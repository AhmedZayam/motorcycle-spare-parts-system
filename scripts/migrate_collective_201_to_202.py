from __future__ import annotations

"""Create a separate schema-202 Collective Edition sales candidate.

The schema-201 candidate is opened read-only and never modified. A new v202
file is built using SQLite's backup API, upgraded transactionally, and checked
for integrity, foreign keys, and the original 28 migration reconciliations.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT / "database" / "shop_collective_candidate.db"
DEFAULT_OUTPUT = ROOT / "database" / "shop_collective_candidate_v202.db"
TARGET_VERSION = 202


class UpgradeError(RuntimeError):
    pass


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _integrity(conn: sqlite3.Connection) -> tuple[str, int]:
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    fk_errors = len(conn.execute("PRAGMA foreign_key_check").fetchall())
    return integrity, fk_errors


def _create_sales_guards(conn: sqlite3.Connection) -> None:
    # The v1.1 guard requires per-investor sale allocations. Collective Edition
    # replaces it with validation against collective FIFO and line-financial ledgers.
    conn.execute("DROP TRIGGER IF EXISTS trg_sale_finalize_guard")

    conn.execute("""
    CREATE TRIGGER trg_collective_sale_finalize_guard
    BEFORE UPDATE OF status ON sales
    WHEN OLD.status='DRAFT' AND NEW.status='FINALIZED'
    BEGIN
      SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM sale_items WHERE sale_id=NEW.id
      ) THEN RAISE(ABORT,'An invoice must contain at least one product line.') END;

      SELECT CASE WHEN EXISTS (
        SELECT 1 FROM sale_items si
        WHERE si.sale_id=NEW.id
          AND ABS(si.quantity-COALESCE((
            SELECT SUM(fc.quantity_consumed)
            FROM collective_fifo_consumptions fc
            WHERE fc.sale_item_id=si.id
          ),0))>0.000001
      ) THEN RAISE(ABORT,'Every invoice line must have complete collective FIFO consumption.') END;

      SELECT CASE WHEN EXISTS (
        SELECT 1 FROM sale_items si
        LEFT JOIN collective_sale_item_financials f ON f.sale_item_id=si.id
        WHERE si.sale_id=NEW.id AND f.sale_item_id IS NULL
      ) THEN RAISE(ABORT,'Every invoice line must have collective financial details.') END;

      SELECT CASE WHEN NEW.subtotal_paisa <> COALESCE((
        SELECT SUM(gross_amount_paisa) FROM sale_items WHERE sale_id=NEW.id
      ),0) THEN RAISE(ABORT,'Invoice subtotal does not match its product lines.') END;

      SELECT CASE WHEN NEW.item_discount_total_paisa <> COALESCE((
        SELECT SUM(item_discount_amount_paisa) FROM sale_items WHERE sale_id=NEW.id
      ),0) THEN RAISE(ABORT,'Invoice item discount total does not match its product lines.') END;

      SELECT CASE WHEN NEW.invoice_discount_total_paisa <> COALESCE((
        SELECT SUM(f.allocated_invoice_discount_paisa)
        FROM collective_sale_item_financials f
        JOIN sale_items si ON si.id=f.sale_item_id
        WHERE si.sale_id=NEW.id
      ),0) THEN RAISE(ABORT,'Invoice discount is not fully allocated among product lines.') END;

      SELECT CASE WHEN EXISTS (
        SELECT 1 FROM sale_items si
        JOIN collective_sale_item_financials f ON f.sale_item_id=si.id
        WHERE si.sale_id=NEW.id AND
          (f.net_sales_revenue_paisa <> si.line_net_before_invoice_discount_paisa-f.allocated_invoice_discount_paisa
           OR f.fifo_cogs_paisa <> COALESCE((
             SELECT SUM(fc.total_cost_paisa) FROM collective_fifo_consumptions fc
             WHERE fc.sale_item_id=si.id
           ),0))
      ) THEN RAISE(ABORT,'Collective line revenue or FIFO cost does not reconcile.') END;

      SELECT CASE WHEN NEW.taxable_amount_paisa <>
        NEW.subtotal_paisa-NEW.item_discount_total_paisa-NEW.invoice_discount_total_paisa
        THEN RAISE(ABORT,'Invoice taxable amount does not reconcile with discounts.') END;

      SELECT CASE WHEN NEW.tax_amount_paisa <> CAST(ROUND(NEW.taxable_amount_paisa*NEW.tax_percentage/100.0) AS INTEGER)
        THEN RAISE(ABORT,'Invoice tax amount does not match the configured rate and taxable amount.') END;

      SELECT CASE WHEN NEW.grand_total_paisa <> NEW.taxable_amount_paisa+NEW.tax_amount_paisa
        THEN RAISE(ABORT,'Invoice grand total does not reconcile.') END;

      SELECT CASE WHEN NEW.taxable_amount_paisa <> COALESCE((
        SELECT SUM(f.net_sales_revenue_paisa)
        FROM collective_sale_item_financials f
        JOIN sale_items si ON si.id=f.sale_item_id
        WHERE si.sale_id=NEW.id
      ),0) THEN RAISE(ABORT,'Collective net sales revenue does not reconcile with taxable value.') END;

      SELECT CASE WHEN EXISTS (
        SELECT 1 FROM sale_items si
        JOIN products p ON p.id=si.product_id
        LEFT JOIN collective_inventory_balances b ON b.product_id=p.id
        WHERE si.sale_id=NEW.id AND b.product_id IS NULL
      ) THEN RAISE(ABORT,'Collective inventory balance is missing for a sold product.') END;
    END
    """)

    conn.execute("""
    CREATE TRIGGER trg_collective_invoice_balance_insert_guard
    BEFORE INSERT ON collective_invoice_balances
    BEGIN
      SELECT CASE WHEN (SELECT status FROM sales WHERE id=NEW.sale_id)<>'FINALIZED'
        THEN RAISE(ABORT,'Collective invoice balances can only be created for finalized invoices.') END;
      SELECT CASE WHEN NEW.net_receivable_paisa<>(
        SELECT grand_total_paisa FROM sales WHERE id=NEW.sale_id
      ) THEN RAISE(ABORT,'Collective invoice receivable must equal the invoice grand total.') END;
      SELECT CASE WHEN NEW.amount_paid_paisa+NEW.outstanding_amount_paisa<>NEW.net_receivable_paisa
        THEN RAISE(ABORT,'Collective invoice balance does not reconcile.') END;
    END
    """)

    conn.execute("""
    CREATE TRIGGER trg_collective_fifo_consumption_insert_guard
    BEFORE INSERT ON collective_fifo_consumptions
    BEGIN
      SELECT CASE WHEN (SELECT s.status FROM sales s JOIN sale_items si ON si.sale_id=s.id
                        WHERE si.id=NEW.sale_item_id)<>'DRAFT'
        THEN RAISE(ABORT,'Collective FIFO consumption can only be recorded while finalizing a draft invoice.') END;
      SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM sale_items si JOIN collective_inventory_batches b
          ON b.id=NEW.inventory_batch_id AND b.product_id=si.product_id
        WHERE si.id=NEW.sale_item_id AND b.unit_cost_paisa=NEW.unit_cost_paisa
      ) THEN RAISE(ABORT,'Collective FIFO batch, product or purchase cost does not match the sale line.') END;
      SELECT CASE WHEN NEW.quantity_consumed>(
        SELECT remaining_quantity FROM collective_inventory_batches WHERE id=NEW.inventory_batch_id
      ) THEN RAISE(ABORT,'Collective FIFO consumption exceeds the batch remaining quantity.') END;
      SELECT CASE WHEN NEW.total_cost_paisa<>CAST(ROUND(NEW.quantity_consumed*NEW.unit_cost_paisa) AS INTEGER)
        THEN RAISE(ABORT,'Collective FIFO consumption cost does not reconcile.') END;
    END
    """)

    conn.execute("""
    CREATE TRIGGER trg_collective_sale_item_financials_insert_guard
    BEFORE INSERT ON collective_sale_item_financials
    BEGIN
      SELECT CASE WHEN (SELECT s.status FROM sales s JOIN sale_items si ON si.sale_id=s.id
                        WHERE si.id=NEW.sale_item_id)<>'DRAFT'
        THEN RAISE(ABORT,'Collective sale financial details can only be recorded for a draft invoice.') END;
      SELECT CASE WHEN NEW.allocated_invoice_discount_paisa>
        (SELECT line_net_before_invoice_discount_paisa FROM sale_items WHERE id=NEW.sale_item_id)
        THEN RAISE(ABORT,'Allocated invoice discount exceeds the sale line net amount.') END;
    END
    """)

    conn.execute("""
    CREATE TRIGGER trg_collective_invoice_balance_no_delete
    BEFORE DELETE ON collective_invoice_balances
    BEGIN SELECT RAISE(ABORT,'Collective invoice balances cannot be deleted.'); END
    """)

    conn.execute("""
    CREATE TRIGGER trg_collective_sale_item_financials_no_update
    BEFORE UPDATE ON collective_sale_item_financials
    WHEN (SELECT s.status FROM sales s JOIN sale_items si ON si.sale_id=s.id
          WHERE si.id=OLD.sale_item_id) IN ('FINALIZED','CANCELLED')
    BEGIN SELECT RAISE(ABORT,'Finalized collective sale financial details are immutable.'); END
    """)
    conn.execute("""
    CREATE TRIGGER trg_collective_sale_item_financials_no_delete
    BEFORE DELETE ON collective_sale_item_financials
    WHEN (SELECT s.status FROM sales s JOIN sale_items si ON si.sale_id=s.id
          WHERE si.id=OLD.sale_item_id) IN ('FINALIZED','CANCELLED')
    BEGIN SELECT RAISE(ABORT,'Finalized collective sale financial details cannot be deleted.'); END
    """)

    conn.execute("CREATE INDEX IF NOT EXISTS idx_collective_sales_history ON sales(status,actual_sale_date,entry_timestamp)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_collective_sales_distributor_date ON sales(distributor_id,actual_sale_date,status)")


def upgrade(source: Path = DEFAULT_SOURCE, output: Path = DEFAULT_OUTPUT) -> dict:
    source = source.resolve()
    output = output.resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Schema-201 collective candidate not found: {source}")
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite an existing schema-202 candidate: {output}")
    if source == output:
        raise UpgradeError("Source and output candidate paths must be different.")

    source_hash_before = sha256(source)
    src = sqlite3.connect(source.resolve().as_uri()+"?mode=ro", uri=True, timeout=30)
    src.row_factory = sqlite3.Row
    try:
        version = src.execute("PRAGMA user_version").fetchone()[0]
        if version != 201:
            raise UpgradeError(f"Source candidate schema is {version}; expected 201.")
        integrity, fk_errors = _integrity(src)
        if integrity != "ok" or fk_errors:
            raise UpgradeError(f"Source candidate failed integrity checks: {integrity}; FK errors={fk_errors}.")
        recon = src.execute("""SELECT COUNT(*),
            COALESCE(SUM(CASE WHEN passed=0 THEN 1 ELSE 0 END),0)
            FROM collective_migration_reconciliation""").fetchone()
        if recon is None or recon[0] != 28 or recon[1] != 0:
            raise UpgradeError(f"Source migration audit must be 28/28 passed; found {tuple(recon) if recon else None}.")
        if not src.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='trg_sale_finalize_guard'").fetchone():
            raise UpgradeError("Expected legacy investor-specific sale finalization guard was not found.")
        if not src.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='trg_collective_sales_require_distributor'").fetchone():
            raise UpgradeError("Collective mandatory-distributor guard is missing.")

        output.parent.mkdir(parents=True, exist_ok=True)
        dst = sqlite3.connect(output, timeout=30)
        try:
            src.backup(dst, pages=256, sleep=0.1)
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()

    stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    conn = sqlite3.connect(output, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("PRAGMA user_version").fetchone()[0] != 201:
            raise UpgradeError("Copied candidate changed unexpectedly before schema upgrade.")
        _create_sales_guards(conn)
        schema_text = "\n".join(r[0] or "" for r in conn.execute(
            "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type,name"
        ))
        checksum = hashlib.sha256(schema_text.encode("utf-8")).hexdigest()
        conn.execute("""INSERT INTO schema_migrations
            (version,version_name,applied_at,checksum_sha256) VALUES(202,?,?,?)""",
            ("2.1-collective-sales-engine", stamp, checksum))
        conn.execute("PRAGMA user_version=202")
        integrity, fk_errors = _integrity(conn)
        if integrity != "ok" or fk_errors:
            raise UpgradeError(f"Upgraded candidate failed integrity checks: {integrity}; FK errors={fk_errors}.")
        conn.commit()
    except Exception:
        conn.rollback()
        conn.close()
        output.unlink(missing_ok=True)
        raise
    else:
        recon = conn.execute("""SELECT COUNT(*),
            COALESCE(SUM(CASE WHEN passed=0 THEN 1 ELSE 0 END),0)
            FROM collective_migration_reconciliation""").fetchone()
        integrity, fk_errors = _integrity(conn)
        table_count = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchone()[0]
        trigger_names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'trg_collective_%'")]
        conn.close()

    source_hash_after = sha256(source)
    if source_hash_before != source_hash_after:
        output.unlink(missing_ok=True)
        raise UpgradeError("Source schema-201 candidate changed during upgrade; schema-202 output removed.")

    report = {
        "created_at": stamp,
        "source_candidate": str(source),
        "source_schema_version": 201,
        "source_sha256_before": source_hash_before,
        "source_sha256_after": source_hash_after,
        "source_unchanged": source_hash_before == source_hash_after,
        "output_candidate": str(output),
        "output_sha256": sha256(output),
        "candidate_schema_version": 202,
        "table_count": table_count,
        "integrity_check": integrity,
        "foreign_key_errors": fk_errors,
        "migration_reconciliation_checks": int(recon[0]),
        "migration_reconciliation_failures": int(recon[1]),
        "legacy_investor_finalize_guard_removed": True,
        "collective_finalize_guard_installed": "trg_collective_sale_finalize_guard" in trigger_names,
        "mandatory_distributor_guard_preserved": "trg_collective_sales_require_distributor" in trigger_names,
        "status": "PASS" if integrity == "ok" and fk_errors == 0 and recon[0] == 28 and recon[1] == 0 and source_hash_before == source_hash_after else "FAIL",
    }
    if report["status"] != "PASS":
        output.unlink(missing_ok=True)
        raise UpgradeError("Schema-202 candidate verification failed.")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a separate schema-202 collective sales candidate.")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = upgrade(args.source, args.output)
    report_path = args.output.resolve().parent / "backups" / f"collective_sales_schema_migration_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("===== COLLECTIVE SALES SCHEMA 202 CREATED =====")
    for key in ("source_candidate", "output_candidate", "candidate_schema_version", "table_count", "integrity_check", "foreign_key_errors", "migration_reconciliation_checks", "migration_reconciliation_failures", "source_unchanged", "status"):
        print(f"{key}: {report[key]}")
    print(f"Report: {report_path}")
    print("Original shop.db, frozen Investor Edition, and schema-201 candidate were not modified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
