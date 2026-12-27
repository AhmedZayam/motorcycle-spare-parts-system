from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import report_export_preferences as prefs


class ReportExportPreferencesTests(unittest.TestCase):
    def test_reads_existing_legacy_preference_after_path_migration(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            local = root / "Local"
            old_directory = root / "ExistingReports"
            old_directory.mkdir()
            new_config = root / "MSPS" / "Configuration"
            legacy_file = local / "MotorcycleSpareParts" / "export_preferences.json"
            legacy_file.parent.mkdir(parents=True)
            legacy_file.write_text(
                json.dumps({"last_export_directory": str(old_directory)}),
                encoding="utf-8",
            )

            with patch.dict(os.environ, {"LOCALAPPDATA": str(local)}, clear=False), \
                 patch.object(prefs, "configuration_directory", return_value=new_config):
                self.assertEqual(prefs.last_export_directory(), str(old_directory))

    def test_writes_new_preference_to_standard_msps_configuration_folder(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            export_dir = root / "Reports"
            export_dir.mkdir()
            saved_file = export_dir / "sample.pdf"
            saved_file.write_bytes(b"%PDF-test")
            new_config = root / "MSPS" / "Configuration"

            with patch.object(prefs, "configuration_directory", return_value=new_config):
                self.assertTrue(prefs.remember_export_directory(saved_file))

            saved_settings = json.loads(
                (new_config / "export_preferences.json").read_text(encoding="utf-8")
            )
            self.assertEqual(saved_settings["last_export_directory"], str(export_dir.resolve()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
