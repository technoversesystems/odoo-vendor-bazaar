from odoo.exceptions import UserError
from odoo.tests import tagged

from .test_order import TestOrder


@tagged('post_install', '-at_install')
class TestExtras(TestOrder):

    def test_coupon_paid_by_seller(self):
        Coupon = self.env['vb.seller.coupon']
        Coupon.create({'code': 'ALPHA10', 'seller_id': self.s1.id, 'percent': 10, 'min_amount': 150})
        Coupon.create({'code': 'BETA50', 'seller_id': self.s2.id, 'percent': 50, 'min_amount': 100})
        with self.assertRaises(UserError):
            self.so._vb_apply_coupon('nope')
        with self.assertRaises(UserError):
            self.so._vb_apply_coupon('beta50')  # only 40 of Beta products in the cart
        line = self.so._vb_apply_coupon('alpha10')
        self.assertEqual(line.price_unit, -20)
        with self.assertRaises(UserError):
            self.so._vb_apply_coupon('ALPHA10')  # once per seller

        self.so.action_confirm()
        alpha = self.so.vb_seller_order_ids.filtered(lambda s: s.seller_id == self.s1)
        self.assertEqual(alpha.amount_earning, 180 - 20)  # 200 - 10% commission - coupon
        self.assertEqual(line.vb_coupon_id.used_count, 1)

    def test_plan_limit_and_commission(self):
        plan = self.env['vb.seller.plan'].create({'name': 'Starter', 'max_products': 1, 'commission_percent': 5})
        self.s1.vb_plan_id = plan
        with self.assertRaises(UserError):
            self.env['product.template']._vb_seller_save(self.s1, {'name': 'Second'})
        self.so.action_confirm()
        line = self.so.order_line.filtered(lambda l: l.product_id == self.p1)
        self.assertEqual(line.vb_commission_rate, 5)

    def test_fraud_hold_and_question(self):
        self.env['ir.config_parameter'].sudo().set_str('vendor_bazaar.fraud_max_new_customer', '100')
        self.so.action_confirm()
        self.assertTrue(self.so.vb_fraud_reason)
        order = self.so.vb_seller_order_ids[:1]
        with self.assertRaises(UserError):
            order.action_ship()
        self.so.action_vb_clear_fraud()
        order.action_ship()

        question = self.env['vb.question'].create({'seller_id': self.s1.id, 'partner_id': self.customer.id,
                                                   'question': 'Is it waterproof?'})
        question.action_answer('Yes')
        self.assertEqual(question.state, 'answered')
