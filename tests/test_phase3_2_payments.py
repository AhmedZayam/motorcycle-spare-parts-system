"""Phase 3.2 regression tests — every test uses its own disposable SQLite DB."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from app.db import connect
from app.stock_entry import receive_stock
from app.store import save_customer,save_investor,save_product
from app.sales import post_sale,invoice_detail
from app.payments import (customer_groups,customer_invoices,customer_payment_history,
                          investor_receivables,investor_split,preview_receipt,post_payment)

ROOT=Path(__file__).resolve().parents[1]


class CustomerPaymentTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'test.db'
        with closing(sqlite3.connect(self.path)) as c:
            c.executescript((ROOT/'database'/'schema.sql').read_text(encoding='utf-8'))
        self.conn=connect(self.path)
        self.a=save_investor(self.conn,code='OWN-A',name='Investor A')
        self.b=save_investor(self.conn,code='OWN-B',name='Investor B')
        self.product=save_product(self.conn,sku='SHA-1',name='Brake Shoe',unit='pair',selling_price='100')
        self.c=save_customer(self.conn,name='Ali',shop='Ali Repair Shop',phone='0300000000')
        self.other_customer=save_customer(self.conn,name='Sara',shop='Sara Autos',phone='0311000000')
        receive_stock(self.conn,invoice_number='FACT-1',invoice_date='2026-11-21',lines=[
            {'product_id':self.product,'investor_id':self.a,'quantity':'50','unit_cost':'60'},
            {'product_id':self.product,'investor_id':self.b,'quantity':'50','unit_cost':'70'}])
        self.s1=self.sale({self.a:'6',self.b:'4'},customer_id=self.c)['sale_id']
        self.s2=self.sale({self.a:'2',self.b:'8'},customer_id=self.c)['sale_id']
        self.s3=self.sale({self.a:'5'},customer_id=None)['sale_id']
        self.s4=self.sale({self.b:'2'},customer_id=self.other_customer)['sale_id']
        self.customer_key='S:'+self.c

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def sale(self,owners,customer_id=None):
        return post_sale(self.conn,sale_type='PRE_ORDER',actual_sale_date='2026-11-20',
            lines=[{'product_id':self.product,'quantity':str(sum(int(x) for x in owners.values())),
                    'unit_price':'100','item_discount':'0',
                    'allocations':[{'investor_id':investor,'quantity':qty} for investor,qty in owners.items()]}],
            customer_id=customer_id, customer_name='Ali' if customer_id!=self.other_customer else 'Sara',
            customer_shop='Ali Repair Shop' if customer_id!=self.other_customer else 'Sara Autos',
            invoice_discount='0',tax_percentage='0',consent_confirmed=True)

    def payment(self,allocations=None,amount='500',**kwargs):
        options=dict(customer_key=self.customer_key,payment_date='2026-11-21',amount=amount,
                     payment_method='CASH',invoice_allocations=allocations or [
                         {'sale_id':self.s1,'amount':'300'}, {'sale_id':self.s2,'amount':'200'}],
                     reference_number='RCPT-001')
        options.update(kwargs)
        return post_payment(self.conn,**options)

    def balance(self,sale_id,owner):
        row=self.conn.execute('SELECT net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa '
           'FROM invoice_investor_balances WHERE sale_id=? AND investor_id=?',(sale_id,owner)).fetchone()
        return tuple(row)

    def test_two_invoices_and_investors_proportional_partial_payment(self):
        receipt=self.payment()
        self.assertEqual(receipt['amount_paisa'],50000)
        self.assertEqual(receipt['invoice_count'],2)
        self.assertEqual(self.balance(self.s1,self.a),(60000,18000,42000))
        self.assertEqual(self.balance(self.s1,self.b),(40000,12000,28000))
        self.assertEqual(self.balance(self.s2,self.a),(20000,4000,16000))
        self.assertEqual(self.balance(self.s2,self.b),(80000,16000,64000))
        self.assertEqual(invoice_detail(self.conn,self.s1)['outstanding_paisa'],70000)
        self.assertEqual(invoice_detail(self.conn,self.s2)['outstanding_paisa'],80000)

    def test_customer_receipt_fully_allocated_and_immutable(self):
        result=self.payment()
        self.assertEqual(self.conn.execute('SELECT allocation_status FROM customer_payments WHERE id=?',
                                           (result['payment_id'],)).fetchone()[0],'ALLOCATED')
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute('UPDATE customer_payments SET amount_paisa=1 WHERE id=?',(result['payment_id'],))
        self.conn.rollback()
        self.assertEqual(self.conn.execute('SELECT amount_paisa FROM customer_payments WHERE id=?',
                                           (result['payment_id'],)).fetchone()[0],50000)

    def test_customer_groups_saved_and_quick_invoice_separate(self):
        groups=customer_groups(self.conn)
        saved=next(x for x in groups if x['key']==self.customer_key)
        self.assertEqual(saved['invoice_count'],2)
        self.assertEqual(saved['outstanding_paisa'],200000)
        quick=next(x for x in groups if x['key']=='Q:'+self.s3)
        self.assertEqual(quick['invoice_count'],1)
        self.assertFalse(quick['saved'])

    def test_unsaved_quick_invoice_payment_is_allowed_as_single_invoice(self):
        result=self.payment(customer_key='Q:'+self.s3,amount='100',
                            allocations=[{'sale_id':self.s3,'amount':'100'}])
        self.assertEqual(result['amount_paisa'],10000)
        self.assertEqual(self.balance(self.s3,self.a),(50000,10000,40000))

    def test_cross_customer_invoice_rejected_without_changes(self):
        with self.assertRaisesRegex(ValueError,'same customer|selected customer'):
            self.payment(allocations=[{'sale_id':self.s1,'amount':'300'},
                                      {'sale_id':self.s4,'amount':'200'}])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM customer_payments').fetchone()[0],0)
        self.assertEqual(self.balance(self.s1,self.a),(60000,0,60000))

    def test_quick_invoice_cannot_be_combined_with_saved_customer(self):
        with self.assertRaisesRegex(ValueError,'selected customer'):
            self.payment(allocations=[{'sale_id':self.s1,'amount':'300'},
                                      {'sale_id':self.s3,'amount':'200'}])

    def test_no_customer_advance_or_unallocated_remainder(self):
        with self.assertRaisesRegex(ValueError,'advances are not supported'):
            self.payment(amount='501')
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM customer_payments').fetchone()[0],0)

    def test_invoice_overpayment_rejected_and_database_is_unchanged(self):
        with self.assertRaisesRegex(ValueError,'exceeds its outstanding'):
            self.payment(amount='1200',allocations=[{'sale_id':self.s1,'amount':'1200'}])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM payment_invoice_allocations').fetchone()[0],0)

    def test_duplicate_invoice_allocation_is_rejected(self):
        with self.assertRaisesRegex(ValueError,'same invoice'):
            self.payment(allocations=[{'sale_id':self.s1,'amount':'300'},
                                      {'sale_id':self.s1,'amount':'200'}])

    def test_invalid_date_and_method_and_other_name(self):
        for kwargs in ({'payment_date':'2026-02-30'}, {'payment_method':'BITCOIN'},
                       {'payment_method':'OTHER'}, {'amount':'0'}, {'amount':'-5'},
                       {'amount':'1.005'}, {'amount':'NaN'}):
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):
                self.payment(**kwargs)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM customer_payments').fetchone()[0],0)

    def test_second_payment_uses_remaining_investor_balances(self):
        self.payment()
        second=self.payment(amount='200',allocations=[{'sale_id':self.s1,'amount':'200'}],reference_number='RCPT-002')
        self.assertEqual(second['amount_paisa'],20000)
        self.assertEqual(self.balance(self.s1,self.a),(60000,30000,30000))
        self.assertEqual(self.balance(self.s1,self.b),(40000,20000,20000))

    def test_overpayment_after_previous_payment_rejected(self):
        self.payment()
        with self.assertRaisesRegex(ValueError,'exceeds its outstanding'):
            self.payment(amount='800',allocations=[{'sale_id':self.s1,'amount':'800'}])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM customer_payments').fetchone()[0],1)

    def test_receipt_history_and_investor_ledger(self):
        self.payment()
        history=customer_payment_history(self.conn,self.customer_key)
        self.assertEqual(len(history),2)
        self.assertEqual({r['invoice_number'] for r in history},{'INV-000001','INV-000002'})
        self.assertEqual(sum(r['amount_allocated_paisa'] for r in history),50000)
        owners=investor_receivables(self.conn,self.customer_key)
        self.assertEqual(sum(r['amount_paid_paisa'] for r in owners),50000)
        self.assertEqual(sum(r['outstanding_paisa'] for r in owners),150000)

    def test_reopen_database_preserves_receipt_and_balances(self):
        self.payment()
        self.conn.close()
        self.conn=connect(self.path)
        self.assertEqual(len(customer_payment_history(self.conn,self.customer_key)),2)
        self.assertEqual(invoice_detail(self.conn,self.s1)['paid_paisa'],30000)

    def test_exact_paisa_largest_remainder_split(self):
        # Exact 1-paisa receipt spread across investor balances without overpayment.
        self.assertEqual(sum(x[1] for x in investor_split(self.conn,self.s1,1)),1)
        self.assertTrue(all(isinstance(x[1],int) for x in investor_split(self.conn,self.s1,1)))

    def test_fully_paid_invoice_remains_visible_in_history(self):
        self.payment(amount='1000',allocations=[{'sale_id':self.s1,'amount':'1000'}])
        self.assertEqual(invoice_detail(self.conn,self.s1)['outstanding_paisa'],0)
        self.assertEqual(len(customer_invoices(self.conn,self.customer_key,include_paid=True)),2)
        self.assertEqual(len(customer_invoices(self.conn,self.customer_key,include_paid=False)),1)
        self.assertEqual(len(customer_payment_history(self.conn,self.customer_key)),1)

    def test_failed_payment_does_not_create_sync_outbox_entry(self):
        count=self.conn.execute('SELECT COUNT(*) FROM sync_outbox').fetchone()[0]
        with self.assertRaises(ValueError):self.payment(amount='501')
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM sync_outbox').fetchone()[0],count)

    def test_successful_payment_creates_one_sync_event_and_activity_log(self):
        receipt=self.payment()
        event=self.conn.execute('SELECT entity_type,entity_id FROM sync_outbox '
                                'WHERE entity_type="customer_payments"').fetchall()
        self.assertEqual(len(event),1)
        self.assertEqual(tuple(event[0]),('customer_payments',receipt['payment_id']))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM activity_logs WHERE event_type='CUSTOMER_PAYMENT_RECORDED'").fetchone()[0],1)

    def test_invoice_after_partial_payment_cannot_be_cancelled(self):
        self.payment()
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("UPDATE sales SET status='CANCELLED' WHERE id=?",(self.s1,))
        self.conn.rollback()
        self.assertEqual(self.conn.execute('SELECT status FROM sales WHERE id=?',(self.s1,)).fetchone()[0],'FINALIZED')


if __name__=='__main__':unittest.main()
