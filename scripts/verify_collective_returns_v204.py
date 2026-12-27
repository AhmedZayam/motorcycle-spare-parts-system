from __future__ import annotations

"""Read-only verification of the schema-204 Collective returns/credits candidate."""

import argparse
from pathlib import Path
import sqlite3

from app.collective_returns import reconcile_collective_returns
from app.legacy_invoice_archive import list_legacy_invoices
from app.collective_inventory import DEFAULT_COLLECTIVE_DB


REQUIRED_TRIGGERS = {
    "trg_collective_sales_return_line_guard",
    "trg_collective_sales_return_condition_guard",
    "trg_collective_return_batch_guard",
    "trg_collective_sales_return_lines_no_update",
    "trg_collective_sales_return_lines_no_delete",
    "trg_collective_credit_note_line_guard",
    "trg_collective_credit_note_lines_no_update",
    "trg_collective_credit_note_lines_no_delete",
}


def verify(db: Path) -> dict:
    db = Path(db).resolve()
    if not db.is_file():
        raise FileNotFoundError(f"Schema-204 candidate not found: {db}")
    conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version != 204:
            raise RuntimeError(f"Expected schema 204; found {version}.")
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if integrity != "ok" or fk_errors:
            raise RuntimeError(
                f"Candidate integrity failed: integrity={integrity}; foreign-key errors={len(fk_errors)}."
            )
        migration_count = int(conn.execute(
            "SELECT COUNT(*) FROM schema_migrations WHERE version=204"
        ).fetchone()[0])
        if migration_count != 1:
            raise RuntimeError("The schema-204 migration record is missing or duplicated.")
        recon = conn.execute(
            """SELECT COUNT(*) total,
                      COALESCE(SUM(CASE WHEN passed=0 THEN 1 ELSE 0 END),0) failed
               FROM collective_migration_reconciliation"""
        ).fetchone()
        if int(recon["total"]) != 28 or int(recon["failed"]) != 0:
            raise RuntimeError("The original 28/28 collective migration reconciliation is not clean.")
        trigger_names = {
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )
        }
        missing = sorted(REQUIRED_TRIGGERS - trigger_names)
        if missing:
            raise RuntimeError("Missing schema-204 integrity triggers: " + ", ".join(missing))

        return_reconciliation = reconcile_collective_returns(conn)
        if return_reconciliation["status"] != "PASS":
            raise RuntimeError(
                "Collective return/credit reconciliation requires review: "
                + "; ".join(return_reconciliation["issues"])
            )
        legacy_count = len(list_legacy_invoices(conn))
        counts = {
            table: int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
            for table in (
                "sales_returns", "collective_sales_return_lines",
                "credit_notes", "collective_credit_note_lines",
                "invoice_cancellations", "collective_customer_payments",
                "collective_payment_invoice_allocations",
            )
        }
        return {
            "database": str(db),
            "schema": version,
            "integrity": integrity,
            "foreign_key_errors": len(fk_errors),
            "migration_204_records": migration_count,
            "migration_reconciliation": f"{int(recon['total'])-int(recon['failed'])}/28",
            "required_triggers": len(REQUIRED_TRIGGERS),
            "legacy_invoice_archive_count": legacy_count,
            "collective_return_credit_reconciliation": return_reconciliation,
            "row_counts": counts,
            "result": "PASS",
        }
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only verification of schema-204 collective returns.")
    parser.add_argument("--db", type=Path, default=DEFAULT_COLLECTIVE_DB)
    args = parser.parse_args()
    result = verify(args.db)
    print("===== COLLECTIVE RETURNS / CREDIT NOTES — READ-ONLY VERIFICATION =====")
    for key in (
        "database", "schema", "integrity", "foreign_key_errors",
        "migration_204_records", "migration_reconciliation",
        "required_triggers", "legacy_invoice_archive_count",
    ):
        print(f"{key}: {result[key]}")
    print("Return/credit reconciliation:", result["collective_return_credit_reconciliation"]["status"])
    for table, count in result["row_counts"].items():
        print(f"{table}: {count}")
    print("RESULT:", result["result"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
