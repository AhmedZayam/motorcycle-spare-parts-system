from __future__ import annotations

from datetime import date
from decimal import Decimal
import importlib.util
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
import zipfile

from app.collective_dashboard import financial_snapshot
from app.collective_desktop import CollectiveDashboard
from app.collective_inventory import add_supplier, inventory_snapshot, receive_stock, save_distributor
from app.collective_master import save_product
from app.collective_sales import post_collective_sale
from app.collective_reports import (
    REPORTS, build_report, build_dashboard_detail, DASHBOARD_DETAIL_REPORTS,
)
from app.business_report_exports import export_pdf, export_xlsx, _display, _filters_text
from app.report_pdf_layout import iter_row_chunks, MAX_REPORT_ROWS_PER_PAGE

ROOT = Path(__file__).resolve().parents[1]

from tests import test_collective_migration as migration_fixture
from scripts.migrate_collective_201_to_202 import upgrade as upgrade_202
from scripts.migrate_collective_202_to_203 import upgrade as upgrade_203
from scripts.migrate_collective_203_to_204 import upgrade as upgrade_204


class CollectiveReportTests(unittest.TestCase):
    def setUp(self):
        self.fixture = migration_fixture.CollectiveMigrationTests()
        self.fixture.setUp()
        migration_fixture.MIGRATION.migrate(self.fixture.source, self.fixture.candidate, self.fixture.backup)
        self.v202 = self.fixture.root / "collective_v202.db"
        self.v203 = self.fixture.root / "collective_v203.db"
        self.v204 = self.fixture.root / "collective_v204.db"
        upgrade_202(self.fixture.candidate, self.v202)
        upgrade_203(
            self.v202, self.v203,
            backup_path=self.fixture.root / "v202_pre203.db",
            report_path=self.fixture.root / "v202_to_v203.json",
        )
        upgrade_204(
            self.v203, self.v204,
            backup_path=self.fixture.root / "v203_pre204.db",
            report_path=self.fixture.root / "v203_to_v204.json",
        )
        self.conn = sqlite3.connect(self.v204)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")

    def tearDown(self):
        self.conn.close()
        self.fixture.tearDown()

    def test_all_collective_reports_build_on_schema_204(self):
        self.assertEqual(self.conn.execute("PRAGMA user_version").fetchone()[0], 204)
        self.assertGreaterEqual(len(REPORTS), 18)
        for key in REPORTS:
            with self.subTest(report=key):
                report = build_report(self.conn, key)
                self.assertEqual(report.key, key)
                self.assertTrue(report.title)
                self.assertTrue(report.columns)
                self.assertIsInstance(report.rows, list)
                for col in report.columns:
                    if col.key == "sku":
                        self.assertEqual(col.title, "SKU / Product Code")

    def test_invoice_summary_groups_sold_quantities_by_saved_unit(self):
        day = "2026-11-25"
        ids = [
            save_product(self.conn, sku=sku, name=name, unit=unit,
                         selling_price="25", minimum_qty="0")
            for sku, name, unit in (("CF-1", "Filter", "piece"), ("CF-2", "Filter 2", "Pieces"),
                                    ("MS-3", "Mirror set", "sets"))
        ]
        supplier = add_supplier(self.conn, name="Sample supplier")
        distributor = save_distributor(self.conn, name="Sample distributor", mobile="03000000100")
        receive_stock(self.conn, invoice_number="P-100", invoice_date=day, supplier_id=supplier,
                      lines=[{"product_id": pid, "quantity": "30", "unit_cost": "5"} for pid in ids])
        sale = post_collective_sale(
            self.conn, sale_type="DISTRIBUTION_RUN", actual_sale_date=day, distributor_id=distributor,
            customer_name="Sample customer",
            lines=[{"product_id": pid, "quantity": qty, "unit_price": "25", "discounted_price": "25"}
                   for pid, qty in zip(ids, ("12", "0.5", "3"))],
        )
        report = build_report(self.conn, "collective_sales_invoice", date_from=day, distributor_id=distributor)
        self.assertEqual(report.title, "Sales Invoice Summary")
        self.assertEqual([row["sale_id"] for row in report.rows], [sale["sale_id"]])
        self.assertEqual(report.rows[0]["quantity_sold"], {"piece": Decimal("12.5"), "set": Decimal("3")})
        self.assertEqual(report.totals["quantity_sold"], report.rows[0]["quantity_sold"])
        self.assertEqual(_display(report.totals["quantity_sold"], "unit_qty"), "12.5 pieces, 3 sets")
        self.assertNotIn("Lines", [col.title for col in report.columns])
        self.assertEqual(report.totals["total_paisa"], sale["grand_total_paisa"])

        # Product units can change after the sale. Reports use the invoiced unit.
        self.conn.execute("UPDATE products SET unit_name='box' WHERE id=?", (ids[0],))
        self.assertEqual(build_report(self.conn, report.key, date_from=day).totals["quantity_sold"],
                         report.totals["quantity_sold"])
        xlsx = export_xlsx(report, self.fixture.root / "invoice-quantity.xlsx")
        with zipfile.ZipFile(xlsx) as archive:
            sheet = archive.read("xl/worksheets/sheet1.xml")
            summary = archive.read("xl/worksheets/sheet2.xml")
            self.assertIn(b"Sales Invoice Summary", sheet)
            self.assertEqual(sheet.count(b"12.5 pieces, 3 sets"), 2)
            self.assertIn(b"12.5 pieces, 3 sets", summary)

    def test_dashboard_kpis_reconcile_to_underlying_report_rows(self):
        financial = financial_snapshot(self.conn)
        stock = inventory_snapshot(self.conn)

        self.assertEqual(
            sum(r["total_paisa"] for r in build_report(self.conn, "collective_sales_invoice").rows),
            financial["total_invoiced_paisa"],
        )
        gross = build_report(self.conn, "collective_gross_profit")
        self.assertEqual(sum(r["profit_effect_paisa"] for r in gross.rows), financial["gross_profit_paisa"])

        expenses = build_report(self.conn, "collective_expenses")
        self.assertEqual(sum(r["amount_paisa"] for r in expenses.rows), financial["total_expenses_paisa"])

        net = build_report(self.conn, "collective_net_profit")
        self.assertEqual(sum(r["profit_effect_paisa"] for r in net.rows), financial["net_business_profit_paisa"])
        self.assertEqual(
            financial["net_business_profit_paisa"],
            financial["gross_profit_paisa"] - financial["total_expenses_paisa"],
        )

        self.assertEqual(
            sum(r["value_paisa"] for r in build_report(self.conn, "collective_stock").rows),
            stock["collective_value_paisa"],
        )
        self.assertEqual(
            sum(r["amount_paisa"] for r in build_report(self.conn, "collective_incoming_stock").rows),
            financial["purchase_received_paisa"],
        )
        self.assertEqual(
            sum(r["amount_paisa"] for r in build_report(self.conn, "collective_purchase_returns").rows),
            financial["purchase_returns_paisa"],
        )
        self.assertEqual(
            sum(r["outstanding_paisa"] for r in build_report(self.conn, "collective_outstanding").rows),
            financial["customer_outstanding_paisa"],
        )
        self.assertEqual(
            sum(r["amount_paisa"] for r in build_report(self.conn, "collective_payments").rows),
            financial["customer_payments_received_paisa"],
        )
        sales_returns = build_report(self.conn, "collective_sales_returns")
        self.assertEqual(
            sum(r["returned_cost_paisa"] for r in sales_returns.rows if r["event"] == "PHYSICAL RETURN"),
            financial["physical_returns_cost_paisa"],
        )
        self.assertEqual(
            sum(r["credit_paisa"] for r in sales_returns.rows if r["event"] == "CREDIT NOTE"),
            financial["credit_notes_issued_paisa"],
        )
        stock_report = build_report(self.conn, "collective_stock")
        self.assertEqual(sum(r["available_qty"] for r in stock_report.rows), stock["total_available_qty"])
        self.assertEqual(sum(r["defective_qty"] for r in stock_report.rows), stock["total_defective_qty"])

    def test_every_dashboard_metric_has_a_dedicated_detail_report(self):
        expected = {
            "total_invoiced", "gross_profit", "expenses", "net_profit", "stock_value",
            "purchase_received", "purchase_returns", "outstanding", "payments_received",
            "sales_returns", "available", "defective", "products", "low", "invoices", "customers", "distributors",
        }
        self.assertEqual(set(DASHBOARD_DETAIL_REPORTS), expected)
        for key in expected:
            with self.subTest(metric=key):
                report = build_dashboard_detail(self.conn, key)
                self.assertEqual(report.metric_key, key)
                self.assertIsNotNone(report.metric_total)
                self.assertTrue(report.rows is not None)

    def test_dashboard_detail_totals_match_snapshot(self):
        financial = financial_snapshot(self.conn)
        stock = inventory_snapshot(self.conn)
        expected = {
            "total_invoiced": financial["total_invoiced_paisa"],
            "gross_profit": financial["gross_profit_paisa"],
            "expenses": financial["total_expenses_paisa"],
            "net_profit": financial["net_business_profit_paisa"],
            "stock_value": stock["collective_value_paisa"],
            "purchase_received": financial["purchase_received_paisa"],
            "purchase_returns": financial["purchase_returns_paisa"],
            "outstanding": financial["customer_outstanding_paisa"],
            "payments_received": financial["customer_payments_received_paisa"],
            "sales_returns": {
                "physical_returns_cost_paisa": financial["physical_returns_cost_paisa"],
                "credit_notes_issued_paisa": financial["credit_notes_issued_paisa"],
            },
            "available": stock["total_available_qty"],
            "defective": stock["total_defective_qty"],
            "products": stock["active_stock_product_count"],
            "low": stock["low_stock_count"],
            "invoices": financial["finalized_invoice_count"],
            "customers": financial["customer_count"],
            "distributors": financial["distributor_count"],
        }
        for key, value in expected.items():
            with self.subTest(metric=key):
                self.assertEqual(build_dashboard_detail(self.conn, key).metric_total, value)

    def test_financial_snapshot_filters_each_activity_by_its_transaction_date(self):
        all_time = financial_snapshot(self.conn)

        sales_day = financial_snapshot(self.conn, date_from="2026-11-21", date_to="2026-11-21")
        self.assertEqual(sales_day["finalized_invoice_count"], 1)
        self.assertEqual(sales_day["total_invoiced_paisa"], 10000)
        self.assertEqual(sales_day["gross_profit_paisa"], 6000)
        self.assertEqual(sales_day["purchase_received_paisa"], 0)

        physical_return_day = financial_snapshot(
            self.conn, date_from="2026-11-22", date_to="2026-11-22"
        )
        self.assertEqual(physical_return_day["finalized_invoice_count"], 0)
        self.assertEqual(physical_return_day["total_invoiced_paisa"], 0)
        self.assertEqual(physical_return_day["physical_returns_cost_paisa"], 1000)
        self.assertEqual(physical_return_day["credit_notes_issued_paisa"], 0)
        self.assertEqual(physical_return_day["gross_profit_paisa"], 0)

        credit_note_day = financial_snapshot(
            self.conn, date_from="2026-11-23", date_to="2026-11-23"
        )
        self.assertEqual(credit_note_day["physical_returns_cost_paisa"], 0)
        self.assertEqual(credit_note_day["credit_notes_issued_paisa"], 1000)
        self.assertEqual(credit_note_day["purchase_returns_paisa"], 500)
        self.assertEqual(credit_note_day["gross_profit_paisa"], -1000)

        expense_day = financial_snapshot(self.conn, date_from="2026-11-24", date_to="2026-11-24")
        self.assertEqual(expense_day["total_expenses_paisa"], 150000)
        self.assertEqual(expense_day["net_business_profit_paisa"], -150000)

        purchase_day = financial_snapshot(self.conn, date_from="2026-11-20", date_to="2026-11-20")
        self.assertEqual(purchase_day["purchase_received_paisa"], 10000)

        # Outstanding is a current balance, not a transaction flow, so it is
        # deliberately identical regardless of the selected reporting period.
        self.assertEqual(
            physical_return_day["customer_outstanding_paisa"],
            all_time["customer_outstanding_paisa"],
        )

    def test_sales_returns_dashboard_metric_shows_physical_returns_and_credits_separately(self):
        all_time = build_dashboard_detail(self.conn, "sales_returns")
        self.assertEqual(all_time.metric_kind, "split_money")
        self.assertEqual(all_time.metric_total, {
            "physical_returns_cost_paisa": 1000,
            "credit_notes_issued_paisa": 1000,
        })
        self.assertEqual(all_time.totals["returned_cost_paisa"], 1000)
        self.assertEqual(all_time.totals["credit_paisa"], 1000)

        return_day = build_dashboard_detail(
            self.conn, "sales_returns", date_from="2026-11-22",
            date_to="2026-11-22", period_label="Custom Date Range",
        )
        self.assertEqual(return_day.metric_total, {
            "physical_returns_cost_paisa": 1000,
            "credit_notes_issued_paisa": 0,
        })
        self.assertEqual(return_day.period_label, "Custom Date Range")
        self.assertEqual(len(return_day.rows), 1)

        combined_period = build_dashboard_detail(
            self.conn, "sales_returns", date_from="2026-11-22",
            date_to="2026-11-23", period_label="Custom Date Range",
        )
        self.assertEqual(combined_period.metric_total, {
            "physical_returns_cost_paisa": 1000,
            "credit_notes_issued_paisa": 1000,
        })
        self.assertEqual(combined_period.totals["returned_cost_paisa"], 1000)
        self.assertEqual(combined_period.totals["credit_paisa"], 1000)

        credit_day = build_dashboard_detail(
            self.conn, "sales_returns", date_from="2026-11-23",
            date_to="2026-11-23", period_label="This Week",
        )
        self.assertEqual(credit_day.metric_total, {
            "physical_returns_cost_paisa": 0,
            "credit_notes_issued_paisa": 1000,
        })
        self.assertEqual(len(credit_day.rows), 1)

    def test_dashboard_detail_uses_period_for_flows_but_keeps_current_position_live(self):
        no_sales_day = build_dashboard_detail(
            self.conn, "total_invoiced", date_from="2026-11-22",
            date_to="2026-11-22", period_label="Today",
        )
        self.assertEqual(no_sales_day.metric_total, 0)
        self.assertEqual(no_sales_day.rows, [])

        current_outstanding = build_dashboard_detail(
            self.conn, "outstanding", date_from="2026-11-22",
            date_to="2026-11-22", period_label="Today",
        )
        self.assertEqual(
            current_outstanding.metric_total,
            financial_snapshot(self.conn)["customer_outstanding_paisa"],
        )
        self.assertTrue(current_outstanding.rows)
        self.assertEqual(current_outstanding.period_label, "Current Position")

    def test_dashboard_period_presets_use_month_to_today_and_monday_to_today(self):
        today = date(2026, 12, 1)
        self.assertEqual(CollectiveDashboard._preset_dates("All Time", today), (None, None))
        self.assertEqual(
            CollectiveDashboard._preset_dates("This Year", today),
            (date(2026, 1, 1), today),
        )
        self.assertEqual(
            CollectiveDashboard._preset_dates("This Month", today),
            (date(2026, 12, 1), date(2026, 12, 1)),
        )
        self.assertEqual(
            CollectiveDashboard._preset_dates("This Week", today),
            (date(2026, 11, 30), date(2026, 12, 1)),
        )
        self.assertEqual(
            CollectiveDashboard._preset_dates("Today", today),
            (date(2026, 12, 1), date(2026, 12, 1)),
        )

    def test_financial_snapshot_rejects_invalid_or_reversed_periods(self):
        with self.assertRaises(ValueError):
            financial_snapshot(self.conn, date_from="2026-13-01")
        with self.assertRaisesRegex(ValueError, "From date must not be after To date"):
            financial_snapshot(self.conn, date_from="2026-11-30", date_to="2026-11-01")

    def test_legacy_payment_is_in_customer_ledger_but_not_new_collective_receipts_kpi(self):
        report = build_report(self.conn, "collective_customer_ledger")
        legacy = [r for r in report.rows if r["event"] == "LEGACY PAYMENT"]
        self.assertTrue(legacy)
        self.assertEqual(sum(r["debit_paisa"] - r["credit_paisa"] for r in report.rows),
                         financial_snapshot(self.conn)["customer_outstanding_paisa"])
        self.assertEqual(financial_snapshot(self.conn)["customer_payments_received_paisa"], 0)

    def test_collective_receipt_report_and_customer_ledger_reconcile(self):
        # Promote the disposable legacy invoice to an assigned invoice only for
        # this test, then exercise the schema-203 immutable payment workflow.
        triggers = [r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='sales'"
        )]
        for name in triggers:
            self.conn.execute('DROP TRIGGER "' + name.replace('"', '""') + '"')
        self.conn.execute("""INSERT INTO distributors
            (id,distributor_name,mobile_number,contact_person,address,is_active,registration_date,notes,created_at,updated_at)
            VALUES('dist-test','Test Distributor','03000000000','Contact','','1','2026-11-01','','now','now')""")
        self.conn.execute("""UPDATE sales SET distributor_id='dist-test',
            distributor_name_snapshot='Test Distributor',distributor_mobile_snapshot='03000000000',
            distributor_attribution_status='ASSIGNED' WHERE id='s1'""")
        self.conn.execute("""INSERT INTO collective_customer_payments
            (id,idempotency_key,payment_date,amount_paisa,allocation_status,payment_method,
             other_method_name,reference_number,remarks,request_fingerprint,created_at)
            VALUES('cp-test','idem-test','2026-11-25',5000,'DRAFT','CASH',NULL,'RCPT-TEST',NULL,'fingerprint','now')""")
        self.conn.execute("""INSERT INTO collective_payment_invoice_allocations
            (id,payment_id,sale_id,amount_allocated_paisa,created_at)
            VALUES('cpa-test','cp-test','s1',5000,'now')""")
        self.conn.execute("UPDATE collective_customer_payments SET allocation_status='ALLOCATED' WHERE id='cp-test'")
        self.conn.commit()

        snapshot = financial_snapshot(self.conn)
        report = build_report(self.conn, "collective_payments")
        self.assertEqual(sum(r["amount_paisa"] for r in report.rows), 5000)
        self.assertEqual(sum(r["allocations_paisa"] for r in report.rows), 5000)
        self.assertEqual(snapshot["customer_payments_received_paisa"], 5000)
        payment_day = financial_snapshot(
            self.conn, date_from="2026-11-25", date_to="2026-11-25"
        )
        self.assertEqual(payment_day["customer_payments_received_paisa"], 5000)
        self.assertEqual(financial_snapshot(
            self.conn, date_from="2026-11-24", date_to="2026-11-24"
        )["customer_payments_received_paisa"], 0)
        self.assertEqual(sum(r["amount_paisa"] for r in build_report(
            self.conn, "collective_payments", customer_id="c1").rows), 5000)
        self.assertEqual(sum(r["amount_paisa"] for r in build_report(
            self.conn, "collective_payments", distributor_id="dist-test").rows), 5000)
        ledger = build_report(self.conn, "collective_customer_ledger")
        self.assertEqual(sum(r["debit_paisa"]-r["credit_paisa"] for r in ledger.rows),
                         snapshot["customer_outstanding_paisa"])

    def test_date_filters_are_applied_to_actual_transaction_dates(self):
        all_rows = build_report(self.conn, "collective_sales_invoice").rows
        self.assertTrue(all_rows)
        selected_date = all_rows[0]["date"]
        filtered = build_report(
            self.conn, "collective_sales_invoice", date_from=selected_date, date_to=selected_date
        )
        self.assertEqual(len(filtered.rows), len(all_rows))
        with self.assertRaises(ValueError):
            build_report(self.conn, "collective_sales_invoice", date_from="2026-12-31", date_to="2026-01-01")

    def test_business_expense_report_supports_category_filter(self):
        report = build_report(self.conn, "collective_expenses", category_id="ec1")
        self.assertEqual(len(report.rows), 1)
        self.assertEqual(report.rows[0]["category"], "Rent")
        self.assertEqual(report.totals["amount_paisa"], 150000)
        self.assertIn("Expense category: Rent", _filters_text(report))

    def test_collective_reports_do_not_expose_investor_breakdowns(self):
        for key in REPORTS:
            report = build_report(self.conn, key)
            headings = " ".join(col.title.lower() for col in report.columns)
            self.assertNotIn("investor", headings, key)
        report = build_report(self.conn, "collective_sales_invoice")
        self.assertIn("Scope: Business records", _filters_text(report))
        self.assertNotIn("Investor scope", _filters_text(report))

    def test_report_filters_use_distributor_not_investor(self):
        self.assertIn("distributor_id", __import__("app.collective_reports", fromlist=["FILTERS"]).FILTERS["collective_sales_invoice"])
        self.assertNotIn("investor_id", __import__("app.collective_reports", fromlist=["FILTERS"]).FILTERS["collective_sales_invoice"])

    def test_all_collective_reports_export_to_valid_pdf_and_excel(self):
        for key in REPORTS:
            with self.subTest(report=key):
                report = build_report(self.conn, key)
                pdf_path = self.fixture.root / f"{key}.pdf"
                xlsx_path = self.fixture.root / f"{key}.xlsx"
                try:
                    export_pdf(report, pdf_path)
                except RuntimeError as exc:
                    self.skipTest(str(exc))
                export_xlsx(report, xlsx_path)
                self.assertGreater(pdf_path.stat().st_size, 100)
                self.assertTrue(zipfile.is_zipfile(xlsx_path))
                with zipfile.ZipFile(xlsx_path) as archive:
                    self.assertIsNone(archive.testzip())
                    self.assertIn("xl/worksheets/sheet1.xml", archive.namelist())

    def test_report_pdf_pagination_is_capped_at_twenty_data_rows(self):
        rows = list(range(47))
        chunks = list(iter_row_chunks(rows))
        self.assertEqual([len(chunk) for chunk in chunks], [20, 20, 7])
        self.assertEqual(MAX_REPORT_ROWS_PER_PAGE, 20)

    def test_desktop_registers_reports_and_clickable_dashboard_details(self):
        desktop = (ROOT / "app" / "collective_desktop.py").read_text(encoding="utf-8")
        ui = (ROOT / "app" / "collective_reports_ui.py").read_text(encoding="utf-8")
        self.assertIn("CollectiveReportsTab", desktop)
        self.assertIn('self.reports = self._add(CollectiveReportsTab, "Reports")', desktop)
        self.assertIn("open_dashboard_detail", desktop)
        self.assertIn("DashboardFigures(body, self._open_detail)", desktop)
        self.assertIn("Back to Dashboard", ui)
        self.assertIn('"This Month"', desktop)
        self.assertIn("sales_returns", desktop)


if __name__ == "__main__":
    unittest.main()
