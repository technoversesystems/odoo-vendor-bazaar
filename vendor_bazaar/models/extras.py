from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import UserError


# ---------------------------------------------------------------- seller plans

class VbSellerPlan(models.Model):
    _name = 'vb.seller.plan'
    _description = 'Seller Subscription Plan'
    _order = 'monthly_fee'

    name = fields.Char(required=True)
    monthly_fee = fields.Float('Monthly Fee')
    max_products = fields.Integer('Max Products', help='0 = unlimited.')
    commission_percent = fields.Float('Commission %', help='Used instead of the default commission (commission rules still win). '
                                                          'Leave 0 to use the default.')
    active = fields.Boolean(default=True)


class ResPartnerExtras(models.Model):
    _inherit = 'res.partner'

    vb_plan_id = fields.Many2one('vb.seller.plan', 'Plan')
    vb_low_stock_qty = fields.Float('Low Stock Alert At', default=5)

    def _vb_default_commission(self, default_pct):
        if self.vb_plan_id.commission_percent:
            return self.vb_plan_id.commission_percent
        return super()._vb_default_commission(default_pct)

    def _vb_check_product_limit(self):
        limit = self.vb_plan_id.max_products
        if limit and self.env['product.template'].sudo().search_count([('vb_seller_id', '=', self.id)]) >= limit:
            raise UserError(self.env._('Your plan "%(plan)s" allows %(n)s products. Please upgrade your plan.',
                                       plan=self.vb_plan_id.name, n=limit))

    @api.model
    def _cron_bill_plans(self):
        """Monthly: one invoice per seller for the plan fee."""
        sellers = self.search([('is_seller', '=', True), ('seller_state', '=', 'approved'), ('vb_plan_id.monthly_fee', '>', 0)])
        for seller in sellers:
            self.env['account.move'].sudo().create({
                'move_type': 'out_invoice',
                'partner_id': seller.id,
                'invoice_line_ids': [(0, 0, {
                    'name': self.env._('Marketplace plan: %s', seller.vb_plan_id.name),
                    'quantity': 1,
                    'price_unit': seller.vb_plan_id.monthly_fee,
                })],
            })


class ProductTemplateExtras(models.Model):
    _inherit = 'product.template'

    vb_low_stock_sent = fields.Boolean(copy=False)

    def _vb_seller_save(self, seller, vals, product=None):
        if not product:
            seller._vb_check_product_limit()
        return super()._vb_seller_save(seller, vals, product)

    @api.model
    def _cron_low_stock(self):
        """Daily: tell sellers which products are running out (once, until stock is back)."""
        products = self.search([('vb_seller_id', '!=', False), ('vb_state', '=', 'approved')])
        for product in products:
            is_low = product.qty_available <= product.vb_seller_id.vb_low_stock_qty
            if is_low and not product.vb_low_stock_sent:
                product.message_post(
                    body=self.env._('Low stock: only %s left of %s.', product.qty_available, product.name),
                    partner_ids=product.vb_seller_id.ids, subtype_xmlid='mail.mt_comment')
                product.vb_low_stock_sent = True
            elif not is_low and product.vb_low_stock_sent:
                product.vb_low_stock_sent = False


# ---------------------------------------------------------------- seller coupons

class VbSellerCoupon(models.Model):
    _name = 'vb.seller.coupon'
    _description = 'Seller Coupon'

    code = fields.Char(required=True)
    seller_id = fields.Many2one('res.partner', 'Seller', required=True, domain=[('is_seller', '=', True)])
    percent = fields.Float('Discount %', required=True, default=10)
    min_amount = fields.Float('Minimum Order', help='Minimum amount of this seller\'s products in the cart.')
    expiry_date = fields.Date('Valid Until')
    max_uses = fields.Integer('Max Uses', help='0 = unlimited.')
    used_count = fields.Integer('Used', readonly=True)
    active = fields.Boolean(default=True)

    def init(self):
        super().init()
        self.env.cr.execute('CREATE UNIQUE INDEX IF NOT EXISTS %s_unique_code_idx ON %s (upper(code))' % (self._table, self._table))

    @api.constrains('percent')
    def _check_percent(self):
        for coupon in self:
            if not 0 < coupon.percent <= 100:
                raise UserError(self.env._('The discount must be between 1 and 100%.'))


class SaleOrderLineCoupon(models.Model):
    _inherit = 'sale.order.line'

    vb_coupon_id = fields.Many2one('vb.seller.coupon', copy=False)


class SaleOrderExtras(models.Model):
    _inherit = 'sale.order'

    vb_fraud_reason = fields.Text('Fraud Check', copy=False, readonly=True)

    def _vb_apply_coupon(self, code):
        self.ensure_one()
        coupon = self.env['vb.seller.coupon'].sudo().search([('code', '=ilike', (code or '').strip())], limit=1)
        if not coupon:
            raise UserError(self.env._('This coupon code does not exist.'))
        if coupon.expiry_date and coupon.expiry_date < fields.Date.today():
            raise UserError(self.env._('This coupon has expired.'))
        if coupon.max_uses and coupon.used_count >= coupon.max_uses:
            raise UserError(self.env._('This coupon has been used up.'))
        if self.order_line.filtered(lambda l: l.vb_coupon_id.seller_id == coupon.seller_id):
            raise UserError(self.env._('A coupon of this seller is already applied.'))
        seller_lines = self.order_line.filtered(lambda l: l.vb_seller_id == coupon.seller_id)
        subtotal = sum(seller_lines.mapped('price_subtotal'))
        if not seller_lines or subtotal < coupon.min_amount:
            raise UserError(self.env._('Add at least %s of products from this seller to use the coupon.', coupon.min_amount))
        product = self.env.ref('vendor_bazaar.product_seller_discount')
        return self.env['sale.order.line'].sudo().create({
            'order_id': self.id,
            'product_id': product.id,
            'name': self.env._('Coupon %s - %s', coupon.code, coupon.seller_id.seller_shop_name or coupon.seller_id.name),
            'price_unit': -subtotal * coupon.percent / 100,
            'product_uom_qty': 1,
            'tax_ids' if 'tax_ids' in self.order_line._fields else 'tax_id': [(6, 0, seller_lines[:1].product_id.taxes_id.ids)],
            'vb_coupon_id': coupon.id,
            'sequence': 9998,
        })

    def _vb_split(self):
        super()._vb_split()
        for line in self.order_line.filtered(lambda l: l.vb_coupon_id and not l.vb_seller_order_id):
            # the seller pays the discount out of the earning
            seller_order = line.order_id.vb_seller_order_ids.filtered(lambda s: s.seller_id == line.vb_coupon_id.seller_id)[:1]
            line.write({'vb_seller_order_id': seller_order.id, 'vb_seller_earning': line.price_subtotal})
            line.vb_coupon_id.used_count += 1
        self._vb_fraud_check()

    # ------------------------------------------------------------ fraud rules

    def _vb_fraud_check(self):
        ICP = self.env['ir.config_parameter'].sudo()
        max_amount = float(ICP.get_param('vendor_bazaar.fraud_max_new_customer', 0) or 0)
        max_per_day = int(ICP.get_param('vendor_bazaar.fraud_max_orders_day', 0) or 0)
        for order in self:
            customer = order.partner_id.commercial_partner_id
            reasons = []
            previous = self.search_count([('partner_id', 'child_of', customer.id), ('state', '=', 'sale'), ('id', '!=', order.id)])
            if max_amount and not previous and order.amount_total > max_amount:
                reasons.append(self.env._('First order of this customer is above %s.', max_amount))
            if max_per_day:
                today = self.search_count([('partner_id', 'child_of', customer.id), ('state', '=', 'sale'),
                                           ('date_order', '>=', fields.Datetime.now() - timedelta(days=1))])
                if today > max_per_day:
                    reasons.append(self.env._('%s orders in the last 24 hours.', today))
            if reasons:
                order.vb_fraud_reason = '\n'.join(reasons)
                order.activity_schedule('mail.mail_activity_data_todo', summary=self.env._('Check order for fraud'),
                                        note=order.vb_fraud_reason, user_id=order.user_id.id or self.env.uid)

    def action_vb_clear_fraud(self):
        self.vb_fraud_reason = False


class VbSellerOrderExtras(models.Model):
    _inherit = 'vb.seller.order'

    on_hold = fields.Boolean(compute='_compute_on_hold', help='The order is being checked for fraud; do not ship yet.')

    @api.depends('sale_order_id.vb_fraud_reason')
    def _compute_on_hold(self):
        for order in self:
            order.on_hold = bool(order.sale_order_id.vb_fraud_reason)

    def action_ship(self, tracking_ref=None, carrier=None):
        if self.filtered('on_hold'):
            raise UserError(self.env._('This order is on hold for a fraud check. Please wait for the marketplace.'))
        return super().action_ship(tracking_ref=tracking_ref, carrier=carrier)


# ---------------------------------------------------------------- customer questions

class VbQuestion(models.Model):
    _name = 'vb.question'
    _description = 'Question to Seller'
    _inherit = ['mail.thread']
    _order = 'id desc'

    seller_id = fields.Many2one('res.partner', 'Seller', required=True, index=True)
    partner_id = fields.Many2one('res.partner', 'Customer', required=True)
    product_id = fields.Many2one('product.template', 'Product')
    question = fields.Text(required=True)
    answer = fields.Text()
    state = fields.Selection([('open', 'Waiting for Answer'), ('answered', 'Answered')], default='open', tracking=True)

    @api.model_create_multi
    def create(self, vals_list):
        questions = super().create(vals_list)
        for q in questions:
            q.message_subscribe(partner_ids=(q.seller_id | q.partner_id).ids)
            q.message_post(body=q.question, author_id=q.partner_id.id, partner_ids=q.seller_id.ids,
                           subtype_xmlid='mail.mt_comment')
        return questions

    def action_answer(self, answer):
        for q in self:
            q.write({'answer': answer, 'state': 'answered'})
            q.message_post(body=answer, author_id=q.seller_id.id, partner_ids=q.partner_id.ids,
                           subtype_xmlid='mail.mt_comment')


class ResConfigSettingsExtras(models.TransientModel):
    _inherit = 'res.config.settings'

    vb_fraud_max_new_customer = fields.Float('Hold First Orders Above', config_parameter='vendor_bazaar.fraud_max_new_customer',
                                             help='0 = off.')
    vb_fraud_max_orders_day = fields.Integer('Hold When Orders per Day Above', config_parameter='vendor_bazaar.fraud_max_orders_day',
                                             help='0 = off.')
