"""Run Phase 4.4.2 unit tests and optional disposable PostgreSQL integration tests."""
from __future__ import annotations

import sys
import unittest


def main() -> int:
    names = [
        "tests.test_phase4_4_1_cloud_foundation",
        "tests.test_phase4_4_2_postgres_schema",
        "tests.test_phase4_4_2_postgres_integration",
    ]
    suite = unittest.TestSuite()
    loader = unittest.defaultTestLoader
    for name in names:
        suite.addTests(loader.loadTestsFromName(name))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(
        f"\nPHASE 4.4.2 CHECKS: "
        f"{result.testsRun} tests, {len(result.failures)} failures, "
        f"{len(result.errors)} errors, {len(result.skipped)} skipped"
    )
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
