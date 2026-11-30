from datetime import timedelta

from odoo import api, fields, models, _
from odoo.exceptions import UserError


class VbCarrier(models.Model):
    _name = 'vb.carrier'
    _description = 'Shipping Carrier'

    name = fields.Char(required=True)
    tracking_url = fields.Char(help='Tracking page address. {ref} is replaced by the tracking number, '
                                    'e.g. https://www.dhl.com/track?id={ref}')


class ResPartnerShipping(models.Model):
    _inherit = 'res.partner'

    vb_shipping_fee = fields.Float('Shipping Fee per Order')
    vb_free_shipping_over = fields.Float('Free Shipping Over', help='Order amount from this seller for free shipping. 0 = never free.')
    vb_handling_days = fields.Integer('Handling Time (days)', default=2, help='Days the seller needs to ship an order.')
    vb_return_days = fields.Integer('Return Period (days)', default=14, help='0 = returns not accepted.')


class SaleOrderLineShipping(models.Model):
    _inherit = 'sale.order.line'

    vb_shipping_seller_id = fields.Many2one('res.partner', 'Shipping of Seller', copy=False)


class SaleOrderShipping(models.Model):
    _inherit = 'sale.order'

    def _vb_shipping_product(self):
        product = self.env.ref('vendor_bazaar.product_seller_shipping', raise_if_not_found=False)
        if not product:
            raise UserError(_('The "Seller Shipping" product is missing. Please update the module.'))
        return product

    def _vb_apply_seller_shipping(self):
        """Add (or update) one shipping line per seller in a quotation."""
        for order in self.filtered(lambda o: o.state in ('draft', 'sent')):
            shipping_lines = order.order_line.filtered('vb_shipping_seller_id')
            seller_lines = order.order_line.filtered(lambda l: l.vb_seller_id and not l.display_type)
            for seller in seller_lines.vb_seller_id:
                subtotal = sum(seller_lines.filtered(lambda l: l.vb_seller_id == seller).mapped('price_subtotal'))
                fee = seller.vb_shipping_fee
                if seller.vb_free_shipping_over and subtotal >= seller.vb_free_shipping_over:
                    fee = 0
                line = shipping_lines.filtered(lambda l: l.vb_shipping_seller_id == seller)
                if not fee:
                    line.unlink()
                elif line:
                    line.price_unit = fee
                else:
                    self.env['sale.order.line'].sudo().create({
                        'order_id': order.id,
                        'product_id': order._vb_shipping_product().id,
                        'name': _('Shipping - %s', seller.seller_shop_name or seller.name),
                        'price_unit': fee,
                        'product_uom_qty': 1,
                        'vb_shipping_seller_id': seller.id,
                        'sequence': 9999,
                    })
            # seller removed from the cart: drop the old shipping line
            shipping_lines.filtered(lambda l: l.exists() and l.vb_shipping_seller_id not in seller_lines.vb_seller_id).unlink()

    def action_confirm(self):
        self._vb_apply_seller_shipping()
        return super().action_confirm()

    def _vb_split(self):
        super()._vb_split()
        # shipping goes fully to the seller, no commission
        for line in self.order_line.filtered(lambda l: l.vb_shipping_seller_id and not l.vb_seller_order_id):
            seller_order = self.vb_seller_order_ids.filtered(lambda s: s.seller_id == line.vb_shipping_seller_id)[:1]
            line.write({'vb_seller_order_id': seller_order.id, 'vb_seller_earning': line.price_subtotal})


class VbSellerOrderShipping(models.Model):
    _inherit = 'vb.seller.order'

    ship_by = fields.Date('Ship By', compute='_compute_ship_by', store=True)
    is_late = fields.Boolean('Late', compute='_compute_is_late', search='_search_is_late')
    tracking_url = fields.Char(compute='_compute_tracking_url')
    return_ids = fields.One2many('vb.return', 'seller_order_id', 'Returns')

    @api.depends('create_date', 'seller_id.vb_handling_days')
    def _compute_ship_by(self):
        for order in self:
            start = order.create_date or fields.Datetime.now()
            order.ship_by = (start + timedelta(days=order.seller_id.vb_handling_days)).date()

    def _compute_is_late(self):
        today = fields.Date.today()
        for order in self:
            order.is_late = order.state in ('new', 'accepted', 'packed') and order.ship_by and order.ship_by < today

    def _search_is_late(self, operator, value):
        late = [('state', 'in', ('new', 'accepted', 'packed')), ('ship_by', '<', fields.Date.today())]
        if (operator in ('=', 'in') and value) or (operator == '!=' and not value):
            return late
        return ['!', '&'] + late

    def _compute_tracking_url(self):
        for order in self:
            carrier = self.env['vb.carrier'].sudo().search([('name', '=ilike', order.carrier_name)], limit=1) if order.carrier_name else None
            if carrier and carrier.tracking_url and order.tracking_ref:
                order.tracking_url = carrier.tracking_url.replace('{ref}', order.tracking_ref)
            else:
                order.tracking_url = False

    def action_ship(self, tracking_ref=None, carrier=None):
        res = super().action_ship(tracking_ref=tracking_ref, carrier=carrier)
        for order in self.filtered('tracking_url'):
            order.sale_order_id.message_post(
                body=_('Track your parcel: %s', order.tracking_url),
                partner_ids=order.partner_id.ids, subtype_xmlid='mail.mt_comment')
        return res

    def _vb_can_return(self):
        self.ensure_one()
        days = self.seller_id.vb_return_days
        return (self.state == 'delivered' and days and self.date_delivered
                and self.date_delivered >= fields.Datetime.now() - timedelta(days=days))


class VbReturn(models.Model):
    _name = 'vb.return'
    _description = 'Return Request'
    _inherit = ['mail.thread']
    _order = 'id desc'

    name = fields.Char(default='/', readonly=True, copy=False)
    seller_order_id = fields.Many2one('vb.seller.order', required=True, index=True)
    seller_id = fields.Many2one(related='seller_order_id.seller_id', store=True)
    partner_id = fields.Many2one(related='seller_order_id.partner_id', string='Customer', store=True)
    line_id = fields.Many2one('sale.order.line', 'Product', required=True,
                              domain="[('vb_seller_order_id', '=', seller_order_id), ('vb_seller_id', '!=', False)]")
    quantity = fields.Float(required=True, default=1)
    reason = fields.Text(required=True)
    state = fields.Selection([('requested', 'Requested'), ('approved', 'Approved'), ('received', 'Received'),
                              ('refunded', 'Refunded'), ('rejected', 'Rejected')], default='requested', tracking=True)
    currency_id = fields.Many2one(related='seller_order_id.currency_id')
    refund_amount = fields.Monetary(compute='_compute_amounts', store=True, help='Paid back to the customer.')
    seller_amount = fields.Monetary(compute='_compute_amounts', store=True, help='Taken back from the seller earning.')
    credit_note_id = fields.Many2one('account.move', readonly=True, copy=False)

    @api.depends('line_id', 'quantity')
    def _compute_amounts(self):
        for ret in self:
            line = ret.line_id
            share = ret.quantity / line.product_uom_qty if line.product_uom_qty else 0
            ret.refund_amount = line.price_total * share
            ret.seller_amount = line.vb_seller_earning * share

    @api.model_create_multi
    def create(self, vals_list):
        returns = super().create(vals_list)
        for ret in returns:
            if ret.quantity <= 0 or ret.quantity > ret.line_id.product_uom_qty:
                raise UserError(_('Please enter a quantity between 1 and %s.', ret.line_id.product_uom_qty))
            ret.name = 'RET/%05d' % ret.id
            ret.message_subscribe(partner_ids=(ret.seller_id | ret.partner_id).ids)
        return returns

    def _move_to(self, state, allowed):
        for ret in self:
            if ret.state not in allowed:
                raise UserError(_('%s cannot be changed now.', ret.name))
            ret.state = state

    def action_approve(self):
        self._move_to('approved', ('requested',))

    def action_reject(self):
        self._move_to('rejected', ('requested', 'approved'))

    def action_received(self):
        self._move_to('received', ('approved',))

    def action_refund(self):
        """Create a credit note for the returned quantity and close the return."""
        for ret in self:
            ret._move_to('refunded', ('approved', 'received'))
            line = ret.line_id
            ret.credit_note_id = self.env['account.move'].sudo().create({
                'move_type': 'out_refund',
                'partner_id': ret.partner_id.id,
                'invoice_origin': ret.name,
                'invoice_line_ids': [(0, 0, {
                    'product_id': line.product_id.id,
                    'quantity': ret.quantity,
                    'price_unit': line.price_unit,
                    'discount': line.discount,
                    'tax_ids': [(6, 0, line.tax_ids.ids)] if 'tax_ids' in line._fields else [(6, 0, line.tax_id.ids)],
                })],
            })


class ResPartnerReturns(models.Model):
    _inherit = 'res.partner'

    def _compute_wallet(self):
        super()._compute_wallet()
        for seller in self:
            refunded = self.env['vb.return'].sudo().search([('seller_id', '=', seller.id), ('state', '=', 'refunded')])
            seller.vb_balance -= sum(refunded.mapped('seller_amount'))
