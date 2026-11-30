from urllib.parse import quote

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request

from odoo.addons.website_sale.controllers.main import WebsiteSale


class SellerShop(http.Controller):

    def _approved_sellers(self):
        return request.env['res.partner'].sudo().search([('is_seller', '=', True), ('seller_state', '=', 'approved')])

    @http.route('/sellers', type='http', auth='public', website=True, sitemap=True)
    def sellers(self, **kw):
        return request.render('vendor_bazaar.seller_list_page', {'sellers': self._approved_sellers()})

    @http.route('/seller/<string:slug>', type='http', auth='public', website=True, sitemap=False, methods=['GET', 'POST'])
    def shop(self, slug, **post):
        seller = request.env['res.partner'].sudo().search([('seller_slug', '=', slug), ('is_seller', '=', True),
                                                           ('seller_state', '=', 'approved')], limit=1)
        if not seller:
            raise request.not_found()
        error = message = None
        customer = request.env.user.partner_id
        if request.httprequest.method == 'POST' and not request.env.user._is_public():
            try:
                seller._vb_add_review(customer, post.get('rating') or 5, post.get('comment'))
                message = request.env._('Thank you for your review!')
            except (UserError, ValueError) as e:
                error = str(e)
        products = request.env['product.template'].sudo().search([('vb_seller_id', '=', seller.id), ('is_published', '=', True)])
        can_review = not request.env.user._is_public() and bool(seller._vb_reviewable_order(customer))
        return request.render('vendor_bazaar.seller_shop_page', {
            'seller': seller,
            'products': products,
            'reviews': seller.vb_review_ids.filtered('is_published'),
            'can_review': can_review,
            'error': error,
            'message': message,
        })


def current_cart():
    # request.cart is new in Odoo 19
    return request.cart if hasattr(request, 'cart') else request.website.sale_get_order()


class WebsiteSaleSellerShipping(WebsiteSale):

    @http.route()
    def shop_payment(self, **post):
        # add the seller shipping lines before the customer pays
        order = current_cart()
        if order:
            order.sudo()._vb_apply_seller_shipping()
        return super().shop_payment(**post)


class CustomerReturns(http.Controller):

    @http.route('/my/returns', type='http', auth='user', website=True, methods=['GET', 'POST'])
    def returns(self, **post):
        customer = request.env.user.partner_id.commercial_partner_id
        orders = request.env['vb.seller.order'].sudo().search([('partner_id', 'child_of', customer.id), ('state', '=', 'delivered')])
        orders = orders.filtered(lambda o: o._vb_can_return())
        error = message = None
        if request.httprequest.method == 'POST':
            line = request.env['sale.order.line'].sudo().browse(int(post.get('line_id') or 0))
            if line.vb_seller_order_id not in orders:
                error = request.env._('This product can no longer be returned.')
            else:
                try:
                    request.env['vb.return'].sudo().create({
                        'seller_order_id': line.vb_seller_order_id.id,
                        'line_id': line.id,
                        'quantity': float(post.get('quantity') or 1),
                        'reason': post.get('reason') or '-',
                    })
                    message = request.env._('Your return request was sent to the seller.')
                except UserError as e:
                    error = str(e)
        my_returns = request.env['vb.return'].sudo().search([('partner_id', 'child_of', customer.id)])
        return request.render('vendor_bazaar.portal_customer_returns', {
            'orders': orders, 'returns': my_returns, 'error': error, 'message': message})


class SellerExtras(http.Controller):

    @http.route('/shop/seller_coupon', type='http', auth='public', website=True, methods=['POST'])
    def apply_coupon(self, code=None, **kw):
        order = current_cart()
        if order:
            try:
                order.sudo()._vb_apply_coupon(code)
            except UserError as e:
                return request.redirect('/shop/cart?vb_coupon_error=%s' % quote(str(e)))
        return request.redirect('/shop/cart')

    @http.route('/seller/<string:slug>/ask', type='http', auth='user', website=True, methods=['POST'])
    def ask_seller(self, slug, question=None, product_id=None, **kw):
        seller = request.env['res.partner'].sudo().search([('seller_slug', '=', slug), ('seller_state', '=', 'approved')], limit=1)
        if not seller:
            raise request.not_found()
        if question and question.strip():
            request.env['vb.question'].sudo().create({
                'seller_id': seller.id,
                'partner_id': request.env.user.partner_id.id,
                'product_id': int(product_id) if product_id else False,
                'question': question.strip(),
            })
        return request.redirect('/seller/%s?asked=1' % slug)
