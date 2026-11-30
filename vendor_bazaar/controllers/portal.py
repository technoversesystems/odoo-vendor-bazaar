import base64

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request


class SellerPortal(http.Controller):
    """Seller dashboard on the website: /my/seller"""

    def _get_seller(self):
        seller = request.env.user.partner_id.sudo()
        if not seller.is_seller or seller.seller_state != 'approved':
            return None
        return seller

    def _render(self, template, values):
        values['seller'] = self._get_seller()
        return request.render('vendor_bazaar.' + template, values)

    def _get_product(self, seller, product_id):
        product = request.env['product.template'].sudo().browse(int(product_id)).exists()
        if not product or product.vb_seller_id != seller:
            raise request.not_found()
        return product

    def _get_order(self, seller, order_id):
        order = request.env['vb.seller.order'].sudo().browse(int(order_id)).exists()
        if not order or order.seller_id != seller:
            raise request.not_found()
        return order

    @http.route('/my/seller', type='http', auth='user', website=True)
    def dashboard(self, **kw):
        seller = self._get_seller()
        if not seller:
            return request.redirect('/seller/signup')
        orders = request.env['vb.seller.order'].sudo().search([('seller_id', '=', seller.id)])
        products = request.env['product.template'].sudo().search([('vb_seller_id', '=', seller.id)])
        stats = {
            'to_ship': len(orders.filtered(lambda o: o.state in ('new', 'accepted', 'packed'))),
            'sales': sum(orders.filtered(lambda o: o.state != 'cancelled').mapped('amount_untaxed')),
            'products': len(products),
            'pending_products': len(products.filtered(lambda p: p.vb_state == 'pending')),
        }
        return self._render('portal_seller_dashboard', {'stats': stats, 'orders': orders[:5]})

    # ---------- products ----------

    @http.route('/my/seller/products', type='http', auth='user', website=True)
    def products(self, **kw):
        seller = self._get_seller()
        if not seller:
            return request.redirect('/seller/signup')
        products = request.env['product.template'].sudo().search([('vb_seller_id', '=', seller.id)])
        return self._render('portal_seller_products', {'products': products})

    @http.route(['/my/seller/product/new', '/my/seller/product/<int:product_id>'], type='http', auth='user',
                website=True, methods=['GET', 'POST'])
    def product_form(self, product_id=None, **post):
        seller = self._get_seller()
        if not seller:
            return request.redirect('/seller/signup')
        product = self._get_product(seller, product_id) if product_id else None
        error = None
        if request.httprequest.method == 'POST':
            vals = {
                'name': post.get('name', '').strip(),
                'list_price': float(post.get('list_price') or 0),
                'default_code': post.get('default_code') or False,
                'description_sale': post.get('description_sale') or False,
            }
            if post.get('categ_id'):
                vals['categ_id'] = int(post['categ_id'])
            image = request.httprequest.files.get('image')
            if image and image.filename:
                vals['image_1920'] = base64.b64encode(image.read()).decode()
            if not vals['name']:
                error = request.env._('Please enter a product name.')
            else:
                try:
                    product = request.env['product.template']._vb_seller_save(seller, vals, product)
                    return request.redirect('/my/seller/products')
                except UserError as e:
                    error = str(e)
        categories = request.env['product.category'].sudo().search([])
        return self._render('portal_seller_product_form', {'product': product, 'categories': categories, 'error': error})

    @http.route('/my/seller/product/<int:product_id>/stock', type='http', auth='user', website=True, methods=['POST'])
    def product_stock(self, product_id, quantity=0, **kw):
        seller = self._get_seller()
        if not seller:
            return request.redirect('/seller/signup')
        product = self._get_product(seller, product_id)
        if float(quantity or 0) > 0:
            request.env['vb.stock.request'].sudo().create({
                'seller_id': seller.id,
                'product_id': product.product_variant_id.id,
                'quantity': float(quantity),
            })
        return request.redirect('/my/seller/products')

    # ---------- orders ----------

    @http.route('/my/seller/orders', type='http', auth='user', website=True)
    def orders(self, **kw):
        seller = self._get_seller()
        if not seller:
            return request.redirect('/seller/signup')
        orders = request.env['vb.seller.order'].sudo().search([('seller_id', '=', seller.id)])
        return self._render('portal_seller_orders', {'orders': orders})

    @http.route('/my/seller/order/<int:order_id>', type='http', auth='user', website=True, methods=['GET', 'POST'])
    def order(self, order_id, **post):
        seller = self._get_seller()
        if not seller:
            return request.redirect('/seller/signup')
        order = self._get_order(seller, order_id)
        error = None
        if request.httprequest.method == 'POST':
            try:
                action = post.get('action')
                if action == 'accept':
                    order.action_accept()
                elif action == 'pack':
                    order.action_pack()
                elif action == 'ship':
                    order.action_ship(tracking_ref=post.get('tracking_ref'), carrier=post.get('carrier'))
                elif action == 'cancel':
                    order.action_cancel()
                return request.redirect('/my/seller/order/%s' % order.id)
            except UserError as e:
                error = str(e)
        return self._render('portal_seller_order', {'order': order, 'error': error})

    @http.route('/my/seller/return/<int:return_id>', type='http', auth='user', website=True, methods=['POST'])
    def return_action(self, return_id, action=None, **kw):
        seller = self._get_seller()
        ret = request.env['vb.return'].sudo().browse(return_id).exists()
        if not seller or not ret or ret.seller_id != seller:
            raise request.not_found()
        if action == 'approve':
            ret.action_approve()
        elif action == 'reject':
            ret.action_reject()
        elif action == 'received':
            ret.action_received()
        return request.redirect('/my/seller/order/%s' % ret.seller_order_id.id)

    # ---------- coupons & questions ----------

    @http.route('/my/seller/coupons', type='http', auth='user', website=True, methods=['GET', 'POST'])
    def coupons(self, **post):
        seller = self._get_seller()
        if not seller:
            return request.redirect('/seller/signup')
        Coupon = request.env['vb.seller.coupon'].sudo()
        error = None
        if request.httprequest.method == 'POST':
            code = post.get('code', '').strip().upper()
            if not code or Coupon.with_context(active_test=False).search_count([('code', '=ilike', code)]):
                error = request.env._('Please choose another coupon code.')
            else:
                try:
                    Coupon.create({
                        'seller_id': seller.id,
                        'code': code,
                        'percent': float(post.get('percent') or 0),
                        'min_amount': float(post.get('min_amount') or 0),
                        'expiry_date': post.get('expiry_date') or False,
                        'max_uses': int(post.get('max_uses') or 0),
                    })
                except (UserError, ValueError) as e:
                    error = str(e)
        coupons = Coupon.with_context(active_test=False).search([('seller_id', '=', seller.id)])
        return self._render('portal_seller_coupons', {'coupons': coupons, 'tab': 'coupons', 'error': error})

    @http.route('/my/seller/questions', type='http', auth='user', website=True, methods=['GET', 'POST'])
    def questions(self, **post):
        seller = self._get_seller()
        if not seller:
            return request.redirect('/seller/signup')
        Question = request.env['vb.question'].sudo()
        if request.httprequest.method == 'POST' and post.get('answer'):
            question = Question.browse(int(post.get('question_id') or 0)).exists()
            if question.seller_id == seller:
                question.action_answer(post['answer'])
        return self._render('portal_seller_questions', {'questions': Question.search([('seller_id', '=', seller.id)])})

    # ---------- wallet ----------

    @http.route('/my/seller/wallet', type='http', auth='user', website=True, methods=['GET', 'POST'])
    def wallet(self, **post):
        seller = self._get_seller()
        if not seller:
            return request.redirect('/seller/signup')
        error = message = None
        if request.httprequest.method == 'POST':
            try:
                seller.action_request_payout(float(post.get('amount') or 0) or None)
                message = request.env._('Your payout request was sent.')
            except UserError as e:
                error = str(e)
        return self._render('portal_seller_wallet', {'error': error, 'message': message})
