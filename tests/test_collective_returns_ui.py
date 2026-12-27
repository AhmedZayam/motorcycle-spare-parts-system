from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class CollectiveReturnsUITests(unittest.TestCase):
    def test_collective_returns_tab_is_registered_in_collective_desktop(self):
        source = (ROOT / "app" / "collective_desktop.py").read_text(encoding="utf-8")
        self.assertIn("from .collective_returns_ui import CollectiveReturnsTab", source)
        self.assertIn(
            '("returns", "Stock Returns", CollectiveReturnsTab)',
            source,
        )
        self.assertIn("if version != 204:", source)

    def test_returns_workspace_uses_scroll_page_and_binds_after_building_controls(self):
        source = (ROOT / "app" / "collective_returns_ui.py").read_text(encoding="utf-8")
        self.assertIn("class CollectiveReturnsTab(ScrollPage):", source)
        self.assertIn("self.install_content(self.content)", source)
        self.assertLess(source.index("self._build_history()"), source.index("self.install_content(self.content)"))

    def test_financial_credit_is_separate_from_physical_return(self):
        source = (ROOT / "app" / "collective_returns_ui.py").read_text(encoding="utf-8")
        self.assertIn("Stock, payments and the amount due are handled separately.", source)
        self.assertIn("I authorize this financial correction.", source)
        self.assertIn("Record physical return", source)
        self.assertIn("Issue credit note", source)

    def test_manual_unmatched_return_requires_explicit_confirmation(self):
        source = (ROOT / "app" / "collective_returns_ui.py").read_text(encoding="utf-8")
        self.assertIn("self.manual_confirm = tk.BooleanVar(self)", source)
        self.assertIn("manual_confirmed=bool(self.manual_confirm.get())", source)

    def test_collective_returns_module_does_not_import_investor_return_services(self):
        source = (ROOT / "app" / "collective_returns.py").read_text(encoding="utf-8")
        self.assertNotIn("from .returns import", source)
        self.assertNotIn("investor_id", source)
        self.assertIn("collective_sales_return_lines", source)
        self.assertIn("collective_credit_note_lines", source)


if __name__ == "__main__":
    unittest.main()
