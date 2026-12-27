"""Products regressions. Each test uses a fresh in-memory copy of the blank template."""
from __future__ import annotations

from contextlib import closing
import os
import sqlite3
import sys
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app.collective_desktop import CollectiveMasterTab
from app.collective_master import (
    list_products, product_model_ids, product_model_labels,
    save_motorcycle_model, save_product,
)
from app.collective_sales import models_for_sale
from app.collective_theme import apply_collective_theme
from app.runtime_paths import template_database_path


def blank_connection():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    uri = template_database_path().resolve(strict=True).as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as source:
        source.backup(conn)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


class _ProductsCase(unittest.TestCase):
    def setUp(self):
        self.conn = blank_connection()
        self.addCleanup(self.conn.close)

    def model(self, make, name, year=""):
        return save_motorcycle_model(self.conn, make=make, model=name, year=year)

    def part(self, sku, ids=(), **options):
        return save_product(self.conn, sku=sku, name="Carburetor filter", unit="piece",
                            selling_price="350.75", minimum_qty="4.5", model_ids=ids, **options)


class ProductLookupTests(_ProductsCase):
    def test_search_one_model_returns_all_models_for_only_its_product(self):
        yamaha = self.model("Yamaha", "YBR 125")
        honda = self.model("Honda", "CD 70", "2024")
        first = self.part("CF-001", [yamaha, honda])
        second = self.part("CF-002", [yamaha])
        no_models = self.part("CF-003", active=False)
        for query in ("Honda", "CD 70", "2024", "honda cd 70", "Honda CD 70 (2024)"):
            self.assertEqual([r["id"] for r in list_products(self.conn, query)], [first])
        self.assertEqual(product_model_labels(self.conn, [second, first, no_models]), {
            first: ["Honda CD 70 (2024)", "Yamaha YBR 125"],
            second: ["Yamaha YBR 125"], no_models: [],
        })

    def test_lookup_batches_large_catalogue_without_writes(self):
        honda = self.model("Honda", "CG 125")
        first = self.part("CF-001", [honda])
        last = self.part("CF-002", [honda])
        start = self.conn.total_changes
        self.assertEqual(product_model_labels(self.conn, []), {})
        statements = []
        self.conn.set_trace_callback(statements.append)
        results = product_model_labels(self.conn, [first, *map(str, range(1000)), last])
        self.conn.set_trace_callback(None)
        self.assertEqual(len(statements), 2)
        self.assertEqual(results[first], ["Honda CG 125"])
        self.assertEqual(results[last], results[first])
        self.assertEqual(len(results), 1002)
        self.assertEqual(start, self.conn.total_changes)


class ProductsPageTests(_ProductsCase):
    @classmethod
    def setUpClass(cls):
        if os.name != "nt" and not os.environ.get("DISPLAY") and sys.platform != "darwin":
            raise unittest.SkipTest("A graphical display is required for the Products page checks.")
        cls.root = tk.Tk()
        cls.addClassCleanup(cls.root.destroy)
        apply_collective_theme(cls.root)

    def setUp(self):
        super().setUp()
        self.root.geometry("1160x820+0+0")
        self.errors = []
        self.root.report_callback_exception = lambda typ, exc, tb: self.errors.append(str(exc))
        self.app = SimpleNamespace(conn=self.conn, status=tk.StringVar(master=self.root),
                                   refresh_all=Mock())
        self.tab = CollectiveMasterTab(self.root, self.app, "products")
        self.addCleanup(self.tab.destroy)
        self.tab.pack(fill="both", expand=True)
        self.root.update()

    def tearDown(self):
        self.root.update()
        self.assertEqual(self.errors, [])
        self.assertEqual(self.conn.execute("PRAGMA user_version").fetchone()[0], 204)
        self.assertEqual(self.conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def fill(self, code="CF-001", unit="set"):
        for field, value in dict(sku=code, name="Carburetor filter", unit=unit,
                                 price="455.25", minimum="2.5").items():
            entry = self.tab.entries[field]
            entry.delete(0, "end")
            entry.insert(0, value)

    def click(self, y=12):
        self.tab.tree.canvas.event_generate("<Button-1>", x=20, y=y)
        self.root.update()

    def cell(self, key, row=0):
        canvas = self.tab.tree.canvas
        return canvas.itemcget(canvas.find_withtag(key)[row], "text")

    def test_explanations_and_free_form_unit(self):
        def labels(node):
            for child in node.winfo_children():
                if isinstance(child, ttk.Label):
                    yield str(child.cget("text"))
                yield from labels(child)
        text = " ".join(labels(self.tab.body))
        for phrase in ("receiving stock", "invoice", "Product code (SKU)", "CF-001",
                       "Unit (piece, set, carton", "No models yet"):
            self.assertIn(phrase, text)
        self.assertIn("carton", self.tab.entries["unit"]["values"])
        self.fill(unit="bundle of six")
        self.tab.save_new()
        self.click()
        self.assertEqual(self.tab.entries["unit"].get(), "bundle of six")
        self.assertEqual(self.cell("models"), "None selected")
        self.assertEqual(self.cell("price"), "Rs. 455.25")
        self.assertEqual(self.cell("minimum"), "2.5")

    def test_add_model_keeps_previous_checks_and_cancel_does_nothing(self):
        self.fill()
        with patch("app.shop_dialogs.askstring", side_effect=[
            "Yamaha", "YBR 125", "", "Honda", "CD 70", "2024", None
        ]):
            self.tab.add_model()
            self.tab.add_model()
            self.tab.add_model()
        self.root.update()
        models = self.tab.models
        self.assertEqual(len(models.selected_ids()), 2)
        self.assertEqual(models.count.get(), "2 selected")
        self.assertTrue(all(isinstance(button, tk.Checkbutton) for button in models.buttons.values()))
        self.tab.save_new()
        self.assertEqual(self.cell("models").replace("\n", ", "), "Honda CD 70 (2024), Yamaha YBR 125")
        self.assertEqual(models.selected_ids(), [])
        self.assertEqual(models.count.get(), "0 selected")

    def test_create_reopen_edit_and_clear_preserve_model_ids(self):
        a, b, c = self.model("Yamaha", "YBR 125"), self.model("Honda", "CD 70"), self.model("Honda", "CG 125")
        self.tab.refresh_models()
        self.fill()
        for ident in (a, c):
            self.tab.models.buttons[ident].invoke()
        self.tab.save_new()
        key = list_products(self.conn)[0]["id"]
        self.assertEqual(set(product_model_ids(self.conn, key)), {a, c})
        self.assertEqual(self.tab.tree.selection(), ())
        self.click()
        self.assertEqual(set(self.tab.models.selected_ids()), {a, c})
        self.tab.models.buttons[a].invoke()
        self.tab.models.buttons[b].invoke()
        self.tab.active.set(False)
        self.tab.update()
        self.assertEqual([r["id"] for r in list_products(self.conn)], [key])
        self.assertEqual({r["id"] for r in models_for_sale(self.conn, key)}, {b, c})
        self.assertEqual(self.cell("status"), "Inactive")
        self.click()
        self.assertEqual(set(self.tab.models.selected_ids()), {b, c})
        self.assertFalse(self.tab.active.get())
        self.tab.clear()
        self.assertEqual(self.tab.models.selected_ids(), [])
        self.assertTrue(self.tab.active.get())
        self.assertFalse(any(e.get() for e in self.tab.entries.values()))
        self.assertEqual(self.tab.tree.selection(), ())

    def test_existing_records_search_and_selection_are_read_only(self):
        honda, suzuki = self.model("Honda", "CG 125"), self.model("Suzuki", "GS 150")
        first = self.part("CF-001", [honda, suzuki])
        second = self.part("CF-002", [suzuki])
        start = self.conn.total_changes
        self.tab.search.insert(0, "Honda CG 125")
        self.tab.refresh()
        self.assertEqual(list(self.tab.records), [first])
        self.assertIn("Suzuki GS 150", self.cell("models"))
        self.click()
        self.assertEqual(set(self.tab.models.selected_ids()), {honda, suzuki})
        self.tab.search.delete(0, "end")
        self.tab.search.insert(0, "CF-002")
        self.tab.refresh()
        with patch("app.shop_dialogs.showinfo") as info:
            self.tab.update()
            info.assert_called_once()
        self.assertEqual(self.tab.tree.selection(), ())
        self.click()
        self.assertEqual(self.tab.current_id, second)
        self.assertEqual(self.tab.models.selected_ids(), [suzuki])
        self.assertEqual(start, self.conn.total_changes)

    def test_failed_save_keeps_draft_and_checkbox_selections(self):
        first = self.part("CF-001")
        honda = self.model("Honda", "CD 70")
        self.tab.refresh_models()
        self.tab.models.buttons[honda].invoke()
        self.fill()
        with patch("app.shop_dialogs.showerror") as error:
            self.tab.save_new()
            error.assert_called_once()
        self.assertEqual(self.tab.models.selected_ids(), [honda])
        self.assertEqual(self.tab.entries["sku"].get(), "CF-001")
        self.assertEqual(product_model_ids(self.conn, first), [])

    def test_all_labels_wrap_without_overlap_and_lower_line_selects_same_product(self):
        ids = [self.model("Honda", f"Model-{i:02d}", "2026") for i in range(18)]
        ids.append(self.model("Yamaha", "W" * 88))
        first = self.part("CF-001", ids)
        self.part("CF-002")
        self.tab.refresh()
        table = self.tab.tree
        heights = []
        for size in ("900x620", "1250x820", "900x620"):
            self.root.geometry(size + "+0+0")
            self.root.update()
            text = self.cell("models")
            self.assertIn("\n", text)
            for label in product_model_labels(self.conn, [first])[first]:
                self.assertEqual(text.count(label), 1)
            box = table.canvas.bbox(table.canvas.find_withtag("models")[0])
            heights.append(box[3] - box[1])
            self.assertLess(box[3], table.canvas.bbox("row1")[1])
            self.assertLess(box[2], table.canvas.bbox("unit")[0])
            self.assertEqual(self.cell("models", 1), "None selected")
        self.assertGreater(heights[0], heights[1])
        self.assertEqual(heights[0], heights[2])
        table.canvas.yview_moveto(0)
        self.click(y=table._line * 3)
        self.assertEqual(self.tab.current_id, first)
        self.assertEqual(set(self.tab.models.selected_ids()), set(ids))

    def test_checklist_scroll_and_keyboard_table_navigation(self):
        ids = [self.model("Honda", f"Model {n:02d}") for n in range(40)]
        for n in range(40):
            self.part(f"CF-{n:03d}", [ids[n]])
        self.tab.refresh_models()
        self.tab.refresh()
        self.root.update()
        self.assertLess(self.tab.models.canvas.yview()[1], 1)
        self.tab.models.buttons[ids[0]].event_generate("<MouseWheel>", delta=-120)
        self.root.update()
        self.assertGreater(self.tab.models.canvas.yview()[0], 0)
        canvas = self.tab.tree.canvas
        canvas.focus_force()
        self.root.update()
        for key, sku in [("End", "CF-039"), ("Up", "CF-038"), ("Home", "CF-000"), ("Down", "CF-001")]:
            canvas.event_generate("<KeyPress-" + key + ">")
            self.root.update()
            self.assertEqual(self.tab.entries["sku"].get(), sku)
            self.assertEqual(self.tab.models.selected_ids(), [ids[int(sku[3:])]])

    def test_large_table_draws_only_visible_rows_and_reaches_last_row(self):
        table = self.tab.tree
        total = 2500
        table.set_rows([
            (f"part-{i}", (f"CF-{i:04d}", "Carburetor filter",
                            ["Atlas Honda Motorcycle Model", "Suzuki GD 110"], "piece", "Rs. 25.00", "1", "Active"))
            for i in range(total)
        ])
        self.root.update()
        canvas = table.canvas
        self.assertLess(len(canvas.find_all()), 250)
        self.assertTrue(canvas.find_withtag("row0"))
        self.assertFalse(canvas.find_withtag(f"row{total - 1}"))
        canvas.focus_force()
        self.root.update()
        canvas.event_generate("<KeyPress-End>")
        self.root.update()
        self.assertEqual(table.selection(), (f"part-{total - 1}",))
        self.assertTrue(canvas.find_withtag(f"row{total - 1}"))
        self.assertFalse(canvas.find_withtag("row0"))
        canvas.yview_moveto(0)
        self.root.update()
        self.assertTrue(canvas.find_withtag("row0"))
        self.assertLess(len(canvas.find_all()), 250)

    def test_dragging_a_column_rewraps_the_selected_product(self):
        models = [self.model("Honda", f"Model {n:02d}") for n in range(12)]
        key = self.part("CF-001", models)
        self.tab.refresh()
        self.click()
        table = self.tab.tree
        right = table._edges[2]
        before = table._tops[1]
        table.header.event_generate("<Button-1>", x=right, y=8)
        table.header.event_generate("<B1-Motion>", x=right - 190, y=8)
        table.header.event_generate("<ButtonRelease-1>", x=right - 190, y=8)
        self.root.update()
        self.assertLess(table._edges[2], right)
        self.assertGreaterEqual(table._tops[1], before)
        self.assertEqual(table.selection(), (key,))
        self.assertEqual(self.cell("models").count("Honda"), 12)


if __name__ == "__main__":
    unittest.main()
