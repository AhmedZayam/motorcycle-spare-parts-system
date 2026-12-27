from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import runtime_paths
from app.auth import create_initial_account, authenticate, has_shop_account


PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = PROJECT_ROOT / "database" / runtime_paths.TEMPLATE_FILENAME


class RuntimePathTests(unittest.TestCase):
    def test_development_database_remains_project_local(self):
        with patch.object(runtime_paths, "is_frozen", return_value=False), \
             patch.object(runtime_paths, "bundle_root", return_value=PROJECT_ROOT):
            self.assertEqual(
                runtime_paths.active_collective_database_path(),
                PROJECT_ROOT / "database" / runtime_paths.DATABASE_FILENAME,
            )


    def test_frozen_bundle_root_uses_pyinstaller_internal_directory(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(runtime_paths, "is_frozen", return_value=True),
            patch.object(runtime_paths.sys, "_MEIPASS", temporary, create=True),
        ):
            self.assertEqual(runtime_paths.bundle_root(), Path(temporary).resolve())

    def test_localappdata_is_the_single_user_data_root(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict("os.environ", {"LOCALAPPDATA": temporary}, clear=False),
        ):
            self.assertEqual(runtime_paths.user_data_dir(), Path(temporary) / "MSPS")

    def test_template_is_resolved_from_the_bundled_resource_directory(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(runtime_paths, "bundle_root", return_value=Path(temporary)),
        ):
            self.assertEqual(
                runtime_paths.template_database_path(),
                Path(temporary) / "database" / runtime_paths.TEMPLATE_FILENAME,
            )

    def test_frozen_database_is_under_local_user_data(self):
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(runtime_paths, "is_frozen", return_value=True), \
             patch.object(runtime_paths, "user_data_dir", return_value=Path(temporary)):
            self.assertEqual(
                runtime_paths.active_collective_database_path(),
                Path(temporary) / runtime_paths.DATABASE_FILENAME,
            )

    def test_clean_template_passes_strict_validation(self):
        runtime_paths._validate_clean_template(TEMPLATE)

    def test_first_launch_copies_clean_template_to_user_data(self):
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(runtime_paths, "is_frozen", return_value=True), \
             patch.object(runtime_paths, "user_data_dir", return_value=Path(temporary)), \
             patch.object(runtime_paths, "bundle_root", return_value=PROJECT_ROOT):
            target = runtime_paths.ensure_collective_database()
            self.assertTrue(target.is_file())
            self.assertEqual(
                hashlib.sha256(target.read_bytes()).hexdigest(),
                hashlib.sha256(TEMPLATE.read_bytes()).hexdigest(),
            )
            with closing(sqlite3.connect(target)) as conn:
                conn.row_factory = sqlite3.Row
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 204)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM shop_user").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM products").fetchone()[0], 0)
                self.assertFalse(has_shop_account(conn))
                create_initial_account(conn, "new-owner", "A secure test password 204!")
                self.assertTrue(has_shop_account(conn))
                self.assertTrue(authenticate(conn, "new-owner", "A secure test password 204!"))

    def test_existing_user_database_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(runtime_paths, "is_frozen", return_value=True), \
             patch.object(runtime_paths, "user_data_dir", return_value=Path(temporary)), \
             patch.object(runtime_paths, "bundle_root", return_value=PROJECT_ROOT):
            target = runtime_paths.ensure_collective_database()
            with closing(sqlite3.connect(target)) as conn:
                conn.execute("PRAGMA user_version=999")
                conn.commit()
            before = target.read_bytes()

            returned = runtime_paths.ensure_collective_database()

            self.assertEqual(returned, target)
            self.assertEqual(target.read_bytes(), before)
            with closing(sqlite3.connect(target)) as conn:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 999)

    def test_development_mode_never_creates_a_missing_database(self):
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(runtime_paths, "is_frozen", return_value=False), \
             patch.object(runtime_paths, "bundle_root", return_value=Path(temporary)):
            with self.assertRaises(runtime_paths.RuntimePathError):
                runtime_paths.ensure_collective_database()
            self.assertFalse(
                (Path(temporary) / "database" / runtime_paths.DATABASE_FILENAME).exists()
            )

    def test_user_data_subfolders_are_consistent(self):
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(runtime_paths, "is_frozen", return_value=True), \
             patch.object(runtime_paths, "user_data_dir", return_value=Path(temporary)):
            self.assertEqual(runtime_paths.data_transfer_directory(), Path(temporary) / "DataTransfer")
            self.assertEqual(runtime_paths.invoices_directory(), Path(temporary) / "Invoices")
            self.assertEqual(runtime_paths.configuration_directory(), Path(temporary) / "Configuration")

        with patch.object(runtime_paths, "is_frozen", return_value=False), \
             patch.object(runtime_paths, "bundle_root", return_value=PROJECT_ROOT):
            self.assertEqual(
                runtime_paths.invoices_directory(),
                PROJECT_ROOT / "reports" / "invoices",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
