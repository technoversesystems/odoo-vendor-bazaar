from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestOrder(TransactionCase):

    def setUp(self):
        super().setUp()
        P, T = self.env['res.partner'], self.env['product.template']
        self.s1 = P.create({'name': 'A', 'seller_shop_name': 'Alpha', 'email': 'a@x.test'})
        self.s2 = P.create({'name': 'B', 'seller_shop_name': 'Beta', 'email': 'b@x.test'})
        (self.s1 | self.s2).action_seller_submit()
        (self.s1 | self.s2).action_seller_approve()
        self.env['ir.config_parameter'].sudo().set_param('vendor_bazaar.auto_approve_products', 'True')
        self.p1 = T._vb_seller_save(self.s1, {'name': 'Bag', 'list_price': 100}).product_variant_id
        self.p2 = T._vb_seller_save(self.s2, {'name': 'Shoe', 'list_price': 40}).product_variant_id
        self.own = self.env['product.product'].create({'name': 'Gift wrap', 'list_price': 5})
        (self.p1 | self.p2 | self.own).product_tmpl_id.write({'invoice_policy': 'order'})
        self.customer = P.create({'name': 'Customer', 'email': 'c@x.test'})
        self.so = self.env['sale.order'].create({'partner_id': self.customer.id, 'order_line': [
            (0, 0, {'product_id': self.p1.id, 'product_uom_qty': 2}), (0, 0, {'product_id': self.p2.id, 'product_uom_qty': 1}),
            (0, 0, {'product_id': self.own.id, 'product_uom_qty': 1})]})

    def test_split_status_invoice_report(self):
        self.so.action_confirm()
        subs = self.so.vb_seller_order_ids
        self.assertEqual(len(subs), 2)
        a = subs.filtered(lambda s: s.seller_id == self.s1)
        self.assertEqual((a.name, a.amount_untaxed), (self.so.name + '/1', 200))
        self.assertTrue(a.message_ids.filtered(lambda m: self.s1 in m.partner_ids))
        a.action_accept()
        a.action_ship(tracking_ref='TCS-123', carrier='TCS')
        self.assertEqual((a.state, a.line_ids.vb_line_state, a.tracking_ref), ('shipped', 'shipped', 'TCS-123'))
        with self.assertRaises(UserError):
            a.action_cancel()
        a.action_deliver()
        b = subs - a
        b.action_cancel()
        self.assertEqual(b.line_ids.vb_line_state, 'cancelled')

        self.so.action_vb_invoice_per_seller()
        self.assertEqual(len(a.invoice_ids), 1)
        inv_a = a.invoice_ids
        self.assertEqual(inv_a.invoice_line_ids.product_id, self.p1)
        self.assertEqual(inv_a.invoice_line_ids.sale_line_ids, a.line_ids)
        own_inv = self.so.invoice_ids - a.invoice_ids - b.invoice_ids
        self.assertEqual(own_inv.invoice_line_ids.product_id, self.own)
        html = self.env['ir.actions.report']._render_qweb_html('vendor_bazaar.report_seller_order_doc', a.ids)[0]
        self.assertIn(b'TCS-123', html)
        self.assertIn(b'Alpha', html)
