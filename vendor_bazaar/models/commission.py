from odoo import api, fields, models
from odoo.exceptions import ValidationError


class VbCommissionRule(models.Model):
    _name = 'vb.commission.rule'
    _description = 'Marketplace Commission Rule'
    _order = 'priority desc, id'

    name = fields.Char(compute='_compute_name', store=True)
    seller_id = fields.Many2one('res.partner', 'Seller', domain=[('is_seller', '=', True)], help='Empty = every seller.')
    categ_id = fields.Many2one('product.category', 'Product Category', help='Empty = every category (sub-categories included).')
    percent = fields.Float('Commission %', digits=(5, 2))
    fixed = fields.Float('Fixed per Unit', help='Added to the percentage, per unit sold.')
    active = fields.Boolean(default=True)
    priority = fields.Integer(compute='_compute_priority', store=True)
    company_id = fields.Many2one('res.company', default=lambda s: s.env.company)

    @api.depends('seller_id', 'categ_id')
    def _compute_priority(self):
        for r in self:
            r.priority = (2 if r.seller_id else 0) + (1 if r.categ_id else 0)

    @api.depends('seller_id', 'categ_id', 'percent', 'fixed')
    def _compute_name(self):
        for r in self:
            who = r.seller_id.seller_shop_name or r.seller_id.name or self.env._('All sellers')
            what = r.categ_id.complete_name or self.env._('all products')
            r.name = '%s - %s: %s%%%s' % (who, what, r.percent, ' + %s/unit' % r.fixed if r.fixed else '')

    @api.constrains('percent', 'fixed')
    def _check_values(self):
        for r in self:
            if not 0 <= r.percent <= 100 or r.fixed < 0:
                raise ValidationError(self.env._('Commission must be between 0 and 100% and the fixed part not negative.'))

    @api.model
    def _find(self, seller, product):
        """Most specific active rule: seller + category > seller > category > global (parent categories count)."""
        categ = product.categ_id
        parents = categ.parent_path and [int(c) for c in categ.parent_path.strip('/').split('/')] or categ.ids
        rules = self.search([('seller_id', 'in', [False, seller.id]), ('categ_id', 'in', [False] + parents),
                             ('company_id', 'in', [False, self.env.company.id])])
        # deeper category wins among rules of the same priority
        return rules.sorted(lambda r: (r.priority, parents.index(r.categ_id.id) if r.categ_id else -1), reverse=True)[:1]


class SaleOrderLineCommission(models.Model):
    _inherit = 'sale.order.line'

    vb_commission_rate = fields.Float('Commission %', digits=(5, 2), copy=False)
    vb_commission_amount = fields.Monetary('Commission', copy=False)
    vb_seller_earning = fields.Monetary('Seller Earning', copy=False)

    def _vb_compute_commission(self):
        ICP = self.env['ir.config_parameter'].sudo()
        default_pct = float(ICP.get_param('vendor_bazaar.commission_percent', '10') or 0)
        on_total = ICP.get_param('vendor_bazaar.commission_base') == 'total'
        Rule = self.env['vb.commission.rule'].sudo()
        for l in self.filtered('vb_seller_id'):
            rule = Rule._find(l.vb_seller_id, l.product_id)
            pct, fixed = (rule.percent, rule.fixed) if rule else (l.vb_seller_id._vb_default_commission(default_pct), 0.0)
            base = l.price_total if on_total else l.price_subtotal
            amount = l.currency_id.round(base * pct / 100 + fixed * l.product_uom_qty)
            amount = min(amount, base)
            l.write({'vb_commission_rate': pct, 'vb_commission_amount': amount, 'vb_seller_earning': base - amount})


class SaleOrderCommission(models.Model):
    _inherit = 'sale.order'

    def _vb_split(self):
        super()._vb_split()
        self.order_line.filtered(lambda l: l.vb_seller_id and not l.vb_commission_amount and not l.vb_seller_earning)._vb_compute_commission()


class VbSellerOrderCommission(models.Model):
    _inherit = 'vb.seller.order'

    amount_commission = fields.Monetary(compute='_compute_commission', store=True)
    amount_earning = fields.Monetary('Seller Earning', compute='_compute_commission', store=True)

    @api.depends('line_ids.vb_commission_amount', 'line_ids.vb_seller_earning', 'line_ids.vb_line_state')
    def _compute_commission(self):
        for so in self:
            lines = so.line_ids.filtered(lambda l: l.vb_line_state != 'cancelled')
            so.amount_commission = sum(lines.mapped('vb_commission_amount'))
            so.amount_earning = sum(lines.mapped('vb_seller_earning'))


class ResPartnerCommission(models.Model):
    _inherit = 'res.partner'

    def _vb_default_commission(self, default_pct):
        return default_pct


class ResConfigSettingsCommission(models.TransientModel):
    _inherit = 'res.config.settings'

    vb_commission_percent = fields.Float('Default Commission %', config_parameter='vendor_bazaar.commission_percent', default=10)
    vb_commission_base = fields.Selection([('untaxed', 'Amount without tax'), ('total', 'Amount with tax')], default='untaxed',
                                          string='Commission On', config_parameter='vendor_bazaar.commission_base')
