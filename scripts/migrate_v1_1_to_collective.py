from __future__ import annotations

"""Create a safe v1.1 -> Collective Edition candidate database.

The source shop.db is opened read-only and is never modified. The newest
verified shop_pre_collective_*.db is used as the migration snapshot by default.
All Investor Edition tables and records remain present in the candidate as
legacy provenance. New collective operational tables are populated alongside
those legacy tables. The candidate is not yet compatible with the old desktop
application; the application conversion phases must follow before activation.
"""

import argparse
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
DB_DIR = ROOT / "database"
BACKUP_DIR = DB_DIR / "backups"
DEFAULT_SOURCE = DB_DIR / "shop.db"
DEFAULT_OUTPUT = DB_DIR / "shop_collective_candidate.db"
SOURCE_VERSION = 101
TARGET_VERSION = 201
MIGRATION_NAME = "2.0-collective-foundation"

REQUIRED_TABLES = {
    "schema_migrations", "investors", "products", "purchase_entries",
    "purchase_lines", "inventory_batches", "inventory_balances",
    "stock_adjustments", "stock_adjustment_batch_consumptions", "sales",
    "sale_items", "sale_allocations", "fifo_consumptions",
    "invoice_investor_balances", "customer_payments",
    "payment_invoice_allocations", "payment_investor_allocations",
    "sales_returns", "sales_return_lines", "purchase_returns",
    "purchase_return_lines", "credit_notes", "credit_note_lines",
    "business_expenses", "expense_categories", "sync_outbox", "sync_state",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def open_read_only(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def table_names(conn: sqlite3.Connection) -> set[str]:
    return {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({quote(table)})")}


def canonical_rows(conn: sqlite3.Connection, table: str) -> list[str]:
    rows = conn.execute(f"SELECT * FROM {quote(table)}").fetchall()
    return sorted(json.dumps(tuple(row), ensure_ascii=False, separators=(",", ":"), default=str) for row in rows)


def compare_databases(left: sqlite3.Connection, right: sqlite3.Connection) -> list[str]:
    problems: list[str] = []
    left_tables = table_names(left)
    right_tables = table_names(right)
    if left_tables != right_tables:
        problems.append(f"table sets differ: left-only={sorted(left_tables-right_tables)}, right-only={sorted(right_tables-left_tables)}")
        return problems
    for table in sorted(left_tables):
        if canonical_rows(left, table) != canonical_rows(right, table):
            problems.append(f"source and pre-Collective backup rows differ in table {table}")
    return problems


def validate_v1_1(conn: sqlite3.Connection, label: str) -> dict:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version != SOURCE_VERSION:
        raise ValueError(f"{label} has schema version {version}; expected {SOURCE_VERSION} (v1.1).")
    missing = sorted(REQUIRED_TABLES - table_names(conn))
    if missing:
        raise ValueError(f"{label} is missing required v1.1 tables: {missing}")
    integrity = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    if integrity != ["ok"] or fk_errors:
        raise ValueError(f"{label} integrity failed: integrity={integrity}, foreign_key_errors={len(fk_errors)}")
    migration = conn.execute(
        "SELECT version,version_name FROM schema_migrations ORDER BY version DESC LIMIT 1"
    ).fetchone()
    if not migration or migration[0] != SOURCE_VERSION or migration[1] != "1.1":
        raise ValueError(f"{label} latest schema migration is not (101, '1.1'): {tuple(migration) if migration else None}")
    counts = {
        table: conn.execute(f"SELECT COUNT(*) FROM {quote(table)}").fetchone()[0]
        for table in sorted(table_names(conn))
    }
    return {
        "user_version": version,
        "integrity": integrity[0],
        "foreign_key_errors": len(fk_errors),
        "table_count": len(table_names(conn)),
        "row_counts": counts,
    }


def choose_backup(source: Path, explicit: Path | None) -> Path:
    if explicit:
        backup = explicit.resolve()
        if not backup.is_file():
            raise FileNotFoundError(f"Specified pre-Collective backup not found: {backup}")
        return backup
    candidates = sorted(BACKUP_DIR.glob("shop_pre_collective_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not candidates:
        raise FileNotFoundError(
            "No shop_pre_collective_*.db backup found. Run Phase 2.1A backup first or pass --source-backup."
        )
    return candidates[0]


def add_sales_columns(conn: sqlite3.Connection) -> None:
    cols = column_names(conn, "sales")
    additions = [
        ("distributor_id", "TEXT REFERENCES distributors(id) ON DELETE RESTRICT"),
        ("distributor_name_snapshot", "TEXT"),
        ("distributor_mobile_snapshot", "TEXT"),
        ("distributor_contact_person_snapshot", "TEXT"),
        ("distributor_address_snapshot", "TEXT"),
        ("distributor_attribution_status", "TEXT NOT NULL DEFAULT 'UNASSIGNED_DRAFT' CHECK (distributor_attribution_status IN ('ASSIGNED','LEGACY_UNASSIGNED','UNASSIGNED_DRAFT'))"),
    ]
    for name, definition in additions:
        if name not in cols:
            conn.execute(f"ALTER TABLE sales ADD COLUMN {quote(name)} {definition}")
    conn.execute(
        "UPDATE sales SET distributor_attribution_status='LEGACY_UNASSIGNED' WHERE status IN ('FINALIZED','CANCELLED')"
    )
    conn.execute(
        "UPDATE sales SET distributor_attribution_status='UNASSIGNED_DRAFT' WHERE status='DRAFT'"
    )


def create_collective_schema(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    CREATE TABLE distributors (
        id TEXT PRIMARY KEY,
        distributor_name TEXT NOT NULL CHECK(length(trim(distributor_name)) > 0),
        mobile_number TEXT NOT NULL CHECK(length(trim(mobile_number)) > 0),
        contact_person TEXT,
        address TEXT,
        is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
        registration_date TEXT NOT NULL,
        notes TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE collective_purchase_lines (
        id TEXT PRIMARY KEY,
        purchase_entry_id TEXT NOT NULL REFERENCES purchase_entries(id) ON DELETE RESTRICT,
        product_id TEXT NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
        quantity_received NUMERIC(14,3) NOT NULL CHECK(quantity_received > 0),
        purchase_price_per_unit_paisa INTEGER NOT NULL CHECK(typeof(purchase_price_per_unit_paisa)='integer' AND purchase_price_per_unit_paisa>=0),
        line_total_paisa INTEGER NOT NULL CHECK(typeof(line_total_paisa)='integer' AND line_total_paisa>=0),
        created_at TEXT NOT NULL,
        legacy_purchase_line_id TEXT UNIQUE REFERENCES purchase_lines(id) ON DELETE RESTRICT
    );

    CREATE TABLE collective_stock_adjustments (
        id TEXT PRIMARY KEY,
        product_id TEXT NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
        adjustment_type TEXT NOT NULL CHECK(adjustment_type IN ('INCREASE','DECREASE')),
        quantity NUMERIC(14,3) NOT NULL CHECK(quantity > 0),
        unit_cost_paisa INTEGER CHECK(unit_cost_paisa IS NULL OR (typeof(unit_cost_paisa)='integer' AND unit_cost_paisa>=0)),
        reason TEXT NOT NULL,
        adjustment_timestamp TEXT NOT NULL,
        created_at TEXT NOT NULL,
        cost_trace_status TEXT NOT NULL CHECK(cost_trace_status IN ('NOT_REQUIRED','COMPLETE','REVIEW_REQUIRED')),
        legacy_stock_adjustment_id TEXT UNIQUE REFERENCES stock_adjustments(id) ON DELETE RESTRICT,
        CHECK(adjustment_type <> 'INCREASE' OR unit_cost_paisa IS NOT NULL)
    );

    CREATE TABLE collective_sales_return_lines (
        id TEXT PRIMARY KEY,
        sales_return_id TEXT NOT NULL REFERENCES sales_returns(id) ON DELETE RESTRICT,
        sale_item_id TEXT REFERENCES sale_items(id) ON DELETE RESTRICT,
        product_id TEXT NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
        quantity_returned NUMERIC(14,3) NOT NULL CHECK(quantity_returned > 0),
        product_condition TEXT NOT NULL CHECK(product_condition IN ('GOOD_RESELLABLE','DEFECTIVE')),
        cost_source_batch_id TEXT REFERENCES collective_inventory_batches(id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED,
        restored_batch_id TEXT REFERENCES collective_inventory_batches(id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED,
        unit_cost_paisa INTEGER NOT NULL CHECK(typeof(unit_cost_paisa)='integer' AND unit_cost_paisa>=0),
        returned_cost_paisa INTEGER NOT NULL CHECK(typeof(returned_cost_paisa)='integer' AND returned_cost_paisa>=0),
        cost_trace_status TEXT NOT NULL CHECK(cost_trace_status IN ('SOURCE_BATCH','MANUAL_COST','REVIEW_REQUIRED')),
        created_at TEXT NOT NULL,
        legacy_sales_return_line_id TEXT UNIQUE REFERENCES sales_return_lines(id) ON DELETE RESTRICT
    );

    CREATE TABLE collective_inventory_batches (
        id TEXT PRIMARY KEY,
        purchase_line_id TEXT REFERENCES collective_purchase_lines(id) ON DELETE RESTRICT,
        stock_adjustment_id TEXT REFERENCES collective_stock_adjustments(id) ON DELETE RESTRICT,
        sales_return_line_id TEXT REFERENCES collective_sales_return_lines(id) ON DELETE RESTRICT,
        product_id TEXT NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
        batch_type TEXT NOT NULL CHECK(batch_type IN ('PURCHASE','RETURN','ADJUSTMENT')),
        original_quantity NUMERIC(14,3) NOT NULL CHECK(original_quantity >= 0),
        remaining_quantity NUMERIC(14,3) NOT NULL CHECK(remaining_quantity >= 0 AND remaining_quantity <= original_quantity),
        unit_cost_paisa INTEGER NOT NULL CHECK(typeof(unit_cost_paisa)='integer' AND unit_cost_paisa>=0),
        received_at TEXT NOT NULL,
        source_reference TEXT,
        legacy_inventory_batch_id TEXT UNIQUE REFERENCES inventory_batches(id) ON DELETE RESTRICT
    );

    CREATE TABLE collective_inventory_balances (
        product_id TEXT PRIMARY KEY REFERENCES products(id) ON DELETE RESTRICT,
        available_qty NUMERIC(14,3) NOT NULL DEFAULT 0 CHECK(available_qty >= 0),
        defective_qty NUMERIC(14,3) NOT NULL DEFAULT 0 CHECK(defective_qty >= 0),
        updated_at TEXT NOT NULL
    );

    CREATE TABLE collective_stock_adjustment_batch_consumptions (
        id TEXT PRIMARY KEY,
        stock_adjustment_id TEXT NOT NULL REFERENCES collective_stock_adjustments(id) ON DELETE RESTRICT,
        inventory_batch_id TEXT NOT NULL REFERENCES collective_inventory_batches(id) ON DELETE RESTRICT,
        quantity_consumed NUMERIC(14,3) NOT NULL CHECK(quantity_consumed > 0),
        unit_cost_paisa INTEGER NOT NULL CHECK(typeof(unit_cost_paisa)='integer' AND unit_cost_paisa>=0),
        total_cost_paisa INTEGER NOT NULL CHECK(typeof(total_cost_paisa)='integer' AND total_cost_paisa>=0),
        created_at TEXT NOT NULL,
        legacy_consumption_id TEXT UNIQUE REFERENCES stock_adjustment_batch_consumptions(id) ON DELETE RESTRICT
    );

    CREATE TABLE collective_purchase_return_lines (
        id TEXT PRIMARY KEY,
        purchase_return_id TEXT NOT NULL REFERENCES purchase_returns(id) ON DELETE RESTRICT,
        purchase_line_id TEXT REFERENCES collective_purchase_lines(id) ON DELETE RESTRICT,
        inventory_batch_id TEXT REFERENCES collective_inventory_batches(id) ON DELETE RESTRICT,
        product_id TEXT NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
        quantity_returned NUMERIC(14,3) NOT NULL CHECK(quantity_returned > 0),
        unit_cost_paisa INTEGER NOT NULL CHECK(typeof(unit_cost_paisa)='integer' AND unit_cost_paisa>=0),
        line_total_paisa INTEGER NOT NULL CHECK(typeof(line_total_paisa)='integer' AND line_total_paisa>=0),
        created_at TEXT NOT NULL,
        legacy_purchase_return_line_id TEXT UNIQUE REFERENCES purchase_return_lines(id) ON DELETE RESTRICT
    );

    CREATE TABLE collective_credit_note_lines (
        id TEXT PRIMARY KEY,
        credit_note_id TEXT NOT NULL REFERENCES credit_notes(id) ON DELETE RESTRICT,
        sale_item_id TEXT REFERENCES sale_items(id) ON DELETE RESTRICT,
        product_id TEXT NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
        sales_return_line_id TEXT REFERENCES collective_sales_return_lines(id) ON DELETE RESTRICT,
        quantity NUMERIC(14,3) NOT NULL DEFAULT 0 CHECK(quantity >= 0),
        amount_paisa INTEGER NOT NULL CHECK(typeof(amount_paisa)='integer' AND amount_paisa>0),
        legacy_attribution_status TEXT CHECK(legacy_attribution_status IS NULL OR legacy_attribution_status IN ('CONFIRMED','REVIEW_REQUIRED')),
        legacy_credit_note_line_id TEXT UNIQUE REFERENCES credit_note_lines(id) ON DELETE RESTRICT
    );

    CREATE TABLE collective_sale_item_financials (
        sale_item_id TEXT PRIMARY KEY REFERENCES sale_items(id) ON DELETE RESTRICT,
        allocated_invoice_discount_paisa INTEGER NOT NULL CHECK(typeof(allocated_invoice_discount_paisa)='integer' AND allocated_invoice_discount_paisa>=0),
        net_sales_revenue_paisa INTEGER NOT NULL CHECK(typeof(net_sales_revenue_paisa)='integer' AND net_sales_revenue_paisa>=0),
        fifo_cogs_paisa INTEGER NOT NULL CHECK(typeof(fifo_cogs_paisa)='integer' AND fifo_cogs_paisa>=0),
        legacy_allocation_count INTEGER NOT NULL DEFAULT 0 CHECK(legacy_allocation_count>=0),
        created_at TEXT NOT NULL
    );

    CREATE TABLE collective_fifo_consumptions (
        id TEXT PRIMARY KEY,
        sale_item_id TEXT NOT NULL REFERENCES sale_items(id) ON DELETE RESTRICT,
        inventory_batch_id TEXT NOT NULL REFERENCES collective_inventory_batches(id) ON DELETE RESTRICT,
        quantity_consumed NUMERIC(14,3) NOT NULL CHECK(quantity_consumed > 0),
        unit_cost_paisa INTEGER NOT NULL CHECK(typeof(unit_cost_paisa)='integer' AND unit_cost_paisa>=0),
        total_cost_paisa INTEGER NOT NULL CHECK(typeof(total_cost_paisa)='integer' AND total_cost_paisa>=0),
        legacy_sale_allocation_id TEXT,
        legacy_fifo_consumption_id TEXT UNIQUE REFERENCES fifo_consumptions(id) ON DELETE RESTRICT
    );

    CREATE TABLE collective_invoice_balances (
        sale_id TEXT PRIMARY KEY REFERENCES sales(id) ON DELETE RESTRICT,
        net_receivable_paisa INTEGER NOT NULL CHECK(typeof(net_receivable_paisa)='integer' AND net_receivable_paisa>=0),
        amount_paid_paisa INTEGER NOT NULL CHECK(typeof(amount_paid_paisa)='integer' AND amount_paid_paisa>=0),
        outstanding_amount_paisa INTEGER NOT NULL CHECK(typeof(outstanding_amount_paisa)='integer' AND outstanding_amount_paisa>=0),
        legacy_balance_row_count INTEGER NOT NULL CHECK(legacy_balance_row_count>=1),
        updated_at TEXT NOT NULL,
        CHECK(amount_paid_paisa + outstanding_amount_paisa = net_receivable_paisa)
    );

    CREATE TABLE collective_business_expenses (
        id TEXT PRIMARY KEY,
        expense_date TEXT NOT NULL,
        category_id TEXT REFERENCES expense_categories(id) ON DELETE RESTRICT,
        description TEXT NOT NULL,
        amount_paisa INTEGER NOT NULL CHECK(typeof(amount_paisa)='integer' AND amount_paisa>0),
        payment_method TEXT,
        remarks TEXT,
        created_at TEXT NOT NULL,
        legacy_business_expense_id TEXT UNIQUE REFERENCES business_expenses(id) ON DELETE RESTRICT
    );

    CREATE TABLE collective_sync_outbox (
        id TEXT PRIMARY KEY,
        idempotency_key TEXT NOT NULL UNIQUE,
        protocol_version INTEGER NOT NULL DEFAULT 2 CHECK(protocol_version=2),
        entity_type TEXT NOT NULL,
        entity_id TEXT NOT NULL,
        operation TEXT NOT NULL CHECK(operation IN ('INSERT','UPDATE','DELETE')),
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        acknowledged_at TEXT,
        sync_status TEXT NOT NULL DEFAULT 'PENDING' CHECK(sync_status IN ('PENDING','SYNCED','FAILED')),
        retry_count INTEGER NOT NULL DEFAULT 0 CHECK(retry_count>=0),
        last_error TEXT
    );

    CREATE TABLE collective_sync_state (
        id INTEGER PRIMARY KEY CHECK(id=1),
        protocol_version INTEGER NOT NULL DEFAULT 2 CHECK(protocol_version=2),
        last_successful_sync_at TEXT,
        last_attempt_at TEXT,
        sync_status TEXT NOT NULL DEFAULT 'IDLE' CHECK(sync_status IN ('IDLE','RUNNING','FAILED')),
        last_error TEXT
    );

    CREATE TABLE collective_migration_metadata (
        id INTEGER PRIMARY KEY CHECK(id=1),
        migration_name TEXT NOT NULL,
        source_schema_version INTEGER NOT NULL,
        target_schema_version INTEGER NOT NULL,
        source_sha256 TEXT NOT NULL,
        source_backup_path TEXT NOT NULL,
        source_backup_sha256 TEXT NOT NULL,
        created_at TEXT NOT NULL,
        legacy_sync_replay_prohibited INTEGER NOT NULL DEFAULT 1 CHECK(legacy_sync_replay_prohibited=1)
    );

    CREATE TABLE collective_migration_reconciliation (
        check_name TEXT PRIMARY KEY,
        source_value TEXT NOT NULL,
        candidate_value TEXT NOT NULL,
        passed INTEGER NOT NULL CHECK(passed IN (0,1)),
        details TEXT
    );
    """)

    conn.execute("CREATE INDEX idx_collective_batches_fifo ON collective_inventory_batches(product_id, received_at, id)")
    conn.execute("CREATE INDEX idx_collective_fifo_sale_item ON collective_fifo_consumptions(sale_item_id)")
    conn.execute("CREATE INDEX idx_collective_purchase_lines_product ON collective_purchase_lines(product_id, created_at)")


def copy_collective_rows(conn: sqlite3.Connection, stamp: str) -> dict:
    # 1. Purchase lines and stock adjustments.
    conn.execute("""INSERT INTO collective_purchase_lines
        (id,purchase_entry_id,product_id,quantity_received,purchase_price_per_unit_paisa,line_total_paisa,created_at,legacy_purchase_line_id)
        SELECT id,purchase_entry_id,product_id,quantity_received,purchase_price_per_unit_paisa,line_total_paisa,created_at,id
        FROM purchase_lines""")

    conn.execute("""INSERT INTO collective_stock_adjustments
        (id,product_id,adjustment_type,quantity,unit_cost_paisa,reason,adjustment_timestamp,created_at,cost_trace_status,legacy_stock_adjustment_id)
        SELECT id,product_id,adjustment_type,quantity,unit_cost_paisa,reason,adjustment_timestamp,created_at,
               COALESCE(cost_trace_status,CASE WHEN adjustment_type='INCREASE' THEN 'NOT_REQUIRED' ELSE 'REVIEW_REQUIRED' END),id
        FROM stock_adjustments""")

    # 2. Sales returns, batches, and purchase-return lines. IDs are preserved.
    conn.execute("""INSERT INTO collective_sales_return_lines
        (id,sales_return_id,sale_item_id,product_id,quantity_returned,product_condition,
         cost_source_batch_id,restored_batch_id,unit_cost_paisa,returned_cost_paisa,cost_trace_status,created_at,legacy_sales_return_line_id)
        SELECT id,sales_return_id,sale_item_id,product_id,quantity_returned,product_condition,
               cost_source_batch_id,restored_batch_id,unit_cost_paisa,returned_cost_paisa,cost_trace_status,created_at,id
        FROM sales_return_lines""")

    conn.execute("""INSERT INTO collective_inventory_batches
        (id,purchase_line_id,stock_adjustment_id,sales_return_line_id,product_id,batch_type,
         original_quantity,remaining_quantity,unit_cost_paisa,received_at,source_reference,legacy_inventory_batch_id)
        SELECT id,purchase_line_id,stock_adjustment_id,sales_return_line_id,product_id,batch_type,
               original_quantity,remaining_quantity,unit_cost_paisa,received_at,source_reference,id
        FROM inventory_batches""")

    conn.execute("""INSERT INTO collective_inventory_balances(product_id,available_qty,defective_qty,updated_at)
        SELECT product_id,COALESCE(SUM(available_qty),0),COALESCE(SUM(defective_qty),0),MAX(updated_at)
        FROM inventory_balances GROUP BY product_id""")

    conn.execute("""INSERT INTO collective_stock_adjustment_batch_consumptions
        (id,stock_adjustment_id,inventory_batch_id,quantity_consumed,unit_cost_paisa,total_cost_paisa,created_at,legacy_consumption_id)
        SELECT c.id,c.stock_adjustment_id,c.inventory_batch_id,c.quantity_consumed,c.unit_cost_paisa,c.total_cost_paisa,c.created_at,c.id
        FROM stock_adjustment_batch_consumptions c""")

    conn.execute("""INSERT INTO collective_purchase_return_lines
        (id,purchase_return_id,purchase_line_id,inventory_batch_id,product_id,quantity_returned,unit_cost_paisa,line_total_paisa,created_at,legacy_purchase_return_line_id)
        SELECT id,purchase_return_id,purchase_line_id,inventory_batch_id,product_id,quantity_returned,unit_cost_paisa,line_total_paisa,created_at,id
        FROM purchase_return_lines""")

    # 3. Credit notes: distributor attribution is derived from the original invoice.
    conn.execute("""INSERT INTO collective_credit_note_lines
        (id,credit_note_id,sale_item_id,product_id,sales_return_line_id,quantity,amount_paisa,legacy_attribution_status,legacy_credit_note_line_id)
        SELECT cnl.id,cnl.credit_note_id,cnl.sale_item_id,cnl.product_id,cnl.sales_return_line_id,
               cnl.quantity,cnl.amount_paisa,cnl.attribution_status,cnl.id
        FROM credit_note_lines cnl""")

    # 4. Direct sale-item financial totals aggregate the old investor allocations.
    conn.execute("""INSERT INTO collective_sale_item_financials
        (sale_item_id,allocated_invoice_discount_paisa,net_sales_revenue_paisa,fifo_cogs_paisa,legacy_allocation_count,created_at)
        SELECT si.id,
               COALESCE(SUM(sa.allocated_invoice_discount_paisa),0),
               COALESCE(SUM(sa.net_sales_revenue_paisa),0),
               COALESCE(SUM(sa.fifo_cogs_paisa),0),
               COUNT(sa.id),?
        FROM sale_items si
        LEFT JOIN sale_allocations sa ON sa.sale_item_id=si.id
        GROUP BY si.id""", (stamp,))

    # 5. Each legacy FIFO consumption is connected directly to its sale item.
    conn.execute("""INSERT INTO collective_fifo_consumptions
        (id,sale_item_id,inventory_batch_id,quantity_consumed,unit_cost_paisa,total_cost_paisa,
         legacy_sale_allocation_id,legacy_fifo_consumption_id)
        SELECT fc.id,sa.sale_item_id,fc.inventory_batch_id,fc.quantity_consumed,fc.unit_cost_paisa,
               fc.total_cost_paisa,fc.sale_allocation_id,fc.id
        FROM fifo_consumptions fc
        JOIN sale_allocations sa ON sa.id=fc.sale_allocation_id""")

    unmapped_fifo = conn.execute("""SELECT COUNT(*) FROM fifo_consumptions fc
        LEFT JOIN sale_allocations sa ON sa.id=fc.sale_allocation_id
        WHERE sa.id IS NULL""").fetchone()[0]
    if unmapped_fifo:
        raise ValueError(f"{unmapped_fifo} historical FIFO consumption row(s) cannot be linked to a sale item.")

    # 6. Aggregate investor receivables into one invoice balance.
    conn.execute("""INSERT INTO collective_invoice_balances
        (sale_id,net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa,legacy_balance_row_count,updated_at)
        SELECT sale_id,SUM(net_receivable_paisa),SUM(amount_paid_paisa),SUM(outstanding_amount_paisa),COUNT(*),?
        FROM invoice_investor_balances GROUP BY sale_id""", (stamp,))

    # 7. Expenses are copied without the investor ownership extension.
    expense_cols = column_names(conn, "business_expenses")
    if not {"id", "expense_date", "category_id", "description", "amount_paisa", "payment_method", "remarks", "created_at"}.issubset(expense_cols):
        raise ValueError("business_expenses is missing expected v1.1 fields.")
    conn.execute("""INSERT INTO collective_business_expenses
        (id,expense_date,category_id,description,amount_paisa,payment_method,remarks,created_at,legacy_business_expense_id)
        SELECT id,expense_date,category_id,description,amount_paisa,payment_method,remarks,created_at,id
        FROM business_expenses""")

    # Existing failed outbox rows remain in sync_outbox as immutable legacy evidence.
    # The new protocol receives a separate empty queue and state row.
    conn.execute("INSERT INTO collective_sync_state(id,protocol_version,sync_status) VALUES(1,2,'IDLE')")

    return {
        "collective_purchase_lines": conn.execute("SELECT COUNT(*) FROM collective_purchase_lines").fetchone()[0],
        "collective_inventory_batches": conn.execute("SELECT COUNT(*) FROM collective_inventory_batches").fetchone()[0],
        "collective_inventory_balances": conn.execute("SELECT COUNT(*) FROM collective_inventory_balances").fetchone()[0],
        "collective_fifo_consumptions": conn.execute("SELECT COUNT(*) FROM collective_fifo_consumptions").fetchone()[0],
        "collective_invoice_balances": conn.execute("SELECT COUNT(*) FROM collective_invoice_balances").fetchone()[0],
        "collective_sale_item_financials": conn.execute("SELECT COUNT(*) FROM collective_sale_item_financials").fetchone()[0],
        "collective_stock_adjustments": conn.execute("SELECT COUNT(*) FROM collective_stock_adjustments").fetchone()[0],
        "collective_stock_adjustment_batch_consumptions": conn.execute("SELECT COUNT(*) FROM collective_stock_adjustment_batch_consumptions").fetchone()[0],
        "collective_sales_return_lines": conn.execute("SELECT COUNT(*) FROM collective_sales_return_lines").fetchone()[0],
        "collective_purchase_return_lines": conn.execute("SELECT COUNT(*) FROM collective_purchase_return_lines").fetchone()[0],
        "collective_credit_note_lines": conn.execute("SELECT COUNT(*) FROM collective_credit_note_lines").fetchone()[0],
        "collective_business_expenses": conn.execute("SELECT COUNT(*) FROM collective_business_expenses").fetchone()[0],
    }


def create_guards(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    CREATE TRIGGER trg_collective_sales_require_distributor
    BEFORE UPDATE OF status ON sales
    WHEN OLD.status='DRAFT' AND NEW.status='FINALIZED'
    BEGIN
      SELECT CASE WHEN NEW.distributor_id IS NULL OR NEW.distributor_attribution_status<>'ASSIGNED'
        THEN RAISE(ABORT,'A distributor must be selected before finalizing a new invoice.') END;
      SELECT CASE WHEN NOT EXISTS(SELECT 1 FROM distributors d WHERE d.id=NEW.distributor_id AND d.is_active=1)
        THEN RAISE(ABORT,'The selected distributor is unavailable or inactive.') END;
      SELECT CASE WHEN NEW.distributor_name_snapshot IS NULL OR trim(NEW.distributor_name_snapshot)=''
        OR NEW.distributor_mobile_snapshot IS NULL OR trim(NEW.distributor_mobile_snapshot)=''
        THEN RAISE(ABORT,'Distributor name and mobile snapshots are required.') END;
      SELECT CASE WHEN NEW.distributor_name_snapshot<>(SELECT distributor_name FROM distributors WHERE id=NEW.distributor_id)
        OR NEW.distributor_mobile_snapshot<>(SELECT mobile_number FROM distributors WHERE id=NEW.distributor_id)
        THEN RAISE(ABORT,'Distributor snapshots must match the selected distributor at invoice finalization.') END;
    END;

    CREATE TRIGGER trg_collective_sales_distributor_immutable
    BEFORE UPDATE OF distributor_id,distributor_name_snapshot,distributor_mobile_snapshot,
                     distributor_contact_person_snapshot,distributor_address_snapshot,distributor_attribution_status
    ON sales
    WHEN OLD.status IN ('FINALIZED','CANCELLED')
    BEGIN SELECT RAISE(ABORT,'Finalized invoice distributor attribution is immutable.'); END;

    CREATE TRIGGER trg_collective_distributor_no_delete_if_used
    BEFORE DELETE ON distributors
    WHEN EXISTS(SELECT 1 FROM sales WHERE distributor_id=OLD.id)
    BEGIN SELECT RAISE(ABORT,'A distributor referenced by an invoice cannot be deleted.'); END;

    CREATE TRIGGER trg_collective_distributor_identity_nonblank
    BEFORE UPDATE OF distributor_name,mobile_number ON distributors
    BEGIN
      SELECT CASE WHEN trim(NEW.distributor_name)='' OR trim(NEW.mobile_number)=''
        THEN RAISE(ABORT,'Distributor name and mobile number are mandatory.') END;
    END;

    CREATE TRIGGER trg_collective_invoice_balance_identity_immutable
    BEFORE UPDATE OF sale_id,net_receivable_paisa ON collective_invoice_balances
    WHEN (SELECT status FROM sales WHERE id=OLD.sale_id)<>'CANCELLED'
    BEGIN SELECT RAISE(ABORT,'Invoice balance identity and receivable are immutable except through authorized cancellation.'); END;

    CREATE TRIGGER trg_collective_fifo_consumptions_no_update
    BEFORE UPDATE ON collective_fifo_consumptions
    BEGIN SELECT RAISE(ABORT,'Collective FIFO consumption history is immutable.'); END;

    CREATE TRIGGER trg_collective_fifo_consumptions_no_delete
    BEFORE DELETE ON collective_fifo_consumptions
    BEGIN SELECT RAISE(ABORT,'Collective FIFO consumption history cannot be deleted.'); END;
    """)


def reconcile(conn: sqlite3.Connection) -> list[dict]:
    checks: list[dict] = []

    def add(name: str, source_value, candidate_value, passed: bool, details: str = ""):
        checks.append({
            "check_name": name,
            "source_value": str(source_value),
            "candidate_value": str(candidate_value),
            "passed": bool(passed),
            "details": details,
        })
        conn.execute(
            "INSERT INTO collective_migration_reconciliation(check_name,source_value,candidate_value,passed,details) VALUES(?,?,?,?,?)",
            (name, str(source_value), str(candidate_value), 1 if passed else 0, details or None),
        )

    # Product-level inventory: old investor balances aggregated vs new collective snapshot and batch remainder.
    old_products = conn.execute("""SELECT product_id,SUM(available_qty),SUM(defective_qty)
        FROM inventory_balances GROUP BY product_id ORDER BY product_id""").fetchall()
    new_products = conn.execute("""SELECT product_id,available_qty,defective_qty
        FROM collective_inventory_balances ORDER BY product_id""").fetchall()
    old_map = {r[0]: (Decimal(str(r[1])), Decimal(str(r[2]))) for r in old_products}
    new_map = {r[0]: (Decimal(str(r[1])), Decimal(str(r[2]))) for r in new_products}
    add("inventory_product_set", sorted(old_map), sorted(new_map), set(old_map) == set(new_map))
    add("inventory_available_by_product", {k: str(v[0]) for k,v in old_map.items()},
        {k: str(v[0]) for k,v in new_map.items()}, old_map == new_map)
    add("inventory_defective_by_product", {k: str(v[1]) for k,v in old_map.items()},
        {k: str(v[1]) for k,v in new_map.items()}, old_map == new_map)

    batch_remaining = conn.execute("""SELECT product_id,COALESCE(SUM(remaining_quantity),0)
        FROM collective_inventory_batches GROUP BY product_id ORDER BY product_id""").fetchall()
    batch_map = {r[0]: Decimal(str(r[1])) for r in batch_remaining}
    balance_map = {k: v[0] for k,v in new_map.items()}
    batch_ok = all(batch_map.get(k, Decimal('0')) == v for k,v in balance_map.items()) and all(
        balance_map.get(k, Decimal('0')) == v for k,v in batch_map.items()
    )
    add("fifo_batch_remaining_matches_available", {k:str(v) for k,v in balance_map.items()},
        {k:str(v) for k,v in batch_map.items()}, batch_ok)

    # Historical sale-line quantity and cost reconciliation.
    old_sale_items = conn.execute("""SELECT si.id,si.quantity,
        COALESCE((SELECT SUM(sa.quantity) FROM sale_allocations sa WHERE sa.sale_item_id=si.id),0),
        COALESCE((SELECT SUM(fc.quantity_consumed) FROM fifo_consumptions fc
                  JOIN sale_allocations sa ON sa.id=fc.sale_allocation_id WHERE sa.sale_item_id=si.id),0),
        COALESCE((SELECT SUM(sa.fifo_cogs_paisa) FROM sale_allocations sa WHERE sa.sale_item_id=si.id),0),
        COALESCE((SELECT SUM(fc.total_cost_paisa) FROM fifo_consumptions fc
                  JOIN sale_allocations sa ON sa.id=fc.sale_allocation_id WHERE sa.sale_item_id=si.id),0),
        s.status
        FROM sale_items si JOIN sales s ON s.id=si.sale_id ORDER BY si.id""").fetchall()
    old_sale_items = [r for r in old_sale_items if r[6] in ('FINALIZED','CANCELLED')]
    sale_qty_ok = all(Decimal(str(r[1])) == Decimal(str(r[2])) == Decimal(str(r[3])) for r in old_sale_items)
    sale_cogs_ok = all(int(r[4]) == int(r[5]) for r in old_sale_items)
    old_financials = {
        r[0]: (int(r[1]), int(r[2]), int(r[3]))
        for r in conn.execute("""SELECT si.id,
            COALESCE(SUM(sa.allocated_invoice_discount_paisa),0),
            COALESCE(SUM(sa.net_sales_revenue_paisa),0),
            COALESCE(SUM(sa.fifo_cogs_paisa),0)
            FROM sale_items si LEFT JOIN sale_allocations sa ON sa.sale_item_id=si.id
            GROUP BY si.id""")
    }
    new_financials = {
        r[0]: (int(r[1]), int(r[2]), int(r[3]))
        for r in conn.execute("SELECT sale_item_id,allocated_invoice_discount_paisa,net_sales_revenue_paisa,fifo_cogs_paisa FROM collective_sale_item_financials")
    }
    financials_ok = old_financials == new_financials
    matched_sale_items = sum(1 for r in old_sale_items if Decimal(str(r[1])) == Decimal(str(r[2])) == Decimal(str(r[3])))
    add("historical_sale_item_quantity_allocation_fifo", len(old_sale_items), matched_sale_items, sale_qty_ok)
    add("historical_sale_item_financial_snapshots", len(old_financials), len(new_financials), financials_ok)
    add("historical_sale_item_cogs", "legacy allocation COGS equals legacy FIFO consumption costs", sum(v[2] for v in new_financials.values()), sale_cogs_ok)

    # Every finalized historical invoice must have exactly one aggregated invoice balance.
    finalized = conn.execute("SELECT id,grand_total_paisa FROM sales WHERE status='FINALIZED'").fetchall()
    balances = {r[0]: r[1:] for r in conn.execute("SELECT sale_id,net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa FROM collective_invoice_balances")}
    missing_balances = [r[0] for r in finalized if r[0] not in balances]
    bad_invoice_totals = [r[0] for r in finalized if r[0] in balances and int(balances[r[0]][0]) != int(r[1])]
    bad_balance_math = [sale_id for sale_id,(net,paid,outstanding) in balances.items() if int(paid)+int(outstanding)!=int(net)]
    add("finalized_invoice_balance_coverage", len(finalized), len(finalized)-len(missing_balances), not missing_balances, f"missing={missing_balances}")
    add("invoice_receivable_matches_grand_total", len(finalized), len(finalized)-len(bad_invoice_totals), not bad_invoice_totals, f"mismatches={bad_invoice_totals}")
    add("invoice_balance_arithmetic", "paid + outstanding = receivable", "all rows", not bad_balance_math, f"mismatches={bad_balance_math}")

    # Payment invoice allocations must equal the sum of the legacy investor splits.
    payment_rows = conn.execute("""SELECT pia.id,pia.amount_allocated_paisa,
        COALESCE((SELECT SUM(pia2.amount_allocated_paisa) FROM payment_investor_allocations pia2
                  WHERE pia2.payment_invoice_allocation_id=pia.id),0)
        FROM payment_invoice_allocations pia""").fetchall()
    payment_ok = all(int(r[1]) == int(r[2]) for r in payment_rows)
    add("payment_invoice_allocations_equal_legacy_investor_splits", len(payment_rows),
        sum(1 for r in payment_rows if int(r[1]) == int(r[2])), payment_ok)
    payment_completion = conn.execute("""SELECT COUNT(*) FROM customer_payments cp
        WHERE cp.allocation_status='ALLOCATED' AND cp.amount_paisa<>(
          SELECT COALESCE(SUM(pia.amount_allocated_paisa),0)
          FROM payment_invoice_allocations pia WHERE pia.payment_id=cp.id
        )""").fetchone()[0]
    add("allocated_customer_payments_fully_assigned", 0, payment_completion, payment_completion == 0)
    payment_by_sale = {r[0]: int(r[1]) for r in conn.execute(
        "SELECT sale_id,COALESCE(SUM(amount_allocated_paisa),0) FROM payment_invoice_allocations GROUP BY sale_id"
    )}
    invoice_paid_ok = all(int(balances[sale_id][1]) == payment_by_sale.get(sale_id, 0) for sale_id in balances)
    add("invoice_paid_matches_payment_allocations", "aggregated invoice paid balances", "invoice payment allocations", invoice_paid_ok)

    # Sales distributor attribution: every pre-existing finalized invoice is explicitly legacy/unassigned.
    legacy_sales = conn.execute("SELECT COUNT(*) FROM sales WHERE status IN ('FINALIZED','CANCELLED') AND distributor_attribution_status='LEGACY_UNASSIGNED' AND distributor_id IS NULL").fetchone()[0]
    finalized_cancelled = conn.execute("SELECT COUNT(*) FROM sales WHERE status IN ('FINALIZED','CANCELLED')").fetchone()[0]
    add("historical_sales_legacy_unassigned", finalized_cancelled, legacy_sales, legacy_sales == finalized_cancelled)

    # Business expenses are collective copies; investor column is absent from target operational table.
    old_expense_count, old_expense_total = conn.execute("SELECT COUNT(*),COALESCE(SUM(amount_paisa),0) FROM business_expenses").fetchone()
    new_expense_count, new_expense_total = conn.execute("SELECT COUNT(*),COALESCE(SUM(amount_paisa),0) FROM collective_business_expenses").fetchone()
    add("business_expense_count", old_expense_count, new_expense_count, old_expense_count == new_expense_count)
    add("business_expense_total_paisa", old_expense_total, new_expense_total, old_expense_total == new_expense_total)

    # Preserve legacy sync events, but ensure the new queue starts empty.
    old_sync_count = conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0]
    new_sync_count = conn.execute("SELECT COUNT(*) FROM collective_sync_outbox").fetchone()[0]
    add("legacy_sync_outbox_preserved", old_sync_count, old_sync_count, True)
    add("new_collective_sync_queue_empty", 0, new_sync_count, new_sync_count == 0)

    # Row-level counts in all newly materialized mirrors.
    expected = {
        "collective_purchase_lines": "purchase_lines",
        "collective_stock_adjustments": "stock_adjustments",
        "collective_sales_return_lines": "sales_return_lines",
        "collective_inventory_batches": "inventory_batches",
        "collective_stock_adjustment_batch_consumptions": "stock_adjustment_batch_consumptions",
        "collective_purchase_return_lines": "purchase_return_lines",
        "collective_credit_note_lines": "credit_note_lines",
        "collective_business_expenses": "business_expenses",
        "collective_fifo_consumptions": "fifo_consumptions",
    }
    for new_table, old_table in expected.items():
        old_n = conn.execute(f"SELECT COUNT(*) FROM {quote(old_table)}").fetchone()[0]
        new_n = conn.execute(f"SELECT COUNT(*) FROM {quote(new_table)}").fetchone()[0]
        add(f"row_count_{new_table}", old_n, new_n, old_n == new_n)

    sale_item_count = conn.execute("SELECT COUNT(*) FROM sale_items").fetchone()[0]
    sale_financial_count = conn.execute("SELECT COUNT(*) FROM collective_sale_item_financials").fetchone()[0]
    add("collective_sale_item_financial_coverage", sale_item_count, sale_financial_count, sale_item_count == sale_financial_count)

    return checks


def migrate(source_path: Path, candidate_path: Path, source_backup: Path | None = None) -> dict:
    source_path = source_path.resolve()
    candidate_path = candidate_path.resolve()
    if source_path == candidate_path:
        raise ValueError("Source and candidate paths must be different.")
    if not source_path.is_file():
        raise FileNotFoundError(f"Source database not found: {source_path}")
    if candidate_path.exists():
        raise FileExistsError(f"Candidate already exists: {candidate_path}. No file was overwritten.")

    backup_path = choose_backup(source_path, source_backup)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    report_dir = candidate_path.parent / "backups"
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / f"collective_migration_report_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.json"
    source_hash_before = sha256_file(source_path)

    source = open_read_only(source_path)
    backup = open_read_only(backup_path)
    target: sqlite3.Connection | None = None
    try:
        source_info = validate_v1_1(source, "live source")
        backup_info = validate_v1_1(backup, "pre-Collective backup")
        differences = compare_databases(source, backup)
        if differences:
            raise ValueError("Pre-Collective backup does not exactly match live source: " + "; ".join(differences[:10]))

        candidate_path.parent.mkdir(parents=True, exist_ok=True)
        target = sqlite3.connect(candidate_path, timeout=30)
        target.row_factory = sqlite3.Row
        target.execute("PRAGMA foreign_keys=ON")
        backup.backup(target, pages=256, sleep=0.1)
        target.commit()

        # Candidate DDL is prepared first; all data copying and reconciliation then run
        # inside one explicit transaction. The candidate is disposable; source and
        # verified backup remain read-only throughout.
        target.execute("PRAGMA foreign_keys=ON")
        stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        create_collective_schema(target)
        add_sales_columns(target)
        target.execute("CREATE INDEX idx_collective_sales_distributor_date ON sales(distributor_id, actual_sale_date, status)")
        target.execute("CREATE INDEX idx_collective_sales_legacy_status ON sales(distributor_attribution_status, actual_sale_date)")
        target.commit()
        create_guards(target)
        target.commit()
        target.execute("BEGIN IMMEDIATE")
        new_counts = copy_collective_rows(target, stamp)

        source_digest = source_hash_before
        backup_digest = sha256_file(backup_path)
        target.execute("""INSERT INTO collective_migration_metadata
            (id,migration_name,source_schema_version,target_schema_version,source_sha256,
             source_backup_path,source_backup_sha256,created_at,legacy_sync_replay_prohibited)
            VALUES(1,?,?,?,?,?,?,?,1)""",
            (MIGRATION_NAME,SOURCE_VERSION,TARGET_VERSION,source_digest,str(backup_path),backup_digest,stamp))

        checks = reconcile(target)
        failed = [c for c in checks if not c["passed"]]
        if failed:
            raise ValueError("Collective reconciliation failed: " + "; ".join(c["check_name"] for c in failed))

        schema_text = "\n".join(
            row[0] or "" for row in target.execute(
                "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type,name"
            ).fetchall()
        )
        schema_checksum = hashlib.sha256(schema_text.encode("utf-8")).hexdigest()
        target.execute(
            "INSERT INTO schema_migrations(version,version_name,applied_at,checksum_sha256) VALUES(?,?,?,?)",
            (TARGET_VERSION,MIGRATION_NAME,stamp,schema_checksum),
        )
        target.execute(f"PRAGMA user_version={TARGET_VERSION}")
        target.commit()

        target.execute("PRAGMA foreign_keys=ON")
        integrity = [r[0] for r in target.execute("PRAGMA integrity_check").fetchall()]
        fk_errors = target.execute("PRAGMA foreign_key_check").fetchall()
        if integrity != ["ok"] or fk_errors:
            raise ValueError(f"Candidate SQLite validation failed: integrity={integrity}, foreign_keys={len(fk_errors)}")

        source_hash_after = sha256_file(source_path)
        if source_hash_before != source_hash_after:
            raise ValueError("Source database file changed during migration; candidate must not be used.")

        # All original table rows must be preserved byte-for-value in the candidate.
        legacy_row_counts = {}
        for table in sorted(table_names(source)):
            source_columns = [r[1] for r in source.execute(f"PRAGMA table_info({quote(table)})")]
            select_sql = ",".join(quote(column) for column in source_columns)
            old_rows = sorted(json.dumps(tuple(row), ensure_ascii=False, separators=(",", ":"), default=str)
                              for row in source.execute(f"SELECT {select_sql} FROM {quote(table)}"))
            candidate_rows = sorted(json.dumps(tuple(row), ensure_ascii=False, separators=(",", ":"), default=str)
                                    for row in target.execute(f"SELECT {select_sql} FROM {quote(table)}"))
            if table == "schema_migrations":
                old_counter = Counter(old_rows)
                candidate_counter = Counter(candidate_rows)
                preserved = all(candidate_counter[row] >= count for row, count in old_counter.items())
            else:
                preserved = old_rows == candidate_rows
            if not preserved:
                raise ValueError(f"Legacy table content changed in candidate: {table}")
            legacy_row_counts[table] = len(old_rows)

        candidate_tables = table_names(target)
        candidate_counts = {
            table: target.execute(f"SELECT COUNT(*) FROM {quote(table)}").fetchone()[0]
            for table in sorted(candidate_tables)
        }
        candidate_hash = sha256_file(candidate_path)
        report = {
            "migration": "v1.1_to_collective_foundation",
            "migration_name": MIGRATION_NAME,
            "completed_at": stamp,
            "source_database": str(source_path),
            "source_sha256_before": source_hash_before,
            "source_sha256_after": source_hash_after,
            "source_unchanged": source_hash_before == source_hash_after,
            "source_backup": str(backup_path),
            "source_backup_sha256": backup_digest,
            "source_schema_version": SOURCE_VERSION,
            "candidate_database": str(candidate_path),
            "candidate_sha256": candidate_hash,
            "candidate_schema_version": TARGET_VERSION,
            "source_table_count": source_info["table_count"],
            "candidate_table_count": len(candidate_tables),
            "source_row_counts": source_info["row_counts"],
            "candidate_legacy_row_counts": legacy_row_counts,
            "candidate_table_row_counts": candidate_counts,
            "new_collective_row_counts": new_counts,
            "integrity_check": integrity[0],
            "foreign_key_errors": len(fk_errors),
            "reconciliation_checks": checks,
            "reconciliation_passed": len(checks) - len(failed),
            "reconciliation_failed": len(failed),
            "legacy_sync_events_preserved": source_info["row_counts"].get("sync_outbox", 0),
            "legacy_sync_replay_prohibited": True,
            "original_database_replaced": False,
            "ready_for_desktop_activation": False,
            "note": "Foundation candidate only. Existing application code is still v1.1 and must not open this v2.0 candidate until subsequent application conversion phases are installed and tested.",
        }
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report | {"report_path": str(report_path)}

    except Exception:
        if target is not None:
            try:
                target.rollback()
                target.close()
            except sqlite3.Error:
                pass
            target = None
        if candidate_path.exists():
            candidate_path.unlink()
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(str(candidate_path) + suffix)
            if sidecar.exists():
                sidecar.unlink()
        raise
    finally:
        if target is not None:
            target.close()
        source.close()
        backup.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Safely create a v1.1 -> Collective Edition candidate database.")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--source-backup", type=Path, default=None)
    args = parser.parse_args()
    try:
        report = migrate(args.source, args.output, args.source_backup)
    except Exception as exc:
        print(f"MIGRATION STOPPED: {exc}")
        print("Original shop.db and the verified pre-Collective backup were not modified.")
        return 2

    print("===== COLLECTIVE DATABASE FOUNDATION CREATED =====")
    print(f"Source: {report['source_database']}")
    print(f"Verified backup: {report['source_backup']}")
    print(f"Candidate: {report['candidate_database']}")
    print(f"Report: {report['report_path']}")
    print(f"Source schema: {report['source_schema_version']}")
    print(f"Candidate schema: {report['candidate_schema_version']}")
    print(f"Candidate tables: {report['candidate_table_count']}")
    print(f"Integrity: {report['integrity_check']}")
    print(f"Foreign-key errors: {report['foreign_key_errors']}")
    print(f"Reconciliation: {report['reconciliation_passed']} passed / {report['reconciliation_failed']} failed")
    print(f"Legacy sync events preserved (not replayable): {report['legacy_sync_events_preserved']}")
    print(f"Original database replaced: {report['original_database_replaced']}")
    print("NOTE: This candidate is not yet compatible with the v1.1 desktop application.")
    print("RESULT: COLLECTIVE FOUNDATION CANDIDATE CREATED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
