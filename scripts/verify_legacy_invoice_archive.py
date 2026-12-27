from __future__ import annotations

"""Read-only live verification of the schema-202/203/204 historical invoice archive."""

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.collective_inventory import DEFAULT_COLLECTIVE_DB
from app.legacy_invoice_archive import list_legacy_invoices, legacy_invoice_detail


def main() -> int:
    db = DEFAULT_COLLECTIVE_DB.resolve()
    if not db.is_file():
        raise SystemExit(f"Collective schema-203 database not found: {db}")

    conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (202, 203, 204):
            raise SystemExit(f"Expected schema 202, 203 or 204; found {version}.")

        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()

        raw_count = conn.execute("""
            SELECT COUNT(*) FROM sales
            WHERE status IN ('FINALIZED','CANCELLED')
              AND distributor_attribution_status='LEGACY_UNASSIGNED'
              AND distributor_id IS NULL
        """).fetchone()[0]

        archive_rows = list_legacy_invoices(conn, limit=2000)

        totals = {
            "items": 0,
            "investor_allocations": 0,
            "investor_balances": 0,
            "payments": 0,
            "payment_investor_splits": 0,
            "returns": 0,
            "return_lines": 0,
            "credit_notes": 0,
            "credit_note_lines": 0,
            "fifo_consumptions": 0,
        }
        review_count = 0

        print("===== LEGACY INVOICE ARCHIVE — READ-ONLY VERIFICATION =====")
        print("Schema version:", version)
        print("Integrity:", integrity)
        print("Foreign-key errors:", len(fk_errors))
        print("Raw legacy invoice count:", raw_count)
        print("Archive list count:", len(archive_rows))
        print("\nINVOICE REGISTER")

        for row in archive_rows:
            detail = legacy_invoice_detail(conn, row["id"])
            totals["items"] += len(detail["items"])
            totals["investor_allocations"] += len(detail["investor_allocations"])
            totals["investor_balances"] += len(detail["investor_balances"])
            totals["payments"] += len(detail["payments"])
            totals["payment_investor_splits"] += len(detail["payment_investor_allocations"])
            totals["returns"] += len({
                r["return_id"] for r in detail["returns"] if r["return_id"]
            })
            totals["return_lines"] += len([
                r for r in detail["returns"] if r["return_line_id"]
            ])
            totals["credit_notes"] += len({
                r["credit_note_id"] for r in detail["credit_notes"] if r["credit_note_id"]
            })
            totals["credit_note_lines"] += len([
                r for r in detail["credit_notes"] if r["credit_note_line_id"]
            ])
            totals["fifo_consumptions"] += len(detail["fifo_consumptions"])

            if row["archive_status"] != "OK":
                review_count += 1

            print(
                f"{row['invoice_number']} | {row['actual_sale_date']} | "
                f"{row['status']} | Total PKR {int(row['grand_total_paisa'])/100:,.2f} | "
                f"Items {row['item_count']} | Investor splits {row['investor_allocation_count']} | "
                f"Payments {row['payment_count']} | Returns {row['return_count']} | "
                f"Credit notes {row['credit_note_count']} | {row['archive_status']}"
            )

        print("\nPRESERVED HISTORICAL DETAIL COUNTS")
        for key, value in totals.items():
            print(f"{key.replace('_', ' ').title()}: {value}")

        passed = (
            integrity == "ok"
            and len(fk_errors) == 0
            and raw_count == len(archive_rows)
            and review_count == 0
        )
        print("\nInvoices requiring review:", review_count)
        print("Database writes performed: 0")
        print("FINAL RESULT:", "PASS" if passed else "REVIEW REQUIRED")

        if not passed:
            return 2
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
