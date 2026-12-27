from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
UI_SOURCE = (ROOT / "app" / "collective_data_management_ui.py").read_text(encoding="utf-8")
DESKTOP_SOURCE = (ROOT / "app" / "collective_desktop.py").read_text(encoding="utf-8")
SERVICE_SOURCE = (ROOT / "app" / "collective_data_management.py").read_text(encoding="utf-8")


class CollectiveDataManagementUITests(unittest.TestCase):
    def test_all_three_deletion_operations_are_wired(self):
        self.assertIn('text="Delete selected data"', UI_SOURCE)
        self.assertIn('text="Full Business Reset"', UI_SOURCE)
        self.assertIn('text="Complete Data Erasure"', UI_SOURCE)
        self.assertIn("def delete_selected(self):", UI_SOURCE)
        self.assertIn("def full_reset(self):", UI_SOURCE)
        self.assertIn("def complete_erasure(self):", UI_SOURCE)

    def test_complete_erasure_has_distinct_final_confirmation(self):
        self.assertIn('"ERASE ALL BUSINESS DATA" if complete_erasure', UI_SOURCE)
        self.assertIn("complete_erasure=complete_erasure", UI_SOURCE)

    def test_payment_deletion_category_is_available(self):
        self.assertIn('"customer_payments": "Customer payments and allocations"', SERVICE_SOURCE)
        self.assertIn('"customer_payments": {"collective_customer_payments", "customer_payments"}', SERVICE_SOURCE)

    def test_runtime_footer_uses_the_connected_database_name(self):
        self.assertIn("PRAGMA database_list", DESKTOP_SOURCE)
        self.assertIn("active_database_name", DESKTOP_SOURCE)
        self.assertNotIn(
            'Connected to schema 204 Collective Edition candidate.',
            DESKTOP_SOURCE,
        )

    def test_complete_erasure_warns_that_recovery_backup_is_retained(self):
        self.assertIn("pre-erasure backup is retained outside the live database", SERVICE_SOURCE)
        self.assertIn("encrypted pre-erasure backup for recovery", UI_SOURCE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
