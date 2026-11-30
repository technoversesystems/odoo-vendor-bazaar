import base64
import io
import zipfile

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestProduct(TransactionCase):

    def setUp(self):
        super().setUp()
        self.seller = self.env['res.partner'].create({'name': 'S', 'seller_shop_name': 'Shop One', 'email': 's@x.test'})
        self.seller.action_seller_submit()
        self.seller.action_seller_approve()
        self.T = self.env['product.template']

    def test_approval_and_publish_guard(self):
        t = self.T._vb_seller_save(self.seller, {'name': 'Bag', 'list_price': 50})
        self.assertEqual((t.vb_state, t.is_published, t.vb_seller_id), ('pending', False, self.seller))
        with self.assertRaises(UserError):
            t.is_published = True
        t.action_vb_approve()
        self.assertTrue(t.is_published and t.vb_state == 'approved')
        # seller edits an approved product -> back to approval
        self.T._vb_seller_save(self.seller, {'list_price': 55}, product=t)
        self.assertEqual((t.vb_state, t.is_published, t.list_price), ('pending', False, 55))
        w = self.env['vb.product.reject.wizard'].create({'product_ids': [(6, 0, t.ids)], 'reason': 'Blurry photos'})
        w.action_reject()
        self.assertEqual((t.vb_state, t.vb_reject_reason), ('rejected', 'Blurry photos'))
        other = self.env['res.partner'].create({'name': 'O', 'seller_shop_name': 'Other'})
        with self.assertRaises(UserError):
            self.T._vb_seller_save(other, {'list_price': 1}, product=t)
        self.env['ir.config_parameter'].sudo().set_param('vendor_bazaar.auto_approve_products', 'True')
        self.assertEqual(self.T._vb_seller_save(self.seller, {'name': 'Belt'}).vb_state, 'approved')

    def test_stock_request_and_bulk_upload(self):
        t = self.T._vb_seller_save(self.seller, {'name': 'Cup'})
        req = self.env['vb.stock.request'].create({'seller_id': self.seller.id, 'product_id': t.product_variant_id.id, 'quantity': 7})
        self.assertEqual(t.qty_available, 0)
        req.action_approve()
        self.assertEqual((req.state, t.qty_available), ('done', 7))
        req2 = self.env['vb.stock.request'].create({'seller_id': self.seller.id, 'product_id': t.product_variant_id.id, 'quantity': 3})
        req2.action_approve()
        self.assertEqual(t.qty_available, 10)

        png = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==')
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            z.writestr('pics/plate.png', png)
        csv_data = 'name,price,sku,quantity,category,description,image\nPlate,12.5,PL-1,4,Kitchen,Nice plate,plate.png\n,1,,,,,\nBowl,abc,BW-1,,,,\n'
        w = self.env['vb.product.import'].create({'seller_id': self.seller.id, 'csv_file': base64.b64encode(csv_data.encode()).decode(),
                                                  'images_zip': base64.b64encode(buf.getvalue()).decode()})
        w.action_import()
        self.assertIn('1 products imported', w.result)
        self.assertIn('line 3', w.result)
        self.assertIn('line 4', w.result)
        plate = self.T.search([('default_code', '=', 'PL-1')])
        self.assertEqual((plate.vb_seller_id, plate.categ_id.name, plate.list_price, bool(plate.image_1920)), (self.seller, 'Kitchen', 12.5, True))
        self.assertTrue(self.env['vb.stock.request'].search([('product_id', '=', plate.product_variant_id.id), ('quantity', '=', 4)]))
        # same SKU again updates instead of duplicating
        w2 = self.env['vb.product.import'].create({'seller_id': self.seller.id, 'csv_file': base64.b64encode(b'name,price,sku\nPlate XL,20,PL-1\n').decode()})
        w2.action_import()
        self.assertEqual(self.T.search_count([('default_code', '=', 'PL-1')]), 1)
        self.assertEqual(plate.name, 'Plate XL')
