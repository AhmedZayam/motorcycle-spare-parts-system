
"""SRS 8.3 regression tests for investor-owned FIFO stock corrections."""
from contextlib import closing
from decimal import Decimal
from pathlib import Path
import sqlite3
import tempfile
import unittest

from app.db import connect
from app.store import save_investor,save_product
from app.stock_entry import receive_stock
from app.stock_adjustments import (adjustment_options,stock_position,post_stock_adjustment,
                                   adjustment_history,adjustment_totals)
from app.valuation import snapshot
from app.sales_reporting import sales_snapshot

SCHEMA=Path(__file__).resolve().parents[1]/'database'/'schema.sql'


class StockAdjustmentModuleTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'shop.db'
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA.read_text(encoding='utf-8'))
        self.db=connect(self.path)
        self.a=save_investor(self.db,code='A-001',name='Investor A')
        self.b=save_investor(self.db,code='B-002',name='Investor B')
        self.p=save_product(self.db,sku='BRAKE',name='Brake Shoe',unit='pair',selling_price='350')
        receive_stock(self.db,invoice_number='FAC-001',invoice_date='2026-11-20',lines=[
            {'product_id':self.p,'investor_id':self.a,'quantity':'5','unit_cost':'100'},
            {'product_id':self.p,'investor_id':self.b,'quantity':'8','unit_cost':'200'}])
        receive_stock(self.db,invoice_number='FAC-002',invoice_date='2026-11-21',lines=[
            {'product_id':self.p,'investor_id':self.a,'quantity':'4','unit_cost':'150'}])

    def tearDown(self):
        self.db.close();self.temp.cleanup()

    def post(self,movement='INCREASE',investor=None,qty='2',cost='180.25',**kw):
        args=dict(product_id=self.p,investor_id=investor or self.a,
            adjustment_type=movement,quantity=qty,reason='Physical stock check')
        if movement=='INCREASE':args['unit_cost']=cost
        args.update(kw)
        return post_stock_adjustment(self.db,**args)

    def qty(self, investor):
        return Decimal(str(stock_position(self.db,product_id=self.p,investor_id=investor)['available_qty']))

    def test_option_lists_are_active_and_nonempty(self):
        choices=adjustment_options(self.db)
        self.assertEqual(len(choices['products']),1)
        self.assertEqual(len(choices['investors']),2)

    def test_increase_manually_costed_and_owned_by_correct_investor(self):
        before=stock_position(self.db,product_id=self.p,investor_id=self.a)
        result=self.post()
        after=stock_position(self.db,product_id=self.p,investor_id=self.a)
        self.assertEqual((result['before_qty'],result['after_qty']),('9','11'))
        self.assertEqual(result['signed_stock_value_paisa'],36050)
        self.assertEqual(after['fifo_stock_value_paisa']-before['fifo_stock_value_paisa'],36050)
        self.assertEqual(self.qty(self.b),8)
        self.assertEqual(self.db.execute("SELECT unit_cost_paisa FROM inventory_batches WHERE stock_adjustment_id=?",(result['id'],)).fetchone()[0],18025)

    def test_fifo_decrease_spans_two_cost_layers(self):
        result=self.post('DECREASE',qty='7')
        self.assertEqual(self.qty(self.a),2)
        self.assertEqual(result['signed_stock_value_paisa'],-80000)
        lots=self.db.execute('''SELECT quantity_consumed,unit_cost_paisa,total_cost_paisa
           FROM stock_adjustment_batch_consumptions WHERE stock_adjustment_id=?
           ORDER BY rowid''',(result['id'],)).fetchall()
        self.assertEqual([(str(r[0]),r[1],r[2]) for r in lots], [('5',10000,50000),('2',15000,30000)])
        self.assertEqual(self.qty(self.b),8)

    def test_decrease_cannot_use_other_investor_stock(self):
        with self.assertRaisesRegex(ValueError,'exceeds'):
            self.post('DECREASE',qty='10')
        self.assertEqual(self.qty(self.a),9)
        self.assertEqual(self.qty(self.b),8)
        self.assertEqual(len(adjustment_history(self.db)),0)

    def test_reject_incorrect_quantity_price_and_reason(self):
        for kw in ({'qty':'0'},{'qty':'NaN'},{'qty':'1.0001'},{'qty':'-3'},
                   {'cost':'1.002'},{'cost':'NaN'},{'cost':''},{'reason':' '}):
            with self.subTest(kw=kw),self.assertRaises(ValueError):self.post(**kw)
        self.assertEqual(len(adjustment_history(self.db)),0)

    def test_decrease_must_not_allow_manual_cost(self):
        with self.assertRaisesRegex(ValueError, 'recorded purchase costs'):
            self.post('DECREASE',qty='1',unit_cost='100')
        self.assertEqual(self.qty(self.a),9)

    def test_duplicate_request_id_rejected_without_double_change(self):
        key='unique-stock-adjustment-001'
        self.post(idempotency_key=key)
        with self.assertRaises(ValueError):self.post(idempotency_key=key)
        self.assertEqual(self.qty(self.a),11)
        self.assertEqual(len(adjustment_history(self.db)),1)

    def test_stock_and_adjustment_survive_reopening(self):
        self.post('DECREASE',qty='3')
        self.db.close();self.db=connect(self.path)
        self.assertEqual(self.qty(self.a),6)
        self.assertEqual(len(adjustment_history(self.db)),1)
        self.assertEqual(adjustment_totals(self.db)['decreased_qty'],3)

    def test_fifo_valuation_remains_consistent_with_balances(self):
        self.post('INCREASE',qty='3',cost='75')
        self.post('DECREASE',qty='5')
        result=snapshot(self.db)
        self.assertGreaterEqual(result['collective_value_paisa'],0)
        self.assertEqual(self.qty(self.a),7)

    def test_sales_and_customer_finances_unchanged(self):
        before=sales_snapshot(self.db)
        self.post('INCREASE',qty='2')
        self.post('DECREASE',qty='1')
        after=sales_snapshot(self.db)
        for key in ('gross_sales_paisa','adjusted_net_sales_paisa','combined_gross_profit_paisa','net_business_profit_paisa','invoiced_total_paisa'):
            self.assertEqual(after[key],before[key],key)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM customer_payments').fetchone()[0],0)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM supplier_payments').fetchone()[0],0)

    def test_search_and_ledger_totals(self):
        self.post('INCREASE',qty='2',reason='Warehouse physical count')
        self.post('DECREASE',qty='1',investor=self.b,reason='Damaged stock removed')
        self.assertEqual(len(adjustment_history(self.db,search='warehouse')),1)
        self.assertEqual(len(adjustment_history(self.db,search='B-002')),1)
        self.assertEqual(adjustment_totals(self.db)['adjustment_count'],2)
        self.assertEqual(Decimal(str(adjustment_totals(self.db)['increased_qty'])),Decimal('2'))

    def test_atomic_rollback_if_stock_batches_inconsistent(self):
        self.db.execute("UPDATE inventory_balances SET available_qty=available_qty+1 WHERE product_id=? AND investor_id=?",(self.p,self.a))
        self.db.commit()
        with self.assertRaisesRegex(ValueError,'reconcile'):
            self.post('DECREASE',qty='1')
        self.assertEqual(len(adjustment_history(self.db)),0)

    def test_adjustment_and_stock_outbox_events_in_same_commit(self):
        key='stock-event-123'
        self.post('DECREASE',qty='6',idempotency_key=key)
        events=self.db.execute('SELECT entity_type,operation FROM sync_outbox WHERE entity_id=?',(key,)).fetchall()
        self.assertEqual([(r[0],r[1]) for r in events],[('stock_adjustments','INSERT')])
        entities={r[0] for r in self.db.execute("SELECT entity_type FROM sync_outbox WHERE entity_type LIKE 'stock_adjust%' OR entity_type='inventory_batches' ORDER BY rowid")}
        self.assertIn('stock_adjustment_batch_consumptions',entities)
        self.assertIn('inventory_batches',entities)

    def test_history_is_immutable(self):
        key=self.post('INCREASE')['id']
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM stock_adjustments WHERE id=?",(key,))
        self.db.rollback()
        self.assertEqual(len(adjustment_history(self.db)),1)

    def test_zero_cost_manual_adjustment_is_explicitly_allowed(self):
        result=self.post('INCREASE',cost='0',qty='1.25')
        self.assertEqual(result['signed_stock_value_paisa'],0)
        self.assertEqual(self.qty(self.a),Decimal('10.25'))


if __name__=='__main__':unittest.main()
