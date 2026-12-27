"""Regression tests for the single shared scrolling architecture."""
from __future__ import annotations

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.page_scroll import ScrollPage

ROOT = Path(__file__).resolve().parents[1]


class UniversalScrollUnitTests(unittest.TestCase):
    def setUp(self):
        self.page = ScrollPage.__new__(ScrollPage)
        self.page._wheel_remainder = {}

    def test_windows_and_linux_wheel_steps_remain_predictable(self):
        self.assertEqual(self.page._units(SimpleNamespace(delta=-120, num=None), "page_y", 4), 4)
        self.assertEqual(self.page._units(SimpleNamespace(delta=120, num=None), "page_y", 4), -4)
        self.assertEqual(self.page._units(SimpleNamespace(delta=0, num=4), "page_y", 4), -4)
        self.assertEqual(self.page._units(SimpleNamespace(delta=0, num=5), "page_y", 4), 4)

    def test_high_resolution_trackpad_delta_is_accumulated(self):
        values = [self.page._units(SimpleNamespace(delta=-15, num=None), "page_y", 4)
                  for _ in range(8)]
        self.assertEqual(sum(values), 4)
        self.assertTrue(all(abs(value) <= 1 for value in values))

    def test_x_and_y_trackpad_accumulators_are_independent(self):
        self.page._units(SimpleNamespace(delta=-15, num=None), "page_y", 4)
        self.assertEqual(self.page._units(SimpleNamespace(delta=-30, num=None), "page_x", 4), 1)
        self.assertEqual(self.page._wheel_remainder["page_y"], 0.5)
        self.assertEqual(self.page._wheel_remainder["page_x"], 0.0)

    def test_all_collective_full_page_surfaces_use_shared_scrollpage(self):
        files = {
            "collective_payments_ui.py": "class CollectivePaymentsTab(ScrollPage):",
            "collective_expenses_ui.py": "class CollectiveExpensesTab(ScrollPage):",
            "collective_data_management_ui.py": "class CollectiveDataManagementTab(ScrollPage):",
            "collective_returns_ui.py": "class CollectiveReturnsTab(ScrollPage):",
            "collective_reports_ui.py": "class CollectiveReportsTab(ScrollPage):",
        }
        for filename, marker in files.items():
            source = (ROOT / "app" / filename).read_text(encoding="utf-8")
            self.assertIn(marker, source, filename)

    def test_wheel_events_are_not_bound_globally_per_page(self):
        for path in (ROOT / "app").glob("*.py"):
            source = path.read_text(encoding="utf-8")
            self.assertNotIn('bind_all("<MouseWheel>"', source, path.name)
            self.assertNotIn("bind_all('<MouseWheel>'", source, path.name)
            self.assertNotIn('bind_all("<Button-4>"', source, path.name)
            self.assertNotIn('bind_all("<Button-5>"', source, path.name)

    def test_one_shared_router_uses_a_pre_class_bindtag(self):
        source = (ROOT / "app" / "page_scroll.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        class_names = {node.name for node in tree.body if isinstance(node, ast.ClassDef)}
        self.assertIn("_ScrollRouter", class_names)
        self.assertIn("ScrollPage", class_names)
        self.assertIn("root.bind_class(self.BIND_TAG", source)
        self.assertIn("widget.bindtags", source)
        self.assertIn('root.bind_all("<Map>"', source)
        self.assertIn('root.bind_all("<Unmap>"', source)
        self.assertNotIn('root.bind_all("<Expose>"', source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
