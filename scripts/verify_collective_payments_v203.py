from __future__ import annotations

"""Read-only verification of the schema-203 collective payment candidate."""
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "database" / "shop_collective_candidate_v203.db"


def main() -> int:
    if not DB.is_file():
        raise SystemExit(f"STOP: Schema-203 candidate not found: {DB}")
    conn = sqlite3.connect(DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version != 203:
            raise SystemExit(f"STOP: Expected schema 203; found {version}.")
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fk_errors = len(conn.execute("PRAGMA foreign_key_check").fetchall())
        if integrity != "ok" or fk_errors:
            raise SystemExit(f"STOP: Integrity={integrity}; foreign-key errors={fk_errors}.")
        recon = conn.execute("""SELECT COUNT(*) total,
            COALESCE(SUM(CASE WHEN passed=0 THEN 1 ELSE 0 END),0) failed
            FROM collective_migration_reconciliation""").fetchone()
        if int(recon["total"]) != 28 or int(recon["failed"]) != 0:
            raise SystemExit(f"STOP: Original migration reconciliation is {recon['total']-recon['failed']}/28.")
        required = ("collective_customer_payments", "collective_payment_invoice_allocations")
        for table in required:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                raise SystemExit(f"STOP: Required table missing: {table}")
        trigger = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' AND name='trg_invoice_cancellation_guard'"
        ).fetchone()
        if not trigger or "collective_payment_invoice_allocations" not in trigger[0]:
            raise SystemExit("STOP: Invoice cancellation does not check collective payment allocations.")
        legacy_payments = int(conn.execute("SELECT COUNT(*) FROM customer_payments").fetchone()[0])
        legacy_allocations = int(conn.execute("SELECT COUNT(*) FROM payment_invoice_allocations").fetchone()[0])
        legacy_investor_allocations = int(conn.execute("SELECT COUNT(*) FROM payment_investor_allocations").fetchone()[0])
        collective_payments = int(conn.execute("SELECT COUNT(*) FROM collective_customer_payments").fetchone()[0])
        collective_allocations = int(conn.execute("SELECT COUNT(*) FROM collective_payment_invoice_allocations").fetchone()[0])
        schema_migration = conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE version=203").fetchone()[0]
        if schema_migration != 1:
            raise SystemExit("STOP: Schema migration record 203 is missing or duplicated.")
        if collective_payments or collective_allocations:
            raise SystemExit("STOP: Fresh schema migration unexpectedly contains new collective payment rows.")
        print("===== COLLECTIVE CUSTOMER PAYMENT CANDIDATE — READ-ONLY VERIFICATION =====")
        print("Database:", DB)
        print("Schema version:", version)
        print("Integrity:", integrity)
        print("Foreign-key errors:", fk_errors)
        print("Original migration reconciliation:", "28/28 passed")
        print("Schema migration 203:", "present")
        print("Legacy customer payment rows preserved:", legacy_payments)
        print("Legacy invoice allocation rows preserved:", legacy_allocations)
        print("Legacy investor allocation rows preserved:", legacy_investor_allocations)
        print("New collective payment rows:", collective_payments)
        print("New collective allocation rows:", collective_allocations)
        print("Invoice cancellation payment guard:", "present")
        print("Read-only verification: PASS")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
