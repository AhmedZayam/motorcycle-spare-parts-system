"""Expense export regression: print/export must match the APPLIED ledger filters."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
import sqlite3
import tempfile
import unittest

from app.db import connect
from app.expenses import add_expense_category, post_expense
from app.expenses_ui import BusinessExpensesTab

SCHEMA=Path(__file__).resolve().parents[1]/'database'/'schema.sql'

class _Field:
    def __init__(self, text):
        self.text=text
    def get(self):
        return self.text


class ExpenseReportAlignmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path=Path(self.tmp.name)/'shop.db'
        with closing(sqlite3.connect(path)) as init:
            init.executescript(SCHEMA.read_text(encoding='utf-8'))
        self.db=connect(path)
        self.addCleanup(self.db.close)
        rent=add_expense_category(self.db,'Rent')
        electricity=add_expense_category(self.db,'Electricity Bill')
        for category,description,value in [
            (electricity,'warehouse bill','4000'),
            (rent,'Vehicle Rent','5000'),
            (rent,'Warehouse Rent','2300'),
            (electricity,'Electricity Bill for month of september','4000'),
        ]:
            post_expense(self.db, expense_date='2026-11-22',category_id=category,
                         description=description,amount=value,payment_method='CASH')
        # This is an uninitialized Tk class only because its export method is
        # controller logic. No widgets or display are needed for this test.
        self.tab=object.__new__(BusinessExpensesTab)
        self.tab.app=SimpleNamespace(conn=self.db)
        self.tab.from_date=_Field('2026-11-01')
        self.tab.to_date=_Field('2026-11-27')
        self.tab.search=_Field('')
        self.tab.category_filter=_Field('All categories')
        self.tab.filter_category_ids={'All categories':None}
        self.tab._applied_filter_params={
            'date_from':'2026-11-01','date_to':'2026-11-27',
            'category_id':None,'search':''}
        self.tab._applied_filter_summary=(4,1530000)

    def test_typing_an_unapplied_search_does_not_empty_the_export(self):
        self.tab.search.text='Monthly Report'
        self.assertEqual(self.tab._current_filter_params()['search'],'Monthly Report')
        snapshot=self.tab._export_data()
        self.assertEqual((snapshot['count'],snapshot['total_paisa']),(4,1530000))
        self.assertEqual(snapshot['search'],'')

    def test_unapplied_date_edit_does_not_change_the_report(self):
        self.tab.from_date.text='2027-01-01'
        self.tab.to_date.text='2027-01-31'
        snapshot=self.tab._export_data()
        self.assertEqual(snapshot['count'],4)
        self.assertEqual(snapshot['date_from'],'2026-11-01')

    def test_intentionally_applied_non_matching_search_produces_empty_report(self):
        self.tab._applied_filter_params['search']='Monthly Report'
        self.tab._applied_filter_summary=(0,0)
        snapshot=self.tab._export_data()
        self.assertEqual(snapshot['count'],0)
        self.assertEqual(snapshot['search'],'Monthly Report')

    def test_new_expenses_without_refresh_cannot_silently_change_printed_totals(self):
        category=self.db.execute("SELECT id FROM expense_categories WHERE category_name='Rent'").fetchone()[0]
        post_expense(self.db,expense_date='2026-11-22',category_id=category,
                     description='Extra expense',amount='300',payment_method='CASH')
        with self.assertRaisesRegex(ValueError,'changed since the ledger'):
            self.tab._export_data()
        self.tab._applied_filter_summary=(5,1560000)
        self.assertEqual(self.tab._export_data()['total_paisa'],1560000)

    def test_export_requires_applied_filter_state(self):
        self.tab._applied_filter_params=None
        with self.assertRaisesRegex(ValueError,'Apply filters'):
            self.tab._export_data()

if __name__=='__main__':
    unittest.main()
