from odoo import api, fields, models, _
from odoo.exceptions import UserError

LINE_STATES = [('new', 'New'), ('accepted', 'Accepted'), ('packed', 'Packed'), ('shipped', 'Shipped'),
               ('delivered', 'Delivered'), ('cancelled', 'Cancelled')]


class SaleOrderLineVB(models.Model):
    _inherit = 'sale.order.line'

    vb_seller_id = fields.Many2one('res.partner', 'Seller', related='product_id.product_tmpl_id.vb_seller_id', store=True, index=True)
    vb_line_state = fields.Selection(LINE_STATES, 'Seller Status', default='new', copy=False)
    vb_seller_order_id = fields.Many2one('vb.seller.order', copy=False, index=True)


class SaleOrderVB(models.Model):
    _inherit = 'sale.order'

    vb_seller_order_ids = fields.One2many('vb.seller.order', 'sale_order_id', 'Seller Orders')
    vb_seller_order_count = fields.Integer(compute='_compute_vb_count')

    def _compute_vb_count(self):
        for o in self:
            o.vb_seller_order_count = len(o.vb_seller_order_ids)

    def action_confirm(self):
        res = super().action_confirm()
        self._vb_split()
        return res

    def _vb_split(self):
        SellerOrder = self.env['vb.seller.order'].sudo()
        for order in self:
            lines = order.order_line.filtered(lambda l: l.vb_seller_id and not l.vb_seller_order_id and not l.display_type)
            for seller in lines.mapped('vb_seller_id'):
                so = SellerOrder.create({'sale_order_id': order.id, 'seller_id': seller.id})
                lines.filtered(lambda l: l.vb_seller_id == seller).write({'vb_seller_order_id': so.id})
                so._vb_notify_seller()

    def action_vb_seller_orders(self):
        return {'type': 'ir.actions.act_window', 'res_model': 'vb.seller.order', 'view_mode': 'tree,form',
                'domain': [('sale_order_id', 'in', self.ids)], 'name': _('Seller Orders')}

    def action_vb_invoice_per_seller(self):
        """One customer invoice per seller (plus one for the marketplace's own products)."""
        moves = self.env['account.move']
        for order in self:
            for so in order.vb_seller_order_ids:
                moves |= so.action_create_invoice(open_form=False)
            own = order.order_line.filtered(lambda l: not l.vb_seller_id and not l.display_type and l.qty_to_invoice)
            if own:
                moves |= order._vb_invoice_lines(own)
        return {'type': 'ir.actions.act_window', 'res_model': 'account.move', 'view_mode': 'tree,form',
                'domain': [('id', 'in', moves.ids)], 'name': _('Invoices')}

    def _vb_invoice_lines(self, lines):
        self.ensure_one()
        lines = lines.filtered(lambda l: l.qty_to_invoice)
        if not lines:
            raise UserError(_('Nothing to invoice.'))
        vals = self._prepare_invoice()
        vals['invoice_line_ids'] = [(0, 0, l._prepare_invoice_line(quantity=l.qty_to_invoice)) for l in lines]
        return self.env['account.move'].sudo().create(vals)


class VbSellerOrder(models.Model):
    _name = 'vb.seller.order'
    _description = 'Seller Order'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    name = fields.Char(readonly=True, copy=False, default='/')
    sale_order_id = fields.Many2one('sale.order', required=True, ondelete='cascade', index=True)
    seller_id = fields.Many2one('res.partner', required=True, index=True)
    partner_id = fields.Many2one(related='sale_order_id.partner_id', string='Customer', store=True)
    partner_shipping_id = fields.Many2one(related='sale_order_id.partner_shipping_id', string='Ship To')
    date_order = fields.Datetime(related='sale_order_id.date_order', store=True)
    currency_id = fields.Many2one(related='sale_order_id.currency_id')
    company_id = fields.Many2one(related='sale_order_id.company_id', store=True)
    line_ids = fields.One2many('sale.order.line', 'vb_seller_order_id', 'Lines')
    amount_untaxed = fields.Monetary(compute='_compute_amounts', store=True)
    amount_total = fields.Monetary(compute='_compute_amounts', store=True)
    state = fields.Selection(LINE_STATES, default='new', tracking=True, index=True)
    carrier_name = fields.Char('Carrier')
    tracking_ref = fields.Char('Tracking Number', tracking=True)
    invoice_ids = fields.Many2many('account.move', string='Invoices', copy=False)
    note = fields.Text('Seller Note')

    @api.depends('line_ids.price_subtotal', 'line_ids.price_total')
    def _compute_amounts(self):
        for so in self:
            so.amount_untaxed = sum(so.line_ids.mapped('price_subtotal'))
            so.amount_total = sum(so.line_ids.mapped('price_total'))

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        for r in recs:
            n = self.search_count([('sale_order_id', '=', r.sale_order_id.id), ('id', '<=', r.id)])
            r.name = '%s/%s' % (r.sale_order_id.name, n)
        return recs

    def _vb_notify_seller(self):
        for so in self:
            user = so.seller_id.seller_user_id
            so.message_subscribe(partner_ids=so.seller_id.ids)
            so.message_post(body=_('New order %(o)s: %(n)s item(s) to ship.', o=so.name, n=len(so.line_ids)),
                            partner_ids=so.seller_id.ids, subtype_xmlid='mail.mt_comment')

    def _set_state(self, state, check=None):
        for so in self:
            if check and so.state not in check:
                raise UserError(_('%(o)s is %(s)s.', o=so.name, s=dict(LINE_STATES)[so.state]))
            so.state = state
            so.line_ids.filtered(lambda l: l.vb_line_state != 'cancelled').write({'vb_line_state': state})
        return True

    def action_accept(self):
        return self._set_state('accepted', ('new',))

    def action_pack(self):
        return self._set_state('packed', ('new', 'accepted'))

    def action_ship(self, tracking_ref=None, carrier=None):
        for so in self:
            if tracking_ref or carrier:
                so.write({'tracking_ref': tracking_ref or so.tracking_ref, 'carrier_name': carrier or so.carrier_name})
            so._set_state('shipped', ('new', 'accepted', 'packed'))
            so.sale_order_id.message_post(body=_('%(s)s shipped %(o)s. Tracking: %(t)s',
                                                          s=so.seller_id.seller_shop_name or so.seller_id.name, o=so.name,
                                                          t=so.tracking_ref or '-'))
        return True

    def action_deliver(self):
        return self._set_state('delivered', ('shipped',))

    def action_cancel(self):
        return self._set_state('cancelled', ('new', 'accepted', 'packed'))

    def action_create_invoice(self, open_form=True):
        moves = self.env['account.move']
        for so in self:
            move = so.sale_order_id._vb_invoice_lines(so.line_ids)
            move.invoice_origin = so.name
            so.invoice_ids = [(4, move.id)]
            moves |= move
        if not open_form:
            return moves
        return {'type': 'ir.actions.act_window', 'res_model': 'account.move', 'res_id': moves[:1].id, 'view_mode': 'form'}
