from __future__ import annotations

import sqlite3
import unittest

from app.collective_expenses import (
    add_collective_expense, add_collective_expense_category,
    expense_history, expense_summary, category_totals,
)
from app.collective_dashboard import financial_snapshot


class CollectiveExpenseTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA user_version=204")
        self.conn.executescript("""
            CREATE TABLE expense_categories(
                id TEXT PRIMARY KEY, category_name TEXT NOT NULL UNIQUE,
                is_active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE business_expenses(
                id TEXT PRIMARY KEY, expense_date TEXT, category_id TEXT,
                description TEXT, amount_paisa INTEGER, payment_method TEXT,
                remarks TEXT, created_at TEXT
            );
            CREATE TABLE collective_business_expenses(
                id TEXT PRIMARY KEY, expense_date TEXT NOT NULL,
                category_id TEXT REFERENCES expense_categories(id),
                description TEXT NOT NULL,
                amount_paisa INTEGER NOT NULL CHECK(typeof(amount_paisa)='integer' AND amount_paisa>0),
                payment_method TEXT, remarks TEXT, created_at TEXT NOT NULL,
                legacy_business_expense_id TEXT UNIQUE REFERENCES business_expenses(id)
            );
            CREATE TABLE collective_sync_outbox(
                id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE,
                protocol_version INTEGER NOT NULL DEFAULT 2,
                entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
                operation TEXT NOT NULL, payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL, acknowledged_at TEXT,
                sync_status TEXT NOT NULL DEFAULT 'PENDING',
                retry_count INTEGER NOT NULL DEFAULT 0, last_error TEXT
            );
            CREATE TABLE sales(id TEXT PRIMARY KEY, status TEXT, grand_total_paisa INTEGER,
                taxable_amount_paisa INTEGER, actual_sale_date TEXT);
            CREATE TABLE sale_items(id TEXT PRIMARY KEY, sale_id TEXT);
            CREATE TABLE collective_sale_item_financials(
                sale_item_id TEXT, net_sales_revenue_paisa INTEGER, fifo_cogs_paisa INTEGER
            );
            CREATE TABLE credit_notes(id TEXT PRIMARY KEY, issue_date TEXT);
            CREATE TABLE collective_credit_note_lines(amount_paisa INTEGER, credit_note_id TEXT);
            CREATE TABLE sales_returns(id TEXT PRIMARY KEY, return_date TEXT);
            CREATE TABLE collective_sales_return_lines(
                product_condition TEXT, cost_trace_status TEXT, returned_cost_paisa INTEGER,
                sales_return_id TEXT
            );
            CREATE TABLE collective_invoice_balances(sale_id TEXT, outstanding_amount_paisa INTEGER);
            CREATE TABLE collective_customer_payments(
                amount_paisa INTEGER, allocation_status TEXT, payment_date TEXT
            );
            CREATE TABLE collective_payment_invoice_allocations(id TEXT);
            CREATE TABLE purchase_entries(id TEXT PRIMARY KEY, supplier_invoice_date TEXT);
            CREATE TABLE collective_purchase_lines(line_total_paisa INTEGER, purchase_entry_id TEXT);
            CREATE TABLE purchase_returns(id TEXT PRIMARY KEY, return_date TEXT);
            CREATE TABLE collective_purchase_return_lines(line_total_paisa INTEGER, purchase_return_id TEXT);
            CREATE TABLE customers(is_active INTEGER);
            CREATE TABLE distributors(is_active INTEGER);
        """)
        self.conn.execute("INSERT INTO expense_categories VALUES('cat-rent','Rent',1)")
        self.conn.execute("INSERT INTO expense_categories VALUES('cat-power','Electricity',1)")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_existing_migrated_expenses_are_shown_from_collective_mirror_once(self):
        self.conn.execute("""INSERT INTO business_expenses
            VALUES('legacy-1','2026-11-01','cat-rent','Shop rent',250000,'CASH','', 'now')""")
        self.conn.execute("""INSERT INTO collective_business_expenses
            VALUES('legacy-1','2026-11-01','cat-rent','Shop rent',250000,'CASH','', 'now','legacy-1')""")
        rows = expense_history(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['description'], 'Shop rent')
        self.assertEqual(rows[0]['legacy_business_expense_id'], 'legacy-1')
        self.assertEqual(expense_summary(self.conn), {'count': 1, 'total_paisa': 250000})

    def test_new_expense_writes_only_collective_table_and_emits_sync_event(self):
        result = add_collective_expense(
            self.conn, expense_date='2026-12-01', category_id='cat-rent',
            description='Warehouse rent', amount='1250.75', payment_method='BANK_TRANSFER',
            remarks='December', expense_id='expense-new-1',
        )
        self.assertEqual(result['amount_paisa'], 125075)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM collective_business_expenses').fetchone()[0], 1)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM business_expenses').fetchone()[0], 0)
        event = self.conn.execute(
            "SELECT entity_type,entity_id,operation FROM collective_sync_outbox"
        ).fetchone()
        self.assertEqual(tuple(event), ('collective_business_expenses', 'expense-new-1', 'INSERT'))

    def test_add_category_rejects_case_insensitive_duplicate(self):
        with self.assertRaisesRegex(ValueError, 'already exists'):
            add_collective_expense_category(self.conn, 'rent')
        ident = add_collective_expense_category(self.conn, 'Transport')
        self.assertTrue(ident)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM expense_categories WHERE category_name='Transport'"
        ).fetchone()[0], 1)

    def test_filters_and_category_totals_use_collective_records(self):
        add_collective_expense(self.conn, expense_date='2026-11-01', category_id='cat-rent',
                               description='November rent', amount='1000', expense_id='e1')
        add_collective_expense(self.conn, expense_date='2026-11-02', category_id='cat-power',
                               description='Electricity bill', amount='250.50', expense_id='e2')
        summary = expense_summary(self.conn, date_from='2026-11-02', date_to='2026-11-02')
        self.assertEqual((summary['count'], summary['total_paisa']), (1, 25050))
        self.assertEqual(len(expense_history(self.conn, search='Electricity')), 1)
        totals = category_totals(self.conn)
        self.assertEqual(totals[0]['category_name'], 'Rent')
        self.assertEqual(totals[0]['total_paisa'], 100000)

    def test_invalid_date_amount_and_inactive_category_are_rejected(self):
        for bad_date in ('2026-02-30', '01/12/2026'):
            with self.subTest(bad_date=bad_date), self.assertRaises(ValueError):
                add_collective_expense(self.conn, expense_date=bad_date, category_id='cat-rent',
                                       description='Test', amount='10')
        with self.assertRaises(ValueError):
            add_collective_expense(self.conn, expense_date='2026-12-01', category_id='cat-rent',
                                   description='Zero', amount='0')
        self.conn.execute("UPDATE expense_categories SET is_active=0 WHERE id='cat-rent'")
        self.conn.commit()
        with self.assertRaisesRegex(ValueError, 'not active'):
            add_collective_expense(self.conn, expense_date='2026-12-01', category_id='cat-rent',
                                   description='Inactive', amount='10')

    def test_dashboard_collective_profit_and_expense_calculation(self):
        self.conn.execute("INSERT INTO sales VALUES('sale-1','FINALIZED',1180000,1000000,'2026-12-01')")
        self.conn.execute("INSERT INTO sale_items VALUES('item-1','sale-1')")
        self.conn.execute("INSERT INTO collective_sale_item_financials VALUES('item-1',1000000,600000)")
        self.conn.execute("INSERT INTO credit_notes VALUES('cn-1','2026-12-01')")
        self.conn.execute("INSERT INTO collective_credit_note_lines VALUES(50000,'cn-1')")
        self.conn.execute("INSERT INTO sales_returns VALUES('sr-1','2026-12-01')")
        self.conn.execute("INSERT INTO collective_sales_return_lines VALUES('GOOD_RESELLABLE','SOURCE_BATCH',20000,'sr-1')")
        self.conn.execute("INSERT INTO collective_sales_return_lines VALUES('DEFECTIVE','SOURCE_BATCH',10000,'sr-1')")
        self.conn.execute("INSERT INTO collective_invoice_balances VALUES('sale-1',40000)")
        self.conn.execute("INSERT INTO collective_customer_payments VALUES(30000,'ALLOCATED','2026-12-01')")
        self.conn.execute("INSERT INTO collective_customer_payments VALUES(90000,'DRAFT','2026-12-01')")
        self.conn.execute("INSERT INTO purchase_entries VALUES('pe-1','2026-12-01')")
        self.conn.execute("INSERT INTO collective_purchase_lines VALUES(250000,'pe-1')")
        self.conn.execute("INSERT INTO purchase_returns VALUES('pr-1','2026-12-01')")
        self.conn.execute("INSERT INTO collective_purchase_return_lines VALUES(30000,'pr-1')")
        self.conn.execute("INSERT INTO customers VALUES(1)")
        self.conn.execute("INSERT INTO customers VALUES(0)")
        self.conn.execute("INSERT INTO distributors VALUES(1)")
        self.conn.commit()
        add_collective_expense(self.conn, expense_date='2026-12-01', category_id='cat-rent',
                               description='Rent', amount='700', expense_id='e-dashboard')
        data = financial_snapshot(self.conn)
        self.assertEqual(data['total_invoiced_paisa'], 1180000)
        self.assertEqual(data['gross_profit_paisa'], 370000)  # 1000000 - 600000 - 50000 + 20000
        self.assertEqual(data['total_expenses_paisa'], 70000)
        self.assertEqual(data['net_business_profit_paisa'], 300000)
        self.assertEqual(data['customer_outstanding_paisa'], 40000)
        self.assertEqual(data['customer_payments_received_paisa'], 30000)  # excludes DRAFT
        self.assertEqual(data['net_purchase_value_paisa'], 220000)
        self.assertEqual(data['physical_returns_cost_paisa'], 30000)  # includes defective physical returns
        self.assertEqual(data['credit_notes_issued_paisa'], 50000)
        self.assertEqual(data['customer_count'], 1)
        self.assertEqual(data['distributor_count'], 1)

    def test_expense_tab_and_dashboard_are_registered_in_desktop(self):
        root = __import__('pathlib').Path(__file__).resolve().parents[1]
        desktop = (root / 'app' / 'collective_desktop.py').read_text(encoding='utf-8')
        ui = (root / 'app' / 'collective_expenses_ui.py').read_text(encoding='utf-8')
        self.assertIn('from .collective_expenses_ui import CollectiveExpensesTab', desktop)
        self.assertIn('("expenses", "Expenses")', desktop)
        self.assertIn('CollectiveExpensesTab(self, self.app)', desktop)
        self.assertNotIn('self._add(CollectiveExpensesTab', desktop)
        from app.collective_dashboard_ui import HIGHLIGHTS, SECTIONS
        self.assertIn("net_profit", {key for key, *_ in HIGHLIGHTS})
        financial_rows = dict(SECTIONS)["Financial Summary"]
        self.assertIn(("expenses", "Total business expenses"), financial_rows)
        self.assertEqual(
            [title for key, title in financial_rows if key == "sales_returns"],
            ["Sales returns at cost", "Credit notes issued"],
        )
        self.assertNotIn('self.owner', ui)
        self.assertNotIn('owner_filter', ui)



if __name__ == '__main__':
    unittest.main()
