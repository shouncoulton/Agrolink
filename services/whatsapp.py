"""
WhatsApp notification service for AgroLink.

Supports three providers selected via WHATSAPP_PROVIDER env var:
  'meta'    — Meta WhatsApp Cloud API (real messages to verified numbers)
  'link'    — no-send; generates wa.me links and records to log
  'console' — (default) logs to console and DB only

Privacy: full phone numbers are NEVER logged or stored.
         The access token is NEVER logged or printed.
"""
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Meta API error code → friendly admin message mapping
# ---------------------------------------------------------------------------
META_ERROR_MESSAGES = {
    '131030': (
        'Recipient not in allowed list. '
        'Add and verify the number in Meta Developer → WhatsApp API Setup → Recipient phone numbers.'
    ),
    '131047': (
        'Outside the 24-hour messaging window. '
        'The farmer must send a message to the test number first to open the window.'
    ),
    '190': (
        'Access token expired or invalid. '
        'Generate a new temporary token in Meta App Dashboard → WhatsApp API Setup.'
    ),
    '100': (
        'Invalid parameter or wrong Phone Number ID. '
        'Check META_WA_PHONE_NUMBER_ID in your .env file.'
    ),
    '131026': (
        'The recipient is not a WhatsApp user, or the number is not registered.'
    ),
}


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------
@dataclass
class WhatsAppResult:
    ok: bool
    provider: str
    status: str            # 'accepted', 'failed', 'skipped'
    error_code: Optional[str] = None
    error: Optional[str] = None
    provider_message_id: Optional[str] = None
    wa_me_link: Optional[str] = None  # for 'link' provider


# ---------------------------------------------------------------------------
# Phone number helpers
# ---------------------------------------------------------------------------

def _mask_number(e164: str) -> str:
    """
    Mask a phone number for safe logging: +94*****1234.
    Works for any E.164 number; keeps country code + first digit + last 4.
    Example: +94771234567 → +94*****567
    """
    if not e164:
        return '???'
    # keep the + and country code (up to 3 digits) then mask middle, keep last 4
    m = re.match(r'^(\+\d{1,3})(\d+)(\d{4})$', e164.replace(' ', ''))
    if m:
        prefix, middle, last4 = m.group(1), m.group(2), m.group(3)
        return f"{prefix}{'*' * min(len(middle), 5)}{last4}"
    # Fallback: mask everything except first 3 and last 4 chars
    if len(e164) > 7:
        return e164[:3] + '*' * (len(e164) - 7) + e164[-4:]
    return e164[:2] + '***'


def _e164_to_digits(e164: str) -> str:
    """Remove the leading '+' for Meta API (they want digits only, no plus)."""
    return e164.lstrip('+')


# ---------------------------------------------------------------------------
# Provider implementations
# ---------------------------------------------------------------------------

def _send_via_meta(to_e164: str, message: str) -> WhatsAppResult:
    """POST to Meta WhatsApp Cloud API."""
    token = os.getenv('META_WA_ACCESS_TOKEN', '').strip()
    phone_number_id = os.getenv('META_WA_PHONE_NUMBER_ID', '').strip()
    api_version = os.getenv('META_WA_API_VERSION', 'v20.0').strip()
    template_name = os.getenv('META_WA_TEMPLATE_NAME', '').strip()
    template_lang = os.getenv('META_WA_TEMPLATE_LANG', 'en_US').strip()

    missing = []
    if not token:
        missing.append('META_WA_ACCESS_TOKEN')
    if not phone_number_id:
        missing.append('META_WA_PHONE_NUMBER_ID')

    if missing:
        logger.warning(
            "[WhatsApp] Meta provider requested but missing env vars: %s. "
            "Falling back to 'console' provider.",
            ', '.join(missing)
        )
        return _send_via_console(to_e164, message, fallback_note=f"Meta missing: {', '.join(missing)}")

    try:
        import requests as _requests  # import here to avoid issues in tests
    except ImportError:
        return WhatsAppResult(
            ok=False,
            provider='meta',
            status='failed',
            error='requests library not available',
        )

    to_digits = _e164_to_digits(to_e164)
    url = f"https://graph.facebook.com/{api_version}/{phone_number_id}/messages"

    # Build payload: template mode if META_WA_TEMPLATE_NAME is set, else free-form text
    if template_name:
        # Template message: body parameters are single lines (no newlines)
        # Pass the message lines as individual component parameters
        body_lines = [ln.strip() for ln in message.split('\n') if ln.strip()]
        components = [{
            "type": "body",
            "parameters": [{"type": "text", "text": ln} for ln in body_lines[:10]]
        }] if body_lines else []

        payload = {
            "messaging_product": "whatsapp",
            "to": to_digits,
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": template_lang},
                "components": components,
            }
        }
    else:
        # Free-form text message
        payload = {
            "messaging_product": "whatsapp",
            "to": to_digits,
            "type": "text",
            "text": {"body": message}
        }

    # Build headers — NEVER log the token
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    try:
        resp = _requests.post(url, json=payload, headers=headers, timeout=8)
    except _requests.exceptions.Timeout:
        return WhatsAppResult(
            ok=False,
            provider='meta',
            status='failed',
            error='Request timed out after 8 seconds',
        )
    except _requests.exceptions.RequestException as exc:
        return WhatsAppResult(
            ok=False,
            provider='meta',
            status='failed',
            error=f'Network error: {type(exc).__name__}',
        )

    # 2xx → accepted
    if resp.status_code // 100 == 2:
        resp_json = {}
        try:
            resp_json = resp.json()
        except Exception:
            pass
        messages = resp_json.get('messages', [{}])
        msg_id = messages[0].get('id') if messages else None
        logger.info(
            "[WhatsApp/meta] Message accepted for %s — provider_id=%s",
            _mask_number(to_e164), msg_id
        )
        return WhatsAppResult(
            ok=True,
            provider='meta',
            status='accepted',
            provider_message_id=msg_id,
        )

    # Non-2xx → extract error
    error_code = None
    error_msg = f"HTTP {resp.status_code}"
    try:
        err_json = resp.json()
        err_data = err_json.get('error', {})
        err_code = str(err_data.get('code', '')) if err_data.get('code') is not None else ''
        err_subcode = str(err_data.get('error_subcode', '')) if err_data.get('error_subcode') is not None else ''
        error_code = err_code or err_subcode or str(resp.status_code)
        api_message = err_data.get('message', '')
        error_msg = (
            META_ERROR_MESSAGES.get(err_code) or
            META_ERROR_MESSAGES.get(err_subcode) or
            (f"Meta API error: {api_message[:200]}" if api_message else f"HTTP {resp.status_code}")
        )
    except Exception:
        pass

    logger.warning(
        "[WhatsApp/meta] Send failed for %s — code=%s msg=%s",
        _mask_number(to_e164), error_code, error_msg
    )
    return WhatsAppResult(
        ok=False,
        provider='meta',
        status='failed',
        error_code=error_code,
        error=error_msg,
    )


def _send_via_link(to_e164: str, message: str) -> WhatsAppResult:
    """
    Link provider: does not send; produces a wa.me URL for the message log.
    """
    import urllib.parse
    to_digits = _e164_to_digits(to_e164)
    wa_link = f"https://wa.me/{to_digits}?text={urllib.parse.quote(message)}"
    logger.info(
        "[WhatsApp/link] wa.me link generated for %s (not sent)",
        _mask_number(to_e164)
    )
    return WhatsAppResult(
        ok=True,
        provider='link',
        status='skipped',
        wa_me_link=wa_link,
    )


def _send_via_console(to_e164: str, message: str, fallback_note: str = '') -> WhatsAppResult:
    """
    Console provider: logs message to logger and returns skipped.
    """
    note = f" [{fallback_note}]" if fallback_note else ''
    logger.info(
        "[WhatsApp/console%s] Message to %s:\n%s",
        note, _mask_number(to_e164), message
    )
    return WhatsAppResult(
        ok=True,
        provider='console',
        status='skipped',
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def send_whatsapp(to_e164: str, message: str) -> WhatsAppResult:
    """
    Send a WhatsApp message via the configured provider.

    Args:
        to_e164: Recipient phone in E.164 format (e.g. '+94771234567').
        message:  Plain text message body (no HTML).

    Returns:
        WhatsAppResult with ok, provider, status ('accepted'/'failed'/'skipped'),
        error_code, error, provider_message_id.

    Privacy: logs only the masked number.  The token is never logged.
    """
    from utils.phone import normalize_phone_number

    # Validate the number first
    normalized = normalize_phone_number(to_e164)
    if not normalized:
        logger.warning(
            "[WhatsApp] Rejected invalid number format: %s",
            _mask_number(to_e164 or '')
        )
        return WhatsAppResult(
            ok=False,
            provider='none',
            status='failed',
            error=f"Invalid phone number format: {_mask_number(to_e164 or '')}",
        )

    provider = os.getenv('WHATSAPP_PROVIDER', 'console').strip().lower()

    if provider == 'meta':
        return _send_via_meta(normalized, message)
    elif provider == 'link':
        return _send_via_link(normalized, message)
    else:
        return _send_via_console(normalized, message)


# ---------------------------------------------------------------------------
# Log to database (always safe — never fails payment)
# ---------------------------------------------------------------------------

def log_whatsapp_attempt(
    result: WhatsAppResult,
    to_e164: str,
    message: str,
    msg_type: str,
    user_id: Optional[int] = None,
    order_id: Optional[int] = None,
) -> None:
    """
    Persist a WhatsApp send attempt to the whatsapp_log table.
    Never raises; any DB error is swallowed and logged.
    Stores only the masked number — never the full number.
    """
    try:
        from extensions import db
        from models import WhatsAppLog
        entry = WhatsAppLog(
            user_id=user_id,
            to_number_masked=_mask_number(to_e164 or ''),
            type=msg_type,
            message=message[:4000],  # prevent absurdly large text
            provider=result.provider,
            status=result.status,
            error_code=result.error_code,
            error=(result.error or '')[:500] if result.error else None,
            provider_message_id=result.provider_message_id,
            order_id=order_id,
        )
        db.session.add(entry)
        db.session.commit()
    except Exception as exc:
        logger.error("[WhatsApp] Failed to write whatsapp_log entry: %s", exc)
