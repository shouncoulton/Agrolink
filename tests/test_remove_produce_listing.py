"""Tests for Produce Listing Removal (Farmer Dashboard remove button and platform-wide deletion)."""
import unittest
import uuid
from decimal import Decimal

from app import create_app
from extensions import db, limiter
from models import User, Product, Order, MarketPrice


class TestRemoveProduceListing(unittest.TestCase):
    """Verify that removing a produce listing works from the dashboard modal and propagates everywhere."""

    def setUp(self):
        self.app = create_app()
        self.app.config['TESTING'] = True
        self.app.config['WTF_CSRF_ENABLED'] = False
        self.client = self.app.test_client()
        self.ctx = self.app.app_context()
        self.ctx.push()

        limiter.reset()
        self.uid = uuid.uuid4().hex[:8]

        # 1. Create Farmer
        self.farmer = User(
            name=f"Farmer {self.uid}",
            email=f"farmer_{self.uid}@agrolink.lk",
            role='farmer',
            phone='+94771234567',
            location='Kandy',
            latitude=7.2906,
            longitude=80.6337,
            is_active=True
        )
        self.farmer.set_password("FarmerPass123!")

        # 2. Create Another Farmer
        self.other_farmer = User(
            name=f"OtherFarmer {self.uid}",
            email=f"otherfarmer_{self.uid}@agrolink.lk",
            role='farmer',
            phone='+94771234568',
            location='Matale',
            latitude=7.4675,
            longitude=80.6234,
            is_active=True
        )
        self.other_farmer.set_password("FarmerPass123!")

        # 3. Create Buyer
        self.buyer = User(
            name=f"Buyer {self.uid}",
            email=f"buyer_{self.uid}@agrolink.lk",
            role='buyer',
            phone='+94771234569',
            location='Colombo',
            latitude=6.9271,
            longitude=79.8612,
            is_active=True
        )
        self.buyer.set_password("BuyerPass123!")

        db.session.add_all([self.farmer, self.other_farmer, self.buyer])
        db.session.commit()

        # 4. Create Produce Listings
        self.product_mango = Product(
            farmer_id=self.farmer.id,
            name=f"Mango Test {self.uid}",
            category="Fruits",
            description="Sweet Karthacolomban mangoes",
            quantity_kg=500.0,
            price_per_kg=220.0,
            location="Kandy",
            is_available=True,
            is_deleted=False
        )

        self.product_carrot = Product(
            farmer_id=self.farmer.id,
            name=f"Carrot Test {self.uid}",
            category="Roots & Tubers",
            description="Fresh Nuwara Eliya carrots",
            quantity_kg=300.0,
            price_per_kg=180.0,
            location="Kandy",
            is_available=True,
            is_deleted=False
        )

        self.other_product = Product(
            farmer_id=self.other_farmer.id,
            name=f"Papaya Test {self.uid}",
            category="Fruits",
            description="Ripe Red Lady Papaya",
            quantity_kg=200.0,
            price_per_kg=150.0,
            location="Matale",
            is_available=True,
            is_deleted=False
        )

        db.session.add_all([self.product_mango, self.product_carrot, self.other_product])
        db.session.commit()

    def tearDown(self):
        Order.query.filter(Order.product_id.in_([self.product_mango.id, self.product_carrot.id, self.other_product.id])).delete(synchronize_session=False)
        Product.query.filter(Product.id.in_([self.product_mango.id, self.product_carrot.id, self.other_product.id])).delete(synchronize_session=False)
        User.query.filter(User.id.in_([self.farmer.id, self.other_farmer.id, self.buyer.id])).delete(synchronize_session=False)
        db.session.commit()
        self.ctx.pop()

    def _login(self, email, password):
        self.client.get('/auth/logout', follow_redirects=True)
        return self.client.post('/auth/login', data={'email': email, 'password': password}, follow_redirects=True)

    def test_farmer_dashboard_renders_remove_modal_and_form(self):
        """Farmer dashboard must render the produce cards with Remove button and the delete modal with a form."""
        self._login(self.farmer.email, "FarmerPass123!")
        resp = self.client.get('/dashboard', follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        html = resp.data.decode('utf-8')
        # Check produce cards are visible
        self.assertIn(self.product_mango.name, html)
        self.assertIn(self.product_carrot.name, html)

        # Check remove button attributes
        self.assertIn(f'data-product-id="{self.product_mango.id}"', html)
        self.assertIn('openDeleteListingModal', html)

        # Check modal markup and form exist in DOM
        self.assertIn('id="delete-listing-modal"', html)
        self.assertIn('id="delete-listing-modal-form"', html)
        self.assertIn('id="delete-listing-modal-desc"', html)
        self.assertIn('delete-listing-modal-submit-btn', html)

    def test_delete_product_route_soft_deletes_and_sets_reason(self):
        """Posting to /marketplace/product/<id>/delete marks product as is_deleted=True, is_available=False."""
        self._login(self.farmer.email, "FarmerPass123!")

        resp = self.client.post(f'/marketplace/product/{self.product_mango.id}/delete', follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'Product removed from listing.', resp.data)

        # Verify database state
        db.session.expire_all()
        prod = db.session.get(Product, self.product_mango.id)
        self.assertTrue(prod.is_deleted)
        self.assertFalse(prod.is_available)
        self.assertEqual(prod.hidden_reason, 'deleted_by_farmer')

    def test_removed_product_vanishes_from_all_relevant_places(self):
        """Once removed, product must be excluded from dashboard, marketplace, search, prices, deals, and detail."""
        self._login(self.farmer.email, "FarmerPass123!")

        # 1. Delete the mango product
        self.client.post(f'/marketplace/product/{self.product_mango.id}/delete', follow_redirects=True)

        # 2. Check Farmer Dashboard: Mango gone, Carrot remains
        dash_resp = self.client.get('/dashboard', follow_redirects=True)
        dash_html = dash_resp.data.decode('utf-8')
        self.assertNotIn(self.product_mango.name, dash_html)
        self.assertIn(self.product_carrot.name, dash_html)

        # 3. Check Public Marketplace: Mango gone, Carrot remains
        self.client.get('/auth/logout', follow_redirects=True)
        mkt_resp = self.client.get('/marketplace', follow_redirects=True)
        mkt_html = mkt_resp.data.decode('utf-8')
        self.assertNotIn(self.product_mango.name, mkt_html)
        self.assertIn(self.product_carrot.name, mkt_html)

        # 4. Check Marketplace Search
        search_resp = self.client.get(f'/marketplace?q={self.uid}', follow_redirects=True)
        search_html = search_resp.data.decode('utf-8')
        self.assertNotIn(self.product_mango.name, search_html)
        self.assertIn(self.product_carrot.name, search_html)

        # 5. Check Category Filter (Fruits)
        cat_resp = self.client.get('/marketplace?category=Fruits', follow_redirects=True)
        cat_html = cat_resp.data.decode('utf-8')
        self.assertNotIn(self.product_mango.name, cat_html)

        # 6. Check Product Detail Page: Returns 404
        detail_resp = self.client.get(f'/marketplace/product/{self.product_mango.id}')
        self.assertEqual(detail_resp.status_code, 404)

        # 7. Check Related Products on another Fruits product
        other_detail_resp = self.client.get(f'/marketplace/product/{self.other_product.id}')
        self.assertEqual(other_detail_resp.status_code, 200)
        self.assertNotIn(self.product_mango.name, other_detail_resp.data.decode('utf-8'))

        # 8. Check Home Page
        home_resp = self.client.get('/', follow_redirects=True)
        self.assertNotIn(self.product_mango.name, home_resp.data.decode('utf-8'))

        # 9. Check Prices & Bids
        prices_resp = self.client.get('/prices', follow_redirects=True)
        self.assertNotIn(self.product_mango.name, prices_resp.data.decode('utf-8'))

        bids_resp = self.client.get('/prices/bids', follow_redirects=True)
        self.assertNotIn(self.product_mango.name, bids_resp.data.decode('utf-8'))

        # 10. Check Buyer Dashboard (Best Deals)
        self._login(self.buyer.email, "BuyerPass123!")
        buyer_dash_resp = self.client.get('/dashboard', follow_redirects=True)
        self.assertNotIn(self.product_mango.name, buyer_dash_resp.data.decode('utf-8'))

        # 11. Check Order Placement Page: Returns 404
        order_place_resp = self.client.get(f'/orders/place/{self.product_mango.id}')
        self.assertEqual(order_place_resp.status_code, 404)

        # 12. Check Order Quote API: Returns 404
        quote_resp = self.client.post('/orders/quote', json={
            'product_id': self.product_mango.id,
            'quantity_kg': 10,
            'fulfillment_type': 'pickup'
        })
        self.assertEqual(quote_resp.status_code, 404)

    def test_pre_existing_orders_for_deleted_product_remain_functional(self):
        """Historical orders on a removed product can still be viewed, confirmed, and rejected without errors."""
        # Buyer places an order before deletion
        order = Order(
            buyer_id=self.buyer.id,
            product_id=self.product_mango.id,
            quantity_kg=50.0,
            items_total=Decimal('11000.00'),
            delivery_fee=Decimal('0.00'),
            total_price=Decimal('11000.00'),
            status='pending',
            fulfillment_type='pickup',
            notes="Order prior to deletion"
        )
        self.product_mango.quantity_kg -= 50.0
        db.session.add(order)
        db.session.commit()

        # Farmer deletes the listing
        self._login(self.farmer.email, "FarmerPass123!")
        self.client.post(f'/marketplace/product/{self.product_mango.id}/delete', follow_redirects=True)

        # Farmer can still view the pending order
        order_detail_resp = self.client.get(f'/orders/{order.id}')
        self.assertEqual(order_detail_resp.status_code, 200)
        self.assertIn(self.product_mango.name.encode('utf-8'), order_detail_resp.data)

        # Farmer rejects order: stock restored, but product stays is_available=False because is_deleted=True
        reject_resp = self.client.post(f'/orders/{order.id}/update-status', data={
            'status': 'rejected',
            'rejection_reason': 'Listing removed and farm out of stock'
        }, follow_redirects=True)
        self.assertEqual(reject_resp.status_code, 200)

        db.session.expire_all()
        reloaded_prod = db.session.get(Product, self.product_mango.id)
        self.assertTrue(reloaded_prod.is_deleted)
        self.assertFalse(reloaded_prod.is_available)
        self.assertEqual(reloaded_prod.quantity_kg, 500.0)

    def test_authorization_checks_on_delete_product(self):
        """Only the owner farmer can delete a product; non-owners or buyers are denied."""
        # 1. Unauthenticated -> redirects to login
        resp = self.client.post(f'/marketplace/product/{self.product_mango.id}/delete')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/auth/login', resp.headers['Location'])

        # 2. Buyer -> redirected with Access Denied flash
        self._login(self.buyer.email, "BuyerPass123!")
        resp = self.client.post(f'/marketplace/product/{self.product_mango.id}/delete', follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'Access denied', resp.data)

        # 3. Other Farmer -> 404 Not Found (cannot access another farmer's product)
        self._login(self.other_farmer.email, "FarmerPass123!")
        resp = self.client.post(f'/marketplace/product/{self.product_mango.id}/delete')
        self.assertEqual(resp.status_code, 404)
