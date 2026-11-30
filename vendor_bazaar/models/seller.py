import re

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

SELLER_STATES = [('draft', 'New'), ('pending', 'Pending Approval'), ('approved', 'Approved'), ('denied', 'Denied'),
                 ('suspended', 'Suspended')]


class ResPartnerSeller(models.Model):
    _inherit = 'res.partner'

    is_seller = fields.Boolean('Marketplace Seller', index=True, copy=False)
    seller_state = fields.Selection(SELLER_STATES, default='draft', tracking=True, copy=False, index=True)
    seller_shop_name = fields.Char('Shop Name', copy=False)
    seller_slug = fields.Char('Shop URL', copy=False, index=True, help='Public shop address: /seller/<slug>')
    seller_tagline = fields.Char('Tagline')
    seller_description = fields.Html('About the Shop', sanitize_style=True)
    seller_banner = fields.Image('Shop Banner', max_width=1920, max_height=600)
    seller_deny_reason = fields.Text('Reason', copy=False, tracking=True)
    seller_since = fields.Date(copy=False, readonly=True)
    seller_document_ids = fields.One2many('vb.seller.document', 'partner_id', string='Documents')
    seller_docs_ok = fields.Boolean('Documents Verified', compute='_compute_docs_ok', store=True)
    seller_user_id = fields.Many2one('res.users', 'Seller Login', compute='_compute_seller_user', store=True)

    def init(self):
        super().init()
        self.env.cr.execute('CREATE UNIQUE INDEX IF NOT EXISTS %s_uniq_slug_idx ON %s (seller_slug) WHERE seller_slug IS NOT NULL' % (self._table, self._table))

    @api.depends('seller_document_ids.state')
    def _compute_docs_ok(self):
        for p in self:
            docs = p.seller_document_ids
            p.seller_docs_ok = bool(docs) and all(d.state == 'verified' for d in docs)

    @api.depends('user_ids')
    def _compute_seller_user(self):
        for p in self:
            p.seller_user_id = p.user_ids[:1]

    @api.model
    def _vb_slug(self, name, exclude_id=None):
        base = re.sub(r'[^a-z0-9]+', '-', (name or '').lower()).strip('-')[:60] or 'shop'
        slug, n = base, 1
        while self.with_context(active_test=False).search_count([('seller_slug', '=', slug), ('id', '!=', exclude_id or 0)]):
            n += 1
            slug = '%s-%d' % (base, n)
        return slug

    @api.constrains('seller_slug')
    def _check_slug(self):
        for p in self.filtered('seller_slug'):
            if not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,60}', p.seller_slug):
                raise ValidationError(self.env._('The shop URL may only contain lowercase letters, digits and dashes.'))

    # ------------------------------------------------------------------ workflow
    def _vb_config(self):
        ICP = self.env['ir.config_parameter'].sudo()
        return {'auto': ICP.get_param('vendor_bazaar.auto_approve') == 'True',
                'docs': ICP.get_param('vendor_bazaar.require_documents') == 'True'}

    def action_seller_submit(self):
        """Seller applied (website or backend): auto-approve or wait for a manager."""
        for p in self:
            if not p.seller_shop_name:
                raise UserError(self.env._('A shop name is required.'))
            vals = {'is_seller': True, 'seller_state': 'pending', 'seller_deny_reason': False}
            if not p.seller_slug:
                vals['seller_slug'] = self._vb_slug(p.seller_shop_name, p.id)
            p.write(vals)
            conf = p._vb_config()
            if conf['auto'] and (not conf['docs'] or p.seller_docs_ok):
                p.action_seller_approve()
            else:
                p._vb_notify_managers()
        return True

    def _vb_notify_managers(self):
        group = self.env.ref('vendor_bazaar.group_marketplace_manager')
        users = (group.all_user_ids if 'all_user_ids' in group._fields else group.users).filtered(lambda u: not u.share)
        for p in self:
            for u in users[:5]:
                p.activity_schedule('mail.mail_activity_data_todo', user_id=u.id,
                                    summary=self.env._('Review seller application: %s', p.seller_shop_name))

    def action_seller_approve(self):
        conf = self[:1]._vb_config()
        portal_seller = self.env.ref('vendor_bazaar.group_seller')
        for p in self:
            if conf['docs'] and not p.seller_docs_ok and not self.env.context.get('vb_force'):
                raise UserError(self.env._('Verify the documents of %s first.', p.seller_shop_name or p.name))
            p.write({'is_seller': True, 'seller_state': 'approved', 'seller_deny_reason': False,
                     'seller_since': p.seller_since or fields.Date.today()})
            # the seller group is a portal group: employees who sell keep their own access
            if p.seller_user_id and p.seller_user_id.share:
                p.seller_user_id.sudo().write({'group_ids' if 'group_ids' in p.seller_user_id._fields else 'groups_id': [(4, portal_seller.id)]})
            p.activity_ids.filtered(lambda a: 'seller application' in (a.summary or '').lower()).action_feedback(self.env._('Approved'))
            p._vb_mail('vendor_bazaar.mail_seller_approved')
        return True

    def action_seller_deny(self, reason=None):
        if not reason and not self.env.context.get('vb_reason'):
            return {'type': 'ir.actions.act_window', 'res_model': 'vb.seller.deny.wizard', 'view_mode': 'form', 'target': 'new',
                    'context': {'default_partner_ids': self.ids}}
        reason = reason or self.env.context.get('vb_reason')
        for p in self:
            p.write({'seller_state': 'denied', 'seller_deny_reason': reason})
            p._vb_remove_seller_group()
            p.activity_ids.filtered(lambda a: 'seller application' in (a.summary or '').lower()).action_feedback(self.env._('Denied'))
            p._vb_mail('vendor_bazaar.mail_seller_denied')
        return True

    def action_seller_suspend(self):
        for p in self:
            p.seller_state = 'suspended'
            p._vb_remove_seller_group()
        return True

    def action_seller_reset(self):
        self.write({'seller_state': 'pending', 'seller_deny_reason': False})
        return True

    def _vb_remove_seller_group(self):
        group = self.env.ref('vendor_bazaar.group_seller')
        for u in self.mapped('seller_user_id'):
            u.sudo().write({'group_ids' if 'group_ids' in u._fields else 'groups_id': [(3, group.id)]})

    def _vb_mail(self, xmlid):
        tpl = self.env.ref(xmlid, raise_if_not_found=False)
        if tpl:
            for p in self.filtered('email'):
                tpl.sudo().send_mail(p.id, force_send=False)

    # ------------------------------------------------------------------ website signup
    @api.model
    def _vb_apply_from_website(self, user, vals, files=None):
        """Create / update the seller application of a logged-in portal user."""
        partner = user.partner_id.sudo()
        if partner.is_seller and partner.seller_state in ('approved', 'pending'):
            return partner
        partner.write({
            'seller_shop_name': (vals.get('shop_name') or '').strip()[:120],
            'phone': vals.get('phone') or partner.phone,
            'seller_tagline': (vals.get('tagline') or '')[:200],
            'seller_description': Markup('<p>%s</p>') % (vals.get('description') or '')[:4000],
            'country_id': int(vals['country_id']) if str(vals.get('country_id') or '').isdigit() else partner.country_id.id,
            'city': vals.get('city') or partner.city,
        })
        Doc = self.env['vb.seller.document'].sudo()
        for kind, name, data in files or []:
            Doc.create({'partner_id': partner.id, 'doc_type': kind, 'name': name, 'file': data})
        partner.action_seller_submit()
        return partner


class VbSellerDocument(models.Model):
    _name = 'vb.seller.document'
    _description = 'Seller Document'
    _order = 'id desc'

    partner_id = fields.Many2one('res.partner', required=True, ondelete='cascade', index=True)
    doc_type = fields.Selection([('id', 'ID card / passport'), ('company', 'Company registration'), ('tax', 'Tax certificate'),
                                 ('bank', 'Bank details'), ('other', 'Other')], default='other', required=True)
    name = fields.Char('File Name')
    file = fields.Binary(attachment=True, required=True)
    state = fields.Selection([('new', 'To Check'), ('verified', 'Verified'), ('rejected', 'Rejected')], default='new')
    note = fields.Char()

    def action_verify(self):
        self.write({'state': 'verified'})

    def action_reject(self):
        self.write({'state': 'rejected'})


class VbSellerDenyWizard(models.TransientModel):
    _name = 'vb.seller.deny.wizard'
    _description = 'Deny seller'

    partner_ids = fields.Many2many('res.partner')
    reason_id = fields.Many2one('vb.deny.reason', 'Reason')
    reason = fields.Text(required=True)

    @api.onchange('reason_id')
    def _onchange_reason(self):
        if self.reason_id:
            self.reason = self.reason_id.text or self.reason_id.name

    def action_deny(self):
        self.partner_ids.action_seller_deny(reason=self.reason)
        return {'type': 'ir.actions.act_window_close'}


class VbDenyReason(models.Model):
    _name = 'vb.deny.reason'
    _description = 'Reusable rejection reason'
    _order = 'name'

    name = fields.Char(required=True, translate=True)
    text = fields.Text(translate=True)
    scope = fields.Selection([('seller', 'Seller'), ('product', 'Product')], default='seller', required=True)


class ResConfigSettingsVB(models.TransientModel):
    _inherit = 'res.config.settings'

    vb_auto_approve = fields.Boolean('Approve Sellers Automatically', config_parameter='vendor_bazaar.auto_approve')
    vb_require_documents = fields.Boolean('Require Verified Documents', config_parameter='vendor_bazaar.require_documents')
