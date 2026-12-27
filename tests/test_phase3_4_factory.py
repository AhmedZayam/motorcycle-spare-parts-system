"""Phase 3.4 — factory payment and purchase-return integration tests."""
from contextlib import closing
from decimal import Decimal
from pathlib import Path
import sqlite3
import tempfile
import unittest

from app.db import connect
from app.store import save_investor,save_product
from app.stock_entry import receive_stock,add_supplier
from app.purchase_factory import (factory_summary,purchase_receipts,returnable_purchase_batches,
    purchase_return_history,factory_payment_history,post_purchase_return,post_factory_payment)
from app.sales_reporting import sales_snapshot
from app.sales import post_sale

SCHEMA=Path(__file__).resolve().parents[1]/'database'/'schema.sql'


class FactoryModuleTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'shop.db'
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA.read_text(encoding='utf-8'))
        self.db=connect(self.path)
        self.a=save_investor(self.db,code='A-001',name='Investor A')
        self.b=save_investor(self.db,code='B-001',name='Investor B')
        self.p=save_product(self.db,sku='BRAKE',name='Brake Shoe',unit='pair',selling_price='350')
        self.supplier=add_supplier(self.db,name='Factory Alpha')
        self.receipt=receive_stock(self.db,invoice_number='FAC-0001',invoice_date='2026-11-20',supplier_id=self.supplier,lines=[
            {'product_id':self.p,'investor_id':self.a,'quantity':'10','unit_cost':'150'},
            {'product_id':self.p,'investor_id':self.b,'quantity':'6','unit_cost':'200'}])

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def batches(self):
        return list(returnable_purchase_batches(self.db,self.receipt['id']))

    def post(self,qty='2',batch=None,**kwargs):
        b=batch or self.batches()[0]
        args=dict(purchase_entry_id=self.receipt['id'],return_date='2026-11-22',reason='Original factory return',
            lines=[{'batch_id':b['batch_id'],'quantity':qty}])
        args.update(kwargs)
        return post_purchase_return(self.db,**args)

    def stock(self,owner):
        return Decimal(str(self.db.execute('SELECT available_qty FROM inventory_balances WHERE product_id=? AND investor_id=?',
            (self.p,owner)).fetchone()[0]))

    def test_factory_summary_before_any_return_or_payment(self):
        s=factory_summary(self.db)
        self.assertEqual(s['gross_purchase_value_paisa'],270000)
        self.assertEqual(s['net_purchase_value_paisa'],270000)
        self.assertEqual(s['remaining_to_pay_paisa'],270000)

    def test_return_reduces_original_investor_batch_and_factory_due(self):
        result=self.post('3')
        self.assertEqual(result['total_paisa'],45000)
        self.assertEqual(self.stock(self.a),Decimal('7'))
        self.assertEqual(self.stock(self.b),Decimal('6'))
        self.assertEqual(factory_summary(self.db)['remaining_to_pay_paisa'],225000)
        self.assertEqual(purchase_return_history(self.db)[0]['returned_qty'],3)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM customer_payments').fetchone()[0],0)

    def test_multiple_owner_batches_one_return(self):
        bs=self.batches()
        r=self.post(lines=[{'batch_id':bs[0]['batch_id'],'quantity':'2'},
                           {'batch_id':bs[1]['batch_id'],'quantity':'1'}])
        self.assertEqual(r['total_paisa'],50000)
        self.assertEqual((self.stock(self.a),self.stock(self.b)),(Decimal('8'),Decimal('5')))

    def test_stock_and_view_survive_reopening(self):
        self.post('1')
        self.db.close();self.db=connect(self.path)
        self.assertEqual(self.stock(self.a),Decimal('9'))
        self.assertEqual(factory_summary(self.db)['purchase_returns_paisa'],15000)

    def test_overreturn_rollback_no_partial_lines(self):
        bs=self.batches()
        with self.assertRaises(ValueError):
            self.post(lines=[{'batch_id':bs[0]['batch_id'],'quantity':'2'},
                             {'batch_id':bs[1]['batch_id'],'quantity':'99'}])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM purchase_returns').fetchone()[0],0)
        self.assertEqual(self.stock(self.a),Decimal('10'))
        self.assertEqual(factory_summary(self.db)['purchase_returns_paisa'],0)

    def test_original_invoice_is_required_and_wrong_source_rejected(self):
        with self.assertRaisesRegex(ValueError,'not found'):
            self.post(purchase_entry_id='unknown')
        r=receive_stock(self.db,invoice_number='FAC-0002',invoice_date='2026-11-21',lines=[
             {'product_id':self.p,'investor_id':self.a,'quantity':'2','unit_cost':'120'}])
        wrong=returnable_purchase_batches(self.db,r['id'])[0]
        with self.assertRaisesRegex(ValueError,'does not belong'):
            self.post(batch=wrong)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM purchase_returns').fetchone()[0],0)

    def test_sales_consumed_stock_cannot_be_returned_to_factory(self):
        post_sale(self.db,sale_type='PRE_ORDER',actual_sale_date='2026-11-21',customer_name='Shop',
            lines=[{'product_id':self.p,'quantity':'8','unit_price':'350','item_discount':'0',
            'allocations':[{'investor_id':self.a,'quantity':'8'}]}],invoice_discount='0',tax_percentage='0',consent_confirmed=True)
        with self.assertRaisesRegex(ValueError,'exceeds the available'):
            self.post('4')
        self.assertEqual(self.stock(self.a),Decimal('2'))

    def test_factory_payment_collective_and_history(self):
        r=post_factory_payment(self.db,payment_date='2026-11-22',amount='500.25',payment_method='BANK_TRANSFER',supplier_id=self.supplier,remarks='Bank')
        self.assertEqual(r['amount_paisa'],50025)
        self.assertEqual(factory_summary(self.db)['remaining_to_pay_paisa'],219975)
        self.assertEqual(len(factory_payment_history(self.db)),1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM payment_investor_allocations').fetchone()[0],0)

    def test_factory_summary_after_return_and_payment(self):
        self.post('2')
        post_factory_payment(self.db,payment_date='2026-11-22',amount='700')
        s=factory_summary(self.db)
        self.assertEqual(s['purchase_returns_paisa'],30000)
        self.assertEqual(s['total_factory_payments_paisa'],70000)
        self.assertEqual(s['remaining_to_pay_paisa'],170000)

    def test_excess_payment_is_visible_as_factory_credit(self):
        post_factory_payment(self.db,payment_date='2026-11-22',amount='3000')
        s=factory_summary(self.db)
        self.assertEqual(s['remaining_to_pay_paisa'],0)
        self.assertEqual(s['factory_credit_paisa'],30000)

    def test_bad_amount_date_and_payment_method_rejected(self):
        for kw in ({'payment_date':'2026-02-30'}, {'amount':'0'}, {'amount':'1.005'},
                   {'amount':'NaN'}, {'payment_method':'CRYPTO'}, {'supplier_id':'unknown'}):
            args=dict(payment_date='2026-11-22',amount='100',payment_method='CASH')
            args.update(kw)
            with self.subTest(args=args),self.assertRaises(ValueError):
                post_factory_payment(self.db,**args)
        self.assertEqual(len(factory_payment_history(self.db)),0)

    def test_duplicate_submission_id_cannot_duplicate_return_or_payment(self):
        kwargs={'idempotency_key':'return-id-0000001'}
        self.post('1',**kwargs)
        with self.assertRaises(ValueError):self.post('1',**kwargs)
        self.assertEqual(self.stock(self.a),Decimal('9'))
        pay=dict(payment_date='2026-11-22',amount='10',idempotency_key='pay-id-0000001')
        post_factory_payment(self.db,**pay)
        with self.assertRaises(ValueError):post_factory_payment(self.db,**pay)
        self.assertEqual(factory_summary(self.db)['total_factory_payments_paisa'],1000)

    def test_factory_return_does_not_change_sales_profit(self):
        before=sales_snapshot(self.db)['combined_gross_profit_paisa']
        self.post('1')
        self.assertEqual(sales_snapshot(self.db)['combined_gross_profit_paisa'],before)

    def test_outbox_records_stock_return_and_factory_payment(self):
        self.post('1')
        post_factory_payment(self.db,payment_date='2026-11-22',amount='10')
        events={r[0] for r in self.db.execute('SELECT entity_type FROM sync_outbox')}
        self.assertTrue({'purchase_returns','purchase_return_lines','inventory_balances','inventory_batches','supplier_payments'} <= events)


if __name__=='__main__':unittest.main()
