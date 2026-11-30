import base64
import csv
import io
import zipfile

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError

PSTATES = [('draft', 'Draft'), ('pending', 'Pending Approval'), ('approved', 'Approved'), ('rejected', 'Rejected')]


class ProductTemplateVB(models.Model):
    _inherit = 'product.template'

    vb_seller_id = fields.Many2one('res.partner', 'Seller', domain=[('is_seller', '=', True)], index=True, tracking=True, copy=False)
    vb_state = fields.Selection(PSTATES, 'Marketplace Status', default='draft', tracking=True, copy=False, index=True)
    vb_reject_reason = fields.Text('Rejection Reason', copy=False)

    def _vb_auto(self):
        return self.env['ir.config_parameter'].sudo().get_str('vendor_bazaar.auto_approve_products') == 'True'

    def write(self, vals):
        # a seller product goes on the website only once approved
        if vals.get('is_published') and not self.env.context.get('vb_approving'):
            if self.filtered(lambda t: t.vb_seller_id and t.vb_state != 'approved'):
                raise UserError(self.env._('Seller products can be published only after approval.'))
        return super().write(vals)

    def action_vb_submit(self):
        for t in self:
            if not t.vb_seller_id:
                raise UserError(self.env._('Set the seller of %s first.', t.name))
            if t.vb_seller_id.seller_state != 'approved':
                raise UserError(self.env._('Seller %s is not approved.', t.vb_seller_id.seller_shop_name or t.vb_seller_id.name))
            t.write({'vb_state': 'pending', 'vb_reject_reason': False, 'is_published': False})
        auto = self.filtered(lambda t: t._vb_auto())
        auto.action_vb_approve()
        for t in self - auto:
            t.activity_schedule('mail.mail_activity_data_todo', user_id=self.env.ref('base.user_admin').id,
                                summary=self.env._('Review product: %s', t.name))
        return True

    def action_vb_approve(self):
        self.with_context(vb_approving=True).write({'vb_state': 'approved', 'vb_reject_reason': False, 'is_published': True,
                                                     'sale_ok': True})
        self.activity_ids.filtered(lambda a: 'review product' in (a.summary or '').lower()).action_feedback(self.env._('Approved'))
        return True

    def action_vb_reject(self, reason=None):
        if not reason:
            return {'type': 'ir.actions.act_window', 'res_model': 'vb.product.reject.wizard', 'view_mode': 'form', 'target': 'new',
                    'context': {'default_product_ids': self.ids}}
        self.write({'vb_state': 'rejected', 'vb_reject_reason': reason, 'is_published': False})
        self.activity_ids.filtered(lambda a: 'review product' in (a.summary or '').lower()).action_feedback(self.env._('Rejected'))
        for t in self.filtered(lambda t: t.vb_seller_id.email):
            t.message_post(body=Markup('Product rejected: %s') % reason, partner_ids=t.vb_seller_id.ids, subtype_xmlid='mail.mt_comment')
        return True

    # ------------------------------------------------------------------ used by the seller portal
    @api.model
    def _vb_seller_save(self, seller, vals, product=None):
        """Create / update a product of a seller from the portal; editing an approved product sends it back for approval."""
        allowed = {k: vals[k] for k in ('name', 'list_price', 'default_code', 'description_sale', 'categ_id', 'image_1920', 'weight') if k in vals}
        if product:
            if product.vb_seller_id != seller:
                raise UserError(self.env._('Not your product.'))
            product.sudo().write(allowed)
            if product.vb_state == 'approved' and not product._vb_auto():
                product.sudo().write({'vb_state': 'pending', 'is_published': False})
            return product
        tmpl = self.sudo().create(dict(allowed, vb_seller_id=seller.id, type='consu', is_storable=True)
                                  if 'is_storable' in self._fields else dict(allowed, vb_seller_id=seller.id, type='product'))
        tmpl.action_vb_submit()
        return tmpl


class VbProductRejectWizard(models.TransientModel):
    _name = 'vb.product.reject.wizard'
    _description = 'Reject product'

    product_ids = fields.Many2many('product.template')
    reason_id = fields.Many2one('vb.deny.reason', 'Reason', domain=[('scope', '=', 'product')])
    reason = fields.Text(required=True)

    @api.onchange('reason_id')
    def _onchange_reason(self):
        if self.reason_id:
            self.reason = self.reason_id.text or self.reason_id.name

    def action_reject(self):
        self.product_ids.action_vb_reject(reason=self.reason)
        return {'type': 'ir.actions.act_window_close'}


class VbStockRequest(models.Model):
    _name = 'vb.stock.request'
    _description = 'Seller Stock Request'
    _inherit = ['mail.thread']
    _order = 'id desc'

    name = fields.Char(default=lambda self: self.env._('New'), readonly=True, copy=False)
    seller_id = fields.Many2one('res.partner', required=True, domain=[('is_seller', '=', True)], index=True)
    product_id = fields.Many2one('product.product', required=True, domain="[('product_tmpl_id.vb_seller_id', '=', seller_id)]")
    quantity = fields.Float(required=True, default=1)
    location_id = fields.Many2one('stock.location', required=True, domain=[('usage', '=', 'internal')],
                                  default=lambda s: s.env['stock.warehouse'].search([('company_id', '=', s.env.company.id)], limit=1).lot_stock_id)
    note = fields.Text()
    state = fields.Selection([('requested', 'Requested'), ('done', 'Approved'), ('rejected', 'Rejected')], default='requested', tracking=True)

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        for r in recs:
            r.name = 'SR%05d' % r.id
            if r.product_id.product_tmpl_id.vb_seller_id != r.seller_id:
                raise UserError(self.env._('The product does not belong to this seller.'))
            if r.quantity <= 0:
                raise UserError(self.env._('Quantity must be positive.'))
        auto = self.env['ir.config_parameter'].sudo().get_str('vendor_bazaar.auto_approve_stock') == 'True'
        if auto:
            recs.action_approve()
        return recs

    def action_approve(self):
        Quant = self.env['stock.quant'].sudo().with_context(inventory_mode=True)
        for r in self.filtered(lambda r: r.state == 'requested'):
            quant = Quant.search([('product_id', '=', r.product_id.id), ('location_id', '=', r.location_id.id)], limit=1)
            if quant:
                quant.inventory_quantity = quant.quantity + r.quantity
            else:
                quant = Quant.create({'product_id': r.product_id.id, 'location_id': r.location_id.id, 'inventory_quantity': r.quantity})
            quant.action_apply_inventory()
            r.state = 'done'
        return True

    def action_reject(self):
        self.filtered(lambda r: r.state == 'requested').write({'state': 'rejected'})


class VbProductImport(models.TransientModel):
    _name = 'vb.product.import'
    _description = 'Bulk product upload'

    seller_id = fields.Many2one('res.partner', required=True, domain=[('is_seller', '=', True), ('seller_state', '=', 'approved')])
    csv_file = fields.Binary('CSV File', required=True, help='Columns: name, price, sku, quantity, category, description, image')
    csv_name = fields.Char()
    images_zip = fields.Binary('Images (zip)', help='Image files named as in the "image" column.')
    result = fields.Text(readonly=True)

    def action_import(self):
        self.ensure_one()
        raw = self.csv_file.content
        text = raw.decode('utf-8-sig', errors='replace')
        rows = list(csv.DictReader(io.StringIO(text)))
        images = {}
        if self.images_zip:
            with zipfile.ZipFile(io.BytesIO(self.images_zip.content)) as z:
                for n in z.namelist():
                    if n.lower().endswith(('.png', '.jpg', '.jpeg', '.webp')) and z.getinfo(n).file_size < 10 * 1024 * 1024:
                        images[n.rsplit('/', 1)[-1].lower()] = base64.b64encode(z.read(n)).decode()
        Categ = self.env['product.category']
        T = self.env['product.template']
        done, errors = 0, []
        for i, row in enumerate(rows, 2):
            row = {(k or '').strip().lower(): (v or '').strip() for k, v in row.items()}
            if not row.get('name'):
                errors.append(self.env._('line %s: no name', i))
                continue
            try:
                vals = {'name': row['name'], 'list_price': float(row.get('price') or 0), 'default_code': row.get('sku') or False,
                        'description_sale': row.get('description') or False}
                if row.get('category'):
                    vals['categ_id'] = (Categ.search([('name', '=ilike', row['category'])], limit=1) or Categ.create({'name': row['category']})).id
                if row.get('image') and row['image'].lower() in images:
                    vals['image_1920'] = images[row['image'].lower()]
                existing = T.search([('vb_seller_id', '=', self.seller_id.id), ('default_code', '=', vals['default_code'])], limit=1) \
                    if vals['default_code'] else T
                tmpl = T._vb_seller_save(self.seller_id, vals, product=existing or None)
                qty = float(row.get('quantity') or 0)
                if qty > 0:
                    self.env['vb.stock.request'].create({'seller_id': self.seller_id.id, 'product_id': tmpl.product_variant_id.id, 'quantity': qty,
                                                         'note': self.env._('Bulk upload')})
                done += 1
            except (ValueError, UserError) as e:
                errors.append(self.env._('line %(l)s: %(e)s', l=i, e=e))
        self.result = self.env._('%(n)s products imported.', n=done) + ('\n' + '\n'.join(errors[:50]) if errors else '')
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id, 'view_mode': 'form', 'target': 'new'}


class ResConfigSettingsVBProduct(models.TransientModel):
    _inherit = 'res.config.settings'

    vb_auto_approve_products = fields.Boolean('Approve Products Automatically', config_parameter='vendor_bazaar.auto_approve_products')
    vb_auto_approve_stock = fields.Boolean('Approve Stock Requests Automatically', config_parameter='vendor_bazaar.auto_approve_stock')
