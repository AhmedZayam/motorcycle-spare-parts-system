"""Dashboard filter and layout checks on a disposable, populated schema-204 database."""
from __future__ import annotations

from contextlib import closing
from datetime import date, timedelta
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import tkinter as tk
from tkinter import font, ttk
import unittest
from unittest.mock import patch

from app.collective_dashboard_ui import CUSTOM, LOSS
from app.collective_desktop import CollectiveDesktop
from app.collective_expenses import add_collective_expense, add_collective_expense_category
from app.collective_inventory import receive_stock, save_distributor
from app.collective_master import save_customer, save_product
from app.collective_reports import PERIOD_DASHBOARD_METRICS
from app.collective_sales import post_collective_sale
from app.runtime_paths import template_database_path
from scripts.money import format_pkr
from tests.ui_wait import wait_loaded


class DashboardUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.name != "nt" and sys.platform != "darwin" and not os.getenv("DISPLAY"):
            raise unittest.SkipTest("The dashboard checks require a graphical display.")
        folder = tempfile.TemporaryDirectory(prefix="MSPS_Dashboard_Test_")
        cls.addClassCleanup(folder.cleanup)
        data = Path(folder.name)
        settings = patch.dict(os.environ, {"LOCALAPPDATA": str(data), "APPDATA": str(data)})
        settings.start()
        cls.addClassCleanup(settings.stop)
        conn = cls.conn = sqlite3.connect(data / "test.db")
        cls.addClassCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        with closing(sqlite3.connect(template_database_path().as_uri() + "?mode=ro", uri=True)) as template:
            template.backup(conn)
        conn.execute("PRAGMA foreign_keys=ON")

        cls.today = date.today()
        cls.earlier = cls.today.replace(day=1) - timedelta(days=1)
        product = save_product(conn, sku="CF-001", name="Carburetor filter",
                               unit="piece", selling_price="500.00", minimum_qty="5")
        customer = save_customer(conn, name="Sample customer")
        distributor = save_distributor(conn, name="Sample distributor", mobile="03000000000")
        receive_stock(conn, invoice_number="IN-01", invoice_date=cls.earlier.isoformat(),
                      supplier_id=None, lines=[{"product_id": product, "quantity": "10", "unit_cost": "300"}])
        for day, quantity in ((cls.earlier, "4"), (cls.today, "2")):
            post_collective_sale(
                conn, sale_type="DISTRIBUTION_RUN", actual_sale_date=day.isoformat(),
                customer_id=customer, customer_name="Sample customer", distributor_id=distributor,
                lines=[{"product_id": product, "quantity": quantity, "unit_price": "500", "discounted_price": "500"}],
            )
        category = add_collective_expense_category(conn, "Delivery")
        add_collective_expense(conn, expense_date=cls.today.isoformat(), category_id=category,
                               description="Sample expense", amount="600")
        cls.errors = []
        app = cls.app = CollectiveDesktop(conn)
        cls.addClassCleanup(app.destroy)
        app.report_callback_exception = lambda typ, value, tb: cls.errors.append(str(value))
        cls.tab = wait_loaded(app, app.dashboard)

    def setUp(self):
        self.app.geometry("1250x820")
        self.app.tabs.select(self.app.dashboard)
        self.app.update()
        self.tab.filters.close(focus=False)
        self.tab.refresh(period="This Month")
        self.tab.canvas.yview_moveto(0)
        self.writes = self.conn.total_changes

    def tearDown(self):
        self.assertEqual(self.errors, [])
        self.assertEqual(self.conn.total_changes, self.writes)
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def choose(self, option):
        self.tab.filters.button.invoke()
        self.tab.filters.options[option].invoke()
        self.app.update()

    def test_headline_cards_and_category_membership(self):
        figures = self.tab.figures
        self.assertEqual(tuple(figures.cards), ("total_invoiced", "net_profit", "outstanding", "stock_value"))
        groups = {
            "Financial Summary": {"gross_profit", "expenses", "payments_received", "sales_returns"},
            "Inventory Summary": {"purchase_received", "purchase_returns", "available", "defective", "products", "low"},
            "Business Overview": {"invoices", "customers", "distributors"},
        }
        self.assertEqual(set(figures.sections), set(groups))
        for section, keys in groups.items():
            displayed = {key for key, links in figures.rows.items()
                         if all(link.master is figures.sections[section] for link in links)}
            self.assertEqual(displayed, keys)
        self.assertEqual(len(figures.rows["sales_returns"]), 2)
        self.assertEqual(len(figures.metrics), 17)
        smallest_card_font = min(font.Font(root=self.app, font=card.value["font"])["size"]
                                 for card in figures.cards.values())
        self.assertGreater(smallest_card_font, 10)
        self.assertEqual(figures.cards["net_profit"].value["fg"], LOSS)
        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)
        self.assertFalse(any(isinstance(w, ttk.Treeview) for w in descendants(self.tab)))

    def test_presets_change_activity_and_leave_current_balances_live(self):
        filters = self.tab.filters
        self.assertFalse(filters.panel.winfo_ismapped())
        self.assertFalse(filters.custom.winfo_ismapped())
        self.assertEqual(self.tab.current_period_label, "This Month")
        self.assertEqual(filters.button["text"], "This Month")
        self.assertEqual(self.tab.metrics["total_invoiced"].get(), "Rs. 1,000.00")
        current = {key: value.get() for key, value in self.tab.metrics.items()
                   if key not in PERIOD_DASHBOARD_METRICS}
        for period, start in (
            ("This Year", self.today.replace(month=1, day=1)),
            ("Today", self.today), ("This Week", self.today - timedelta(days=self.today.weekday())),
            ("All Time", None), ("This Month", self.today.replace(day=1)),
        ):
            with self.subTest(period=period):
                self.choose(period)
                self.assertEqual(self.tab.current_period, {
                    "date_from": start.isoformat() if start else None,
                    "date_to": self.today.isoformat() if start else None,
                })
                self.assertFalse(filters.panel.winfo_ismapped())
                self.assertEqual(filters.button["text"], period)
                self.assertEqual({key: self.tab.metrics[key].get() for key in current}, current)
        self.choose("All Time")
        self.assertEqual(self.tab.metrics["total_invoiced"].get(), "Rs. 3,000.00")
        self.assertNotEqual(self.tab.figures.cards["net_profit"].value["fg"], LOSS)

    def test_custom_range_stays_in_filter_and_can_be_applied_or_cancelled(self):
        filters = self.tab.filters
        self.choose(CUSTOM)
        self.assertTrue(filters.panel.winfo_ismapped())
        self.assertTrue(filters.custom.winfo_ismapped())
        self.assertIs(filters.custom.master, filters.panel)
        for picker, day in ((filters.start, self.today), (filters.end, self.earlier)):
            picker.delete(0, "end")
            picker.insert(0, day.isoformat())
        with patch("app.shop_dialogs.showwarning") as warn:
            filters.apply_button.invoke()
            warn.assert_called_once()
        self.assertEqual(self.tab.current_period_label, "This Month")
        self.assertTrue(filters.custom.winfo_ismapped())

        filters.start.button.invoke()
        self.app.update()
        self.assertTrue(filters.start._popup.winfo_exists())
        filters.start._choose(self.earlier)
        filters.apply_button.invoke()
        self.app.update()
        self.assertFalse(filters.panel.winfo_ismapped())
        self.assertEqual(filters.button["text"], "Custom dates")
        self.assertTrue(self.earlier.isoformat() in self.tab.current_period_label)
        self.assertEqual(self.tab.metrics["total_invoiced"].get(), "Rs. 2,000.00")
        self.assertEqual(self.tab.metrics["expenses"].get(), "Rs. 0.00")
        filters.button.invoke()
        filters.start.delete(0, "end")
        filters.close()
        filters.button.invoke()
        self.assertEqual(filters.start.get(), self.earlier.isoformat())
        filters.close()

    def test_every_figure_opens_the_same_filtered_details_and_low_stock_has_rows(self):
        self.choose("Today")
        figures = self.tab.figures
        links = [(key, card) for key, card in figures.cards.items()]
        links.extend((key, row) for key, rows in figures.rows.items() for row in rows)
        for key, link in links:
            with self.subTest(metric=key, row=link.title["text"]):
                self.app.tabs.select(self.app.dashboard)
                self.app.update()
                link.value.event_generate("<Button-1>")
                details_slot = self.app.dashboard_details
                self.assertEqual(self.app.tabs.select(), str(details_slot))
                details = wait_loaded(self.app, details_slot)
                report = details.report
                self.assertEqual(report.metric_key, key)
                if key in PERIOD_DASHBOARD_METRICS:
                    self.assertEqual(report.period_label, "Today")
                    self.assertEqual(report.filters["date_from"], self.today.isoformat())
                    self.assertEqual(report.filters["date_to"], self.today.isoformat())
                else:
                    self.assertEqual(report.period_label, "Current Position")
                if report.metric_kind == "money":
                    self.assertEqual(figures.metrics[key].get(), format_pkr(report.metric_total))
                elif report.metric_kind == "count":
                    self.assertEqual(int(figures.metrics[key].get()), report.metric_total)
                if key == "low":
                    self.assertEqual(len(report.rows), 1)
        details.back_to_dashboard()
        self.assertEqual(self.app.tabs.select(), str(self.app.dashboard))

    def test_resize_uses_viewport_width_without_horizontal_overflow(self):
        for width, height in ((1250, 820), (900, 620), (1250, 820)):
            with self.subTest(width=width):
                self.app.geometry(f"{width}x{height}")
                self.app.update()
                self.tab._cancel_layout()
                self.tab._layout()
                self.app.update()
                self.assertEqual(self.tab.canvas.xview(), (0.0, 1.0))
                self.assertTrue(all(panel.winfo_ismapped() for panel in self.tab.figures.sections.values()))
                self.assertTrue(all(card.value.winfo_ismapped() for card in self.tab.figures.cards.values()))


if __name__ == "__main__":
    unittest.main()
