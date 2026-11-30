import re

from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestSellerPortal(HttpCase):

    def setUp(self):
        super().setUp()
        groups = 'group_ids' if 'group_ids' in self.env['res.users']._fields else 'groups_id'
        self.user = self.env['res.users'].create({
            'name': 'Shop Owner', 'login': 'shopowner', 'password': 'shopowner',
            groups: [(6, 0, self.env.ref('base.group_portal').ids)]})
        self.seller = self.user.partner_id
        self.seller.write({'is_seller': True, 'seller_shop_name': 'Owner Shop', 'seller_state': 'approved'})
        self.other = self.env['res.partner'].create({'name': 'Other', 'is_seller': True, 'seller_state': 'approved'})
        self.other_product = self.env['product.template'].create({'name': 'Not mine', 'vb_seller_id': self.other.id})

    def test_pages_and_product(self):
        self.authenticate('shopowner', 'shopowner')
        for url in ('/my/seller', '/my/seller/products', '/my/seller/orders', '/my/seller/wallet', '/my/seller/product/new',
                    '/my/seller/coupons', '/my/seller/questions', '/my/returns'):
            self.assertEqual(self.url_open(url).status_code, 200, url)
        # another seller's product is hidden
        self.assertEqual(self.url_open('/my/seller/product/%s' % self.other_product.id).status_code, 404)

        self.url_open('/my/seller/product/new', data={'name': 'Hand Bag', 'list_price': '25', 'csrf_token': self.csrf_token()})
        product = self.env['product.template'].search([('vb_seller_id', '=', self.seller.id)])
        self.assertEqual((product.name, product.list_price, product.vb_state), ('Hand Bag', 25, 'pending'))

    def test_public_shop(self):
        self.seller.seller_slug = 'owner-shop'
        self.assertEqual(self.url_open('/sellers').status_code, 200)
        self.assertEqual(self.url_open('/seller/owner-shop').status_code, 200)
        self.assertEqual(self.url_open('/seller/no-such-shop').status_code, 404)

    def csrf_token(self):
        """Read the form token from the new product page."""
        page = self.url_open('/my/seller/product/new').text
        match = re.search(r'<input[^>]*name="csrf_token"[^>]*>', page)
        self.assertTrue(match, page[:300])
        return re.search(r'value="([^"]+)"', match.group(0)).group(1)
