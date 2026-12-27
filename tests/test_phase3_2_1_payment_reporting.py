"""Phase 3.2.1: read-only dashboard drilldown regression tests."""
from __future__ import annotations

import sqlite3
import unittest
from app.payment_reporting import outstanding_breakdown,payment_breakdown
from tests import test_phase3_2_payments as fixtures


class PaymentReportingTests(unittest.TestCase):
    setUp=fixtures.CustomerPaymentTests.setUp
    tearDown=fixtures.CustomerPaymentTests.tearDown
    sale=fixtures.CustomerPaymentTests.sale
    payment=fixtures.CustomerPaymentTests.payment
    balance=fixtures.CustomerPaymentTests.balance

    def test_unpaid_customer_and_investor_outstanding_reconcile(self):
        out=outstanding_breakdown(self.conn)
        self.assertEqual(out['total_paisa'],270000)
        self.assertEqual(sum(c['due_paisa'] for c in out['customers']),270000)
        self.assertEqual(sum(i['due_paisa'] for i in out['investors']),270000)
        self.assertEqual(len(out['customers']),3)

    def test_quick_sale_not_merged_with_saved_same_name(self):
        out=outstanding_breakdown(self.conn)
        self.assertIn('S:'+self.c,{r['key'] for r in out['customers']})
        self.assertIn('Q:'+self.s3,{r['key'] for r in out['customers']})

    def test_multiple_invoice_customer_due(self):
        out=outstanding_breakdown(self.conn)
        cust=next(x for x in out['customers'] if x['key']==self.customer_key)
        self.assertEqual(cust['invoice_count'],2)
        self.assertEqual(cust['due_paisa'],200000)
        self.assertEqual(cust['paid_paisa'],0)

    def test_partial_payment_updates_both_view_splits(self):
        self.payment()
        out=outstanding_breakdown(self.conn)
        self.assertEqual(out['total_paisa'],220000)
        cust=next(x for x in out['customers'] if x['key']==self.customer_key)
        self.assertEqual((cust['paid_paisa'],cust['due_paisa']),(50000,150000))
        investor={i['investor_code']:i for i in out['investors']}
        self.assertEqual((investor['OWN-A']['paid_paisa'],investor['OWN-A']['due_paisa']),(22000,108000))
        self.assertEqual((investor['OWN-B']['paid_paisa'],investor['OWN-B']['due_paisa']),(28000,112000))

    def test_no_payments_collected_zero(self):
        pay=payment_breakdown(self.conn)
        self.assertEqual(pay['total_paisa'],0)
        self.assertEqual(pay['receipt_count'],0)
        self.assertEqual(len(pay['customers']),0)

    def test_one_receipt_two_invoices_counted_once(self):
        self.payment()
        pay=payment_breakdown(self.conn)
        self.assertEqual((pay['total_paisa'],pay['receipt_count']),(50000,1))
        self.assertEqual(len(pay['receipt_lines']),2)
        self.assertEqual(sum(v['amount_paisa'] for v in pay['receipt_lines']),50000)

    def test_collected_by_customer_not_double_counted(self):
        self.payment()
        pay=payment_breakdown(self.conn)
        self.assertEqual(len(pay['customers']),1)
        self.assertEqual(pay['customers'][0]['collected_paisa'],50000)
        self.assertEqual(pay['customers'][0]['receipt_count'],1)

    def test_collected_investor_shares_reconcile(self):
        self.payment()
        pay=payment_breakdown(self.conn)
        owners={x['investor_code']:x for x in pay['investors']}
        self.assertEqual(owners['OWN-A']['collected_paisa'],22000)
        self.assertEqual(owners['OWN-B']['collected_paisa'],28000)
        self.assertEqual(sum(x['amount_paisa'] for x in pay['investor_shares']),50000)

    def test_multiple_receipts_and_quick_sales(self):
        self.payment()
        self.payment(customer_key='Q:'+self.s3, amount='100',allocations=[{'sale_id':self.s3,'amount':'100'}])
        pay=payment_breakdown(self.conn)
        self.assertEqual(pay['total_paisa'],60000)
        self.assertEqual(pay['receipt_count'],2)
        self.assertEqual(len(pay['customers']),2)
        self.assertIn('Q:'+self.s3,{c['key'] for c in pay['customers']})

    def test_fully_paid_invoice_not_outstanding_and_receipt_remains(self):
        self.payment(amount='1000',allocations=[{'sale_id':self.s1,'amount':'1000'}])
        out=outstanding_breakdown(self.conn)
        self.assertEqual(out['total_paisa'],170000)
        self.assertEqual(payment_breakdown(self.conn)['total_paisa'],100000)

    def test_discrepant_investor_payment_allocation_rejected(self):
        self.payment()
        # SQLite ledger triggers may prohibit changes; instead fake a missing
        # investor share on a read-only proxy in a separate in-memory copy.
        with sqlite3.connect(':memory:') as test_conn:
            test_conn.row_factory=sqlite3.Row
            self.conn.backup(test_conn)
            # Simulate a corrupted ledger outside the application; reporting
            # must never present an inconsistent number silently.
            row=test_conn.execute('SELECT id FROM payment_investor_allocations LIMIT 1').fetchone()
            triggers=test_conn.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='payment_investor_allocations'").fetchall()
            for (name,) in triggers:
                test_conn.execute('DROP TRIGGER IF EXISTS "'+name.replace('"','""')+'"')
            test_conn.execute('DELETE FROM payment_investor_allocations WHERE id=?',(row[0],))
            with self.assertRaisesRegex(ValueError,'Investor payment|invoice payment'):
                payment_breakdown(test_conn)

if __name__=='__main__':unittest.main()
