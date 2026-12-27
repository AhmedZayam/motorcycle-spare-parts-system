"""Phase 3.1 integration/regression tests; all use disposable SQLite databases."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
import sqlite3
from contextlib import closing
import tempfile
import unittest

from app.db import connect
from app.sales import (post_sale,preview_sale,invoice_detail,invoice_list,
                       next_invoice_number,models_for_sale,sale_products)
from app.stock_entry import receive_stock,add_motorcycle_model
from app.store import save_product,save_investor,save_customer
from app.invoice_pdf import render_invoice
from scripts.money import format_pkr

ROOT=Path(__file__).resolve().parents[1]


class SalesTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'shop.db'
        with closing(sqlite3.connect(self.path)) as c, c:
            c.executescript((ROOT/'database'/'schema.sql').read_text(encoding='utf8'))
        self.conn=connect(self.path)
        self.a=save_investor(self.conn,code='A',name='Investor A')
        self.b=save_investor(self.conn,code='B',name='Investor B')
        self.p=save_product(self.conn,sku='BR-001',name='Brake Shoe',unit='pair',selling_price='320')
        self.q=save_product(self.conn,sku='EO-002',name='Engine Oil',unit='bottle',selling_price='550')
        self.model=add_motorcycle_model(self.conn,make='Honda',model='CD-70',year='2014')
        self.other_model=add_motorcycle_model(self.conn,make='Yamaha',model='YBR',year='2025')
        self.conn.execute('INSERT INTO product_compatibility(product_id,motorcycle_model_id) VALUES(?,?)',(self.p,self.model))
        self.conn.commit()
        receive_stock(self.conn,invoice_number='FACT-100',invoice_date='2026-11-21',lines=[
            {'product_id':self.p,'investor_id':self.a,'quantity':'20','unit_cost':'240'},
            {'product_id':self.p,'investor_id':self.b,'quantity':'20','unit_cost':'250'},
            {'product_id':self.q,'investor_id':self.a,'quantity':'10','unit_cost':'400'}])
        receive_stock(self.conn,invoice_number='FACT-101',invoice_date='2026-11-21',lines=[
            {'product_id':self.p,'investor_id':self.a,'quantity':'8','unit_cost':'260'}])

    def tearDown(self):
        self.conn.close();self.temp.cleanup()

    def line(self,qty='12',owners=None,model=None,discount='20',product=None,price='320'):
        owners=owners or {self.a:'5',self.b:'7'}
        return {'product_id':product or self.p,'model_id':model,'quantity':qty,
                'unit_price':price,'item_discount':discount,
                'allocations':[{'investor_id':k,'quantity':v} for k,v in owners.items()]}

    def post(self,lines=None,**kw):
        args=dict(sale_type='PRE_ORDER',actual_sale_date='2026-11-19',lines=lines or [self.line()],
                  customer_name='Ali',customer_shop='Ali Repair Shop',
                  invoice_discount='30',tax_percentage='18',consent_confirmed=True)
        args.update(kw)
        return post_sale(self.conn,**args)

    def qty(self,investor,product=None):
        return Decimal(str(self.conn.execute('SELECT available_qty FROM inventory_balances WHERE investor_id=? AND product_id=?',
                                             (investor,product or self.p)).fetchone()[0]))

    def test_finalize_one_invoice_with_multiple_investors(self):
        result=self.post()
        self.assertEqual(result['invoice_number'],'INV-000001')
        self.assertEqual(result['grand_total_paisa'],447220)
        self.assertEqual(self.qty(self.a),23)
        self.assertEqual(self.qty(self.b),13)
        detail=invoice_detail(self.conn,result['sale_id'])
        self.assertEqual(detail['sale']['status'],'FINALIZED')
        self.assertEqual(detail['outstanding_paisa'],447220)
        self.assertEqual(len(detail['items']),1)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM sale_allocations').fetchone()[0],2)

    def test_invoice_payment_receivables_reconcile_with_tax_but_gross_profit_excludes_tax(self):
        result=self.post()
        shares=self.conn.execute('SELECT SUM(net_receivable_paisa),SUM(amount_paid_paisa),SUM(outstanding_amount_paisa) FROM invoice_investor_balances').fetchone()
        self.assertEqual(tuple(shares),(447220,0,447220))
        revenues=self.conn.execute('SELECT SUM(net_sales_revenue_paisa),SUM(fifo_cogs_paisa) FROM sale_allocations').fetchone()
        self.assertEqual(revenues[0],379000)
        self.assertEqual(revenues[1],5*24000+7*25000)
        self.assertEqual(result['tax_amount_paisa'],68220)
        self.assertEqual(result['taxable_amount_paisa'],revenues[0])

    def test_line_discount_and_invoice_discount_allocation_exact_paisa(self):
        result=self.post(invoice_discount='0.01',tax_percentage='0',lines=[self.line(discount='0.01')])
        alloc=self.conn.execute('SELECT SUM(allocated_invoice_discount_paisa),SUM(net_sales_revenue_paisa) FROM sale_allocations').fetchone()
        self.assertEqual(alloc[0],1)
        self.assertEqual(alloc[1],result['taxable_amount_paisa'])
        self.assertEqual(result['grand_total_paisa'],384000-2)

    def test_actual_sale_date_is_preserved_separately_from_entry_timestamp(self):
        result=self.post(sale_type='DISTRIBUTION_RUN',actual_sale_date='2026-10-03')
        row=self.conn.execute('SELECT sale_type,actual_sale_date,entry_timestamp FROM sales WHERE id=?',(result['sale_id'],)).fetchone()
        self.assertEqual(row['sale_type'],'DISTRIBUTION_RUN')
        self.assertEqual(row['actual_sale_date'],'2026-10-03')
        self.assertNotEqual(row['actual_sale_date'],row['entry_timestamp'][:10])

    def test_sale_model_snapshot_and_product_rename(self):
        result=self.post(lines=[self.line(model=self.model)])
        save_product(self.conn,sku='BR-RENAMED',name='New Product Name',unit='pair',selling_price='400',row_id=self.p,model_ids=[self.model])
        item=invoice_detail(self.conn,result['sale_id'])['items'][0]
        self.assertEqual(item['product_name_snapshot'],'Brake Shoe')
        self.assertEqual(item['sku_snapshot'],'BR-001')
        self.assertEqual(item['motorcycle_model_snapshot'],'CD-70')
        self.assertEqual(item['motorcycle_year_snapshot'],'2014')

    def test_incompatible_motorcycle_refused_and_no_stock_change(self):
        with self.assertRaisesRegex(ValueError,'not compatible'):
            self.post(lines=[self.line(model=self.other_model)])
        self.assertEqual(self.qty(self.a),28)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM sales').fetchone()[0],0)

    def test_over_selling_rollback_preserves_inventory_and_invoice_count(self):
        with self.assertRaisesRegex(ValueError,'Insufficient.*stock'):
            self.post(lines=[self.line(qty='50',owners={self.a:'30',self.b:'20'})])
        self.assertEqual(self.qty(self.a),28)
        self.assertEqual(self.qty(self.b),20)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM sales').fetchone()[0],0)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM fifo_consumptions').fetchone()[0],0)

    def test_two_lines_compete_for_same_investor_quantity_atomic_rollback(self):
        lines=[self.line(qty='20',owners={self.a:'20'},discount='0'),
               self.line(qty='15',owners={self.a:'15'},discount='0')]
        with self.assertRaisesRegex(ValueError,'Insufficient.*stock'):
            self.post(lines=lines)
        self.assertEqual(self.qty(self.a),28)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM sales').fetchone()[0],0)

    def test_missing_confirmation_never_changes_stock(self):
        with self.assertRaisesRegex(ValueError,'consent'):
            self.post(consent_confirmed=False)
        self.assertEqual(self.qty(self.a),28)

    def test_investor_quantities_must_match_product_qty(self):
        with self.assertRaisesRegex(ValueError,'exactly equal'):
            self.post(lines=[self.line(qty='10')])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM sales').fetchone()[0],0)

    def test_duplicate_investor_in_stage_combines_same_owner(self):
        line=self.line(qty='6',owners={self.a:'6'})
        line['allocations']=[{'investor_id':self.a,'quantity':'2'},
                             {'investor_id':self.a,'quantity':'4'}]
        result=self.post(lines=[line])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM sale_allocations').fetchone()[0],1)
        self.assertEqual(self.qty(self.a),22)

    def test_existing_customer_creates_no_duplicate(self):
        cid=save_customer(self.conn,name='Ali',shop='Ali Repair Shop',phone='03123456789')
        result=self.post(customer_id=cid)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM customers').fetchone()[0],1)
        self.assertEqual(invoice_detail(self.conn,result['sale_id'])['sale']['customer_id'],cid)

    def test_quick_customer_not_saved_unless_selected(self):
        result=self.post()
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM customers').fetchone()[0],0)
        self.assertIsNone(invoice_detail(self.conn,result['sale_id'])['sale']['customer_id'])

    def test_opt_in_save_customer_on_sale(self):
        result=self.post(save_customer=True)
        row=self.conn.execute('SELECT * FROM customers').fetchone()
        self.assertEqual(row['customer_name'],'Ali')
        self.assertEqual(row['shop_name'],'Ali Repair Shop')
        self.assertEqual(invoice_detail(self.conn,result['sale_id'])['sale']['customer_id'],row['id'])

    def test_rollback_on_customer_creation_failure(self):
        with self.assertRaises(ValueError):
            self.post(save_customer=True,lines=[self.line(qty='21',owners={self.a:'21',self.b:'0'})])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM customers').fetchone()[0],0)

    def test_sale_number_increases_and_cannot_be_reused(self):
        a=self.post()
        b=self.post(lines=[self.line(qty='2',owners={self.a:'2'},discount='0')])
        self.assertEqual(a['invoice_number'],'INV-000001')
        self.assertEqual(b['invoice_number'],'INV-000002')
        self.assertEqual(next_invoice_number(self.conn),'INV-000003')

    def test_repeated_sale_deducts_remaining_fifo_batches(self):
        self.post(lines=[self.line(qty='21',owners={self.a:'21'},discount='0')])
        rows=self.conn.execute('''SELECT ib.unit_cost_paisa,fc.quantity_consumed
               FROM fifo_consumptions fc JOIN inventory_batches ib ON ib.id=fc.inventory_batch_id
               ORDER BY ib.received_at,ib.unit_cost_paisa''').fetchall()
        self.assertEqual([r[0] for r in rows],[24000,26000])
        self.assertEqual([Decimal(str(r[1])) for r in rows],[20,1])
        self.assertEqual(self.qty(self.a),7)

    def test_discounts_cannot_exceed_invoice_subtotal(self):
        with self.assertRaisesRegex(ValueError,'discount'):
            self.post(invoice_discount='10000')
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM sales').fetchone()[0],0)

    def test_malformed_date_and_tax_rejected(self):
        with self.assertRaises(ValueError):self.post(actual_sale_date='2026-02-31')
        with self.assertRaises(ValueError):self.post(tax_percentage='101')
        with self.assertRaises(ValueError):self.post(tax_percentage='18.555')

    def test_zero_net_sale_is_permitted_no_tax(self):
        result=self.post(lines=[self.line(qty='1',owners={self.a:'1'},discount='320')],invoice_discount='0',tax_percentage='0')
        self.assertEqual(result['grand_total_paisa'],0)
        self.assertEqual(self.qty(self.a),27)
        self.assertEqual(invoice_detail(self.conn,result['sale_id'])['outstanding_paisa'],0)

    def test_money_uses_integer_paisa(self):
        result=self.post()
        sale=invoice_detail(self.conn,result['sale_id'])['sale']
        self.assertIsInstance(sale['grand_total_paisa'],int)
        self.assertEqual(format_pkr(sale['grand_total_paisa']),'Rs. 4,472.20')

    def test_product_sales_leave_other_inventory_unaffected(self):
        self.post()
        self.assertEqual(self.qty(self.a,self.q),10)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM purchase_lines').fetchone()[0],4)

    def test_no_internet_required(self):
        result=self.post()
        self.assertEqual(invoice_detail(self.conn,result['sale_id'])['sale']['status'],'FINALIZED')
        self.assertGreater(self.conn.execute('SELECT COUNT(*) FROM sync_outbox WHERE entity_type=?',('sales',)).fetchone()[0],0)

    def test_a4_invoice_pdf_no_investor_names_or_purchase_costs(self):
        result=self.post(lines=[self.line(model=self.model)])
        path=render_invoice(self.conn,result['sale_id'],Path(self.temp.name)/'invoice_a4.pdf',paper='A4')
        self.assertGreater(path.stat().st_size,1300)
        self.assertTrue(path.read_bytes().startswith(b'%PDF-'))
        try:
            from pypdf import PdfReader
        except ImportError:
            return
        text='\n'.join(page.extract_text() or '' for page in PdfReader(path).pages)
        for expected in ('INV-000001','Brake Shoe','CD-70','4,472.20'):
            self.assertIn(expected,text)
        self.assertNotIn('Investor A',text)
        self.assertNotIn('Investor B',text)

    def test_80mm_thermal_pdf_is_80mm_wide(self):
        result=self.post()
        path=render_invoice(self.conn,result['sale_id'],Path(self.temp.name)/'invoice_80mm.pdf',paper='THERMAL_80MM')
        self.assertGreater(path.stat().st_size,900)
        try:
            from pypdf import PdfReader
        except ImportError:return
        self.assertAlmostEqual(float(PdfReader(path).pages[0].mediabox.width),80*72/25.4,places=1)

    def test_pdf_does_not_modify_sqlite(self):
        result=self.post()
        before=self.conn.execute('SELECT COUNT(*) FROM sync_outbox').fetchone()[0]
        render_invoice(self.conn,result['sale_id'],Path(self.temp.name)/'invoice.pdf')
        after=self.conn.execute('SELECT COUNT(*) FROM sync_outbox').fetchone()[0]
        self.assertEqual(before,after)

    def test_pdf_and_invoice_do_not_expose_buy_price_in_customer_line(self):
        result=self.post()
        detail=invoice_detail(self.conn,result['sale_id'])
        self.assertNotIn('purchase_price_per_unit_paisa',detail['items'][0])
        self.assertNotIn('fifo_cogs_paisa',detail['items'][0])


if __name__=='__main__':unittest.main()
