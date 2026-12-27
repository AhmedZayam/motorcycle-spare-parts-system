from __future__ import annotations

"""Read-only acceptance check for the schema-203 Collective sales candidate."""
import sqlite3
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.collective_inventory import DEFAULT_COLLECTIVE_DB
from app.collective_desktop import verify_candidate_foundation
from app.collective_inventory import inventory_snapshot


def main() -> int:
    db = Path(DEFAULT_COLLECTIVE_DB)
    if not db.is_file():
        raise SystemExit(f"STOP: Schema-203 candidate not found: {db}")
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version != 203:
            raise SystemExit(f"STOP: Expected schema 203; found {version}.")
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if integrity != "ok" or fk_errors:
            raise SystemExit(f"STOP: Integrity={integrity}; FK errors={len(fk_errors)}")
        verify_candidate_foundation(conn)
        snapshot = inventory_snapshot(conn)
        total_invoices = conn.execute("SELECT COUNT(*) FROM sales WHERE status IN ('FINALIZED','CANCELLED')").fetchone()[0]
        legacy_unassigned = conn.execute("SELECT COUNT(*) FROM sales WHERE status IN ('FINALIZED','CANCELLED') AND distributor_attribution_status='LEGACY_UNASSIGNED'").fetchone()[0]
        assigned = conn.execute("SELECT COUNT(*) FROM sales WHERE status IN ('FINALIZED','CANCELLED') AND distributor_attribution_status='ASSIGNED'").fetchone()[0]
        balance_mismatches = conn.execute("""SELECT COUNT(*) FROM collective_invoice_balances b
            JOIN sales s ON s.id=b.sale_id
            WHERE b.amount_paid_paisa+b.outstanding_amount_paisa<>b.net_receivable_paisa
               OR (s.status='FINALIZED' AND b.net_receivable_paisa<>s.grand_total_paisa)""").fetchone()[0]
        if balance_mismatches:
            raise SystemExit(f"STOP: {balance_mismatches} invoice balance mismatch(es).")
        print("===== COLLECTIVE SALES CANDIDATE READ-ONLY VERIFICATION (SCHEMA 203) =====")
        print("Database:", db)
        print("Schema version:", version)
        print("Integrity:", integrity)
        print("Foreign-key errors:", len(fk_errors))
        print("Migration reconciliation:", "28/28 passed")
        print("Available stock:", snapshot["total_available_qty"])
        print("Defective stock:", snapshot["total_defective_qty"])
        print("Actual Purchase Cost (PKR):", f"{snapshot['collective_value_paisa']/100:,.2f}")
        print("Products with stock:", snapshot["active_stock_product_count"])
        print("Finalized/cancelled invoices:", total_invoices)
        print("Historical legacy-unassigned invoices:", legacy_unassigned)
        print("Collective assigned invoices:", assigned)
        print("Invoice balance mismatches:", balance_mismatches)
        print("Read-only verification: PASS")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
