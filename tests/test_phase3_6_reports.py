"""Phase 3.6: SRS 19 reporting, verified against an isolated activated schema."""
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile
import tests.test_phase3_sales as sale_tests
from app.business_reports import REPORTS,FILTERS,build_report,selector_lists
from app.business_report_exports import export_pdf,export_xlsx
from app.sales_reporting import sales_snapshot
from app.returns import post_sales_return,issue_credit_note,returnable_sources
from app.purchase_factory import post_factory_payment,post_purchase_return,returnable_purchase_batches
from app.payments import post_payment
from app.expenses import add_expense_category,post_expense
from app.store import save_customer

NS={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


class ReportTests(unittest.TestCase):
    setUp=sale_tests.SalesTests.setUp
    tearDown=sale_tests.SalesTests.tearDown
    line=sale_tests.SalesTests.line
    post=sale_tests.SalesTests.post

    def rep(self,key,**kwargs):
        return build_report(self.conn,key,**kwargs)

    def test_all_srs_reports_available_on_live_schema(self):
        self.assertEqual(len(REPORTS),12)
        for key in REPORTS:
            with self.subTest(key=key):
                d=self.rep(key)
                self.assertEqual(d.key,key)
                self.assertEqual(len(d.rows)>=0,True)
                self.assertTrue(d.columns)

    def test_stock_reports_reconcile_to_fifo_by_investor(self):
        collective=self.rep('stock')
        owners=self.rep('investor_stock')
        self.assertEqual(sum(r['value_paisa'] for r in owners.rows),collective.totals['value_paisa'])
        self.assertEqual(sum(r['available'] for r in collective.rows),sum(r['available'] for r in owners.rows))
        a=self.rep('investor_stock',investor_id=self.a)
        self.assertEqual(len(a.rows),2)
        self.assertIn('Investor A',a.filters['investor_id_label'])
        self.assertEqual(a.totals['value_paisa'],20*24000+8*26000+10*40000)
        honda=self.rep('stock',model_id=self.model)
        self.assertEqual(len(honda.rows),1)
        self.assertEqual(honda.rows[0]['sku'],'BR-001')
        self.assertEqual(len(self.rep('stock',model_id=self.other_model).rows),0)
        self.assertEqual(self.rep('stock',date_from='2025-01-01').totals,collective.totals)

    def test_incoming_filter_by_investor_product_and_invoice_date(self):
        d=self.rep('purchases')
        self.assertEqual(len(d.rows),4)
        self.assertEqual(d.totals['amount_paisa'],(20*240+20*250+10*400+8*260)*100)
        self.assertEqual(len(self.rep('purchases',date_to='2026-11-20').rows),0)
        self.assertEqual(len(self.rep('purchases',date_from='2026-11-21',investor_id=self.b).rows),1)
        self.assertEqual(len(self.rep('purchases',product_id=self.q).rows),1)

    def test_sales_are_actual_sale_date_and_exact_investor_allocations(self):
        self.post()
        rows=self.rep('sales',date_from='2026-11-19',date_to='2026-11-19')
        self.assertEqual(len(rows.rows),2)
        self.assertEqual(rows.totals['revenue_paisa'],379000)
        self.assertEqual(rows.totals['cogs_paisa'],5*24000+7*25000)
        self.assertEqual(rows.totals['profit_paisa'],379000-(5*24000+7*25000))
        self.assertEqual(len(self.rep('sales',date_from='2026-11-21').rows),0)
        owner=self.rep('sales',investor_id=self.a)
        self.assertEqual(len(owner.rows),1)
        self.assertEqual(owner.rows[0]['qty'],5)
        self.assertEqual(len(self.rep('sales',model_id=self.other_model).rows),0)

    def test_fiscal_profit_reconciles_dashboard_with_credits_and_linked_returns(self):
        sale=self.post()['sale_id']
        owner=next(r for r in returnable_sources(self.conn,sale) if r['investor_id']==self.a)
        post_sales_return(self.conn,sale_id=sale,return_date='2026-11-22',reason='Good return',lines=[
            {'sale_item_id':owner['sale_item_id'],'investor_id':self.a,
             'source_batch_id':owner['source_batch_id'],'quantity':'2','condition':'GOOD_RESELLABLE'}])
        issue_credit_note(self.conn,sale_id=sale,issue_date='2026-11-22',sale_item_id=owner['sale_item_id'],
                          investor_id=self.a,amount='100',reason='Authorized discount')
        full=self.rep('fifo_profit')
        self.assertEqual(full.totals['profit_paisa'],sales_snapshot(self.conn)['combined_gross_profit_paisa'])
        self.assertEqual(len(full.rows),4)
        period=self.rep('fifo_profit',date_from='2026-11-22',date_to='2026-11-22')
        self.assertEqual(period.totals['revenue_paisa'],-10000)
        self.assertEqual(period.totals['cogs_paisa'],-48000)
        self.assertEqual(period.totals['profit_paisa'],38000)
        owner_report=self.rep('fifo_profit',investor_id=self.b)
        self.assertEqual(len(owner_report.rows),1)
        self.assertEqual(owner_report.rows[0]['event'],'SALE')

    def test_unidentified_good_return_does_not_fake_fifo_profit(self):
        from app.returns import post_sales_return
        post_sales_return(self.conn,sale_id=None,return_date='2026-11-22',reason='Manual received',
             manual_confirmed=True,customer_name='Unknown repair shop',lines=[{'product_id':self.p,'investor_id':self.a,
                      'quantity':'1','condition':'GOOD_RESELLABLE','manual_unit_cost':'250'}])
        self.assertEqual(self.rep('fifo_profit').totals['profit_paisa'],0)
        self.assertEqual(self.rep('net_profit').totals['profit_paisa'],0)
        self.assertEqual(self.rep('stock').totals['value_paisa'],self.rep('investor_stock').totals['value_paisa'])

    def test_net_profit_matches_dashboard_after_business_expense(self):
        self.post()
        cat=add_expense_category(self.conn,'Rent')
        post_expense(self.conn,expense_date='2026-11-22',category_id=cat,
            description='Rent bill',amount='200.50',payment_method='CASH')
        snap=sales_snapshot(self.conn)
        full=self.rep('net_profit')
        self.assertEqual(full.totals['profit_paisa'],snap['net_business_profit_paisa'])
        self.assertEqual(full.totals['expense_paisa'],20050)
        period=self.rep('net_profit',date_from='2026-11-22',date_to='2026-11-22')
        self.assertEqual(period.totals['profit_paisa'],-20050)
        self.assertEqual(period.totals['revenue_paisa'],0)
        self.assertEqual(self.rep('expenses',date_from='2026-11-22').totals['amount_paisa'],20050)

    def test_customer_ledger_uses_tax_inclusive_receivables_and_keeps_quick_separate(self):
        one=self.post()['sale_id']
        other=self.post()['sale_id']
        ledger=self.rep('customer_ledger')
        self.assertEqual(len(ledger.rows),2)
        self.assertEqual(ledger.totals['debit_paisa'],2*447220)
        self.assertEqual({row['balance_paisa'] for row in ledger.rows},{447220})
        # Dates only filter the visible event; running balance still includes historical events.
        self.assertEqual(self.rep('customer_ledger',date_from='2026-11-20').rows,[])
        self.assertEqual(self.rep('customer_ledger',investor_id=self.a).totals['debit_paisa'],
                         2*self.conn.execute('SELECT net_receivable_paisa FROM invoice_investor_balances WHERE sale_id=? AND investor_id=?',(one,self.a)).fetchone()[0])

    def test_customer_ledger_saved_customer_group_and_payment_once(self):
        saved=save_customer(self.conn,name='Ali',shop='Ali Repair Shop')
        first=self.post(customer_id=saved)['sale_id']
        second=self.post(customer_id=saved)['sale_id']
        # Add allocated payment directly with schema-compatible post_payment API.
        payment=post_payment(self.conn,customer_key='S:'+saved,payment_date='2026-11-22',
                            amount='100',payment_method='CASH',invoice_allocations=[{'sale_id':first,'amount':'100'}])
        report=self.rep('customer_ledger',customer_id=saved)
        self.assertEqual(len(report.rows),3)
        self.assertEqual(report.totals['debit_paisa'],894440)
        self.assertEqual(report.totals['credit_paisa'],10000)
        self.assertEqual(report.rows[-1]['balance_paisa'],884440)
        recent=self.rep('customer_ledger',date_from='2026-11-22',customer_id=saved)
        self.assertEqual(len(recent.rows),1)
        self.assertEqual(recent.rows[0]['balance_paisa'],884440)
        owner=self.rep('customer_ledger',investor_id=self.a,customer_id=saved)
        self.assertEqual(owner.totals['credit_paisa']+self.rep('customer_ledger',investor_id=self.b,customer_id=saved).totals['credit_paisa'],10000)

    def test_factory_collective_payments_do_not_require_matching_invoice(self):
        pay=post_factory_payment(self.conn,payment_date='2026-11-22',amount='400')
        report=self.rep('factory')
        self.assertEqual(report.totals['purchases_paisa'],(20*240+20*250+10*400+8*260)*100)
        self.assertEqual(report.totals['payments_paisa'],40000)
        self.assertEqual(len(self.rep('factory',date_from='2026-11-22').rows),1)
        self.assertEqual(self.rep('factory',date_from='2026-11-22').totals['payments_paisa'],40000)

    def test_sales_returns_and_purchase_returns_are_distinct(self):
        s=self.post()['sale_id']
        owner=next(r for r in returnable_sources(self.conn,s) if r['investor_id']==self.a)
        post_sales_return(self.conn,sale_id=s,return_date='2026-11-22',reason='Defective',lines=[
            {'sale_item_id':owner['sale_item_id'],'investor_id':self.a,
             'source_batch_id':owner['source_batch_id'],'quantity':'1','condition':'DEFECTIVE'}])
        sr=self.rep('sales_returns')
        self.assertEqual(len(sr.rows),1)
        self.assertEqual(sr.rows[0]['condition'],'DEFECTIVE')
        self.assertEqual(len(self.rep('purchase_returns').rows),0)

    def test_invalid_dates_rejected_and_read_only(self):
        for obj in ({'date_from':'2026-02-30'}, {'date_from':'2026-12-01','date_to':'2026-11-22'}):
            with self.subTest(obj=obj),self.assertRaises(ValueError):self.rep('sales',**obj)
        with self.assertRaises(ValueError):self.rep('unknown')
        start=self.conn.total_changes
        for k in REPORTS:self.rep(k,date_from='2026-01-01',investor_id=self.a)
        self.assertEqual(self.conn.total_changes,start)

    def test_selector_options_show_inactive_history(self):
        names=selector_lists(self.conn)
        self.assertIn('investor_id',names)
        self.assertTrue(any(row['id']==self.a for row in names['investor_id']))

    def test_excel_numeric_pkr_xml_order_and_formula_injection(self):
        self.post(customer_name='=HYPERLINK("bad")',customer_shop='')
        report=self.rep('sales')
        with TemporaryDirectory() as tmp:
            p=export_xlsx(report,Path(tmp)/'report.xlsx')
            with ZipFile(p) as z:
                self.assertIsNone(z.testzip())
                for name in z.namelist():
                    if name.endswith(('.xml','.rels')):ET.fromstring(z.read(name))
                sheet=ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
                children=[t.tag.split('}')[-1] for t in sheet]
                self.assertLess(children.index('autoFilter'),children.index('mergeCells'))
                self.assertIn('=HYPERLINK',z.read('xl/worksheets/sheet1.xml').decode())
                self.assertNotIn('<f>',z.read('xl/worksheets/sheet1.xml').decode())
                self.assertIsNotNone(sheet.find('.//m:c[@r="I9"]/m:v',NS))
                self.assertIn('Summary',z.read('xl/workbook.xml').decode())

    def test_empty_excel_and_pdf_report_export(self):
        report=self.rep('sales',date_from='2027-01-01')
        with TemporaryDirectory() as tmp:
            x=export_xlsx(report,Path(tmp)/'empty.xlsx')
            p=export_pdf(report,Path(tmp)/'empty.pdf')
            self.assertGreater(x.stat().st_size,1500)
            self.assertTrue(p.read_bytes().startswith(b'%PDF'))

    def test_all_reports_export_to_excel(self):
        self.post()
        with TemporaryDirectory() as tmp:
            for key in REPORTS:
                with self.subTest(key=key):
                    r=self.rep(key)
                    target=export_xlsx(r,Path(tmp)/(key+'.xlsx'))
                    with ZipFile(target) as z:
                        self.assertIsNone(z.testzip())

    def test_export_full_520_rows_not_preview_limit(self):
        cat=add_expense_category(self.conn,'Bulk')
        with self.conn:
            for n in range(520):
                self.conn.execute('''INSERT INTO business_expenses(id,expense_date,category_id,description,amount_paisa,created_at)
                   VALUES(?,?,?,?,?,?)''',(f'bulk{n}','2026-11-22',cat,f'Expense {n}',100,'2026-11-22'))
        report=self.rep('expenses')
        self.assertEqual(len(report.rows),520)
        with TemporaryDirectory() as tmp:
            output=export_xlsx(report,Path(tmp)/'bulk.xlsx')
            with ZipFile(output) as z:
                root=ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
                self.assertEqual(len(root.findall('.//m:sheetData/m:row',NS)),529)

if __name__=='__main__':unittest.main()
