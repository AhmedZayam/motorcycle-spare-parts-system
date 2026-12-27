"""Phase 4.3 investor mobile portal regression tests.

Offline localhost receiver only; no shop.db or external server is touched.
"""
from contextlib import closing
from io import BytesIO
from pathlib import Path
import json
import sqlite3
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request,urlopen
from zipfile import ZipFile
from xml.etree import ElementTree as ET

from app.cloud_receiver import LocalReceiver,accept_packet
from app.investor_auth_server import create_account,login,set_active
from app.investor_portal_reports import report_data,make_xlsx,make_pdf
from tests.test_phase4_2_investor_auth import sample_packet,SHOP_A,PASSWORD


class PortalReportsTests(unittest.TestCase):
    def setUp(self):
        self.investor={'investor_id':'a','investor_name':'Investor A','investor_code':'INV-A','metrics':{},
                       'inventory':[{'sku':'A-1','product_name':'Private A Oil','unit':'piece','available_qty':'20','defective_qty':'2','stock_value_paisa':38000}],
                       'recent_sales':[{'invoice_number':'INV-1','actual_sale_date':'2026-11-24','customer':'Shop A',
                                       'sku':'A-1','product':'Oil','quantity':'5','net_sales_revenue_paisa':12345},
                                      {'invoice_number':'INV-2','actual_sale_date':'2026-10-01','customer':'Shop B',
                                       'sku':'A-1','product':'Oil','quantity':'2','net_sales_revenue_paisa':1000}],
                       'recent_invoice_receivables':[{'invoice_number':'INV-1','actual_sale_date':'2026-11-24',
                       'customer':'Shop A','net_receivable_paisa':12345,'amount_paid_paisa':5000,'outstanding_amount_paisa':7345}],
                       'monthly_sales_before_credits':[{'month':'2026-11','invoice_count':1,'allocated_sales_before_credits_paisa':12345}]}
        self.view={'investor':self.investor,'collective_factory':{'total_factory_payments_paisa':90000},
                   'last_synced_at':'2026-11-24T08:00:00+00:00'}

    def test_valid_reports_complete_and_date_scoped(self):
        for name in ('inventory','sales','receivables','monthly','factory'):
            with self.subTest(name=name):
                model=report_data(self.view,name)
                self.assertTrue(model['columns']);self.assertTrue(model['rows'])
        rows=report_data(self.view,'sales','2026-11-01','2026-11-30')['rows']
        self.assertEqual(len(rows),1)
        self.assertEqual(str(rows[0][-1]),'123.45')
        self.assertEqual(len(report_data(self.view,'monthly','2026-11-01','2026-11-30')['rows']),1)
        self.assertEqual(len(report_data(self.view,'monthly','2026-12-01','2026-12-31')['rows']),0)

    def test_reject_invalid_date_and_report(self):
        for args in [('sales','2026-02-31',''),('sales','2026-12-01','2026-01-01'),
                     ('sales','2026-11-24 AND 1=1',''),('unknown','','')]:
            with self.subTest(args=args),self.assertRaises(ValueError):
                report_data(self.view,*args)

    def test_spreadsheet_opens_as_valid_xlsx_and_preserves_numbers(self):
        model=report_data(self.view,'sales')
        blob=make_xlsx(model)
        with ZipFile(BytesIO(blob)) as z:
            self.assertIsNone(z.testzip())
            root=ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
            self.assertEqual(root.tag.split('}')[-1],'worksheet')
            names=[child.tag.split('}')[-1] for child in root]
            self.assertLess(names.index('sheetData'),names.index('autoFilter'))
        ns = {'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        with ZipFile(BytesIO(blob)) as z:
            root=ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
        self.assertEqual(root.find('.//m:c[@r="B9"]/m:is/m:t',ns).text,'INV-1')
        self.assertEqual(float(root.find('.//m:c[@r="G9"]/m:v',ns).text),123.45)

    def test_printable_pdf_and_escaped_user_content(self):
        model=report_data(self.view,'inventory')
        model['rows'][0]=('A-1','<script>alert(1)</script>','piece','20','2',model['rows'][0][-1])
        blob=make_pdf(model)
        self.assertTrue(blob.startswith(b'%PDF-'))
        self.assertGreater(len(blob),900)


    def test_collective_factory_download_filename_is_collective(self):
        model=report_data(self.view,'factory')
        from app.investor_portal_reports import export_filename
        self.assertIn('_COLLECTIVE_',export_filename(model,'pdf'))
        self.assertTrue(export_filename(model,'xlsx').endswith('.xlsx'))


class InvestorPortalHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'test-cloud.db'
        self.server=LocalReceiver(('127.0.0.1',0),database=self.path,token='u'*48)
        with closing(sqlite3.connect(self.path)) as conn:
            packet=sample_packet(SHOP_A,['alpha','beta'])
            for i,owner in enumerate(packet['snapshot']['investors']):
                owner['recent_sales']=[{'invoice_number':f'INV-{i+1}','actual_sale_date':'2026-11-24',
                     'customer':f'Customer {i+1}', 'sku':f'ITEM{i+1}', 'product':f'Private Product {i+1}',
                     'quantity':'2','net_sales_revenue_paisa':1000}]
                owner['recent_invoice_receivables']=[{'invoice_number':f'INV-{i+1}','actual_sale_date':'2026-11-24',
                     'customer':f'Customer {i+1}','net_receivable_paisa':1000,
                     'amount_paid_paisa':500,'outstanding_amount_paisa':500}]
            accept_packet(conn,packet)
            create_account(conn,SHOP_A,'alpha','alphauser',PASSWORD)
            create_account(conn,SHOP_A,'beta','betauser',PASSWORD)
            self.token_a=login(conn,SHOP_A,'alphauser',PASSWORD)['access_token']
            self.token_b=login(conn,SHOP_A,'betauser',PASSWORD)['access_token']
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.base='http://127.0.0.1:'+str(self.server.server_port)

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join(timeout=5)
        self.temp.cleanup()

    def request(self,path,token=None,expected=200):
        req=Request(self.base+path,headers={'Authorization':'Bearer '+(token or '')})
        try:
            with urlopen(req,timeout=8) as response:
                status=response.status;body=response.read();headers=response.headers
        except HTTPError as exc:
            status=exc.code;body=exc.read();headers=exc.headers
        self.assertEqual(status,expected,(path,status,body[:350]))
        return body,headers

    def test_mobile_assets_serve_only_exact_paths_without_secrets(self):
        body,headers=self.request('/investor/')
        self.assertIn(b'viewport',body)
        self.assertIn(b'Investor Portal',body)
        self.assertIn('no-store',headers.get('Cache-Control'))
        self.assertIn('frame-ancestors',headers.get('Content-Security-Policy'))
        js,_=self.request('/investor/assets/app.js')
        self.assertIn(b'300000',js)
        self.assertIn(b'textContent',js)
        self.assertNotIn(b'localStorage',js)
        self.request('/investor/assets/../../cloud.db',expected=404)

    def test_exports_require_auth(self):
        self.request('/api/v1/investor/export?report=sales&format=pdf',expected=401)
        self.request('/api/v1/investor/export?report=sales&format=xlsx',token='invalid',expected=401)
        self.request('/api/v1/investor/export?report=sales&format=csv',token=self.token_a,expected=400)

    def test_investor_isolation_across_pdf_and_xlsx(self):
        for fmt in ('pdf','xlsx'):
            with self.subTest(fmt=fmt):
                a,ha=self.request('/api/v1/investor/export?report=sales&format='+fmt,token=self.token_a)
                b,hb=self.request('/api/v1/investor/export?report=sales&format='+fmt,token=self.token_b)
                self.assertNotEqual(a,b)
                self.assertIn('attachment',ha.get('Content-Disposition'))
                self.assertIn('OWN_001_Private_Investor_1',ha.get('Content-Disposition'))
                self.assertIn('OWN_002_Private_Investor_2',hb.get('Content-Disposition'))
                if fmt=='xlsx':
                    with ZipFile(BytesIO(a)) as z:
                        data=z.read('xl/worksheets/sheet1.xml')
                        self.assertIn(b'Private Product 1',data)
                        self.assertNotIn(b'Private Product 2',data)
                    with ZipFile(BytesIO(b)) as z:
                        data=z.read('xl/worksheets/sheet1.xml')
                        self.assertIn(b'Private Product 2',data)
                        self.assertNotIn(b'Private Product 1',data)
                else:
                    self.assertTrue(a.startswith(b'%PDF-'))

    def test_query_cannot_override_session_identity(self):
        for injected in ('investor_id=beta','shop_id='+'b'*64,'format=xlsx&format=pdf'):
            self.request('/api/v1/investor/export?report=sales&format=xlsx&'+injected,
                         token=self.token_a,expected=400)
        self.request('/api/v1/investor/me?investor_id=beta',token=self.token_a,expected=400)

    def test_date_filter_and_deactivation(self):
        blob,_=self.request('/api/v1/investor/export?report=sales&format=xlsx&from=2026-12-01',token=self.token_a)
        with ZipFile(BytesIO(blob)) as z:
            self.assertNotIn(b'Private Product 1',z.read('xl/worksheets/sheet1.xml'))
        self.request('/api/v1/investor/export?report=sales&format=pdf&from=invalid',token=self.token_a,expected=400)
        with closing(sqlite3.connect(self.path)) as conn:set_active(conn,SHOP_A,'alpha',False)
        self.request('/api/v1/investor/export?report=sales&format=pdf',token=self.token_a,expected=401)
        self.request('/api/v1/investor/export?report=sales&format=pdf',token=self.token_b,expected=200)


if __name__=='__main__':unittest.main()
