import os
import time
import unittest
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from app import create_app
from extensions import db
from models import AdminAuditLog, Order, Payment, Product, User, WhatsAppLog
from services.gateway_security import sign_payload
from services.notifications import (
    build_farmer_to_buyer_wame_message,
    build_payment_confirm_buyer_wame_message,
    build_payment_success_farmer_message,
    notify_payment_failed,
    notify_payment_success,
)
from services.payments import handle_gateway_result
from services.whatsapp import (
    META_ERROR_MESSAGES,
    WhatsAppResult,
    _e164_to_digits,
    _mask_number,
    send_whatsapp,
)


class TestPayments12C(unittest.TestCase):
    """
    Comprehensive verification for Task 12C deliverables:
    - WhatsApp message content generation for pickup and delivery orders
    - Phone number masking and privacy protection in logs
    - WhatsApp provider selection ('console', 'link', 'meta') and fallback
    - Meta API Cloud API request formatting and friendly error-code mapping
    - Idempotency via payment.farmer_notified_at
    - Failure resilience (WhatsApp errors never fail or roll back the payment)
    - Rejection of invalid phone formats
    - Secret hygiene (tokens never logged or stored)
    - UI backup buttons (wa.me) and privacy visibility rules
    - Admin WhatsApp log and test send with rate limiting
    """

    def setUp(self):
        self.app = create_app()
        self.app.config['TESTING'] = True
        self.app.config['WTF_CSRF_ENABLED'] = False
        self.app.config['PAYMENT_GATEWAY_SECRET'] = 'unit-test-12c-secret-2026'
        self.client = self.app.test_client()
        self.ctx = self.app.app_context()
        self.ctx.push()

        self.uid = uuid.uuid4().hex[:8]

        # 1. Seed Farmer
        self.farmer = User(
            name=f"Farmer {self.uid}",
            email=f"farmer_{self.uid}@agrolink.lk",
            role="farmer",
            phone="0771234567",
            whatsapp_number="+94771234567",
            location="Dambulla",
            wallet_balance=Decimal('0.00'),
            is_active=True,
            session_version=1,
        )
        self.farmer.set_password("FarmerPass!2026")

        # 2. Seed Buyer
        self.buyer = User(
            name=f"Buyer {self.uid}",
            email=f"buyer_{self.uid}@agrolink.lk",
            role="buyer",
            phone="0719876543",
            whatsapp_number="+94719876543",
            location="Colombo",
            wallet_balance=Decimal('0.00'),
            is_active=True,
            session_version=1,
        )
        self.buyer.set_password("BuyerPass!2026")

        # 3. Seed Admin
        self.admin = User(
            name=f"Admin {self.uid}",
            email=f"admin_{self.uid}@agrolink.lk",
            role="admin",
            phone="0779998888",
            whatsapp_number="+94779998888",
            is_active=True,
            session_version=1,
        )
        self.admin.set_password("AdminPass!2026")

        db.session.add_all([self.farmer, self.buyer, self.admin])
        db.session.commit()

        # 4. Seed Product
        self.product = Product(
            farmer_id=self.farmer.id,
            name="Organic Carrots",
            category="Vegetables",
            quantity_kg=100.0,
            price_per_kg=350.0,
            is_available=True,
            offers_delivery=True,
        )
        db.session.add(self.product)
        db.session.commit()

        # 5. Seed Delivery Order
        self.delivery_order = Order(
            buyer_id=self.buyer.id,
            product_id=self.product.id,
            quantity_kg=10.0,
            total_price=Decimal('3800.00'),
            items_total=Decimal('3500.00'),
            delivery_fee=Decimal('300.00'),
            fulfillment_type='delivery',
            delivery_address="No. 45 Peradeniya Road, Kandy",
            delivery_lat=Decimal('7.290572'),
            delivery_lng=Decimal('80.633728'),
            status='confirmed',
            payment_status='unpaid',
        )
        db.session.add(self.delivery_order)

        # 6. Seed Pickup Order
        self.pickup_order = Order(
            buyer_id=self.buyer.id,
            product_id=self.product.id,
            quantity_kg=5.0,
            total_price=Decimal('1750.00'),
            items_total=Decimal('1750.00'),
            delivery_fee=Decimal('0.00'),
            fulfillment_type='pickup',
            status='confirmed',
            payment_status='unpaid',
        )
        db.session.add(self.pickup_order)
        db.session.commit()

        # Seed initial payment for delivery order
        from datetime import datetime, timedelta
        self.payment = Payment(
            order_id=self.delivery_order.id,
            amount=Decimal('3800.00'),
            method='card',
            status='initiated',
            txn_ref=f"SP-TEST12C{self.uid.upper()[:6]}",
            expires_at=datetime.utcnow() + timedelta(minutes=15),
        )
        db.session.add(self.payment)
        db.session.commit()

    def tearDown(self):
        db.session.rollback()
        # Clean up seeded records
        Payment.query.filter(Payment.txn_ref.like(f"%{self.uid.upper()[:6]}%")).delete(synchronize_session=False)
        WhatsAppLog.query.filter(WhatsAppLog.to_number_masked.like("%4567%")).delete(synchronize_session=False)
        Order.query.filter_by(buyer_id=self.buyer.id).delete(synchronize_session=False)
        Product.query.filter_by(farmer_id=self.farmer.id).delete(synchronize_session=False)
        User.query.filter(User.id.in_([self.farmer.id, self.buyer.id, self.admin.id])).delete(synchronize_session=False)
        db.session.commit()
        self.ctx.pop()

    # -----------------------------------------------------------------------
    # 1. Message Content Tests (Delivery vs. Pickup)
    # -----------------------------------------------------------------------
    def test_message_content_pickup(self):
        """Pickup orders must omit delivery address and map links."""
        msg = build_payment_success_farmer_message(self.pickup_order, self.payment)
        self.assertIn("AgroLink: Payment received", msg)
        self.assertIn(f"Order #{self.pickup_order.id}", msg)
        self.assertIn("LKR 1,750.00 (paid)", msg)
        self.assertIn("Items: Organic Carrots 5 kg", msg)
        self.assertIn(f"Buyer: {self.buyer.name}", msg)
        self.assertIn("Please prepare the order.", msg)
        # Pickup omissions
        self.assertNotIn("Deliver to:", msg)
        self.assertNotIn("google.com/maps", msg)
        self.assertLessEqual(len(msg), 1000)

    def test_message_content_delivery(self):
        """Delivery orders must include address and Google Maps coordinates link."""
        msg = build_payment_success_farmer_message(self.delivery_order, self.payment)
        self.assertIn("AgroLink: Payment received", msg)
        self.assertIn(f"Order #{self.delivery_order.id}", msg)
        self.assertIn("Deliver to: No. 45 Peradeniya Road, Kandy", msg)
        self.assertIn("Map: https://www.google.com/maps?q=7.290572,80.633728", msg)
        self.assertIn("Please prepare the order.", msg)
        self.assertLessEqual(len(msg), 1000)

    def test_message_content_truncates_long_address(self):
        """Extremely long delivery addresses must be truncated without exceeding 1000 characters."""
        self.delivery_order.delivery_address = "A" * 200
        msg = build_payment_success_farmer_message(self.delivery_order, self.payment)
        self.assertLessEqual(len(msg), 1000)
        self.assertIn("Deliver to: " + "A" * 117 + "...", msg)

    # -----------------------------------------------------------------------
    # 2. Number Masking & Digits-Only Tests
    # -----------------------------------------------------------------------
    def test_masking_function(self):
        """Phone numbers must be masked to hide PII: e.g. +94*****4567."""
        masked = _mask_number("+94771234567")
        self.assertTrue(masked.startswith("+94"))
        self.assertTrue(masked.endswith("4567"))
        self.assertNotIn("123", masked)
        self.assertIn("*", masked)

    def test_digits_only_conversion(self):
        """_e164_to_digits strips the leading '+' for Meta API and wa.me."""
        self.assertEqual(_e164_to_digits("+94771234567"), "94771234567")
        self.assertEqual(_e164_to_digits("0771234567"), "0771234567")

    # -----------------------------------------------------------------------
    # 3. Provider Selection & Fallback Tests
    # -----------------------------------------------------------------------
    def test_provider_console_default(self):
        """Console provider returns status 'skipped' and logs to console/db."""
        with patch.dict(os.environ, {'WHATSAPP_PROVIDER': 'console'}):
            res = send_whatsapp("+94771234567", "Test hello")
            self.assertTrue(res.ok)
            self.assertEqual(res.provider, 'console')
            self.assertEqual(res.status, 'skipped')

    def test_provider_link(self):
        """Link provider returns status 'skipped' and generates a wa.me URL."""
        with patch.dict(os.environ, {'WHATSAPP_PROVIDER': 'link'}):
            res = send_whatsapp("+94771234567", "Hello Farmer!")
            self.assertTrue(res.ok)
            self.assertEqual(res.provider, 'link')
            self.assertEqual(res.status, 'skipped')
            self.assertIsNotNone(res.wa_me_link)
            self.assertIn("https://wa.me/94771234567?text=", res.wa_me_link)

    def test_provider_meta_fallback_when_vars_missing(self):
        """If WHATSAPP_PROVIDER=meta but tokens are missing, fall back to console with warning."""
        with patch.dict(os.environ, {'WHATSAPP_PROVIDER': 'meta', 'META_WA_ACCESS_TOKEN': '', 'META_WA_PHONE_NUMBER_ID': ''}):
            res = send_whatsapp("+94771234567", "Test fallback")
            self.assertTrue(res.ok)
            self.assertEqual(res.provider, 'console')
            self.assertEqual(res.status, 'skipped')

    @patch('requests.post')
    def test_provider_meta_mocked_success(self, mock_post):
        """Meta 2xx response returns status 'accepted' (NOT 'delivered')."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"messages": [{"id": "wamid.TESTMSG123"}]}
        mock_post.return_value = mock_resp

        env_overrides = {
            'WHATSAPP_PROVIDER': 'meta',
            'META_WA_ACCESS_TOKEN': 'test-secret-token-do-not-log',
            'META_WA_PHONE_NUMBER_ID': '123456789012345',
            'META_WA_API_VERSION': 'v21.0',
            'META_WA_TEMPLATE_NAME': '',
        }
        with patch.dict(os.environ, env_overrides):
            res = send_whatsapp("+94771234567", "Order Confirmed!")
            self.assertTrue(res.ok)
            self.assertEqual(res.provider, 'meta')
            self.assertEqual(res.status, 'accepted')
            self.assertEqual(res.provider_message_id, 'wamid.TESTMSG123')

            # Verify request headers and payload sent to Meta
            mock_post.assert_called_once()
            called_args, called_kwargs = mock_post.call_args
            self.assertIn("Bearer test-secret-token-do-not-log", called_kwargs['headers']['Authorization'])
            self.assertEqual(called_kwargs['json']['to'], '94771234567')
            self.assertEqual(called_kwargs['json']['type'], 'text')
            self.assertEqual(called_kwargs['json']['text']['body'], 'Order Confirmed!')

    # -----------------------------------------------------------------------
    # 4. Error Code Mapping Tests
    # -----------------------------------------------------------------------
    @patch('requests.post')
    def test_error_code_mapping_recipient_not_in_allowed_list(self, mock_post):
        """Error code 131030 maps to friendly guidance regarding allowed list."""
        mock_resp = MagicMock()
        mock_resp.status_code = 400
        mock_resp.json.return_value = {
            "error": {"code": 131030, "message": "Recipient not in allowed list"}
        }
        mock_post.return_value = mock_resp

        env_overrides = {
            'WHATSAPP_PROVIDER': 'meta',
            'META_WA_ACCESS_TOKEN': 'test-token',
            'META_WA_PHONE_NUMBER_ID': '12345',
        }
        with patch.dict(os.environ, env_overrides):
            res = send_whatsapp("+94771234567", "Hello")
            self.assertFalse(res.ok)
            self.assertEqual(res.status, 'failed')
            self.assertEqual(res.error_code, '131030')
            self.assertIn("allowed list", res.error.lower())

    @patch('requests.post')
    def test_error_code_mapping_24_hour_window(self, mock_post):
        """Error code 131047 maps to 24-hour customer window guidance."""
        mock_resp = MagicMock()
        mock_resp.status_code = 400
        mock_resp.json.return_value = {
            "error": {"code": 131047, "message": "Re-engagement message"}
        }
        mock_post.return_value = mock_resp

        env_overrides = {
            'WHATSAPP_PROVIDER': 'meta',
            'META_WA_ACCESS_TOKEN': 'test-token',
            'META_WA_PHONE_NUMBER_ID': '12345',
        }
        with patch.dict(os.environ, env_overrides):
            res = send_whatsapp("+94771234567", "Hello")
            self.assertFalse(res.ok)
            self.assertEqual(res.status, 'failed')
            self.assertEqual(res.error_code, '131047')
            self.assertIn("24-hour", res.error)

    # -----------------------------------------------------------------------
    # 5. Invalid Phone Format Rejection
    # -----------------------------------------------------------------------
    def test_wrong_number_format_rejected(self):
        """Invalid phone numbers must be rejected before attempting dispatch."""
        res = send_whatsapp("invalid_number_123", "Hello")
        self.assertFalse(res.ok)
        self.assertEqual(res.status, 'failed')
        self.assertIn("Invalid phone number format", res.error)

    # -----------------------------------------------------------------------
    # 6. Idempotency & Failure Resilience
    # -----------------------------------------------------------------------
    @patch('requests.post')
    def test_whatsapp_failure_never_breaks_payment(self, mock_post):
        """Even if WhatsApp API raises a network timeout, the payment remains success and wallet credited."""
        import requests
        mock_post.side_effect = requests.exceptions.Timeout("Connection timed out after 8s")

        env_overrides = {
            'WHATSAPP_PROVIDER': 'meta',
            'META_WA_ACCESS_TOKEN': 'test-token',
            'META_WA_PHONE_NUMBER_ID': '12345',
        }
        with patch.dict(os.environ, env_overrides):
            payload = {
                'txn_ref': self.payment.txn_ref,
                'status': 'success',
                'amount': str(self.payment.amount),
                'card_brand': 'Visa',
                'card_last4': '4242',
                'timestamp': int(time.time()),
            }
            sig = sign_payload(payload, self.app.config['PAYMENT_GATEWAY_SECRET'])

            res = handle_gateway_result(payload, sig)
            self.assertTrue(res['success'])
            self.assertEqual(res['status'], 'success')

            # Verify payment and order are paid
            p = Payment.query.get(self.payment.id)
            self.assertEqual(p.status, 'success')
            self.assertEqual(p.order.payment_status, 'paid')

            # Verify WhatsApp failure was recorded in whatsapp_log
            log_entry = WhatsAppLog.query.filter_by(order_id=self.delivery_order.id).first()
            self.assertIsNotNone(log_entry)
            self.assertEqual(log_entry.status, 'failed')
            self.assertEqual(log_entry.to_number_masked, _mask_number(self.farmer.whatsapp_number))

    def test_only_one_message_per_payment(self):
        """Only one WhatsApp message is dispatched per payment (idempotent via farmer_notified_at)."""
        with patch.dict(os.environ, {'WHATSAPP_PROVIDER': 'console'}):
            self.assertIsNone(self.payment.farmer_notified_at)
            # First send
            notify_payment_success(self.delivery_order, self.payment)
            p = Payment.query.get(self.payment.id)
            self.assertIsNotNone(p.farmer_notified_at)

            count_1 = WhatsAppLog.query.filter_by(order_id=self.delivery_order.id).count()
            self.assertEqual(count_1, 1)

            # Second call (repeated callback)
            notify_payment_success(self.delivery_order, self.payment)
            count_2 = WhatsAppLog.query.filter_by(order_id=self.delivery_order.id).count()
            self.assertEqual(count_2, 1)  # No duplicate log or send

    def test_notify_payment_failed_does_not_send_to_farmer(self):
        """notify_payment_failed only alerts the buyer in logs; farmer receives no WhatsApp."""
        notify_payment_failed(self.delivery_order, self.payment)
        count = WhatsAppLog.query.filter_by(order_id=self.delivery_order.id).count()
        self.assertEqual(count, 0)

    # -----------------------------------------------------------------------
    # 7. Privacy & No Secrets in Logs
    # -----------------------------------------------------------------------
    def test_no_secrets_in_logs(self):
        """Secret tokens or unmasked numbers must never appear in WhatsAppLog."""
        test_secret = "SECRET_TOKEN_ABC123XYZ"
        with patch.dict(os.environ, {'WHATSAPP_PROVIDER': 'console', 'META_WA_ACCESS_TOKEN': test_secret}):
            notify_payment_success(self.delivery_order, self.payment)
            logs = WhatsAppLog.query.all()
            for log in logs:
                self.assertNotIn(test_secret, log.message)
                self.assertNotIn(test_secret, log.error or '')
                self.assertNotIn("0771234567", log.to_number_masked)
                self.assertNotIn("+94771234567", log.to_number_masked)

    # -----------------------------------------------------------------------
    # 8. UI Buttons & Privacy Visibility Rules
    # -----------------------------------------------------------------------
    def test_buyer_backup_button_visibility(self):
        """Buyer sees the 'Tell the farmer on WhatsApp' button on paid order, but not on unpaid."""
        # Unpaid state
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.buyer.id)
        resp = self.client.get(f"/orders/{self.delivery_order.id}")
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn(b"Tell the farmer on WhatsApp", resp.data)

        # Mark paid
        self.delivery_order.payment_status = 'paid'
        self.payment.status = 'success'
        db.session.commit()

        resp = self.client.get(f"/orders/{self.delivery_order.id}")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Tell the farmer on WhatsApp", resp.data)
        self.assertIn(b"https://wa.me/94771234567?text=", resp.data)

        # On payment result page
        resp_res = self.client.get(f"/orders/payment-result/{self.payment.txn_ref}")
        self.assertEqual(resp_res.status_code, 200)
        self.assertIn(b"Tell the farmer on WhatsApp", resp_res.data)

    def test_farmer_order_page_buttons_and_privacy(self):
        """Farmer sees 'Message buyer' and 'Copy payment message' only when order is paid."""
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.farmer.id)

        # Unpaid: farmer does not see buyer contact buttons, address is masked
        resp = self.client.get(f"/orders/{self.delivery_order.id}")
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn(b"Message buyer", resp.data)
        self.assertNotIn(b"Copy payment message", resp.data)
        self.assertIn(b"Contact details available after payment", resp.data)

        # Mark paid
        self.delivery_order.payment_status = 'paid'
        self.payment.status = 'success'
        db.session.commit()

        resp_paid = self.client.get(f"/orders/{self.delivery_order.id}")
        self.assertEqual(resp_paid.status_code, 200)
        self.assertIn(b"Message buyer", resp_paid.data)
        self.assertIn(b"Copy payment message", resp_paid.data)
        self.assertIn(b"No. 45 Peradeniya Road, Kandy", resp_paid.data)

    # -----------------------------------------------------------------------
    # 9. Admin WhatsApp Log & Test Send Form
    # -----------------------------------------------------------------------
    def test_admin_whatsapp_log_access(self):
        """Admin can access /admin/whatsapp-log and filter by status."""
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.admin.id)

        # Create sample log
        w_log = WhatsAppLog(
            user_id=self.farmer.id,
            to_number_masked="+94*****4567",
            type="payment_success",
            message="Test message",
            provider="console",
            status="accepted",
            order_id=self.delivery_order.id,
        )
        db.session.add(w_log)
        db.session.commit()

        resp = self.client.get("/admin/whatsapp-log")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"WhatsApp Notification Log", resp.data)
        self.assertIn(b"+94*****4567", resp.data)
        self.assertIn(b"accepted", resp.data)

        # Test filter
        resp_filt = self.client.get("/admin/whatsapp-log?status=accepted")
        self.assertEqual(resp_filt.status_code, 200)
        self.assertIn(b"+94*****4567", resp_filt.data)

    def test_admin_whatsapp_test_send_dispatch(self):
        """Admin can submit a test message via /admin/whatsapp-test."""
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.admin.id)

        with patch.dict(os.environ, {'WHATSAPP_PROVIDER': 'console'}):
            resp = self.client.post("/admin/whatsapp-test", data={
                'phone': '077 123 4567',
            }, follow_redirects=True)
            self.assertEqual(resp.status_code, 200)
            self.assertIn(b"Message dispatched", resp.data)

            # Check audit log
            audit = AdminAuditLog.query.filter_by(action='whatsapp_test_send').first()
            self.assertIsNotNone(audit)
            self.assertEqual(audit.admin_id, self.admin.id)


if __name__ == '__main__':
    unittest.main()
