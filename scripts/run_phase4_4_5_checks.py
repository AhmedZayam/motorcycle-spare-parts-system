"""Run the complete Phase 4.4.1-4.4.5 unit and disposable PostgreSQL suite."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def main() -> int:
    names = [
        "tests.test_phase4_4_1_cloud_foundation",
        "tests.test_phase4_4_2_postgres_schema",
        "tests.test_phase4_4_2_postgres_integration",
        "tests.test_phase4_4_3_sync_api",
        "tests.test_phase4_4_3_postgres_integration",
        "tests.test_phase4_4_4_queue",
        "tests.test_phase4_4_4_postgres_integration",
        "tests.test_phase4_4_5_portal_unit",
        "tests.test_phase4_4_5_postgres_integration",
    ]
    suite = unittest.TestSuite()
    loader = unittest.defaultTestLoader
    for name in names:
        suite.addTests(loader.loadTestsFromName(name))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(
        f"\\nPHASE 4.4.5 CHECKS: {result.testsRun} tests, "
        f"{len(result.failures)} failures, {len(result.errors)} errors, "
        f"{len(result.skipped)} skipped"
    )
    if result.skipped:
        print(
            "WARNING: PostgreSQL integration tests were skipped. Set "
            "MSPS_TEST_DATABASE_URL to the disposable msps_cloud_test database. "
            "A run with skips is not complete acceptance."
        )
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
