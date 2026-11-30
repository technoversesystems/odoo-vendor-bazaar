from odoo.exceptions import UserError
from odoo.tests import tagged

from .test_order import TestOrder


@tagged('post_install', '-at_install')
class TestReview(TestOrder):

    def test_review_after_delivery(self):
        customer = self.so.partner_id
        self.so.action_confirm()
        order = self.so.vb_seller_order_ids.filtered(lambda s: s.seller_id == self.s1)
        with self.assertRaises(UserError):
            self.s1._vb_add_review(customer, 5, 'Too early')

        order.action_ship()
        order.action_deliver()
        self.s1._vb_add_review(customer, 4, 'Good packing')
        self.assertEqual((self.s1.vb_rating, self.s1.vb_review_count), (4, 1))
        # one review per order
        with self.assertRaises(UserError):
            self.s1._vb_add_review(customer, 1, 'Again')
