"""SRS Section 17 collective expenses and financial reconciliation."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from app.db import connect
from app.expenses import (METHODS, add_expense_category, expense_categories,
                          post_expense, expense_history, expense_summary,category_totals)
from app.sales_reporting import sales_snapshot
from app.store import save_investor

SCHEMA=Path(__file__).resolve().parents[1]/'database'/'schema.sql'

class ExpenseTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/'shop.db'
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA.read_text(encoding='utf-8'))
        self.db=connect(self.path)
        self.category=add_expense_category(self.db,'Electricity')
    def tearDown(self):
        self.db.close();self.tmp.cleanup()
    def add(self,**opts):
        kwargs=dict(expense_date='2026-11-20',category_id=self.category,description='Shop utility bill',amount='1250.75',payment_method='CASH',remarks='Paid cash')
        kwargs.update(opts)
        return post_expense(self.db,**kwargs)
    def test_category_created_and_listed(self):
        self.assertEqual(expense_categories(self.db)[0]['category_name'],'Electricity')
    def test_case_insensitive_duplicate_category_rejected(self):
        with self.assertRaisesRegex(ValueError,'exists'):add_expense_category(self.db,'electricity')
        self.assertEqual(len(expense_categories(self.db)),1)
    def test_expense_paisa_and_ledger(self):
        result=self.add()
        self.assertEqual(result['amount_paisa'],125075)
        self.assertEqual(expense_summary(self.db),{'count':1,'total_paisa':125075})
        self.assertEqual(expense_history(self.db)[0]['category_name'],'Electricity')
    def test_invalid_values_leave_db_untouched(self):
        for opts in [{'amount':'-1'},{'amount':'0'},{'amount':'NaN'},{'amount':'1.001'},
                     {'expense_date':'2026-02-30'},{'payment_method':'PAYPAL'},
                     {'category_id':'unmatched'},{'description':''}]:
            with self.subTest(opts=opts), self.assertRaises(ValueError):self.add(**opts)
        self.assertEqual(expense_summary(self.db)['count'],0)
    def test_filter_date_search_and_category(self):
        self.add()
        self.add(expense_date='2026-11-22',amount='450',description='Electric bill overdue')
        self.assertEqual(expense_summary(self.db,date_from='2026-11-21')['total_paisa'],45000)
        self.assertEqual(expense_summary(self.db,search='utility')['count'],1)
        self.assertEqual(expense_summary(self.db,category_id=self.category)['count'],2)
        self.assertEqual(category_totals(self.db)[0]['total_paisa'],170075)
        with self.assertRaises(ValueError):expense_summary(self.db,date_from='2026-11-23',date_to='2026-11-22')
    def test_collective_only_investor_profit_remains_unchanged(self):
        owner=save_investor(self.db,code='OWN-001',name='Investor A')
        before=sales_snapshot(self.db)
        self.add()
        after=sales_snapshot(self.db)
        self.assertEqual(after['business_expenses_paisa'],125075)
        self.assertEqual(after['combined_gross_profit_paisa'],before['combined_gross_profit_paisa'])
        self.assertEqual(after['net_business_profit_paisa'],before['net_business_profit_paisa']-125075)
        self.assertEqual(after['investors'][0]['gross_profit_paisa'],before['investors'][0]['gross_profit_paisa'])
        self.assertEqual(after['investors'][0]['id'],owner)
    def test_expense_persists_after_reopen(self):
        self.add()
        self.db.close();self.db=connect(self.path)
        self.assertEqual(expense_summary(self.db)['total_paisa'],125075)
    def test_outbox_insert_event_and_permanent_history(self):
        receipt=self.add()
        row=self.db.execute("SELECT entity_type,entity_id,payload_json FROM sync_outbox WHERE entity_type='business_expenses'").fetchone()
        self.assertEqual(row['entity_id'],receipt['id'])
        self.assertIn('125075',row['payload_json'])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM business_expenses').fetchone()[0],1)
    def test_database_error_rollback_also_rolls_back_outbox(self):
        self.db.execute("CREATE TRIGGER expense_block BEFORE INSERT ON business_expenses BEGIN SELECT RAISE(ABORT,'no writes'); END;")
        with self.assertRaises(sqlite3.IntegrityError):self.add()
        self.assertEqual(expense_summary(self.db)['count'],0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sync_outbox WHERE entity_type='business_expenses'").fetchone()[0],0)
    def test_category_active_required(self):
        with self.db:self.db.execute('UPDATE expense_categories SET is_active=0 WHERE id=?',(self.category,))
        with self.assertRaisesRegex(ValueError,'not available'):self.add()
    def test_category_event(self):
        c=self.db.execute("SELECT COUNT(*) FROM sync_outbox WHERE entity_type='expense_categories'").fetchone()[0]
        self.assertEqual(c,1)
    def test_payment_method_supported(self):
        for m in METHODS:self.add(payment_method=m)
        self.assertEqual(expense_summary(self.db)['count'],len(METHODS))

if __name__=='__main__':unittest.main()
