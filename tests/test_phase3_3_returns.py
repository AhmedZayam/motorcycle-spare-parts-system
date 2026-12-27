"""SRS §§14-15 integration tests -- isolated SQLite v1.1 only."""
import unittest
from decimal import Decimal
from app.returns import (find_sales,returnable_sources,post_sales_return,return_history,
                         issue_credit_note,credit_note_history,cancel_unpaid_invoice)
from app.sales_reporting import sales_snapshot
from app.payments import post_payment
import tests.test_phase3_sales as sale_tests


class ReturnsCorrectionsTests(unittest.TestCase):
    setUp=sale_tests.SalesTests.setUp
    tearDown=sale_tests.SalesTests.tearDown
    line=sale_tests.SalesTests.line
    post=sale_tests.SalesTests.post
    qty=sale_tests.SalesTests.qty

    def source(self,sale_id,owner):
        for row in returnable_sources(self.conn,sale_id):
            if row['investor_id']==owner:
                return dict(row)
        raise AssertionError('Expected a source')

    def phys(self,sale_id,owner,qty='2',condition='GOOD_RESELLABLE',source=None,**other):
        r=source or self.source(sale_id,owner)
        args=dict(sale_id=sale_id,return_date='2026-11-21',
             lines=[dict(sale_item_id=r['sale_item_id'],investor_id=owner,
                         source_batch_id=r['source_batch_id'],quantity=qty,condition=condition)],
             reason='Customer returned part')
        args.update(other)
        return post_sales_return(self.conn,**args)

    def credit(self,sale_id,owner,amount='10',**other):
        r=self.source(sale_id,owner)
        args=dict(sale_id=sale_id,issue_date='2026-11-21',sale_item_id=r['sale_item_id'],
                  investor_id=owner,amount=amount,reason='Approved credit correction')
        args.update(other)
        return issue_credit_note(self.conn,**args)

    def test_search_invoice_or_customer(self):
        s=self.post()['sale_id']
        self.assertEqual(find_sales(self.conn,'INV-000001')[0]['id'],s)
        self.assertEqual(find_sales(self.conn,'Ali Repair')[0]['id'],s)

    def test_good_return_restores_original_fifo_and_inventory(self):
        s=self.post()['sale_id'];r=self.source(s,self.a)
        before=self.conn.execute('SELECT remaining_quantity FROM inventory_batches WHERE id=?',(r['source_batch_id'],)).fetchone()[0]
        self.phys(s,self.a,'3')
        after=self.conn.execute('SELECT remaining_quantity FROM inventory_batches WHERE id=?',(r['source_batch_id'],)).fetchone()[0]
        self.assertEqual(Decimal(str(after))-Decimal(str(before)),Decimal('3'))
        self.assertEqual(self.qty(self.a),Decimal('26'))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM credit_notes').fetchone()[0],0)
        self.assertEqual(self.conn.execute('SELECT SUM(outstanding_amount_paisa) FROM invoice_investor_balances').fetchone()[0],447220)

    def test_resalable_return_reverses_traceable_fifo_cost_in_profit(self):
        s=self.post()['sale_id'];source=self.source(s,self.a)
        before=sales_snapshot(self.conn)['combined_gross_profit_paisa']
        self.phys(s,self.a,'2')
        after=sales_snapshot(self.conn)['combined_gross_profit_paisa']
        self.assertEqual(after-before,2*int(source['unit_cost_paisa']))

    def test_defective_return_does_not_reverse_fifo_cogs(self):
        s=self.post()['sale_id']
        before=sales_snapshot(self.conn)['combined_gross_profit_paisa']
        self.phys(s,self.a,'2',condition='DEFECTIVE')
        after=sales_snapshot(self.conn)['combined_gross_profit_paisa']
        self.assertEqual(after,before)

    def test_defective_return_no_available_stock(self):
        s=self.post()['sale_id'];self.phys(s,self.b,'2',condition='DEFECTIVE')
        self.assertEqual(self.qty(self.b),Decimal('13'))
        self.assertEqual(self.conn.execute('SELECT defective_qty FROM inventory_balances WHERE product_id=? AND investor_id=?',(self.p,self.b)).fetchone()[0],2)

    def test_partial_then_overreturn_rejected(self):
        s=self.post()['sale_id'];self.phys(s,self.a,'4')
        with self.assertRaisesRegex(ValueError,'Over-return'):
            self.phys(s,self.a,'2')
        self.assertEqual(self.qty(self.a),Decimal('27'))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM sales_returns').fetchone()[0],1)

    def test_replayed_return_request_id_cannot_restore_stock_twice(self):
        s=self.post()['sale_id'];src=self.source(s,self.a)
        args=dict(sale_id=s,return_date='2026-11-21',reason='Original physical return',
                  idempotency_key='physical-return-unique-001',
                  lines=[{'sale_item_id':src['sale_item_id'],'investor_id':self.a,
                          'source_batch_id':src['source_batch_id'],'quantity':'1',
                          'condition':'GOOD_RESELLABLE'}])
        post_sales_return(self.conn,**args)
        before=self.qty(self.a)
        with self.assertRaisesRegex(ValueError,'UNIQUE constraint failed'):
            post_sales_return(self.conn,**args)
        self.assertEqual(self.qty(self.a),before)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM sales_returns').fetchone()[0],1)

    def test_invalid_source_wrong_investor_rejected(self):
        s=self.post()['sale_id'];source=self.source(s,self.a)
        with self.assertRaises(ValueError):
            self.phys(s,self.b,'1',source=source)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM sales_returns').fetchone()[0],0)

    def test_second_invalid_line_rolls_back_entire_return(self):
        s=self.post()['sale_id'];ra=self.source(s,self.a);rb=self.source(s,self.b)
        with self.assertRaisesRegex(ValueError,'Over-return'):
            post_sales_return(self.conn,sale_id=s,return_date='2026-11-21',reason='Return',lines=[
                {'sale_item_id':ra['sale_item_id'],'investor_id':self.a,'source_batch_id':ra['source_batch_id'],'quantity':'2','condition':'GOOD_RESELLABLE'},
                {'sale_item_id':rb['sale_item_id'],'investor_id':self.b,'source_batch_id':rb['source_batch_id'],'quantity':'100','condition':'DEFECTIVE'}])
        self.assertEqual(self.qty(self.a),Decimal('23'))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM sales_returns').fetchone()[0],0)

    def test_manual_unidentified_good_return_uses_new_batch(self):
        r=post_sales_return(self.conn,sale_id=None,return_date='2026-11-21',
              reason='Invoice not identified',customer_name='Repair shop',manual_confirmed=True,
              lines=[{'product_id':self.p,'investor_id':self.a,'quantity':'2',
                      'condition':'GOOD_RESELLABLE','manual_unit_cost':'240'}])
        line=self.conn.execute('SELECT * FROM sales_return_lines WHERE sales_return_id=?',(r['id'],)).fetchone()
        self.assertIsNone(line['sale_item_id'])
        self.assertEqual(line['cost_trace_status'],'MANUAL_COST')
        b=self.conn.execute('SELECT batch_type,unit_cost_paisa,remaining_quantity FROM inventory_batches WHERE id=?',(line['restored_batch_id'],)).fetchone()
        self.assertEqual((b[0],b[1],Decimal(str(b[2]))),('RETURN',24000,Decimal('2')))

    def test_manual_requires_verification(self):
        with self.assertRaisesRegex(ValueError,'verification'):
            post_sales_return(self.conn,sale_id=None,return_date='2026-11-21',reason='Unidentified',
              customer_name='Someone',lines=[{'product_id':self.p,'investor_id':self.a,
              'quantity':'1','condition':'DEFECTIVE','manual_unit_cost':'50'}])

    def test_manual_defective_only_defective_balance(self):
        post_sales_return(self.conn,sale_id=None,return_date='2026-11-21',
            reason='Manual',customer_name='Unknown shop',manual_confirmed=True,
            lines=[{'product_id':self.p,'investor_id':self.a,'quantity':'3',
                    'condition':'DEFECTIVE','manual_unit_cost':'250'}])
        self.assertEqual(self.qty(self.a),Decimal('28'))
        self.assertEqual(self.conn.execute('SELECT defective_qty FROM inventory_balances WHERE product_id=? AND investor_id=?',(self.p,self.a)).fetchone()[0],3)

    def test_credit_issued_separately_updates_profit_not_stock_or_ledger(self):
        s=self.post()['sale_id'];self.phys(s,self.a,'2')
        before=sales_snapshot(self.conn);qty_before=self.qty(self.a)
        cn=self.credit(s,self.a,'20')
        after=sales_snapshot(self.conn)
        self.assertEqual(after['adjusted_net_sales_paisa'],before['adjusted_net_sales_paisa']-2000)
        self.assertEqual(after['combined_gross_profit_paisa'],before['combined_gross_profit_paisa']-2000)
        self.assertEqual(self.qty(self.a),qty_before)
        self.assertEqual(self.conn.execute('SELECT SUM(outstanding_amount_paisa) FROM invoice_investor_balances').fetchone()[0],447220)
        self.assertTrue(cn['credit_note_number'].startswith('CN-'))

    def test_credit_link_matches_original_return_line(self):
        s=self.post()['sale_id'];r=self.phys(s,self.a,'1')
        line=self.conn.execute('SELECT id FROM sales_return_lines WHERE sales_return_id=?',(r['id'],)).fetchone()[0]
        result=self.credit(s,self.a,'10',sales_return_line_id=line)
        self.assertEqual(self.conn.execute('SELECT sales_return_id FROM credit_notes WHERE id=?',(result['id'],)).fetchone()[0],r['id'])

    def test_credit_rejects_duplicate_return_line(self):
        s=self.post()['sale_id'];r=self.phys(s,self.a,'1')
        ln=self.conn.execute('SELECT id FROM sales_return_lines WHERE sales_return_id=?',(r['id'],)).fetchone()[0]
        self.credit(s,self.a,'10',sales_return_line_id=ln)
        with self.assertRaisesRegex(ValueError,'already been linked'):
            self.credit(s,self.a,'5',sales_return_line_id=ln)

    def test_credit_over_net_revenue_rejected(self):
        s=self.post()['sale_id']
        with self.assertRaisesRegex(ValueError,'remaining net revenue'):
            self.credit(s,self.a,'100000')
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM credit_notes').fetchone()[0],0)

    def test_unpaid_cancel_restores_stock_and_reverses_receivable(self):
        s=self.post()['sale_id'];self.assertEqual(self.qty(self.a),23)
        result=cancel_unpaid_invoice(self.conn,sale_id=s,cancellation_date='2026-11-21',reason='Customer cancelled')
        self.assertEqual(result['status'],'CANCELLED')
        self.assertEqual(self.qty(self.a),28)
        self.assertEqual(self.qty(self.b),20)
        self.assertEqual(self.conn.execute('SELECT SUM(outstanding_amount_paisa) FROM invoice_investor_balances').fetchone()[0],0)
        self.assertEqual(self.conn.execute('SELECT status FROM sales WHERE id=?',(s,)).fetchone()[0],'CANCELLED')

    def test_return_rejected_after_invoice_cancelled(self):
        s=self.post()['sale_id'];source=self.source(s,self.a)
        self.cancel(s)
        with self.assertRaisesRegex(ValueError,'finalized invoice'):
            self.phys(s,self.a,'1',source=source)

    def test_customer_phone_invoice_lookup(self):
        s=self.post(customer_phone='03005552222')['sale_id']
        self.assertEqual(find_sales(self.conn,'03005552222')[0]['id'],s)

    def test_duplicate_cancellation_prevented_no_double_stock(self):
        s=self.post()['sale_id'];self.cancel(s)
        with self.assertRaisesRegex(ValueError,'Only a finalized'):
            self.cancel(s)
        self.assertEqual(self.qty(self.a),28)

    def cancel(self,s):
        return cancel_unpaid_invoice(self.conn,sale_id=s,cancellation_date='2026-11-21',reason='Customer cancelled')

    def test_cancellation_blocked_after_return(self):
        s=self.post()['sale_id'];self.phys(s,self.a,'1')
        with self.assertRaisesRegex(ValueError,'physical returns'):
            self.cancel(s)

    def test_cancellation_blocked_after_credit(self):
        s=self.post()['sale_id'];self.credit(s,self.a,'10')
        with self.assertRaisesRegex(ValueError,'credit notes'):
            self.cancel(s)

    def test_cancellation_blocked_after_payment(self):
        s=self.post(customer_id=None)['sale_id']
        post_payment(self.conn,customer_key='Q:'+s,payment_date='2026-11-21',amount='10',
                     payment_method='CASH',invoice_allocations=[{'sale_id':s,'amount':'10'}])
        with self.assertRaisesRegex(ValueError,'payments'):
            self.cancel(s)
        self.assertEqual(self.qty(self.a),23)

    def test_original_immutable_and_history_available(self):
        s=self.post()['sale_id'];self.phys(s,self.a,'1')
        self.assertEqual(len(return_history(self.conn)),1)
        with self.assertRaises(Exception):
            self.conn.execute('DELETE FROM sales_return_lines')
        self.conn.rollback()
        self.credit(s,self.a,'1')
        self.assertEqual(len(credit_note_history(self.conn)),1)

    def test_outbox_and_activity_log_permanent_transaction(self):
        s=self.post()['sale_id'];r=self.phys(s,self.a,'1')
        self.assertTrue(self.conn.execute('SELECT 1 FROM sync_outbox WHERE entity_type=? AND entity_id=?',('sales_returns',r['id'])).fetchone())
        self.assertTrue(self.conn.execute('SELECT 1 FROM activity_logs WHERE transaction_id=?',(r['id'],)).fetchone())
