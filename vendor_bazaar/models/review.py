from odoo import api, fields, models
from odoo.exceptions import UserError


class VbSellerReview(models.Model):
    _name = 'vb.seller.review'
    _description = 'Seller Review'
    _order = 'id desc'

    seller_id = fields.Many2one('res.partner', 'Seller', required=True, index=True, ondelete='cascade')
    partner_id = fields.Many2one('res.partner', 'Customer', required=True)
    seller_order_id = fields.Many2one('vb.seller.order', 'Order')
    rating = fields.Integer(required=True, default=5)
    comment = fields.Text()
    is_published = fields.Boolean('Published', default=True)
    seller_reply = fields.Text('Seller Reply')

    def init(self):
        super().init()
        self.env.cr.execute('CREATE UNIQUE INDEX IF NOT EXISTS %s_one_per_order_idx ON %s (seller_order_id) WHERE seller_order_id IS NOT NULL' % (self._table, self._table))

    @api.constrains('rating')
    def _check_rating(self):
        for review in self:
            if not 1 <= review.rating <= 5:
                raise UserError(self.env._('Rating must be between 1 and 5 stars.'))


class ResPartnerReview(models.Model):
    _inherit = 'res.partner'

    vb_review_ids = fields.One2many('vb.seller.review', 'seller_id', 'Reviews')
    vb_rating = fields.Float('Rating', compute='_compute_rating', digits=(2, 1))
    vb_review_count = fields.Integer('Review Count', compute='_compute_rating')

    def _compute_rating(self):
        for seller in self:
            reviews = seller.vb_review_ids.filtered('is_published')
            seller.vb_review_count = len(reviews)
            seller.vb_rating = sum(reviews.mapped('rating')) / len(reviews) if reviews else 0

    def _vb_reviewable_order(self, customer):
        """A delivered order of this seller that the customer has not reviewed yet."""
        self.ensure_one()
        orders = self.env['vb.seller.order'].sudo().search([
            ('seller_id', '=', self.id),
            ('partner_id', 'child_of', customer.commercial_partner_id.id),
            ('state', '=', 'delivered'),
        ])
        reviewed = self.env['vb.seller.review'].sudo().search([('seller_order_id', 'in', orders.ids)]).seller_order_id
        return (orders - reviewed)[:1]

    def _vb_add_review(self, customer, rating, comment):
        order = self._vb_reviewable_order(customer)
        if not order:
            raise UserError(self.env._('You can review a seller after receiving an order from them.'))
        return self.env['vb.seller.review'].sudo().create({
            'seller_id': self.id,
            'partner_id': customer.id,
            'seller_order_id': order.id,
            'rating': int(rating),
            'comment': comment,
        })
