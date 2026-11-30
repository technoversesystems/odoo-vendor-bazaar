import base64

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request

MAX_DOC = 8 * 1024 * 1024
ALLOWED = ('.pdf', '.jpg', '.jpeg', '.png')


class VendorBazaarSeller(http.Controller):

    def _signup_page(self, error=None):
        return request.render('vendor_bazaar.seller_signup', {
            'partner': request.env.user.partner_id.sudo(),
            'countries': request.env['res.country'].sudo().search([]),
            'error': error,
        })

    @http.route('/seller/signup', type='http', auth='public', website=True, sitemap=True, methods=['GET'])
    def signup(self, **kw):
        if request.env.user._is_public():
            return request.redirect('/web/login?redirect=/seller/signup')
        return self._signup_page()

    @http.route('/seller/signup', type='http', auth='user', website=True, methods=['POST'])
    def signup_post(self, **post):
        files = []
        for field, kind in (('doc_id', 'id'), ('doc_company', 'company')):
            f = request.httprequest.files.get(field)
            if f and f.filename:
                data = f.read(MAX_DOC + 1)
                if len(data) > MAX_DOC or not f.filename.lower().endswith(ALLOWED):
                    return self._signup_page(error=request.env._('Documents must be PDF or images of at most 8 MB.'))
                files.append((kind, f.filename[:120], base64.b64encode(data).decode()))
        if not (post.get('shop_name') or '').strip():
            return self._signup_page(error=request.env._('Please enter a shop name.'))
        try:
            request.env['res.partner'].sudo()._vb_apply_from_website(request.env.user, post, files)
        except UserError as e:
            return self._signup_page(error=str(e))
        return request.redirect('/seller/signup')
