"""Phase 4.3.2: Collective and investor-specific business expense ownership."""
from __future__ import annotations

from contextlib import closing
from datetime import date
from pathlib import Path
import sqlite3
import tempfile
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from app.db import connect, SCHEMA_VERSION
from app.expense_ownership_schema import (
    EXPENSE_SCOPE_ALL, EXPENSE_SCOPE_COLLECTIVE, ensure_expense_ownership_schema,
)
from app.expenses import (
    add_expense_category, post_expense, expense_summary, expense_history,
    category_totals,
)
from app.expense_reports import report_snapshot, export_xlsx
from app.business_reports import build_report
from app.report_export_preferences import business_report_filename, expense_report_filename

NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


def create_old_schema(conn):
    conn.executescript('''
    PRAGMA foreign_keys=ON;
    CREATE TABLE investors (
        id TEXT PRIMARY KEY, investor_code TEXT NOT NULL UNIQUE,
        full_name TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT, updated_at TEXT
    );
    CREATE TABLE expense_categories (
        id TEXT PRIMARY KEY, category_name TEXT NOT NULL UNIQUE,
        is_active INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE business_expenses (
        id TEXT PRIMARY KEY, expense_date TEXT NOT NULL,
        category_id TEXT NOT NULL REFERENCES expense_categories(id),
        description TEXT NOT NULL, amount_paisa INTEGER NOT NULL,
        payment_method TEXT, remarks TEXT, created_at TEXT NOT NULL
    );
    CREATE TABLE sync_outbox (
        id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL,
        entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
        operation TEXT NOT NULL, payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE company_settings (id INTEGER PRIMARY KEY, business_name TEXT);
    CREATE TABLE products (id TEXT PRIMARY KEY, sku TEXT, product_name TEXT);
    CREATE TABLE motorcycle_models (id TEXT PRIMARY KEY, make_name TEXT, model_name TEXT, model_year TEXT);
    CREATE TABLE customers (id TEXT PRIMARY KEY, customer_name TEXT, shop_name TEXT);
    CREATE TABLE suppliers (id TEXT PRIMARY KEY, supplier_name TEXT);
    INSERT INTO company_settings VALUES(1,'Test Motorcycle Shop');
    ''')


class ExpenseOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('PRAGMA foreign_keys=ON')
        create_old_schema(self.conn)
        ensure_expense_ownership_schema(self.conn)
        self.conn.execute("INSERT INTO investors VALUES('inv-a','AMD','Ahmed Zayam Adil',1,'now','now')")
        self.conn.execute("INSERT INTO investors VALUES('inv-b','BLEEGH-001','Raja Baleegh ud Din',1,'now','now')")
        self.conn.commit()
        self.electricity = add_expense_category(self.conn, 'Electricity Bill')
        self.rent = add_expense_category(self.conn, 'Rent')

    def tearDown(self):
        self.conn.close()

    def add(self, *, owner=None, description='Test expense', amount='100.00', category=None):
        return post_expense(
            self.conn, expense_date='2026-11-28', category_id=category or self.electricity,
            description=description, amount=amount, payment_method='CASH', investor_id=owner,
        )

    def test_new_expense_defaults_to_collective(self):
        result = self.add()
        row = self.conn.execute('SELECT investor_id FROM business_expenses WHERE id=?', (result['id'],)).fetchone()
        self.assertIsNone(row['investor_id'])
        self.assertEqual(result['investor_id'], None)
        self.assertEqual(expense_summary(self.conn, investor_id=EXPENSE_SCOPE_COLLECTIVE)['count'], 1)

    def test_existing_rows_remain_collective_after_additive_migration(self):
        self.conn.execute('''INSERT INTO business_expenses
            (id,expense_date,category_id,description,amount_paisa,payment_method,remarks,created_at)
            VALUES('legacy','2026-11-20',?,'Legacy shop rent',250000,'CASH','','now')''', (self.rent,))
        self.conn.commit()
        self.assertTrue(ensure_expense_ownership_schema(self.conn) is False)
        row = self.conn.execute("SELECT investor_id FROM business_expenses WHERE id='legacy'").fetchone()
        self.assertIsNone(row['investor_id'])
        data = report_snapshot(self.conn, investor_id=EXPENSE_SCOPE_COLLECTIVE)
        self.assertEqual((data['count'], data['owner_label']), (1, 'Collective'))

    def test_individual_owner_validation_and_outbox_payload(self):
        receipt = self.add(owner='inv-a', description='AMD transport')
        self.assertEqual(receipt['investor_id'], 'inv-a')
        row = self.conn.execute("SELECT payload_json FROM sync_outbox WHERE entity_id=?", (receipt['id'],)).fetchone()
        self.assertIn('inv-a', row['payload_json'])
        with self.assertRaisesRegex(ValueError, 'active investor'):
            self.add(owner='unknown')

    def test_collective_and_each_investor_filter_are_separate(self):
        self.add(description='Shared electricity', amount='4000')
        self.add(owner='inv-a', description='AMD delivery', amount='800')
        self.add(owner='inv-b', description='BLEEGH transport', amount='1200')
        self.assertEqual(expense_summary(self.conn)['total_paisa'], 600000)
        self.assertEqual(expense_summary(self.conn, investor_id=EXPENSE_SCOPE_COLLECTIVE)['total_paisa'], 400000)
        self.assertEqual(expense_summary(self.conn, investor_id='inv-a')['total_paisa'], 80000)
        self.assertEqual(expense_summary(self.conn, investor_id='inv-b')['total_paisa'], 120000)
        self.assertEqual(category_totals(self.conn, investor_id='inv-a')[0]['total_paisa'], 80000)
        self.assertEqual(expense_history(self.conn, investor_id='inv-a')[0]['owner_label'], 'AMD - Ahmed Zayam Adil')

    def test_expense_export_snapshot_and_filename_include_scope(self):
        self.add(owner='inv-a', description='AMD transport', amount='875.50')
        data = report_snapshot(self.conn, investor_id='inv-a')
        self.assertEqual((data['count'], data['owner_label'], data['owner_token']),
                         (1, 'AMD - Ahmed Zayam Adil', 'AMD_Ahmed_Zayam_Adil'))
        self.assertEqual(expense_report_filename(data, '.xlsx', date(2026, 11, 28)),
                         'Business_Report_Business_Expenses_AMD_Ahmed_Zayam_Adil_20261128.xlsx')
        with tempfile.TemporaryDirectory() as tmp:
            file = export_xlsx(data, Path(tmp) / 'amd-expenses.xlsx')
            with ZipFile(file) as archive:
                self.assertIsNone(archive.testzip())
                sheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
                owner_cell = sheet.find('.//m:c[@r="H9"]', NS)
                self.assertIsNotNone(owner_cell)
                self.assertIn('AMD - Ahmed Zayam Adil', ''.join(owner_cell.itertext()))

    def test_business_reports_expense_filter_supports_all_collective_and_investor(self):
        self.add(description='Shared electricity', amount='4000')
        self.add(owner='inv-a', description='AMD delivery', amount='800')
        self.add(owner='inv-b', description='BLEEGH transport', amount='1200')
        all_report = build_report(self.conn, 'expenses')
        collective_report = build_report(self.conn, 'expenses', investor_id=EXPENSE_SCOPE_COLLECTIVE)
        amd_report = build_report(self.conn, 'expenses', investor_id='inv-a')
        self.assertEqual(len(all_report.rows), 3)
        self.assertEqual(all_report.filters['investor_id_label'], 'All owners')
        self.assertEqual(len(collective_report.rows), 1)
        self.assertEqual(collective_report.filters['investor_id_label'], 'Collective')
        self.assertEqual(len(amd_report.rows), 1)
        self.assertEqual(amd_report.rows[0]['owner'], 'AMD - Ahmed Zayam Adil')
        self.assertIn('AMD_Ahmed_Zayam_Adil', business_report_filename(amd_report, '.xlsx', date(2026, 11, 28)))

    def test_invalid_inactive_investor_cannot_receive_new_expense(self):
        self.conn.execute("UPDATE investors SET is_active=0 WHERE id='inv-a'")
        self.conn.commit()
        with self.assertRaisesRegex(ValueError, 'active investor'):
            self.add(owner='inv-a')

    def test_total_expenses_include_collective_and_investor_owned_entries(self):
        self.add(amount='50.00')
        self.add(owner='inv-a', amount='20.00')
        total = self.conn.execute('SELECT COALESCE(SUM(amount_paisa),0) FROM business_expenses').fetchone()[0]
        self.assertEqual(total, 7000)


class ExpenseOwnershipMigrationTests(unittest.TestCase):
    def test_database_connect_applies_idempotent_migration_and_preserves_legacy_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'shop.db'
            with closing(sqlite3.connect(db_path)) as raw:
                raw.execute('PRAGMA foreign_keys=ON')
                create_old_schema(raw)
                # Required tables checked by app.db.connect; only existence matters here.
                raw.executescript('''
                    CREATE TABLE inventory_balances(product_id TEXT, investor_id TEXT);
                    CREATE TABLE shop_user(id TEXT PRIMARY KEY);
                ''')
                raw.execute('''INSERT INTO expense_categories(id,category_name,is_active) VALUES('c','Rent',1)''')
                raw.execute('''INSERT INTO business_expenses
                    (id,expense_date,category_id,description,amount_paisa,created_at)
                    VALUES('legacy','2026-11-20','c','Old rent',10000,'now')''')
                raw.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
                raw.commit()
            conn = connect(db_path)
            try:
                columns = {r['name'] for r in conn.execute('PRAGMA table_info(business_expenses)')}
                self.assertIn('investor_id', columns)
                self.assertIsNone(conn.execute("SELECT investor_id FROM business_expenses WHERE id='legacy'").fetchone()[0])
                self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)
                self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])
                index_names = {r['name'] for r in conn.execute('PRAGMA index_list(business_expenses)')}
                self.assertIn('idx_business_expenses_investor_date', index_names)
            finally:
                conn.close()
            conn2 = connect(db_path)
            conn2.close()  # second open proves the migration is idempotent


if __name__ == '__main__':
    unittest.main(verbosity=2)
