from datetime import timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from .test_order import TestOrder


@tagged('post_install', '-at_install')
class TestShipping(TestOrder):

    def test_shipping_fee_per_seller(self):
        self.s1.write({'vb_shipping_fee': 10, 'vb_free_shipping_over': 150})  # 200 in cart -> free
        self.s2.write({'vb_shipping_fee': 7})
        self.so.action_confirm()
        shipping = self.so.order_line.filtered('vb_shipping_seller_id')
        self.assertEqual((shipping.vb_shipping_seller_id, shipping.price_unit), (self.s2, 7))
        beta = self.so.vb_seller_order_ids.filtered(lambda s: s.seller_id == self.s2)
        self.assertIn(shipping, beta.line_ids)
        self.assertEqual(beta.amount_earning, 36 + 7)  # 40 - 10% commission, shipping goes to seller

    def test_tracking_late_and_return(self):
        self.env['vb.carrier'].create({'name': 'DHL', 'tracking_url': 'https://dhl.test/t?id={ref}'})
        self.so.action_confirm()
        order = self.so.vb_seller_order_ids.filtered(lambda s: s.seller_id == self.s1)
        order.ship_by = fields.Date.today() - timedelta(days=1)
        self.assertIn(order, order.search([('is_late', '=', True)]))

        order.action_ship(tracking_ref='ABC1', carrier='dhl')
        self.assertEqual(order.tracking_url, 'https://dhl.test/t?id=ABC1')
        order.action_deliver()
        order.date_delivered = fields.Datetime.now() - timedelta(days=30)
        self.assertEqual(self.s1.vb_balance, 180)

        line = order.line_ids[:1]
        with self.assertRaises(UserError):
            self.env['vb.return'].create({'seller_order_id': order.id, 'line_id': line.id, 'quantity': 5, 'reason': 'x'})
        ret = self.env['vb.return'].create({'seller_order_id': order.id, 'line_id': line.id, 'quantity': 1, 'reason': 'Broken'})
        ret.action_approve()
        ret.action_received()
        ret.action_refund()
        self.assertEqual(ret.credit_note_id.move_type, 'out_refund')
        self.s1.invalidate_cache()
        self.assertEqual(self.s1.vb_balance, 90)
