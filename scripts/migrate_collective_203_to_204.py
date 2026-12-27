from __future__ import annotations

"""Create a separate schema-204 candidate with collective returns and credits.

The schema-203 source is opened read-only and never modified. The migration adds
database guards to the already-present collective return/credit mirror tables;
it does not alter historical investor-linked rows or business transactions.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT / "database" / "shop_collective_candidate_v203.db"
DEFAULT_OUTPUT = ROOT / "database" / "shop_collective_candidate_v204.db"
DEFAULT_BACKUP_DIR = ROOT / "database" / "backups"
TARGET_VERSION = 204


class UpgradeError(RuntimeError):
    pass


SCHEMA_STATEMENTS = (
    "CREATE INDEX idx_collective_sales_return_header ON collective_sales_return_lines(sales_return_id)",
    "CREATE INDEX idx_collective_sales_return_source ON collective_sales_return_lines(sale_item_id,cost_source_batch_id)",
    "CREATE INDEX idx_collective_credit_note_header ON collective_credit_note_lines(credit_note_id)",
    "CREATE INDEX idx_collective_credit_note_sale_item ON collective_credit_note_lines(sale_item_id)",
    "CREATE INDEX idx_collective_credit_note_return_line ON collective_credit_note_lines(sales_return_line_id)",
    """CREATE TRIGGER trg_collective_sales_return_line_guard
    BEFORE INSERT ON collective_sales_return_lines
    WHEN NEW.legacy_sales_return_line_id IS NULL
    BEGIN
      SELECT CASE WHEN NEW.quantity_returned<=0
        THEN RAISE(ABORT,'Collective return quantity must be positive.') END;
      SELECT CASE WHEN typeof(NEW.unit_cost_paisa)<>'integer' OR NEW.unit_cost_paisa<0
        THEN RAISE(ABORT,'Collective return cost must be integer paisa.') END;
      SELECT CASE WHEN NEW.returned_cost_paisa<>CAST(ROUND(NEW.quantity_returned*NEW.unit_cost_paisa) AS INTEGER)
        THEN RAISE(ABORT,'Collective return cost must equal quantity multiplied by unit cost.') END;
      SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM sales_returns h WHERE h.id=NEW.sales_return_id)
        THEN RAISE(ABORT,'Collective return header is missing.') END;
      SELECT CASE WHEN NEW.sale_item_id IS NULL AND
        (SELECT original_sale_id FROM sales_returns WHERE id=NEW.sales_return_id) IS NOT NULL
        THEN RAISE(ABORT,'Invoice-linked collective returns must identify an original invoice line.') END;
      SELECT CASE WHEN NEW.sale_item_id IS NULL AND
        (NEW.cost_source_batch_id IS NOT NULL OR NEW.cost_trace_status<>'MANUAL_COST')
        THEN RAISE(ABORT,'Manual collective returns require a verified manual cost and no source batch.') END;
      SELECT CASE WHEN NEW.sale_item_id IS NULL AND
        COALESCE((SELECT NULLIF(trim(customer_name_snapshot),'') FROM sales_returns WHERE id=NEW.sales_return_id),'')=''
        THEN RAISE(ABORT,'Manual collective returns require a customer name.') END;
      SELECT CASE WHEN NEW.sale_item_id IS NOT NULL AND NOT EXISTS (
        SELECT 1
        FROM sale_items si
        JOIN sales s ON s.id=si.sale_id
        JOIN sales_returns h ON h.original_sale_id=s.id
        WHERE h.id=NEW.sales_return_id
          AND si.id=NEW.sale_item_id
          AND si.product_id=NEW.product_id
          AND s.status='FINALIZED'
          AND s.distributor_attribution_status='ASSIGNED'
      ) THEN RAISE(ABORT,'Collective return line must match an assigned finalized invoice and product line.') END;
      SELECT CASE WHEN NEW.sale_item_id IS NOT NULL AND
        (NEW.cost_source_batch_id IS NULL OR NEW.cost_trace_status<>'SOURCE_BATCH')
        THEN RAISE(ABORT,'Invoice-linked collective returns must use the original FIFO cost batch.') END;
      SELECT CASE WHEN NEW.sale_item_id IS NOT NULL AND NOT EXISTS (
        SELECT 1
        FROM collective_fifo_consumptions fc
        JOIN collective_inventory_batches b ON b.id=fc.inventory_batch_id
        WHERE fc.sale_item_id=NEW.sale_item_id
          AND fc.inventory_batch_id=NEW.cost_source_batch_id
          AND b.product_id=NEW.product_id
          AND b.unit_cost_paisa=NEW.unit_cost_paisa
      ) THEN RAISE(ABORT,'Collective return cost source was not consumed by this invoice line.') END;
      SELECT CASE WHEN NEW.sale_item_id IS NOT NULL AND NEW.quantity_returned > (
        SELECT COALESCE(SUM(fc.quantity_consumed),0) -
          COALESCE((
            SELECT SUM(r.quantity_returned)
            FROM collective_sales_return_lines r
            WHERE r.sale_item_id=NEW.sale_item_id
              AND r.cost_source_batch_id=NEW.cost_source_batch_id
          ),0)
        FROM collective_fifo_consumptions fc
        WHERE fc.sale_item_id=NEW.sale_item_id
          AND fc.inventory_batch_id=NEW.cost_source_batch_id
      ) THEN RAISE(ABORT,'Collective return quantity exceeds the quantity sold from this FIFO batch.') END;
    END""",
    """CREATE TRIGGER trg_collective_sales_return_condition_guard
    BEFORE INSERT ON collective_sales_return_lines
    WHEN NEW.legacy_sales_return_line_id IS NULL
    BEGIN
      SELECT CASE WHEN NEW.product_condition='DEFECTIVE' AND NEW.restored_batch_id IS NOT NULL
        THEN RAISE(ABORT,'Defective collective returns cannot restore an available FIFO batch.') END;
      SELECT CASE WHEN NEW.product_condition='GOOD_RESELLABLE' AND NEW.restored_batch_id IS NULL
        THEN RAISE(ABORT,'Good/resalable collective returns must identify a restored FIFO batch.') END;
      SELECT CASE WHEN NEW.restored_batch_id IS NOT NULL
        AND EXISTS (SELECT 1 FROM collective_inventory_batches b WHERE b.id=NEW.restored_batch_id)
        AND NOT EXISTS (
          SELECT 1 FROM collective_inventory_batches b
          WHERE b.id=NEW.restored_batch_id
            AND b.product_id=NEW.product_id
            AND b.unit_cost_paisa=NEW.unit_cost_paisa
        ) THEN RAISE(ABORT,'Restored collective FIFO batch must match product and Actual Purchase Cost.') END;
      SELECT CASE WHEN NEW.sale_item_id IS NOT NULL
        AND NEW.restored_batch_id IS NOT NULL
        AND EXISTS (SELECT 1 FROM collective_inventory_batches b WHERE b.id=NEW.restored_batch_id)
        AND NEW.restored_batch_id<>NEW.cost_source_batch_id
        THEN RAISE(ABORT,'An existing batch can only be restored when it is the original sale FIFO batch.') END;
      SELECT CASE WHEN NEW.sale_item_id IS NULL
        AND NEW.restored_batch_id IS NOT NULL
        AND EXISTS (SELECT 1 FROM collective_inventory_batches b WHERE b.id=NEW.restored_batch_id)
        THEN RAISE(ABORT,'A manual return must create its own return batch.') END;
    END""",
    """CREATE TRIGGER trg_collective_return_batch_guard
    BEFORE INSERT ON collective_inventory_batches
    WHEN NEW.batch_type='RETURN'
    BEGIN
      SELECT CASE WHEN NEW.sales_return_line_id IS NULL
        THEN RAISE(ABORT,'A collective RETURN batch must reference its physical return line.') END;
      SELECT CASE WHEN NEW.purchase_line_id IS NOT NULL OR NEW.stock_adjustment_id IS NOT NULL
        THEN RAISE(ABORT,'A collective RETURN batch cannot also reference a purchase or stock adjustment.') END;
      SELECT CASE WHEN NEW.remaining_quantity<>NEW.original_quantity
        THEN RAISE(ABORT,'A new collective RETURN batch must begin with its full returned quantity.') END;
      SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM collective_sales_return_lines r
        WHERE r.id=NEW.sales_return_line_id
          AND r.restored_batch_id=NEW.id
          AND r.product_id=NEW.product_id
          AND r.product_condition='GOOD_RESELLABLE'
          AND r.quantity_returned=NEW.original_quantity
          AND r.unit_cost_paisa=NEW.unit_cost_paisa
          AND r.legacy_sales_return_line_id IS NULL
      ) THEN RAISE(ABORT,'Collective RETURN batch must exactly match its good/resalable return line.') END;
    END""",
    """CREATE TRIGGER trg_collective_sales_return_lines_no_update
    BEFORE UPDATE ON collective_sales_return_lines
    BEGIN SELECT RAISE(ABORT,'Collective physical return lines are immutable.'); END""",
    """CREATE TRIGGER trg_collective_sales_return_lines_no_delete
    BEFORE DELETE ON collective_sales_return_lines
    BEGIN SELECT RAISE(ABORT,'Collective physical return lines cannot be deleted.'); END""",
    """CREATE TRIGGER trg_collective_credit_note_line_guard
    BEFORE INSERT ON collective_credit_note_lines
    WHEN NEW.legacy_credit_note_line_id IS NULL
    BEGIN
      SELECT CASE WHEN NEW.sale_item_id IS NULL
        THEN RAISE(ABORT,'A collective credit note must identify an original invoice product line.') END;
      SELECT CASE WHEN typeof(NEW.amount_paisa)<>'integer' OR NEW.amount_paisa<=0
        THEN RAISE(ABORT,'Collective credit-note amount must be positive integer paisa.') END;
      SELECT CASE WHEN NEW.quantity<0
        THEN RAISE(ABORT,'Collective credit-note quantity cannot be negative.') END;
      SELECT CASE WHEN NOT EXISTS (
        SELECT 1
        FROM credit_notes h
        JOIN sales s ON s.id=h.original_sale_id
        JOIN sale_items si ON si.sale_id=s.id
        JOIN collective_sale_item_financials f ON f.sale_item_id=si.id
        WHERE h.id=NEW.credit_note_id
          AND si.id=NEW.sale_item_id
          AND si.product_id=NEW.product_id
          AND s.status='FINALIZED'
          AND s.distributor_attribution_status='ASSIGNED'
      ) THEN RAISE(ABORT,'Collective credit-note line must match an assigned finalized invoice product line.') END;
      SELECT CASE WHEN NEW.sales_return_line_id IS NULL AND NEW.quantity<>0
        THEN RAISE(ABORT,'A credit note without a physical-return link must have zero linked return quantity.') END;
      SELECT CASE WHEN NEW.sales_return_line_id IS NOT NULL AND NOT EXISTS (
        SELECT 1
        FROM collective_sales_return_lines r
        JOIN sales_returns rh ON rh.id=r.sales_return_id
        JOIN credit_notes h ON h.id=NEW.credit_note_id
        WHERE r.id=NEW.sales_return_line_id
          AND r.sale_item_id=NEW.sale_item_id
          AND r.product_id=NEW.product_id
          AND r.quantity_returned=NEW.quantity
          AND r.legacy_sales_return_line_id IS NULL
          AND rh.id=h.sales_return_id
          AND rh.original_sale_id=h.original_sale_id
      ) THEN RAISE(ABORT,'Credit-note return link must match the same invoice, product and physical return line.') END;
      SELECT CASE WHEN NEW.sales_return_line_id IS NOT NULL AND EXISTS (
        SELECT 1 FROM collective_credit_note_lines c
        WHERE c.sales_return_line_id=NEW.sales_return_line_id
      ) THEN RAISE(ABORT,'A physical return line can only be linked to one collective credit note.') END;
      SELECT CASE WHEN NEW.sales_return_line_id IS NOT NULL
        AND (SELECT sales_return_id FROM credit_notes WHERE id=NEW.credit_note_id) IS NULL
        THEN RAISE(ABORT,'Credit-note header must reference the linked physical return.') END;
      SELECT CASE WHEN NEW.sales_return_line_id IS NULL
        AND (SELECT sales_return_id FROM credit_notes WHERE id=NEW.credit_note_id) IS NOT NULL
        THEN RAISE(ABORT,'Credit-note header and line must use the same physical-return link.') END;
      SELECT CASE WHEN NEW.amount_paisa > (
        COALESCE((
          SELECT f.net_sales_revenue_paisa
          FROM collective_sale_item_financials f
          WHERE f.sale_item_id=NEW.sale_item_id
        ),0) -
        COALESCE((
          SELECT SUM(c.amount_paisa)
          FROM collective_credit_note_lines c
          JOIN credit_notes h ON h.id=c.credit_note_id
          WHERE h.original_sale_id=(SELECT original_sale_id FROM credit_notes WHERE id=NEW.credit_note_id)
            AND c.sale_item_id=NEW.sale_item_id
        ),0)
      ) THEN RAISE(ABORT,'Collective credit note exceeds the remaining net revenue for this invoice line.') END;
      SELECT CASE WHEN NEW.amount_paisa > (
        (SELECT total_amount_paisa FROM credit_notes WHERE id=NEW.credit_note_id) -
        COALESCE((SELECT SUM(amount_paisa) FROM collective_credit_note_lines WHERE credit_note_id=NEW.credit_note_id),0)
      ) THEN RAISE(ABORT,'Collective credit-note lines exceed the credit-note header amount.') END;
    END""",
    """CREATE TRIGGER trg_collective_credit_note_lines_no_update
    BEFORE UPDATE ON collective_credit_note_lines
    BEGIN SELECT RAISE(ABORT,'Collective credit-note lines are immutable.'); END""",
    """CREATE TRIGGER trg_collective_credit_note_lines_no_delete
    BEFORE DELETE ON collective_credit_note_lines
    BEGIN SELECT RAISE(ABORT,'Collective credit-note lines cannot be deleted.'); END""",
)


def _integrity(conn: sqlite3.Connection) -> tuple[str, list[tuple]]:
    return (
        str(conn.execute("PRAGMA integrity_check").fetchone()[0]),
        conn.execute("PRAGMA foreign_key_check").fetchall(),
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    tables = [
        row[0] for row in conn.execute(
            """SELECT name FROM sqlite_master
               WHERE type='table' AND name NOT LIKE 'sqlite_%'
               ORDER BY name"""
        )
    ]
    return {
        name: int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])
        for name in tables
    }


def _logical_sha256(conn: sqlite3.Connection) -> str:
    """Hash schema objects and canonically ordered table rows for exact-copy checks."""
    digest = hashlib.sha256()
    objects = conn.execute(
        """SELECT type,name,COALESCE(sql,'') FROM sqlite_master
           WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"""
    ).fetchall()
    for object_type, name, sql_text in objects:
        digest.update(f"{object_type}|{name}|{sql_text}\\n".encode("utf-8"))
    tables = [
        row[0] for row in conn.execute(
            """SELECT name FROM sqlite_master
               WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"""
        )
    ]
    for table in tables:
        rows = []
        for row in conn.execute(f'SELECT * FROM "{table}"'):
            values = []
            for value in row:
                if isinstance(value, bytes):
                    values.append({"__bytes__": value.hex()})
                elif value is None or isinstance(value, (str, int, float)):
                    values.append(value)
                else:
                    values.append(str(value))
            rows.append(json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        digest.update(f"TABLE|{table}|{len(rows)}\\n".encode("utf-8"))
        for item in sorted(rows):
            digest.update(item.encode("utf-8"))
            digest.update(b"\\n")
    return digest.hexdigest()


def apply_schema_204(conn: sqlite3.Connection, *, applied_at: str | None = None) -> None:
    """Apply schema-204 guards and indexes inside the caller's transaction."""
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version != 203:
        raise UpgradeError(f"Schema-204 upgrade requires schema 203; found {version}.")
    required_tables = {
        "schema_migrations", "collective_sales_return_lines",
        "collective_credit_note_lines", "collective_fifo_consumptions",
        "collective_inventory_batches", "collective_sale_item_financials",
        "sales_returns", "credit_notes",
    }
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    missing = sorted(required_tables - tables)
    if missing:
        raise UpgradeError("Schema-203 source is missing required tables: " + ", ".join(missing))
    migration_203 = conn.execute(
        "SELECT COUNT(*) FROM schema_migrations WHERE version=203"
    ).fetchone()[0]
    if migration_203 != 1:
        raise UpgradeError("The schema-203 migration record is missing or duplicated.")

    for statement in SCHEMA_STATEMENTS:
        # Refuse any unexpected pre-existing object instead of silently replacing it.
        parts = statement.split()
        if len(parts) < 3:
            raise UpgradeError("Malformed schema statement in Phase 2.6 migration.")
        if parts[1].upper() == "INDEX":
            kind, name = "index", parts[2]
        elif parts[1].upper() == "TRIGGER":
            kind, name = "trigger", parts[2]
        else:
            raise UpgradeError("Unsupported schema statement in Phase 2.6 migration.")
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type=? AND name=?", (kind, name)
        ).fetchone()
        if exists:
            raise UpgradeError(f"Refusing to overwrite existing schema object: {name}.")
        conn.execute(statement)

    stamp = applied_at or datetime.now(timezone.utc).isoformat(timespec="microseconds")
    schema_text = "\n".join(
        row[0] or "" for row in conn.execute(
            "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type,name"
        )
    )
    checksum = hashlib.sha256(schema_text.encode("utf-8")).hexdigest()
    conn.execute(
        """INSERT INTO schema_migrations(version,version_name,applied_at,checksum_sha256)
           VALUES(204,?,?,?)""",
        ("2.6-collective-sales-returns-credit-notes", stamp, checksum),
    )
    conn.execute("PRAGMA user_version=204")


def upgrade(
    source: Path = DEFAULT_SOURCE,
    output: Path = DEFAULT_OUTPUT,
    backup_path: Path | None = None,
    report_path: Path | None = None,
) -> dict:
    source = Path(source).resolve()
    output = Path(output).resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Schema-203 Collective candidate not found: {source}")
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite an existing schema-204 candidate: {output}")
    if source == output:
        raise UpgradeError("Source and output candidate paths must be different.")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = Path(backup_path).resolve() if backup_path else (
        DEFAULT_BACKUP_DIR / f"{source.stem}_v203_pre_204_{stamp}.db"
    ).resolve()
    report_path = Path(report_path).resolve() if report_path else (
        DEFAULT_BACKUP_DIR / f"collective_returns_schema_migration_{stamp}.json"
    ).resolve()
    if backup_path.exists() or report_path.exists():
        raise FileExistsError("Refusing to overwrite an existing backup or migration report.")
    if len({source, output, backup_path, report_path}) != 4:
        raise UpgradeError("Source, output, backup and report paths must all be different.")

    source_hash_before = _sha256_file(source)
    source_conn = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=30)
    source_conn.row_factory = sqlite3.Row
    output_created = False
    try:
        version = int(source_conn.execute("PRAGMA user_version").fetchone()[0])
        if version != 203:
            raise UpgradeError(f"Source candidate schema must be 203; found {version}.")
        integrity, fk = _integrity(source_conn)
        if integrity != "ok" or fk:
            raise UpgradeError(f"Source candidate is not clean: integrity={integrity}; FK errors={len(fk)}.")
        recon = source_conn.execute(
            """SELECT COUNT(*) total,
                      COALESCE(SUM(CASE WHEN passed=0 THEN 1 ELSE 0 END),0) failed
               FROM collective_migration_reconciliation"""
        ).fetchone()
        if not recon or int(recon["total"]) != 28 or int(recon["failed"]) != 0:
            raise UpgradeError("The original 28/28 collective migration reconciliation is not clean.")

        before_counts = _table_counts(source_conn)
        source_logical_before = _logical_sha256(source_conn)
        for table in (
            "collective_sales_return_lines", "collective_credit_note_lines",
            "collective_fifo_consumptions", "collective_inventory_batches",
            "collective_inventory_balances", "collective_sale_item_financials",
            "sales_returns", "sales_return_lines", "credit_notes", "credit_note_lines",
            "collective_customer_payments", "collective_payment_invoice_allocations",
            "collective_invoice_balances", "collective_sync_outbox",
        ):
            if table not in before_counts:
                raise UpgradeError(f"Schema-203 source is missing required table: {table}")

        backup_path.parent.mkdir(parents=True, exist_ok=True)
        backup_conn = sqlite3.connect(backup_path, timeout=30)
        try:
            source_conn.backup(backup_conn, pages=256, sleep=0.1)
            backup_conn.commit()
        finally:
            backup_conn.close()

        backup_conn = sqlite3.connect(backup_path.as_uri() + "?mode=ro", uri=True)
        try:
            backup_integrity, backup_fk = _integrity(backup_conn)
            if backup_integrity != "ok" or backup_fk:
                raise UpgradeError("Pre-migration backup failed integrity or foreign-key verification.")
            if _table_counts(backup_conn) != before_counts:
                raise UpgradeError("Pre-migration backup row counts do not match the source.")
            if _logical_sha256(backup_conn) != source_logical_before:
                raise UpgradeError("Pre-migration backup contents do not exactly match the source.")
            if int(backup_conn.execute("PRAGMA user_version").fetchone()[0]) != 203:
                raise UpgradeError("Pre-migration backup does not have schema 203.")
        finally:
            backup_conn.close()

        output.parent.mkdir(parents=True, exist_ok=True)
        destination = sqlite3.connect(output, timeout=30)
        output_created = True
        try:
            source_conn.backup(destination, pages=256, sleep=0.1)
            destination.commit()
        finally:
            destination.close()

        destination = sqlite3.connect(output, timeout=30)
        destination.row_factory = sqlite3.Row
        destination.execute("PRAGMA foreign_keys=ON")
        try:
            if _logical_sha256(destination) != source_logical_before:
                raise UpgradeError("New candidate copy does not exactly match the schema-203 source.")
            destination.execute("BEGIN IMMEDIATE")
            apply_schema_204(destination)
            out_integrity, out_fk = _integrity(destination)
            if out_integrity != "ok" or out_fk:
                raise UpgradeError(
                    f"Schema-204 candidate failed integrity: {out_integrity}; FK errors={len(out_fk)}."
                )
            after_counts = _table_counts(destination)
            for table, count in before_counts.items():
                if table == "schema_migrations":
                    continue
                if after_counts.get(table) != count:
                    raise UpgradeError(
                        f"Historical/business row count changed in {table}: "
                        f"{count} -> {after_counts.get(table)}."
                    )
            if after_counts.get("schema_migrations") != before_counts["schema_migrations"] + 1:
                raise UpgradeError("Exactly one schema migration record should have been added.")
            destination.commit()
        except Exception:
            destination.rollback()
            destination.close()
            output.unlink(missing_ok=True)
            output_created = False
            raise
        else:
            destination.close()

        source_hash_after = _sha256_file(source)
        source_logical_after = _logical_sha256(source_conn)
        if source_hash_before != source_hash_after or source_logical_before != source_logical_after:
            output.unlink(missing_ok=True)
            output_created = False
            raise UpgradeError("Source schema-203 candidate changed during migration; output removed.")
    except Exception:
        if output_created:
            output.unlink(missing_ok=True)
        raise
    finally:
        source_conn.close()

    check = sqlite3.connect(output.as_uri() + "?mode=ro", uri=True)
    try:
        check_integrity, check_fk = _integrity(check)
        version = int(check.execute("PRAGMA user_version").fetchone()[0])
        trigger_names = [
            row[0] for row in check.execute(
                """SELECT name FROM sqlite_master WHERE type='trigger'
                   AND name LIKE 'trg_collective_%return%'
                      OR type='trigger' AND name LIKE 'trg_collective_%credit_note%'
                   ORDER BY name"""
            )
        ]
        counts = _table_counts(check)
    finally:
        check.close()

    result = {
        "status": "PASS",
        "source": str(source),
        "source_schema": 203,
        "output_candidate": str(output),
        "candidate_schema": version,
        "backup": str(backup_path),
        "backup_sha256": _sha256_file(backup_path),
        "source_sha256": source_hash_before,
        "source_logical_sha256": source_logical_before,
        "source_unchanged": source_hash_before == source_hash_after and source_logical_before == source_logical_after,
        "preserved_table_counts": before_counts,
        "candidate_table_counts": counts,
        "integrity": check_integrity,
        "foreign_key_errors": len(check_fk),
        "collective_return_credit_triggers": trigger_names,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    result["report"] = str(report_path)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Create a separate schema-204 Collective returns and credit-notes candidate."
    )
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--backup", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    result = upgrade(args.source, args.output, args.backup, args.report)
    print("===== COLLECTIVE RETURNS / CREDIT NOTES SCHEMA 204 CREATED =====")
    for key in (
        "status", "source", "source_schema", "output_candidate", "candidate_schema",
        "backup", "backup_sha256", "source_sha256", "source_unchanged",
        "integrity", "foreign_key_errors", "report",
    ):
        print(f"{key}: {result[key]}")
    print("Preserved tables:", len(result["preserved_table_counts"]))
    print("Return/credit triggers:", len(result["collective_return_credit_triggers"]))
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
