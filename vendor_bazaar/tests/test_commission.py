from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .test_order import TestOrder


@tagged('post_install', '-at_install')
class TestCommission(TestOrder):

    def test_rules_priority_and_freeze(self):
        ICP = self.env['ir.config_parameter'].sudo()
        ICP.set_param('vendor_bazaar.commission_percent', '10')
        Rule = self.env['vb.commission.rule']
        parent = self.env['product.category'].create({'name': 'Fashion'})
        child = self.env['product.category'].create({'name': 'Bags', 'parent_id': parent.id})
        self.p1.categ_id = child
        Rule.create({'categ_id': parent.id, 'percent': 15})
        Rule.create({'seller_id': self.s1.id, 'percent': 12, 'fixed': 2})
        Rule.create({'seller_id': self.s1.id, 'categ_id': parent.id, 'percent': 20})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            Rule.create({'percent': 120})
        self.so.action_confirm()
        l1 = self.so.order_line.filtered(lambda l: l.product_id == self.p1)
        l2 = self.so.order_line.filtered(lambda l: l.product_id == self.p2)
        own = self.so.order_line.filtered(lambda l: l.product_id == self.own)
        self.assertEqual((l1.vb_commission_rate, l1.vb_commission_amount, l1.vb_seller_earning), (20, 40, 160))  # seller+category
        self.assertEqual((l2.vb_commission_rate, l2.vb_commission_amount), (10, 4))  # default
        self.assertFalse(own.vb_commission_amount)
        a = self.so.vb_seller_order_ids.filtered(lambda s: s.seller_id == self.s1)
        self.assertEqual((a.amount_commission, a.amount_earning), (40, 160))
        # changing rules later does not change confirmed orders
        Rule.search([]).write({'percent': 50})
        self.assertEqual(l1.vb_commission_amount, 40)
        b = self.so.vb_seller_order_ids - a
        b.action_cancel()
        self.assertEqual(b.amount_commission, 0)

    def test_fixed_and_tax_base(self):
        self.env['vb.commission.rule'].create({'seller_id': self.s2.id, 'percent': 5, 'fixed': 3})
        self.so.action_confirm()
        l2 = self.so.order_line.filtered(lambda l: l.product_id == self.p2)
        self.assertEqual(l2.vb_commission_amount, 5)  # 5% of 40 + 3 x 1
