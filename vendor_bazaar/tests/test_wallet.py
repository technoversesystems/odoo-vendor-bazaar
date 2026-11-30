from datetime import timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from .test_order import TestOrder


@tagged('post_install', '-at_install')
class TestWallet(TestOrder):

    def test_balance_and_payout(self):
        ICP = self.env['ir.config_parameter'].sudo()
        ICP.set_str('vendor_bazaar.commission_percent', '10')
        ICP.set_str('vendor_bazaar.hold_days', '7')
        ICP.set_str('vendor_bazaar.min_payout', '50')
        self.so.action_confirm()
        order = self.so.vb_seller_order_ids.filtered(lambda s: s.seller_id == self.s1)
        order.action_ship()
        order.action_deliver()
        earning = order.amount_earning

        # just delivered: money is on hold for the return period
        self.assertEqual((self.s1.vb_on_hold, self.s1.vb_balance), (earning, 0))
        with self.assertRaises(UserError):
            self.s1.action_request_payout()

        # after 8 days the money is available
        order.date_delivered = fields.Datetime.now() - timedelta(days=8)
        self.s1.invalidate_recordset()
        self.assertEqual(self.s1.vb_balance, earning)
        with self.assertRaises(UserError):
            self.s1.action_request_payout(earning + 1)

        payout = self.s1.action_request_payout()
        self.s1.invalidate_recordset()
        self.assertEqual(self.s1.vb_balance, 0)
        payout.payment_ref = 'BANK-123'
        payout.action_pay()
        self.s1.invalidate_recordset()
        self.assertEqual(self.s1.vb_paid, earning)

    def test_rejected_payout_returns_money(self):
        self.env['ir.config_parameter'].sudo().set_str('vendor_bazaar.min_payout', '1')
        self.so.action_confirm()
        order = self.so.vb_seller_order_ids.filtered(lambda s: s.seller_id == self.s1)
        order.action_ship()
        order.action_deliver()
        order.date_delivered = fields.Datetime.now() - timedelta(days=30)
        payout = self.s1.action_request_payout()
        payout.action_reject()
        self.s1.invalidate_recordset()
        self.assertEqual(self.s1.vb_balance, order.amount_earning)
