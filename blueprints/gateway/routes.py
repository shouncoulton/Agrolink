import logging
import time
from datetime import datetime
from decimal import Decimal
from typing import Optional, Tuple
from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from flask_limiter.util import get_remote_address

from extensions import db, limiter
from models import Order, Payment
from services.gateway_security import sign_payload
from services.payments import handle_gateway_result
from services.simpay_rules import (
    TEST_CARD_SCENARIOS,
    decide_payment,
    detect_card_brand,
    validate_checkout_form,
    validate_luhn,
)

logger = logging.getLogger(__name__)

gateway_bp = Blueprint('gateway', __name__, url_prefix='/gateway')


def get_user_rate_limit_key() -> str:
    """Rate limit per authenticated user ID, falling back to client IP."""
    if current_user and current_user.is_authenticated:
        return f"user:{current_user.id}"
    return get_remote_address()


# Keep backward-compatible helper signatures
def validate_expiry(expiry_str: str) -> Tuple[bool, Optional[str]]:
    """Legacy expiry validator kept for backward compatibility with tests."""
    from services.simpay_rules import is_card_expired, validate_checkout_form
    is_valid, err, _ = validate_checkout_form("Test", "4242424242424242", expiry_str, "123")
    if not is_valid and "expiry" in err.lower():
        return False, err
    if is_card_expired(expiry_str.strip()):
        return False, "Card has expired (check expiry date)."
    return True, None


TEST_CARD_RULES = {
    '4242424242424242': ('success', None),
    '4000000000000002': ('failed', 'Your card was declined.'),
    '4000000000000003': ('failed', 'Your card has insufficient funds.'),
}


@gateway_bp.route('/checkout/<txn_ref>', methods=['GET'])
@login_required
def checkout(txn_ref: str):
    """
    SimPay simulated card payment checkout view.
    Enforces that only the buyer who owns the order can access the session.
    """
    payment = Payment.query.filter_by(txn_ref=txn_ref).first_or_404()

    # Session ownership verification: Buyer who owns the order only
    if payment.order.buyer_id != current_user.id or current_user.role != 'buyer':
        abort(403)

    now = datetime.utcnow()

    # If already finalized, show friendly completed screen
    if payment.status in ('success', 'failed', 'refunded'):
        return render_template('gateway/session_status.html', payment=payment, status_type='completed')

    # If expired, mark and show friendly expired screen
    if payment.expires_at <= now or payment.status == 'expired':
        if payment.status != 'expired':
            payment.status = 'expired'
            payment.failure_reason = "Payment session expired (15-minute limit)."
            db.session.commit()
        return render_template('gateway/session_status.html', payment=payment, status_type='expired')

    return render_template(
        'gateway/checkout.html',
        payment=payment,
        order=payment.order,
        now=now,
        test_card_scenarios=TEST_CARD_SCENARIOS,
    )


@gateway_bp.route('/checkout/<txn_ref>', methods=['POST'])
@login_required
@limiter.limit("10 per minute", key_func=get_user_rate_limit_key)
def process_checkout(txn_ref: str):
    """
    Process simulated payment submission:
    - Form validation (errors do not count as failed attempts)
    - SimPay decision rules: expired, declined, low balance, or success
    - Never store or log full card numbers or CVV
    - Sign result payload with HMAC-SHA256 and deliver via handle_gateway_result
    - Redirect to shop result page
    """
    payment = Payment.query.filter_by(txn_ref=txn_ref).first_or_404()

    if payment.order.buyer_id != current_user.id or current_user.role != 'buyer':
        abort(403)

    now = datetime.utcnow()

    # Check if session is already completed
    if payment.status in ('success', 'failed', 'refunded'):
        return redirect(url_for('payments.payment_result', txn_ref=payment.txn_ref))

    # Check if session has expired
    if payment.expires_at <= now or payment.status == 'expired':
        if payment.status != 'expired':
            payment.status = 'expired'
            payment.failure_reason = "Payment session expired (15-minute limit)."
            db.session.commit()
        return render_template('gateway/session_status.html', payment=payment, status_type='expired')

    # Enforce attempt caps per order
    max_attempts = current_app.config.get('MAX_PAYMENT_ATTEMPTS_PER_ORDER', 5)
    total_attempts = Payment.query.filter_by(order_id=payment.order_id).count()
    if total_attempts > max_attempts:
        flash(f"Maximum payment attempts ({max_attempts}) reached for this order. Please contact support.", "danger")
        return render_template('gateway/session_status.html', payment=payment, status_type='capped')

    # Read form inputs
    cardholder_name = request.form.get('cardholder_name', '')
    raw_card_number = request.form.get('card_number', '')
    raw_expiry = request.form.get('expiry', '')
    raw_cvv = request.form.get('cvv', '')

    # Form Validation
    require_luhn = current_app.config.get('SIMPAY_REQUIRE_LUHN', False)
    is_valid, form_err, cleaned = validate_checkout_form(
        cardholder_name=cardholder_name,
        raw_card_number=raw_card_number,
        raw_expiry=raw_expiry,
        raw_cvv=raw_cvv,
        require_luhn=require_luhn,
    )

    if not is_valid:
        flash(form_err or "Invalid card information.", "danger")
        return render_template(
            'gateway/checkout.html',
            payment=payment,
            order=payment.order,
            now=now,
            test_card_scenarios=TEST_CARD_SCENARIOS,
            form_cardholder_name=cleaned.get('cardholder_name', ''),
            form_expiry=cleaned.get('clean_expiry', ''),
        ), 400

    clean_card_number = cleaned['clean_card_number']
    clean_expiry = cleaned['clean_expiry']

    # Determine simulated card outcome via simpay_rules
    result_status, failure_code, failure_reason = decide_payment(clean_card_number, clean_expiry)

    card_brand = detect_card_brand(clean_card_number)
    card_last4 = clean_card_number[-4:]
    card_expiry = clean_expiry

    logger.info(
        "SimPay decision: txn_ref=%s status=%s code=%s last4=%s",
        payment.txn_ref, result_status, failure_code, card_last4
    )

    # Build signed result payload (NEVER includes full card number or CVV)
    payload = {
        'txn_ref': payment.txn_ref,
        'order_id': payment.order_id,
        'amount': str(payment.amount),
        'status': result_status,
        'failure_reason': failure_reason,
        'failure_code': failure_code,
        'card_brand': card_brand,
        'card_last4': card_last4,
        'card_expiry': card_expiry,
        'timestamp': int(time.time()),
    }

    signature = sign_payload(payload)

    # Deliver to shop service (locking row, idempotent check)
    handle_gateway_result(payload, signature)

    # Redirect to shop payment result page (reads strictly from database)
    return redirect(url_for('payments.payment_result', txn_ref=payment.txn_ref))

