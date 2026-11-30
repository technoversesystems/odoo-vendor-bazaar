import base64

from odoo.exceptions import UserError
from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestSeller(HttpCase):

    def setUp(self):
        super().setUp()
        self.portal = self.env['res.users'].create({
            'name': 'Ali Crafts', 'login': 'ali_seller', 'password': 'ali_seller_pass1', 'email': 'ali@crafts.test',
            'group_ids' if 'group_ids' in self.env['res.users']._fields else 'groups_id': [(6, 0, self.env.ref('base.group_portal').ids)]})
        self.p = self.portal.partner_id
        self.ICP = self.env['ir.config_parameter'].sudo()

    def test_apply_approve_deny_suspend(self):
        P = self.env['res.partner']
        P._vb_apply_from_website(self.portal, {'shop_name': 'Karachi Crafts!', 'phone': '123', 'description': 'Leather <b>bags</b>'},
                                 [('id', 'id.pdf', base64.b64encode(b'%PDF-1.4').decode())])
        self.assertEqual((self.p.seller_state, self.p.seller_slug, self.p.is_seller), ('pending', 'karachi-crafts', True))
        self.assertIn('&lt;b&gt;', str(self.p.seller_description))  # escaped, not HTML from the website
        self.assertTrue(self.p.activity_ids)
        self.assertFalse(self.portal.has_group('vendor_bazaar.group_seller'))
        # second shop with the same name gets another slug
        other = P.create({'name': 'B', 'seller_shop_name': 'Karachi Crafts'})
        other.action_seller_submit()
        self.assertEqual(other.seller_slug, 'karachi-crafts-2')

        self.ICP.set_param('vendor_bazaar.require_documents', 'True')
        with self.assertRaises(UserError):
            self.p.action_seller_approve()
        self.p.seller_document_ids.action_verify()
        self.assertTrue(self.p.seller_docs_ok)
        self.p.action_seller_approve()
        self.assertEqual(self.p.seller_state, 'approved')
        self.assertTrue(self.portal.has_group('vendor_bazaar.group_seller'))
        self.assertTrue(self.p.seller_since)
        self.assertFalse(self.p.activity_ids)

        self.p.action_seller_suspend()
        self.assertFalse(self.portal.has_group('vendor_bazaar.group_seller'))
        act = self.p.action_seller_deny()
        self.assertEqual(act['res_model'], 'vb.seller.deny.wizard')
        w = self.env['vb.seller.deny.wizard'].create({'partner_ids': [(6, 0, self.p.ids)], 'reason_id': self.env.ref('vendor_bazaar.reason_docs').id, 'reason': 'x'})
        w._onchange_reason()
        w.action_deny()
        self.assertEqual(self.p.seller_state, 'denied')
        self.assertIn('ID card', self.p.seller_deny_reason)

    def test_auto_approve_and_website(self):
        self.ICP.set_param('vendor_bazaar.auto_approve', 'True')
        r = self.url_open('/seller/signup', allow_redirects=False)
        self.assertIn('/web/login', r.headers.get('Location', ''))
        self.authenticate('ali_seller', 'ali_seller_pass1')
        page = self.url_open('/seller/signup')
        self.assertIn('Apply as a seller', page.text)
        r = self.url_open('/seller/signup', data={'shop_name': 'Lahore Shoes', 'phone': '555', 'terms': 'on', 'csrf_token': http_csrf(page.text)},
                          files={'doc_id': ('virus.exe', b'MZ', 'application/octet-stream')})
        self.assertIn('Documents must be PDF', r.text)
        r = self.url_open('/seller/signup', data={'shop_name': 'Lahore Shoes', 'phone': '555', 'terms': 'on', 'csrf_token': http_csrf(page.text)})
        self.p.invalidate_recordset()
        self.assertEqual((self.p.seller_state, self.p.seller_slug), ('approved', 'lahore-shoes'))
        self.assertIn('is open', self.url_open('/seller/signup').text)


def http_csrf(html):
    import re
    m = re.search(r'name="csrf_token" value="([^"]+)"', html)
    return m.group(1) if m else ''
