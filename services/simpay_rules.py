"""
SimPay Rules and Decision Engine.

Single source of truth for:
- Checkout input validation (form errors)
- Decision rules (expired, declined, insufficient funds, success)
- Card brand detection
- Test card constants and scenarios for the help box, tests, and documentation
"""
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

# Sri Lanka timezone for expiry evaluations
COLOMBO_TZ = timezone(timedelta(hours=5, minutes=30))

# Special Simulated Test Cards
CARD_DECLINED = "4000000000000002"
CARD_INSUFFICIENT_FUNDS = "4000000000000003"
CARD_SUCCESS_SAMPLE = "4242424242424242"

# Standard Decline Reasons & Friendly Hints
FAILURE_REASONS: Dict[str, str] = {
    'card_expired': "Your card has expired.",
    'card_declined': "Your card was declined.",
    'insufficient_funds': "Your card has insufficient funds.",
}

FAILURE_HINTS: Dict[str, str] = {
    'card_expired': "Please use a valid card or contact your bank.",
    'card_declined': "Please try another card or contact your bank.",
    'insufficient_funds': "Please use a different card.",
}

# Responsive Test Card Scenarios for the Help Box
TEST_CARD_SCENARIOS: List[Dict[str, str]] = [
    {
        'scenario': 'Successful payment',
        'badge': 'Success',
        'badge_cls': 'bg-emerald-100 text-emerald-800',
        'card_number': '4242 4242 4242 4242',
        'card_display': 'Any 16-digit number, e.g. 4242 4242 4242 4242',
        'expiry': '12/30',
        'expiry_display': 'Any future date (e.g. 12/30)',
        'cvv': '123',
        'cvv_display': 'Any 3 digits',
        'name': 'Bandara Jayasuriya',
    },
    {
        'scenario': 'Card declined',
        'badge': 'Declined',
        'badge_cls': 'bg-red-100 text-red-800',
        'card_number': '4000 0000 0000 0002',
        'card_display': '4000 0000 0000 0002',
        'expiry': '12/30',
        'expiry_display': 'Any future date',
        'cvv': '123',
        'cvv_display': 'Any 3 digits',
        'name': 'Sunil Perera',
    },
    {
        'scenario': 'Insufficient funds',
        'badge': 'Low Balance',
        'badge_cls': 'bg-amber-100 text-amber-800',
        'card_number': '4000 0000 0000 0003',
        'card_display': '4000 0000 0000 0003',
        'expiry': '12/30',
        'expiry_display': 'Any future date',
        'cvv': '123',
        'cvv_display': 'Any 3 digits',
        'name': 'Nimal Silva',
    },
    {
        'scenario': 'Expired card',
        'badge': 'Expired',
        'badge_cls': 'bg-purple-100 text-purple-800',
        'card_number': '4242 4242 4242 4242',
        'card_display': 'Any card number with a past expiry date, e.g. 08/24',
        'expiry': '08/24',
        'expiry_display': 'Past date (e.g. 08/24)',
        'cvv': '123',
        'cvv_display': 'Any 3 digits',
        'name': 'Kamal Gunaratne',
    },
]


def validate_luhn(card_number: str) -> bool:
    """Validate card number using the standard Luhn checksum algorithm."""
    digits = [int(c) for c in card_number if c.isdigit()]
    if len(digits) < 13 or len(digits) > 19:
        return False
    odd_digits = digits[-1::-2]
    even_digits = digits[-2::-2]
    total = sum(odd_digits)
    for d in even_digits:
        total += sum(divmod(d * 2, 10))
    return total % 10 == 0


def detect_card_brand(clean_number: str) -> str:
    """
    Detect card brand from first digits:
    - 4 = Visa
    - 51 to 55 and 2221 to 2720 = Mastercard
    - otherwise "Card"
    """
    digits = clean_number.replace(' ', '').replace('-', '')
    if digits.startswith('4'):
        return 'Visa'
    if len(digits) >= 2:
        try:
            prefix2 = int(digits[:2])
            if 51 <= prefix2 <= 55:
                return 'Mastercard'
        except ValueError:
            pass
    if len(digits) >= 4:
        try:
            prefix4 = int(digits[:4])
            if 2221 <= prefix4 <= 2720:
                return 'Mastercard'
        except ValueError:
            pass
    return 'Card'


def validate_checkout_form(
    cardholder_name: Optional[str],
    raw_card_number: Optional[str],
    raw_expiry: Optional[str],
    raw_cvv: Optional[str],
    require_luhn: bool = False,
) -> Tuple[bool, Optional[str], Dict[str, str]]:
    """
    Validate checkout form fields according to SimPay rules.

    Form validation errors do NOT create a failed payment record and do NOT
    count toward MAX_PAYMENT_ATTEMPTS_PER_ORDER.

    Returns:
        (is_valid, error_message, cleaned_dict)
    """
    cleaned: Dict[str, str] = {
        'cardholder_name': (cardholder_name or '').strip(),
        'clean_card_number': '',
        'clean_expiry': (raw_expiry or '').strip(),
        'clean_cvv': (raw_cvv or '').strip(),
    }

    # 1. Cardholder name: required, 2 to 60 characters
    name = cleaned['cardholder_name']
    if len(name) < 2 or len(name) > 60:
        return False, "Cardholder name is required (2 to 60 characters).", cleaned

    # 2. Card number: digits only after removing spaces and dashes, exactly 16 digits
    clean_num = (raw_card_number or '').replace(' ', '').replace('-', '')
    cleaned['clean_card_number'] = clean_num
    if not (clean_num.isdigit() and len(clean_num) == 16):
        return False, "Enter a 16-digit card number.", cleaned

    # Optional Luhn check (default False)
    if require_luhn:
        if not validate_luhn(clean_num):
            return False, "Invalid card number. Checksum validation failed.", cleaned

    # 3. Expiry: format MM/YY, month 01 to 12
    expiry_match = re.match(r'^\s*(\d{2})\s*/\s*(\d{2})\s*$', cleaned['clean_expiry'])
    if not expiry_match:
        return False, "Enter a valid expiry date (MM/YY).", cleaned
    month = int(expiry_match.group(1))
    year_2digit = expiry_match.group(2)
    if month < 1 or month > 12:
        return False, "Enter a valid expiry date (MM/YY).", cleaned
    cleaned['clean_expiry'] = f"{month:02d}/{year_2digit}"

    # 4. CVV: exactly 3 digits
    cvv = cleaned['clean_cvv']
    if not (cvv.isdigit() and len(cvv) == 3):
        return False, "Enter the 3-digit security code.", cleaned

    return True, None, cleaned


def is_card_expired(clean_expiry: str, now_dt: Optional[datetime] = None) -> bool:
    """
    Check if a card expiry is earlier than current month in Asia/Colombo time.
    The card is valid through the LAST day of its expiry month.
    The current month (e.g. 11/26 in November 2026) is NOT expired.
    """
    if now_dt is None:
        try:
            from zoneinfo import ZoneInfo
            now_colombo = datetime.now(ZoneInfo("Asia/Colombo"))
        except Exception:
            now_colombo = datetime.now(COLOMBO_TZ)
    else:
        if now_dt.tzinfo is None:
            now_colombo = now_dt.replace(tzinfo=COLOMBO_TZ)
        else:
            now_colombo = now_dt.astimezone(COLOMBO_TZ)

    month_str, year_str = clean_expiry.split('/')
    month = int(month_str)
    year = 2000 + int(year_str)

    current_year = now_colombo.year
    current_month = now_colombo.month

    if year < current_year:
        return True
    if year == current_year and month < current_month:
        return True
    return False


def decide_payment(
    clean_card_number: str,
    clean_expiry: str,
    now_dt: Optional[datetime] = None,
) -> Tuple[str, Optional[str], Optional[str]]:
    """
    Apply SimPay decision rules in strict order:
    a. EXPIRED: code 'card_expired', message "Your card has expired."
    b. 4000 0000 0000 0002 -> DECLINED, code 'card_declined', message "Your card was declined."
    c. 4000 0000 0000 0003 -> DECLINED, code 'insufficient_funds', message "Your card has insufficient funds."
    d. EVERYTHING ELSE (any other 16-digit number, including 4242 4242 4242 4242) -> SUCCESS.

    Returns:
        (status, failure_code, failure_reason)
    """
    clean_num = clean_card_number.replace(' ', '').replace('-', '')

    # a. Expired check (expiry beats special cards)
    if is_card_expired(clean_expiry, now_dt=now_dt):
        return 'failed', 'card_expired', FAILURE_REASONS['card_expired']

    # b. Card declined
    if clean_num == CARD_DECLINED:
        return 'failed', 'card_declined', FAILURE_REASONS['card_declined']

    # c. Insufficient funds
    if clean_num == CARD_INSUFFICIENT_FUNDS:
        return 'failed', 'insufficient_funds', FAILURE_REASONS['insufficient_funds']

    # d. Everything else succeeds
    return 'success', None, None


def get_failure_hint(failure_code: Optional[str], failure_reason: Optional[str] = None) -> str:
    """Return friendly failure hint for result page."""
    if failure_code == 'card_expired' or (failure_reason and 'expired' in failure_reason.lower()):
        return FAILURE_HINTS['card_expired']
    elif failure_code == 'card_declined' or (failure_reason and 'declined' in failure_reason.lower()):
        return FAILURE_HINTS['card_declined']
    elif failure_code == 'insufficient_funds' or (failure_reason and 'insufficient' in failure_reason.lower()):
        return FAILURE_HINTS['insufficient_funds']
    return "Please try another card or contact your bank."


def mask_card_number(card_last4: Optional[str]) -> str:
    """Format masked card number: **** **** **** last4"""
    last4 = (card_last4 or '').strip()[-4:] if card_last4 else '••••'
    return f"**** **** **** {last4}"
