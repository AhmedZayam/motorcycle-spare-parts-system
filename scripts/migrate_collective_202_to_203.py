from __future__ import annotations

"""Create a separate schema-203 candidate with collective customer payments.

The schema-202 source is opened read-only and never modified. A verified backup
is created first, then SQLite's backup API creates a new candidate. Investor
payment tables and historical rows remain unchanged.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT / "database" / "shop_collective_candidate_v202.db"
DEFAULT_OUTPUT = ROOT / "database" / "shop_collective_candidate_v203.db"
DEFAULT_BACKUP_DIR = ROOT / "database" / "backups"
TARGET_VERSION = 203


class UpgradeError(RuntimeError):
    pass


SCHEMA_STATEMENTS = (
    """CREATE TABLE collective_customer_payments (
        id TEXT PRIMARY KEY,
        idempotency_key TEXT NOT NULL UNIQUE,
        payment_date TEXT NOT NULL,
        amount_paisa INTEGER NOT NULL CHECK(typeof(amount_paisa)='integer' AND amount_paisa>0),
        allocation_status TEXT NOT NULL DEFAULT 'DRAFT'
            CHECK(allocation_status IN ('DRAFT','ALLOCATED')),
        payment_method TEXT NOT NULL
            CHECK(payment_method IN ('CASH','BANK_TRANSFER','EASYPAISA','JAZZCASH','CHEQUE','OTHER')),
        other_method_name TEXT,
        reference_number TEXT,
        remarks TEXT,
        request_fingerprint TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE collective_payment_invoice_allocations (
        id TEXT PRIMARY KEY,
        payment_id TEXT NOT NULL REFERENCES collective_customer_payments(id) ON DELETE RESTRICT,
        sale_id TEXT NOT NULL REFERENCES sales(id) ON DELETE RESTRICT,
        amount_allocated_paisa INTEGER NOT NULL
            CHECK(typeof(amount_allocated_paisa)='integer' AND amount_allocated_paisa>0),
        created_at TEXT NOT NULL,
        UNIQUE(payment_id,sale_id)
    )""",
    "CREATE INDEX idx_collective_payment_date ON collective_customer_payments(payment_date,created_at)",
    "CREATE INDEX idx_collective_payment_allocation_sale ON collective_payment_invoice_allocations(sale_id)",
    "CREATE INDEX idx_collective_payment_allocation_payment ON collective_payment_invoice_allocations(payment_id)",
    """CREATE TRIGGER trg_collective_payment_insert_guard
    BEFORE INSERT ON collective_customer_payments
    BEGIN
      SELECT CASE WHEN NEW.allocation_status<>'DRAFT'
        THEN RAISE(ABORT,'A collective payment must be created as DRAFT before allocation.') END;
      SELECT CASE WHEN NEW.amount_paisa<=0 OR typeof(NEW.amount_paisa)<>'integer'
        THEN RAISE(ABORT,'Collective payment amount must be a positive integer number of paisa.') END;
    END""",
    """CREATE TRIGGER trg_collective_payment_allocation_guard
    BEFORE INSERT ON collective_payment_invoice_allocations
    BEGIN
      SELECT CASE WHEN (SELECT allocation_status FROM collective_customer_payments WHERE id=NEW.payment_id)<>'DRAFT'
        THEN RAISE(ABORT,'Only a draft collective payment can receive invoice allocations.') END;
      SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM sales s JOIN collective_invoice_balances b ON b.sale_id=s.id
        WHERE s.id=NEW.sale_id AND s.status='FINALIZED'
          AND s.distributor_attribution_status='ASSIGNED'
      ) THEN RAISE(ABORT,'Collective payments can only be allocated to finalized assigned invoices.') END;
      SELECT CASE WHEN NEW.amount_allocated_paisa > (
        SELECT outstanding_amount_paisa FROM collective_invoice_balances WHERE sale_id=NEW.sale_id
      ) THEN RAISE(ABORT,'Collective payment allocation exceeds the invoice outstanding balance.') END;
      SELECT CASE WHEN NEW.amount_allocated_paisa > (
        SELECT amount_paisa FROM collective_customer_payments WHERE id=NEW.payment_id
      ) - COALESCE((SELECT SUM(amount_allocated_paisa)
                    FROM collective_payment_invoice_allocations WHERE payment_id=NEW.payment_id),0)
        THEN RAISE(ABORT,'Collective invoice allocations exceed the receipt amount.') END;
      SELECT CASE WHEN EXISTS (
        SELECT 1
        FROM collective_payment_invoice_allocations prior
        JOIN sales prior_sale ON prior_sale.id=prior.sale_id
        JOIN sales new_sale ON new_sale.id=NEW.sale_id
        WHERE prior.payment_id=NEW.payment_id
          AND COALESCE('S:'||prior_sale.customer_id,'Q:'||prior_sale.id)
              <> COALESCE('S:'||new_sale.customer_id,'Q:'||new_sale.id)
      ) THEN RAISE(ABORT,'One collective receipt cannot combine different customers.') END;
    END""",
    """CREATE TRIGGER trg_collective_payment_allocation_apply
    AFTER INSERT ON collective_payment_invoice_allocations
    BEGIN
      UPDATE collective_invoice_balances
      SET amount_paid_paisa=amount_paid_paisa+NEW.amount_allocated_paisa,
          outstanding_amount_paisa=outstanding_amount_paisa-NEW.amount_allocated_paisa,
          updated_at=strftime('%Y-%m-%dT%H:%M:%f+00:00','now')
      WHERE sale_id=NEW.sale_id;
    END""",
    """CREATE TRIGGER trg_collective_payment_finalize_guard
    BEFORE UPDATE OF allocation_status ON collective_customer_payments
    WHEN OLD.allocation_status='DRAFT' AND NEW.allocation_status='ALLOCATED'
    BEGIN
      SELECT CASE WHEN COALESCE((
        SELECT SUM(amount_allocated_paisa) FROM collective_payment_invoice_allocations
        WHERE payment_id=OLD.id
      ),0)<>OLD.amount_paisa
        THEN RAISE(ABORT,'Collective payment must be fully allocated before it can be finalized.') END;
      SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM collective_payment_invoice_allocations WHERE payment_id=OLD.id
      ) THEN RAISE(ABORT,'A collective payment must be allocated to at least one invoice.') END;
    END""",
    """CREATE TRIGGER trg_collective_payment_status_transition_guard
    BEFORE UPDATE ON collective_customer_payments
    WHEN NOT (
      OLD.allocation_status='DRAFT' AND NEW.allocation_status='ALLOCATED'
      AND OLD.id=NEW.id
      AND OLD.idempotency_key=NEW.idempotency_key
      AND OLD.payment_date=NEW.payment_date
      AND OLD.amount_paisa=NEW.amount_paisa
      AND OLD.payment_method=NEW.payment_method
      AND COALESCE(OLD.other_method_name,'')=COALESCE(NEW.other_method_name,'')
      AND COALESCE(OLD.reference_number,'')=COALESCE(NEW.reference_number,'')
      AND COALESCE(OLD.remarks,'')=COALESCE(NEW.remarks,'')
      AND OLD.request_fingerprint=NEW.request_fingerprint
      AND OLD.created_at=NEW.created_at
    )
    BEGIN SELECT RAISE(ABORT,'Collective payment records are immutable after creation.'); END""",
    """CREATE TRIGGER trg_collective_payment_no_delete
    BEFORE DELETE ON collective_customer_payments
    BEGIN SELECT RAISE(ABORT,'Collective payment history cannot be deleted.'); END""",
    """CREATE TRIGGER trg_collective_payment_allocation_no_update
    BEFORE UPDATE ON collective_payment_invoice_allocations
    BEGIN SELECT RAISE(ABORT,'Collective payment allocations are immutable.'); END""",
    """CREATE TRIGGER trg_collective_payment_allocation_no_delete
    BEFORE DELETE ON collective_payment_invoice_allocations
    BEGIN SELECT RAISE(ABORT,'Collective payment allocations cannot be deleted.'); END""",
)

CANCELLATION_GUARD = """CREATE TRIGGER trg_invoice_cancellation_guard
BEFORE INSERT ON invoice_cancellations
BEGIN
    SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM sales WHERE id=NEW.sale_id AND status='FINALIZED')
        THEN RAISE(ABORT,'Only a finalized invoice can be cancelled.') END;
    SELECT CASE WHEN EXISTS (SELECT 1 FROM payment_invoice_allocations WHERE sale_id=NEW.sale_id)
        THEN RAISE(ABORT,'Invoice cannot be cancelled because historical customer payment has been allocated.') END;
    SELECT CASE WHEN EXISTS (
        SELECT 1 FROM collective_payment_invoice_allocations WHERE sale_id=NEW.sale_id
    ) THEN RAISE(ABORT,'Invoice cannot be cancelled because collective customer payment has been allocated.') END;
    SELECT CASE WHEN EXISTS (SELECT 1 FROM sales_returns WHERE original_sale_id=NEW.sale_id)
      OR EXISTS (SELECT 1 FROM sales_return_lines srl JOIN sale_items si ON si.id=srl.sale_item_id WHERE si.sale_id=NEW.sale_id)
        THEN RAISE(ABORT,'Invoice cannot be cancelled because a physical return has been recorded.') END;
    SELECT CASE WHEN EXISTS (SELECT 1 FROM credit_notes WHERE original_sale_id=NEW.sale_id)
        THEN RAISE(ABORT,'Invoice cannot be cancelled because a credit note has already been issued.') END;
END"""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def logical_sha256(conn: sqlite3.Connection) -> str:
    digest = hashlib.sha256()
    for line in conn.iterdump():
        digest.update(line.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def integrity(conn: sqlite3.Connection) -> tuple[str, int]:
    return (
        conn.execute("PRAGMA integrity_check").fetchone()[0],
        len(conn.execute("PRAGMA foreign_key_check").fetchall()),
    )


def table_counts(conn: sqlite3.Connection, names: tuple[str, ...]) -> dict[str, int]:
    existing = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    result = {}
    for name in names:
        if name in existing:
            result[name] = int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])
    return result


def apply_schema_203(conn: sqlite3.Connection, *, applied_at: str | None = None) -> None:
    """Apply additive schema-203 objects inside the caller's transaction."""
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version != 202:
        raise UpgradeError(f"Schema-203 upgrade requires schema 202; found {version}.")
    for table in ("collective_customer_payments", "collective_payment_invoice_allocations"):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            raise UpgradeError(f"Refusing to overwrite existing object: {table}.")
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='trg_invoice_cancellation_guard'").fetchone():
        raise UpgradeError("The existing invoice-cancellation protection trigger is missing.")

    for statement in SCHEMA_STATEMENTS:
        conn.execute(statement)
    conn.execute("DROP TRIGGER trg_invoice_cancellation_guard")
    conn.execute(CANCELLATION_GUARD)

    stamp = applied_at or datetime.now(timezone.utc).isoformat(timespec="microseconds")
    schema_text = "\n".join(row[0] or "" for row in conn.execute(
        "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type,name"
    ))
    checksum = hashlib.sha256(schema_text.encode("utf-8")).hexdigest()
    conn.execute(
        """INSERT INTO schema_migrations(version,version_name,applied_at,checksum_sha256)
           VALUES(203,?,?,?)""",
        ("2.5a-1-collective-customer-payments", stamp, checksum),
    )
    conn.execute("PRAGMA user_version=203")


def upgrade(source: Path = DEFAULT_SOURCE, output: Path = DEFAULT_OUTPUT,
            backup_path: Path | None = None, report_path: Path | None = None) -> dict:
    source = Path(source).resolve()
    output = Path(output).resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Schema-202 Collective candidate not found: {source}")
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite an existing schema-203 candidate: {output}")
    if source == output:
        raise UpgradeError("Source and output candidate paths must be different.")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = Path(backup_path).resolve() if backup_path else (DEFAULT_BACKUP_DIR / f"shop_collective_v202_pre_203_{stamp}.db").resolve()
    report_path = Path(report_path).resolve() if report_path else (DEFAULT_BACKUP_DIR / f"collective_payments_schema_migration_{stamp}.json").resolve()
    if backup_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing pre-migration backup: {backup_path}")
    if report_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing migration report: {report_path}")
    if backup_path in (source, output) or report_path in (source, output, backup_path):
        raise UpgradeError("Source, output, backup and report paths must all be different.")

    source_conn = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=30)
    source_conn.row_factory = sqlite3.Row
    output_created = False
    try:
        version = int(source_conn.execute("PRAGMA user_version").fetchone()[0])
        if version != 202:
            raise UpgradeError(f"Source candidate schema must be 202; found {version}.")
        source_integrity, source_fk = integrity(source_conn)
        if source_integrity != "ok" or source_fk:
            raise UpgradeError(f"Source candidate is not clean: integrity={source_integrity}; FK errors={source_fk}.")
        recon = source_conn.execute("""SELECT COUNT(*) total,
            COALESCE(SUM(CASE WHEN passed=0 THEN 1 ELSE 0 END),0) failed
            FROM collective_migration_reconciliation""").fetchone()
        if not recon or int(recon["total"]) != 28 or int(recon["failed"]) != 0:
            raise UpgradeError("The original 28/28 collective migration reconciliation is not clean.")
        required = {"sales", "collective_invoice_balances", "customer_payments",
                    "payment_invoice_allocations", "invoice_investor_balances",
                    "payment_investor_allocations", "collective_sync_outbox",
                    "schema_migrations", "invoice_cancellations"}
        existing = {r[0] for r in source_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = sorted(required - existing)
        if missing:
            raise UpgradeError("Schema-202 source is missing required tables: " + ", ".join(missing))

        logical_before = logical_sha256(source_conn)
        preserve_names = (
            "sales", "sale_items", "collective_invoice_balances", "customer_payments",
            "payment_invoice_allocations", "payment_investor_allocations",
            "invoice_investor_balances", "sales_returns", "sales_return_lines",
            "credit_notes", "credit_note_lines", "purchase_entries", "purchase_lines",
            "purchase_returns", "purchase_return_lines", "supplier_payments",
            "business_expenses", "collective_business_expenses", "collective_sync_outbox",
        )
        before_counts = table_counts(source_conn, preserve_names)

        backup_path.parent.mkdir(parents=True, exist_ok=True)
        backup_conn = sqlite3.connect(backup_path, timeout=30)
        try:
            source_conn.backup(backup_conn, pages=256, sleep=0.1)
            backup_conn.commit()
        finally:
            backup_conn.close()

        backup_conn = sqlite3.connect(backup_path.as_uri() + "?mode=ro", uri=True)
        try:
            backup_integrity, backup_fk = integrity(backup_conn)
            if backup_integrity != "ok" or backup_fk:
                raise UpgradeError(f"Pre-migration backup failed verification: {backup_integrity}; FK errors={backup_fk}.")
            if table_counts(backup_conn, preserve_names) != before_counts:
                raise UpgradeError("Pre-migration backup row counts do not match the source candidate.")
            if logical_sha256(backup_conn) != logical_before:
                raise UpgradeError("Pre-migration backup logical contents do not exactly match the source candidate.")
            if int(backup_conn.execute("PRAGMA user_version").fetchone()[0]) != 202:
                raise UpgradeError("Pre-migration backup schema version does not match schema 202.")
        finally:
            backup_conn.close()

        output.parent.mkdir(parents=True, exist_ok=True)
        dst = sqlite3.connect(output, timeout=30)
        output_created = True
        try:
            source_conn.backup(dst, pages=256, sleep=0.1)
            dst.commit()
        finally:
            dst.close()

        copied = sqlite3.connect(output.as_uri() + "?mode=ro", uri=True)
        try:
            if logical_sha256(copied) != logical_before:
                raise UpgradeError("New candidate copy does not exactly match the schema-202 source before migration.")
            if int(copied.execute("PRAGMA user_version").fetchone()[0]) != 202:
                raise UpgradeError("New candidate copy has an unexpected schema version before migration.")
        finally:
            copied.close()

        conn = sqlite3.connect(output, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            conn.execute("BEGIN IMMEDIATE")
            apply_schema_203(conn)
            out_integrity, out_fk = integrity(conn)
            if out_integrity != "ok" or out_fk:
                raise UpgradeError(f"Schema-203 candidate failed integrity: {out_integrity}; FK errors={out_fk}.")
            after_counts = table_counts(conn, preserve_names)
            if after_counts != before_counts:
                raise UpgradeError("Historical financial/business row counts changed during schema upgrade.")
            new_payment_counts = {
                "collective_customer_payments": int(conn.execute("SELECT COUNT(*) FROM collective_customer_payments").fetchone()[0]),
                "collective_payment_invoice_allocations": int(conn.execute("SELECT COUNT(*) FROM collective_payment_invoice_allocations").fetchone()[0]),
            }
            if any(new_payment_counts.values()):
                raise UpgradeError("New collective payment tables must start empty; unexpected rows were found.")
            conn.commit()
        except Exception:
            conn.rollback()
            conn.close()
            output.unlink(missing_ok=True)
            output_created = False
            raise
        else:
            conn.close()

        source_logical_after = logical_sha256(source_conn)
        if logical_before != source_logical_after:
            output.unlink(missing_ok=True)
            output_created = False
            raise UpgradeError("Source schema-202 candidate changed during migration; output candidate removed.")
    except Exception:
        if output_created:
            output.unlink(missing_ok=True)
        raise
    finally:
        source_conn.close()

    out_conn = sqlite3.connect(output.as_uri() + "?mode=ro", uri=True)
    try:
        out_integrity, out_fk = integrity(out_conn)
        version = int(out_conn.execute("PRAGMA user_version").fetchone()[0])
        tables = int(out_conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchone()[0])
        triggers = [r[0] for r in out_conn.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'trg_collective_payment_%' ORDER BY name"
        )]
    finally:
        out_conn.close()

    result = {
        "status": "PASS",
        "source": str(source),
        "source_schema": 202,
        "output_candidate": str(output),
        "candidate_schema": version,
        "backup": str(backup_path),
        "backup_sha256": sha256_file(backup_path),
        "source_logical_sha256": logical_before,
        "source_unchanged": True,
        "preserved_row_counts": before_counts,
        "new_collective_payment_rows": new_payment_counts,
        "tables": tables,
        "integrity": out_integrity,
        "foreign_key_errors": out_fk,
        "payment_triggers": triggers,
        "legacy_investor_payment_rows_preserved": True,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    result["report"] = str(report_path)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Create schema-203 collective customer payment candidate.")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--backup", type=Path, default=None)
    parser.add_argument("--report", type=Path, default=None)
    args = parser.parse_args()
    result = upgrade(args.source, args.output, args.backup, args.report)
    print("===== COLLECTIVE CUSTOMER PAYMENTS SCHEMA 203 CREATED =====")
    for key, value in result.items():
        print(f"{key}: {value}")
    print("Original shop.db, frozen Investor Edition and schema-202 candidate were not modified.")
    print("RESULT: COLLECTIVE PAYMENT FOUNDATION CANDIDATE CREATED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
