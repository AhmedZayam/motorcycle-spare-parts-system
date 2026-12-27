"""Regression tests for unmatched return cost vs recognized FIFO gross profit.

The shop's v1.1 database and posted records remain unchanged. The reporting
query corrects an inherited view that counted *unmatched* inventory returns as
COGS reversals. All tests use disposable SQLite databases.
"""
import unittest
from decimal import Decimal
from app.returns import post_sales_return, returnable_sources, issue_credit_note
from app.sales_reporting import sales_snapshot
import tests.test_phase3_sales as fixture


class ReturnProfitRegressionTests(unittest.TestCase):
    setUp=fixture.SalesTests.setUp
    tearDown=fixture.SalesTests.tearDown
    post=fixture.SalesTests.post
    line=fixture.SalesTests.line
    qty=fixture.SalesTests.qty

    def _manual(self,owner,condition='GOOD_RESELLABLE',qty='2',unit_cost='240'):
        return post_sales_return(self.conn,sale_id=None,return_date='2026-11-21',
            reason='Sale not found; physically verified',customer_name='Manual Return Shop',
            manual_confirmed=True,lines=[{
                'product_id':self.p,'investor_id':owner,'quantity':qty,
                'condition':condition,'manual_unit_cost':unit_cost}])

    def _linked(self,sale_id,owner,qty='2',condition='GOOD_RESELLABLE'):
        src=next(r for r in returnable_sources(self.conn,sale_id) if r['investor_id']==owner)
        post_sales_return(self.conn,sale_id=sale_id,return_date='2026-11-21',
            reason='Verified original invoice',lines=[{
                'sale_item_id':src['sale_item_id'],'investor_id':owner,
                'source_batch_id':src['source_batch_id'],
                'quantity':qty,'condition':condition}])
        return src

    def _investor(self,data,owner):
        return next(r for r in data['investors'] if r['id']==owner)

    def test_good_unidentified_return_without_sales_has_zero_profit(self):
        before=sales_snapshot(self.conn)
        self.assertEqual(before['combined_gross_profit_paisa'],0)
        self._manual(self.a,qty='3',unit_cost='250')
        after=sales_snapshot(self.conn)
        self.assertEqual(after['combined_gross_profit_paisa'],0)
        self.assertEqual(after['net_business_profit_paisa'],0)
        self.assertEqual(after['adjusted_net_sales_paisa'],0)
        self.assertEqual(after['collective_available_qty']-before['collective_available_qty'],Decimal('3'))
        self.assertEqual(self._investor(after,self.a)['fifo_cogs_paisa'],0)

    def test_good_unidentified_return_after_sale_does_not_change_profit(self):
        self.post()
        before=sales_snapshot(self.conn)
        self._manual(self.a,qty='2',unit_cost='180')
        after=sales_snapshot(self.conn)
        self.assertEqual(after['combined_gross_profit_paisa'],before['combined_gross_profit_paisa'])
        self.assertEqual(after['net_business_profit_paisa'],before['net_business_profit_paisa'])
        self.assertEqual(after['adjusted_net_sales_paisa'],before['adjusted_net_sales_paisa'])
        self.assertEqual(after['collective_available_qty']-before['collective_available_qty'],Decimal('2'))

    def test_unidentified_return_cost_not_reversed_from_fifo_cogs(self):
        self.post()
        before=sales_snapshot(self.conn)
        self._manual(self.a,qty='2',unit_cost='10000')
        after=sales_snapshot(self.conn)
        self.assertEqual(self._investor(after,self.a)['fifo_cogs_paisa'],self._investor(before,self.a)['fifo_cogs_paisa'])
        self.assertEqual(self._investor(after,self.a)['gross_profit_paisa'],self._investor(before,self.a)['gross_profit_paisa'])

    def test_unidentified_return_on_b_does_not_affect_a_or_b_profit(self):
        self.post()
        before=sales_snapshot(self.conn)
        self._manual(self.b,qty='1',unit_cost='1200')
        after=sales_snapshot(self.conn)
        for owner in (self.a,self.b):
            self.assertEqual(self._investor(after,owner)['gross_profit_paisa'],
                             self._investor(before,owner)['gross_profit_paisa'])

    def test_linked_good_return_reverses_actual_fifo_cost(self):
        s=self.post()['sale_id']
        before=sales_snapshot(self.conn)
        src=self._linked(s,self.a,qty='2')
        after=sales_snapshot(self.conn)
        cost=2*int(src['unit_cost_paisa'])
        self.assertEqual(after['combined_gross_profit_paisa']-before['combined_gross_profit_paisa'],cost)
        self.assertEqual(self._investor(after,self.a)['fifo_cogs_paisa'],
                         self._investor(before,self.a)['fifo_cogs_paisa']-cost)
        self.assertEqual(self._investor(after,self.b)['gross_profit_paisa'],
                         self._investor(before,self.b)['gross_profit_paisa'])

    def test_defective_unidentified_return_does_not_change_profit(self):
        self.post()
        before=sales_snapshot(self.conn)
        self._manual(self.a,condition='DEFECTIVE',qty='2')
        after=sales_snapshot(self.conn)
        self.assertEqual(after['combined_gross_profit_paisa'],before['combined_gross_profit_paisa'])
        self.assertEqual(after['collective_available_qty'],before['collective_available_qty'])
        self.assertEqual(after['collective_defective_qty']-before['collective_defective_qty'],Decimal('2'))

    def test_credit_note_changes_profit_but_not_outstanding(self):
        sale_id=self.post()['sale_id']
        before=sales_snapshot(self.conn)
        outstanding_before=self.conn.execute('SELECT SUM(outstanding_amount_paisa) FROM invoice_investor_balances').fetchone()[0]
        src=next(r for r in returnable_sources(self.conn,sale_id) if r['investor_id']==self.a)
        issue_credit_note(self.conn,sale_id=sale_id,issue_date='2026-11-21',
            sale_item_id=src['sale_item_id'],investor_id=self.a,
            amount='50',reason='Authorized financial correction')
        after=sales_snapshot(self.conn)
        outstanding_after=self.conn.execute('SELECT SUM(outstanding_amount_paisa) FROM invoice_investor_balances').fetchone()[0]
        self.assertEqual(after['combined_gross_profit_paisa'],before['combined_gross_profit_paisa']-5000)
        self.assertEqual(outstanding_after,outstanding_before)
        self.assertEqual(after['collective_available_qty'],before['collective_available_qty'])

    def test_mixed_linked_unlinked_and_credit_profit_reconciles(self):
        sale_id=self.post()['sale_id']
        initial=sales_snapshot(self.conn)
        linked=self._linked(sale_id,self.a,qty='2')
        self._manual(self.a,qty='5',unit_cost='700')
        self._manual(self.b,qty='2',unit_cost='600')
        after=sales_snapshot(self.conn)
        self.assertEqual(after['combined_gross_profit_paisa'],
                         initial['combined_gross_profit_paisa']+2*int(linked['unit_cost_paisa']))
        self.assertEqual(sum(i['gross_profit_paisa'] for i in after['investors']),
                         after['combined_gross_profit_paisa'])
        self.assertEqual(sum(i['net_sales_paisa'] for i in after['investors']),
                         after['adjusted_net_sales_paisa'])

    def test_repeated_reporting_does_not_create_business_records(self):
        self.post()
        self._manual(self.a)
        counts_before=tuple(self.conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]
                            for t in ('sales','sales_returns','sales_return_lines','credit_notes','inventory_batches'))
        a=sales_snapshot(self.conn);b=sales_snapshot(self.conn)
        counts_after=tuple(self.conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]
                            for t in ('sales','sales_returns','sales_return_lines','credit_notes','inventory_batches'))
        self.assertEqual(a,b)
        self.assertEqual(counts_after,counts_before)

if __name__=='__main__':unittest.main()
