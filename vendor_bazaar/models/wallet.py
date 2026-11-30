from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import UserError


def get_setting(env, key, default):
    return float(env['ir.config_parameter'].sudo().get_str('vendor_bazaar.' + key) or default or 0)


class VbSellerOrderWallet(models.Model):
    _inherit = 'vb.seller.order'

    date_delivered = fields.Datetime('Delivered On', readonly=True, copy=False)

    def action_deliver(self):
        res = super().action_deliver()
        self.write({'date_delivered': fields.Datetime.now()})
        return res


class ResPartnerWallet(models.Model):
    _inherit = 'res.partner'

    vb_payout_ids = fields.One2many('vb.payout', 'seller_id', 'Payouts')
    vb_balance = fields.Monetary('Available Balance', compute='_compute_wallet', currency_field='vb_currency_id')
    vb_on_hold = fields.Monetary('On Hold', compute='_compute_wallet', currency_field='vb_currency_id')
    vb_paid = fields.Monetary('Paid Out', compute='_compute_wallet', currency_field='vb_currency_id')
    vb_currency_id = fields.Many2one('res.currency', compute='_compute_wallet')

    def _compute_wallet(self):
        hold_days = get_setting(self.env, 'hold_days', 7)
        release_date = fields.Datetime.now() - timedelta(days=hold_days)
        for seller in self:
            orders = self.env['vb.seller.order'].sudo().search([('seller_id', '=', seller.id), ('state', '=', 'delivered')])
            released = orders.filtered(lambda o: o.date_delivered and o.date_delivered <= release_date)
            payouts = seller.vb_payout_ids.filtered(lambda p: p.state != 'rejected')
            seller.vb_currency_id = self.env.company.currency_id
            seller.vb_on_hold = sum((orders - released).mapped('amount_earning'))
            seller.vb_paid = sum(payouts.filtered(lambda p: p.state == 'paid').mapped('amount'))
            seller.vb_balance = sum(released.mapped('amount_earning')) - sum(payouts.mapped('amount'))

    def action_request_payout(self, amount=None):
        self.ensure_one()
        amount = amount or self.vb_balance
        minimum = get_setting(self.env, 'min_payout', 50)
        if amount < minimum:
            raise UserError(self.env._('The minimum payout is %s.', minimum))
        if amount > self.vb_balance:
            raise UserError(self.env._('You can request at most %s.', self.vb_balance))
        return self.env['vb.payout'].sudo().create({'seller_id': self.id, 'amount': amount})

    def action_vb_payouts(self):
        return {'type': 'ir.actions.act_window', 'res_model': 'vb.payout', 'view_mode': 'list,form',
                'domain': [('seller_id', '=', self.id)], 'context': {'default_seller_id': self.id},
                'name': self.env._('Payouts')}

    @api.model
    def _cron_monthly_payouts(self):
        if not get_setting(self.env, 'auto_payout', 0):
            return
        minimum = get_setting(self.env, 'min_payout', 50)
        sellers = self.search([('is_seller', '=', True), ('seller_state', '=', 'approved')])
        for seller in sellers:
            if seller.vb_balance >= minimum and not seller.vb_payout_ids.filtered(lambda p: p.state == 'requested'):
                seller.action_request_payout()


class VbPayout(models.Model):
    _name = 'vb.payout'
    _description = 'Seller Payout'
    _inherit = ['mail.thread']
    _order = 'id desc'

    name = fields.Char(default='/', readonly=True, copy=False)
    seller_id = fields.Many2one('res.partner', 'Seller', required=True, domain=[('is_seller', '=', True)], index=True)
    amount = fields.Monetary(required=True, tracking=True)
    currency_id = fields.Many2one('res.currency', default=lambda s: s.env.company.currency_id)
    state = fields.Selection([('requested', 'Requested'), ('approved', 'Approved'), ('paid', 'Paid'), ('rejected', 'Rejected')],
                             default='requested', tracking=True)
    date_paid = fields.Date('Paid On', readonly=True)
    payment_ref = fields.Char('Payment Reference', help='Bank transfer number, PayPal id, etc.')
    note = fields.Text()

    @api.model_create_multi
    def create(self, vals_list):
        payouts = super().create(vals_list)
        for p in payouts:
            p.name = 'PAY/%05d' % p.id
            p.message_subscribe(partner_ids=p.seller_id.ids)
        return payouts

    def action_approve(self):
        self.filtered(lambda p: p.state == 'requested').state = 'approved'

    def action_pay(self):
        for p in self:
            if p.state not in ('requested', 'approved'):
                raise UserError(self.env._('%s is already closed.', p.name))
            p.write({'state': 'paid', 'date_paid': fields.Date.today()})
            p.message_post(body=self.env._('Paid %(a)s %(c)s. Reference: %(r)s', a=p.amount, c=p.currency_id.name,
                                           r=p.payment_ref or '-'),
                           partner_ids=p.seller_id.ids, subtype_xmlid='mail.mt_comment')

    def action_reject(self):
        for p in self.filtered(lambda p: p.state in ('requested', 'approved')):
            p.state = 'rejected'
            p.message_post(body=self.env._('Payout rejected. %s', p.note or ''), partner_ids=p.seller_id.ids,
                           subtype_xmlid='mail.mt_comment')


class ResConfigSettingsWallet(models.TransientModel):
    _inherit = 'res.config.settings'

    vb_hold_days = fields.Integer('Waiting Period (days)', config_parameter='vendor_bazaar.hold_days', default=7,
                                  help='Earnings become available this many days after delivery (time for returns).')
    vb_min_payout = fields.Float('Minimum Payout', config_parameter='vendor_bazaar.min_payout', default=50)
    vb_auto_payout = fields.Boolean('Monthly Payout Requests', config_parameter='vendor_bazaar.auto_payout',
                                    help='On the 1st of every month, create a payout request for each seller above the minimum.')
