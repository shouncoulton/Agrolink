"""Notifications service for AgroLink.

Provides dispatch hooks for user alerts, transactional messages, and administrative interventions.
"""
import logging
import urllib.parse
from datetime import datetime

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Message builder (pure function — testable with no DB/app context)
# ---------------------------------------------------------------------------

def build_payment_success_farmer_message(order, payment) -> str:
    """
    Build the WhatsApp text message sent to the FARMER when payment succeeds.
    Plain text, no HTML. Kept under 1000 characters.

    Delivery orders include: delivery address + Google Maps link.
    Pickup orders omit those lines.

    Args:
        order:   Order ORM object (product, buyer, fulfillment_type, delivery_address, etc.)
        payment: Payment ORM object (amount, txn_ref)

    Returns:
        Formatted plain-text string.
    """
    # Safe attribute access
    order_id = order.id
    amount = f"{float(order.total_price):,.2f}"

    product_name = ''
    qty_kg = ''
    try:
        product_name = order.product.name if order.product else 'Product'
        q = float(order.quantity_kg)
        qty_kg = f"{int(q) if q.is_integer() else q}"
    except Exception:
        product_name = 'Product'
        qty_kg = str(getattr(order, 'quantity_kg', '?'))

    buyer_name = ''
    buyer_contact = ''
    try:
        buyer = order.buyer
        buyer_name = buyer.name if buyer else 'Buyer'
        # Prefer WhatsApp number, fall back to phone
        buyer_contact = (
            getattr(buyer, 'whatsapp_number', None)
            or getattr(buyer, 'phone', None)
            or 'N/A'
        )
    except Exception:
        buyer_name = 'Buyer'
        buyer_contact = 'N/A'

    lines = [
        "AgroLink: Payment received",
        f"Order #{order_id} | LKR {amount} (paid)",
        f"Items: {product_name} {qty_kg} kg",
        f"Buyer: {buyer_name}",
        f"Phone: {buyer_contact}",
    ]

    # Delivery-only lines
    if getattr(order, 'fulfillment_type', 'pickup') == 'delivery':
        address = getattr(order, 'delivery_address', '') or ''
        # Truncate long addresses
        if len(address) > 120:
            address = address[:117] + '...'
        if address:
            lines.append(f"Deliver to: {address}")

        lat = getattr(order, 'delivery_lat', None)
        lng = getattr(order, 'delivery_lng', None)
        if lat and lng:
            lines.append(f"Map: https://www.google.com/maps?q={lat},{lng}")

    lines.append("Please prepare the order.")

    msg = '\n'.join(lines)
    # Hard cap at 1000 characters
    if len(msg) > 1000:
        msg = msg[:997] + '...'
    return msg


def build_payment_confirm_buyer_wame_message(order, payment) -> str:
    """
    Build a prefilled wa.me text the BUYER sends to the FARMER from their own phone.
    This is not sent by the platform; it opens in the buyer's WhatsApp app.

    Returns:
        Plain-text string (not URL-encoded — caller URL-encodes it).
    """
    order_id = order.id
    amount = f"{float(order.total_price):,.2f}"
    txn_ref = payment.txn_ref if payment else 'N/A'

    product_name = ''
    qty_kg = ''
    try:
        product_name = order.product.name if order.product else 'Product'
        q = float(order.quantity_kg)
        qty_kg = f"{int(q) if q.is_integer() else q}"
    except Exception:
        product_name = 'Product'
        qty_kg = str(getattr(order, 'quantity_kg', '?'))

    return (
        f"Hi! I've completed payment for Order #{order_id} on AgroLink.\n"
        f"Amount: LKR {amount}\n"
        f"Items: {product_name} {qty_kg} kg\n"
        f"Ref: {txn_ref}\n"
        f"Please confirm receipt. Thank you!"
    )


def build_farmer_to_buyer_wame_message(order) -> str:
    """
    Short prefilled text from FARMER to BUYER (wa.me button on farmer's order page).
    """
    order_id = order.id
    product_name = ''
    try:
        product_name = order.product.name if order.product else 'your order'
    except Exception:
        product_name = 'your order'
    return (
        f"Hi! I've received payment confirmation for your AgroLink Order #{order_id} "
        f"({product_name}). I'm preparing it now. Thank you!"
    )


# ---------------------------------------------------------------------------
# Notification hooks
# ---------------------------------------------------------------------------

def notify_order_cancelled_by_admin(order, reason, admin):
    """
    Hook called when an administrator cancels an active order.
    Notifies both buyer and farmer regarding the cancellation and reason.

    TODO: Integrate with external SMS / WhatsApp gateway (e.g. Meta Cloud API or local LK gateway)
          and transactional email provider to send immediate alerts to:
          1. Buyer: order.buyer.email / order.buyer.phone
          2. Farmer: order.product.farmer.email / order.product.farmer.phone
    """
    buyer_name = order.buyer.name if order.buyer else f"Buyer #{order.buyer_id}"
    farmer_name = order.product.farmer.name if (order.product and order.product.farmer) else "Farmer"
    product_name = order.product.name if order.product else "Crop"

    logger.info(
        f"[Notification] Order #{order.id} cancelled by Admin {admin.name} ({admin.email}). "
        f"Reason: '{reason}'. Alerting buyer {buyer_name} and farmer {farmer_name} for product '{product_name}'."
    )
    return True


def notify_payment_success(order, payment):
    """
    Called after a payment succeeds (from services/payments.py handle_gateway_result).

    Actions:
    1. Log success for both farmer and buyer.
    2. Send WhatsApp to the FARMER (once per payment via farmer_notified_at guard).
    3. Never fails the payment — catches all exceptions.
    """
    farmer_name = 'N/A'
    try:
        if order.product and order.product.farmer:
            farmer_name = order.product.farmer.name
    except Exception:
        pass

    logger.info(
        "[Payment Notification] SUCCESS: Order #%s payment confirmed via %s "
        "(Txn: %s, Amount: Rs. %s). Buyer: %s, Farmer: %s.",
        order.id, payment.method, payment.txn_ref, payment.amount,
        order.buyer_id, farmer_name
    )

    # ── WhatsApp to FARMER ───────────────────────────────────────────────────
    try:
        _send_farmer_payment_whatsapp(order, payment)
    except Exception as exc:
        logger.error(
            "[Payment Notification] WhatsApp dispatch failed for Order #%s: %s",
            order.id, exc
        )

    return True


def _send_farmer_payment_whatsapp(order, payment):
    """
    Internal: Send WhatsApp to the farmer. Idempotent via payment.farmer_notified_at.
    Records outcome to whatsapp_log regardless of success or failure.
    Never raises — all errors are caught.
    """
    from services.whatsapp import send_whatsapp, log_whatsapp_attempt, _mask_number
    from extensions import db

    # Idempotency guard: only send once per payment
    if payment.farmer_notified_at is not None:
        logger.info(
            "[WhatsApp] Skipping duplicate notification for payment #%s (already sent at %s)",
            payment.id, payment.farmer_notified_at
        )
        return

    farmer = None
    farmer_whatsapp = None
    farmer_id = None

    try:
        if order.product and order.product.farmer:
            farmer = order.product.farmer
            farmer_id = farmer.id
            farmer_whatsapp = (
                getattr(farmer, 'whatsapp_number', None)
                or getattr(farmer, 'phone', None)
            )
    except Exception as exc:
        logger.warning("[WhatsApp] Could not retrieve farmer contact: %s", exc)

    if not farmer_whatsapp:
        logger.info(
            "[WhatsApp] Farmer for Order #%s has no WhatsApp/phone number; skipping send.",
            order.id
        )
        # Still log the skip
        from services.whatsapp import WhatsAppResult
        result = WhatsAppResult(
            ok=False,
            provider=os.getenv('WHATSAPP_PROVIDER', 'console').strip().lower(),
            status='skipped',
            error='Farmer has no WhatsApp or phone number on file.',
        )
        log_whatsapp_attempt(
            result=result,
            to_e164='',
            message='(no number)',
            msg_type='payment_success',
            user_id=farmer_id,
            order_id=order.id,
        )
        return

    message = build_payment_success_farmer_message(order, payment)

    result = None
    try:
        result = send_whatsapp(farmer_whatsapp, message)
    except Exception as exc:
        from services.whatsapp import WhatsAppResult
        result = WhatsAppResult(
            ok=False,
            provider='unknown',
            status='failed',
            error=str(exc)[:300],
        )
        logger.error("[WhatsApp] send_whatsapp raised: %s", exc)

    # Log the attempt to DB regardless of success
    try:
        log_whatsapp_attempt(
            result=result,
            to_e164=farmer_whatsapp,
            message=message,
            msg_type='payment_success',
            user_id=farmer_id,
            order_id=order.id,
        )
    except Exception as exc:
        logger.error("[WhatsApp] log_whatsapp_attempt failed: %s", exc)

    # Mark as notified (even if delivery failed — to avoid spam retries)
    try:
        from models import Payment
        p = Payment.query.get(payment.id)
        if p:
            p.farmer_notified_at = datetime.utcnow()
            payment.farmer_notified_at = p.farmer_notified_at
            db.session.commit()
    except Exception as exc:
        logger.error("[WhatsApp] Could not set farmer_notified_at: %s", exc)


import os


def notify_payment_failed(order, payment):
    """
    Called when a simulated payment fails.
    Logs failure alert. The buyer sees this on the payment result page.
    No WhatsApp is sent to the farmer for a failure.
    """
    logger.info(
        "[Payment Notification] FAILED: Order #%s payment failed via %s "
        "(Txn: %s, Reason: %s). Buyer: %s.",
        order.id, payment.method, payment.txn_ref,
        payment.failure_reason, order.buyer_id
    )
    return True
