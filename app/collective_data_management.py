"""Password-protected, dependency-aware data management for Collective Edition.

Destructive work is performed against a verified SQLite candidate copy. The
running database is not modified until the candidate passes schema, trigger,
foreign-key, inventory, payment, return and protected-data checks.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import uuid
from typing import TYPE_CHECKING

from .auth import authenticate
if TYPE_CHECKING:
    from .backup_service import BackupManager
from .collective_inventory import inventory_snapshot
from .collective_payments import reconcile_customer_payments
from .collective_returns import reconcile_collective_returns

SCHEMA_VERSION = 204

REQUIRED_TABLES = frozenset({
    "products", "motorcycle_models", "product_compatibility", "sales",
    "sale_items", "collective_inventory_batches", "collective_inventory_balances",
    "collective_fifo_consumptions", "collective_sale_item_financials",
    "collective_sales_return_lines", "collective_credit_note_lines",
    "collective_customer_payments", "collective_payment_invoice_allocations",
    "collective_invoice_balances", "collective_stock_adjustments",
    "collective_stock_adjustment_batch_consumptions", "shop_user",
    "company_settings", "schema_migrations", "collective_migration_reconciliation",
    "backup_records", "activity_logs", "collective_sync_outbox", "collective_sync_state",
})

CATEGORY_LABELS = {
    "sales": "Sales invoices / sales",
    "customer_payments": "Customer payments and allocations",
    "returns_credit_notes": "Sales returns and credit notes",
    "customers": "Customers",
    "distributors": "Distributors",
    "stock_adjustments": "Stock adjustments",
    "incoming_stock": "Incoming stock and purchase returns",
    "business_expenses": "Business expenses",
    "suppliers": "Suppliers",
}

CATEGORY_ROOTS = {
    "sales": {"sales"},
    "customer_payments": {"collective_customer_payments", "customer_payments"},
    "returns_credit_notes": {"sales_returns", "credit_notes"},
    "customers": {"customers"},
    "distributors": {"distributors"},
    "stock_adjustments": {"collective_stock_adjustments", "stock_adjustments"},
    "incoming_stock": {"purchase_entries", "purchase_returns"},
    "business_expenses": {"business_expenses", "collective_business_expenses"},
    "suppliers": {"suppliers"},
}

# These linked rows are transaction owners or mirror parents. If a link row is
# selected because one side is being deleted, include the other owning side as
# well. This prevents orphaned receipts, FIFO movements and legacy mirror rows.
COOWNER_PARENTS = {
    "collective_payment_invoice_allocations": {"collective_customer_payments", "sales"},
    "payment_invoice_allocations": {"customer_payments", "sales"},
    "collective_fifo_consumptions": {"sale_items", "fifo_consumptions"},
    "fifo_consumptions": {"sale_allocations"},
    "sale_allocations": {"sale_items"},
    "collective_stock_adjustment_batch_consumptions": {
        "collective_stock_adjustments", "stock_adjustment_batch_consumptions"
    },
    "stock_adjustment_batch_consumptions": {"stock_adjustments"},
    "collective_sales_return_lines": {"sales_returns", "sales_return_lines"},
    "sales_return_lines": {"sales_returns"},
    "collective_credit_note_lines": {"credit_notes", "credit_note_lines"},
    "credit_note_lines": {"credit_notes"},
    "collective_purchase_lines": {"purchase_entries", "purchase_lines"},
    "purchase_lines": {"purchase_entries"},
    "collective_purchase_return_lines": {"purchase_returns", "purchase_return_lines"},
    "purchase_return_lines": {"purchase_returns"},
    "collective_stock_adjustments": {"stock_adjustments"},
    "collective_inventory_batches": {"inventory_batches"},
    "collective_business_expenses": {"business_expenses"},
    "sale_items": {"sales"},
}

# Explicit Schema-204 inventory. An unexpected new table stops Full Reset until
# its preservation/deletion behaviour is reviewed; no unknown table is guessed.
KNOWN_TABLES = frozenset({
    "activity_logs", "backup_records", "business_expenses",
    "collective_business_expenses", "collective_credit_note_lines",
    "collective_customer_payments", "collective_fifo_consumptions",
    "collective_inventory_balances", "collective_inventory_batches",
    "collective_invoice_balances", "collective_migration_metadata",
    "collective_migration_reconciliation", "collective_payment_invoice_allocations",
    "collective_purchase_lines", "collective_purchase_return_lines",
    "collective_sale_item_financials", "collective_sales_return_lines",
    "collective_stock_adjustment_batch_consumptions", "collective_stock_adjustments",
    "collective_sync_outbox", "collective_sync_state", "company_settings",
    "credit_note_lines", "credit_notes", "customer_payments", "customers",
    "distributors", "expense_categories", "fifo_consumptions", "inventory_balances",
    "inventory_batches", "investor_accounts", "investors", "invoice_cancellations",
    "invoice_investor_balances", "motorcycle_models", "payment_investor_allocations",
    "payment_invoice_allocations", "product_compatibility", "products", "purchase_entries",
    "purchase_lines", "purchase_return_lines", "purchase_returns", "sale_allocations",
    "sale_items", "sales", "sales_return_lines", "sales_returns", "schema_migrations",
    "shop_user", "stock_adjustment_batch_consumptions", "stock_adjustments",
    "supplier_payments", "suppliers", "sync_outbox", "sync_state",
})

FULL_RESET_PRESERVE_TABLES = frozenset({
    "backup_records", "company_settings", "expense_categories",
    "collective_migration_metadata", "collective_migration_reconciliation",
    "motorcycle_models", "product_compatibility", "products", "schema_migrations",
    "shop_user",
})
FULL_RESET_CLEAR_TABLES = frozenset({
    "activity_logs", "collective_sync_outbox", "sync_outbox",
})
FULL_RESET_ZERO_TABLES = frozenset({
    "collective_inventory_balances", "collective_sync_state", "sync_state",
})
FULL_RESET_DELETE_TABLES = KNOWN_TABLES - FULL_RESET_PRESERVE_TABLES - FULL_RESET_CLEAR_TABLES - FULL_RESET_ZERO_TABLES

# Complete Data Erasure removes the catalogue and compatibility master data as
# well as all business transactions. Only authentication, company/application
# configuration, migration provenance and backup history remain in the live DB.
COMPLETE_ERASURE_PRESERVE_TABLES = frozenset({
    "backup_records", "company_settings", "expense_categories",
    "collective_migration_metadata", "collective_migration_reconciliation",
    "schema_migrations", "shop_user",
})
COMPLETE_ERASURE_CLEAR_TABLES = FULL_RESET_CLEAR_TABLES
COMPLETE_ERASURE_ZERO_TABLES = frozenset({"collective_sync_state", "sync_state"})
COMPLETE_ERASURE_DELETE_TABLES = (
    KNOWN_TABLES
    - COMPLETE_ERASURE_PRESERVE_TABLES
    - COMPLETE_ERASURE_CLEAR_TABLES
    - COMPLETE_ERASURE_ZERO_TABLES
)

PROTECTED_TABLES = FULL_RESET_PRESERVE_TABLES


class DataManagementError(RuntimeError):
    """A data-management operation could not be completed safely."""


@dataclass(frozen=True)
class DeletionPlan:
    full_reset: bool
    categories: tuple[str, ...]
    delete_rows: dict[str, frozenset[tuple]]
    counts: dict[str, int]
    root_counts: dict[str, int]
    total_rows: int
    warnings: tuple[str, ...]
    complete_erasure: bool = False

    @property
    def has_changes(self) -> bool:
        return self.total_rows > 0


def _q(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def database_path(conn: sqlite3.Connection) -> Path:
    row = conn.execute("PRAGMA database_list").fetchone()
    if row is None or not row[2]:
        raise DataManagementError("The business database must be a file-backed SQLite database.")
    return Path(row[2]).resolve()


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {str(row[0]) for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )}


def _require_schema(conn: sqlite3.Connection) -> None:
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version != SCHEMA_VERSION:
        raise DataManagementError(
            f"Data Management requires database schema {SCHEMA_VERSION}; found {version}."
        )
    tables = _table_names(conn)
    missing = sorted(REQUIRED_TABLES - tables)
    if missing:
        raise DataManagementError("Business database is missing required tables: " + ", ".join(missing))
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        raise DataManagementError("Database integrity check failed: " + str(integrity))
    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        raise DataManagementError(f"Database has {len(fk_errors)} foreign-key error(s). Repair is required first.")
    row = conn.execute(
        """SELECT COUNT(*) AS total,
                  COALESCE(SUM(CASE WHEN passed=0 THEN 1 ELSE 0 END),0) AS failed
           FROM collective_migration_reconciliation"""
    ).fetchone()
    if row is None or int(row["total"]) != 28 or int(row["failed"]) != 0:
        raise DataManagementError("The original 28/28 migration reconciliation is not clean. Deletion is blocked.")


def _primary_key_columns(conn: sqlite3.Connection, table: str) -> tuple[str, ...]:
    rows = conn.execute(f"PRAGMA table_info({_q(table)})").fetchall()
    result = tuple(row[1] for row in sorted((r for r in rows if int(r[5]) > 0), key=lambda r: int(r[5])))
    if not result:
        raise DataManagementError(f"Cannot safely manage table without a primary key: {table}")
    return result


def _foreign_keys(conn: sqlite3.Connection, table: str) -> list[dict]:
    rows = conn.execute(f"PRAGMA foreign_key_list({_q(table)})").fetchall()
    grouped: dict[int, list] = defaultdict(list)
    for row in rows:
        grouped[int(row[0])].append(row)
    result = []
    for group in grouped.values():
        group.sort(key=lambda r: int(r[1]))
        result.append({
            "parent": str(group[0][2]),
            "from": tuple(str(r[3]) for r in group),
            "to": tuple(str(r[4]) if r[4] is not None else "" for r in group),
        })
    return result


def _where(columns: tuple[str, ...]) -> str:
    return " AND ".join(f"{_q(column)}=?" for column in columns)


def _add_row(conn: sqlite3.Connection, selected: dict[str, set[tuple]], queue: deque,
             table: str, key: tuple) -> bool:
    if table in PROTECTED_TABLES or table in FULL_RESET_ZERO_TABLES or table in FULL_RESET_CLEAR_TABLES:
        raise DataManagementError(f"A dependency unexpectedly reached protected/system table '{table}'.")
    if table not in _table_names(conn):
        raise DataManagementError(f"A required dependency table is missing: {table}.")
    pk = _primary_key_columns(conn, table)
    if len(key) != len(pk):
        raise DataManagementError(f"Invalid primary-key reference while planning deletion of {table}.")
    if key in selected.setdefault(table, set()):
        return False
    selected[table].add(key)
    queue.append((table, key))
    return True


def _read_row(conn: sqlite3.Connection, table: str, key: tuple):
    pk = _primary_key_columns(conn, table)
    return conn.execute(
        f"SELECT * FROM {_q(table)} WHERE {_where(pk)}", key
    ).fetchone()


def _query_keys(conn: sqlite3.Connection, table: str, where_columns: tuple[str, ...],
                values: tuple, pk_columns: tuple[str, ...]) -> list[tuple]:
    if not values or any(value is None for value in values):
        return []
    sql = f"SELECT {','.join(_q(c) for c in pk_columns)} FROM {_q(table)} WHERE {_where(where_columns)}"
    return [tuple(row) for row in conn.execute(sql, values).fetchall()]


def _expand_return_consumers(conn: sqlite3.Connection, row, selected: dict[str, set[tuple]], queue: deque) -> None:
    """If a returned source-batch quantity was later consumed, include only later consumers."""
    restored_batch_id = row["restored_batch_id"]
    if not restored_batch_id or row["product_condition"] != "GOOD_RESELLABLE":
        return
    own_batch = conn.execute(
        "SELECT 1 FROM collective_inventory_batches WHERE id=? AND sales_return_line_id=?",
        (restored_batch_id, row["id"]),
    ).fetchone()
    if own_batch:
        return  # The return batch itself is already a child dependency of this line.

    header = conn.execute(
        "SELECT created_at FROM sales_returns WHERE id=?", (row["sales_return_id"],)
    ).fetchone()
    if header is None:
        raise DataManagementError(f"Return line {row['id']} has no return header.")
    returned_at = header["created_at"]

    sale_rows = conn.execute(
        """SELECT DISTINCT si.id
           FROM collective_fifo_consumptions fc
           JOIN sale_items si ON si.id=fc.sale_item_id
           JOIN sales s ON s.id=si.sale_id
           WHERE fc.inventory_batch_id=? AND datetime(s.entry_timestamp)>=datetime(?)""",
        (restored_batch_id, returned_at),
    ).fetchall()
    for sale_row in sale_rows:
        _add_row(conn, selected, queue, "sale_items", tuple(sale_row))

    adjustment_rows = conn.execute(
        """SELECT DISTINCT a.id
           FROM collective_stock_adjustment_batch_consumptions c
           JOIN collective_stock_adjustments a ON a.id=c.stock_adjustment_id
           WHERE c.inventory_batch_id=? AND datetime(a.created_at)>=datetime(?)""",
        (restored_batch_id, returned_at),
    ).fetchall()
    for adjustment_row in adjustment_rows:
        _add_row(conn, selected, queue, "collective_stock_adjustments", (adjustment_row[0],))

    purchase_return_rows = conn.execute(
        """SELECT DISTINCT pr.id
           FROM collective_purchase_return_lines l
           JOIN purchase_returns pr ON pr.id=l.purchase_return_id
           WHERE l.inventory_batch_id=? AND datetime(pr.created_at)>=datetime(?)""",
        (restored_batch_id, returned_at),
    ).fetchall()
    for return_row in purchase_return_rows:
        _add_row(conn, selected, queue, "purchase_returns", (return_row[0],))


def _dependency_closure(
    conn: sqlite3.Connection,
    roots: dict[str, list[tuple]],
    *,
    excluded_coowners: dict[str, set[str]] | None = None,
) -> dict[str, frozenset[tuple]]:
    excluded_coowners = excluded_coowners or {}
    selected: dict[str, set[tuple]] = {}
    queue: deque = deque()
    tables = _table_names(conn)
    fks_by_parent: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    fks_by_child: dict[str, list[dict]] = {}
    for child in sorted(tables):
        groups = _foreign_keys(conn, child)
        fks_by_child[child] = groups
        for fk in groups:
            if fk["parent"] in tables:
                fks_by_parent[fk["parent"]].append((child, fk))

    for table, keys in roots.items():
        for key in keys:
            _add_row(conn, selected, queue, table, key)

    while queue:
        table, key = queue.popleft()
        row = _read_row(conn, table, key)
        if row is None:
            raise DataManagementError(f"A record changed while preparing deletion: {table} {key}.")

        # All rows that reference this record are dependent records.
        for child, fk in fks_by_parent.get(table, []):
            target_columns = fk["to"]
            if any(not col for col in target_columns):
                parent_pk = _primary_key_columns(conn, table)
                target_columns = tuple(parent_pk[:len(fk["from"])])
            values = tuple(row[col] for col in target_columns)
            if any(value is None for value in values):
                continue
            child_pk = _primary_key_columns(conn, child)
            for child_key in _query_keys(conn, child, fk["from"], values, child_pk):
                _add_row(conn, selected, queue, child, child_key)

        # For a link/mirror row, include its other transaction owner(s) too.
        coowners = COOWNER_PARENTS.get(table, set())
        excluded = excluded_coowners.get(table, set())
        if coowners:
            for fk in fks_by_child.get(table, []):
                parent = fk["parent"]
                if parent not in coowners or parent in excluded:
                    continue
                values = tuple(row[col] for col in fk["from"])
                if any(value is None for value in values):
                    continue
                parent_columns = fk["to"]
                if any(not col for col in parent_columns):
                    parent_pk = _primary_key_columns(conn, parent)
                    parent_columns = tuple(parent_pk[:len(fk["from"])])
                parent_pk = _primary_key_columns(conn, parent)
                for parent_key in _query_keys(conn, parent, parent_columns, values, parent_pk):
                    _add_row(conn, selected, queue, parent, parent_key)

        if table == "collective_sales_return_lines":
            _expand_return_consumers(conn, row, selected, queue)

    return {table: frozenset(keys) for table, keys in selected.items()}


def _require_known_table_inventory(conn: sqlite3.Connection, operation: str) -> set[str]:
    tables = _table_names(conn)
    unknown = sorted(tables - KNOWN_TABLES)
    missing = sorted(KNOWN_TABLES - tables)
    if unknown or missing:
        details = []
        if unknown:
            details.append("unreviewed tables: " + ", ".join(unknown))
        if missing:
            details.append("missing expected tables: " + ", ".join(missing))
        raise DataManagementError(
            f"{operation} is blocked because the Schema-204 table inventory differs ("
            + "; ".join(details) + ")."
        )
    return tables


def _full_reset_plan(conn: sqlite3.Connection) -> DeletionPlan:
    tables = _require_known_table_inventory(conn, "Full Business Reset")
    counts = {}
    for table in sorted(FULL_RESET_DELETE_TABLES | FULL_RESET_CLEAR_TABLES | FULL_RESET_ZERO_TABLES):
        if table in tables:
            counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {_q(table)}").fetchone()[0])
    total = sum(counts.values())
    return DeletionPlan(
        full_reset=True, categories=tuple(), delete_rows={}, counts=counts,
        root_counts={"Full Business Reset": total}, total_rows=total,
        warnings=(
            "All sales, receipts, returns, credit notes, purchases, inventory batches, stock adjustments, expenses, customers, distributors, suppliers and legacy investor-era transaction data inside this business database will be cleared.",
            "Products, motorcycle models, compatibility, application login, company settings, expense categories, backup history, schema and migration audit records will be preserved.",
            "The original investor-edition database is a separate file and is not modified.",
            "Previously exported PDF/Excel files outside the database are not deleted. Cloud data, if any, is not deleted by this local operation.",
        ),
    )


def _complete_erasure_plan(conn: sqlite3.Connection) -> DeletionPlan:
    tables = _require_known_table_inventory(conn, "Complete Data Erasure")
    counts = {}
    for table in sorted(
        COMPLETE_ERASURE_DELETE_TABLES
        | COMPLETE_ERASURE_CLEAR_TABLES
        | COMPLETE_ERASURE_ZERO_TABLES
    ):
        if table in tables:
            counts[table] = int(
                conn.execute(f"SELECT COUNT(*) FROM {_q(table)}").fetchone()[0]
            )
    total = sum(counts.values())
    return DeletionPlan(
        full_reset=False,
        categories=tuple(),
        delete_rows={},
        counts=counts,
        root_counts={"Complete Data Erasure": total},
        total_rows=total,
        warnings=(
            "This operation removes the complete live business dataset, including products, motorcycle models, product compatibility, stock, sales, payments, returns, purchases, customers, distributors, suppliers and expenses.",
            "Application login, company settings, expense categories, database schema, migration audit records and backup history will be preserved.",
            "A verified encrypted pre-erasure backup is retained outside the live database for recovery. The erased data therefore remains recoverable from that backup until the archive is separately removed.",
            "Previously exported PDF files outside the application database are not deleted. Remote cloud data, if any, is not deleted by this local operation.",
            "The original investor-edition database is a separate file and is not modified.",
        ),
        complete_erasure=True,
    )


def plan_deletion(
    conn: sqlite3.Connection,
    categories: list[str] | tuple[str, ...] | set[str] = (),
    *,
    full_reset: bool = False,
    complete_erasure: bool = False,
) -> DeletionPlan:
    _require_schema(conn)
    _require_known_table_inventory(conn, "Data deletion")
    if full_reset and complete_erasure:
        raise DataManagementError("Full Business Reset and Complete Data Erasure are separate operations.")
    if full_reset:
        return _full_reset_plan(conn)
    if complete_erasure:
        return _complete_erasure_plan(conn)
    chosen = tuple(sorted(set(categories)))
    if not chosen:
        raise DataManagementError("Select at least one data category to delete.")
    unknown = sorted(set(chosen) - set(CATEGORY_ROOTS))
    if unknown:
        raise DataManagementError("Unknown deletion category: " + ", ".join(unknown))

    roots: dict[str, list[tuple]] = defaultdict(list)
    root_counts: dict[str, int] = {}
    for category in chosen:
        for table in sorted(CATEGORY_ROOTS[category]):
            if table not in _table_names(conn):
                raise DataManagementError(f"The database is missing category table '{table}'.")
            pk = _primary_key_columns(conn, table)
            keys = [tuple(row) for row in conn.execute(
                f"SELECT {','.join(_q(c) for c in pk)} FROM {_q(table)}"
            ).fetchall()]
            roots[table].extend(keys)
            root_counts[table] = len(keys)

    excluded_coowners = {}
    if "customer_payments" in chosen:
        # Removing a receipt removes its allocation links, not the invoices.
        # Invoice balances are recalculated after the candidate deletion.
        excluded_coowners = {
            "collective_payment_invoice_allocations": {"sales"},
            "payment_invoice_allocations": {"sales"},
        }
    delete_rows = _dependency_closure(conn, roots, excluded_coowners=excluded_coowners)
    protected_hits = sorted(set(delete_rows) & PROTECTED_TABLES)
    if protected_hits:
        raise DataManagementError("Deletion would reach protected data: " + ", ".join(protected_hits))
    counts = {table: len(keys) for table, keys in sorted(delete_rows.items())}
    total = sum(counts.values())
    warnings = []
    if "customer_payments" in chosen:
        warnings.append("Customer receipts and their allocations are deleted; linked invoices remain and their paid/outstanding balances are recalculated.")
    if "customer_payments" in chosen:
        warnings.append("Customer receipts and their allocations are deleted; linked invoices remain and their paid/outstanding balances are recalculated.")
    if any(key in chosen for key in ("sales", "customers", "distributors")):
        warnings.append("Linked invoices, sale lines, receipts, returns, credit notes, stock batch history and related records are included automatically.")
    if "stock_adjustments" in chosen:
        warnings.append("Invoices or other adjustments that consumed stock from a deleted adjustment batch may also be included.")
    if "returns_credit_notes" in chosen:
        warnings.append("Later invoices or adjustments that consumed stock restored by a deleted return may also be included.")
    if "incoming_stock" in chosen or "suppliers" in chosen:
        warnings.append("Purchase batches and all dependent stock consumers may be included, including related invoices and adjustments.")
    if "business_expenses" in chosen:
        warnings.append("Both current expense records and their linked legacy mirror records are included.")
    warnings.extend((
        "Products, motorcycle models, compatibility, login and company settings are not deleted.",
        "Previously exported PDF/Excel files outside the database are not deleted. Cloud data, if any, is not deleted by this local operation.",
    ))
    return DeletionPlan(
        full_reset=False, categories=chosen,
        delete_rows=delete_rows, counts=counts, root_counts=dict(sorted(root_counts.items())),
        total_rows=total, warnings=tuple(warnings),
    )


def _schema_signature(conn: sqlite3.Connection) -> tuple:
    rows = conn.execute(
        """SELECT type,name,COALESCE(sql,'') FROM sqlite_master
           WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"""
    ).fetchall()
    return tuple(tuple(row) for row in rows)


def _table_snapshot(conn: sqlite3.Connection, table: str) -> tuple:
    pk = _primary_key_columns(conn, table)
    order = ",".join(_q(c) for c in pk)
    rows = conn.execute(f"SELECT * FROM {_q(table)} ORDER BY {order}").fetchall()
    return tuple(tuple(row) for row in rows)


def _protected_snapshot(
    conn: sqlite3.Connection,
    preserve_tables: frozenset[str] | set[str] = PROTECTED_TABLES,
) -> dict[str, tuple]:
    # backup_records is append-only for Data Management: old rows must survive,
    # while the operation adds one new verified safety-backup record.
    return {
        table: _table_snapshot(conn, table)
        for table in sorted(set(preserve_tables) - {"backup_records"})
    }


def _decimal(value) -> Decimal:
    try:
        result = Decimal(str(value or 0))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise DataManagementError("An inventory ledger contains an invalid quantity.") from exc
    if not result.is_finite():
        raise DataManagementError("An inventory ledger contains a non-finite quantity.")
    return result


def _expected_batch_remaining(conn: sqlite3.Connection, *, collective: bool, batch_id: str,
                              original_quantity) -> Decimal:
    if collective:
        sale_table, sale_fk, sale_qty = "collective_fifo_consumptions", "inventory_batch_id", "quantity_consumed"
        adjustment_table, adjustment_fk, adjustment_qty = "collective_stock_adjustment_batch_consumptions", "inventory_batch_id", "quantity_consumed"
        purchase_table, purchase_fk, purchase_qty = "collective_purchase_return_lines", "inventory_batch_id", "quantity_returned"
        return_table, return_fk, return_qty = "collective_sales_return_lines", "restored_batch_id", "quantity_returned"
        own_column, own_table = "sales_return_line_id", "collective_inventory_batches"
    else:
        sale_table, sale_fk, sale_qty = "fifo_consumptions", "inventory_batch_id", "quantity_consumed"
        adjustment_table, adjustment_fk, adjustment_qty = "stock_adjustment_batch_consumptions", "inventory_batch_id", "quantity_consumed"
        purchase_table, purchase_fk, purchase_qty = "purchase_return_lines", "inventory_batch_id", "quantity_returned"
        return_table, return_fk, return_qty = "sales_return_lines", "restored_batch_id", "quantity_returned"
        own_column, own_table = "sales_return_line_id", "inventory_batches"

    def total(table: str, column: str) -> Decimal:
        fk_column = (
            sale_fk if table == sale_table else
            adjustment_fk if table == adjustment_table else
            purchase_fk if table == purchase_table else
            return_fk
        )
        sql = (
            f"SELECT COALESCE(SUM({_q(column)}),0) "
            f"FROM {_q(table)} WHERE {_q(fk_column)}=?"
        )
        return _decimal(conn.execute(sql, (batch_id,)).fetchone()[0])

    sold = total(sale_table, sale_qty)
    adjusted = total(adjustment_table, adjustment_qty)
    returned_to_factory = total(purchase_table, purchase_qty)
    restored = _decimal(conn.execute(
        f"""SELECT COALESCE(SUM(r.{_q(return_qty)}),0)
            FROM {_q(return_table)} r
            WHERE r.{_q(return_fk)}=?
              AND r.product_condition='GOOD_RESELLABLE'
              AND NOT EXISTS (
                SELECT 1 FROM {_q(own_table)} own
                WHERE own.id=r.{_q(return_fk)} AND own.{_q(own_column)}=r.id
              )""",
        (batch_id,),
    ).fetchone()[0])
    return _decimal(original_quantity) - sold - adjusted - returned_to_factory + restored


def _rebuild_inventory_ledgers(conn: sqlite3.Connection, *, now: str, verify_before: bool = False) -> None:
    # The current batch ledger is authoritative. Recalculate each layer from
    # the surviving immutable movement rows, then rebuild the product summary.
    for batch in conn.execute(
        "SELECT id,original_quantity,remaining_quantity FROM collective_inventory_batches"
    ).fetchall():
        expected = _expected_batch_remaining(
            conn, collective=True, batch_id=batch["id"], original_quantity=batch["original_quantity"]
        )
        current = _decimal(batch["remaining_quantity"])
        if expected < 0 or expected > _decimal(batch["original_quantity"]):
            raise DataManagementError(
                f"Stock batch {batch['id']} would have an invalid remaining quantity ({expected})."
            )
        if verify_before and expected != current:
            raise DataManagementError(
                f"Stock batch {batch['id']} does not reconcile to its movement history. Resolve it before deletion."
            )
        if not verify_before:
            conn.execute(
                "UPDATE collective_inventory_batches SET remaining_quantity=? WHERE id=?",
                (format(expected, "f"), batch["id"]),
            )

    for batch in conn.execute(
        "SELECT id,original_quantity,remaining_quantity FROM inventory_batches"
    ).fetchall():
        expected = _expected_batch_remaining(
            conn, collective=False, batch_id=batch["id"], original_quantity=batch["original_quantity"]
        )
        current = _decimal(batch["remaining_quantity"])
        if expected < 0 or expected > _decimal(batch["original_quantity"]):
            raise DataManagementError(
                f"Legacy inventory batch {batch['id']} would have an invalid remaining quantity ({expected})."
            )
        if verify_before and expected != current:
            raise DataManagementError(
                f"Legacy inventory batch {batch['id']} does not reconcile to its movement history. Resolve it before deletion."
            )
        if not verify_before:
            conn.execute(
                "UPDATE inventory_batches SET remaining_quantity=? WHERE id=?",
                (format(expected, "f"), batch["id"]),
            )

    if verify_before:
        return

    collective_available = {
        row["product_id"]: _decimal(row["qty"])
        for row in conn.execute(
            "SELECT product_id,COALESCE(SUM(remaining_quantity),0) AS qty "
            "FROM collective_inventory_batches GROUP BY product_id"
        )
    }
    collective_defective = {
        row["product_id"]: _decimal(row["qty"])
        for row in conn.execute(
            """SELECT product_id,COALESCE(SUM(quantity_returned),0) AS qty
               FROM collective_sales_return_lines WHERE product_condition='DEFECTIVE'
               GROUP BY product_id"""
        )
    }
    for product in conn.execute("SELECT id FROM products").fetchall():
        product_id = product[0]
        conn.execute(
            """INSERT INTO collective_inventory_balances
               (product_id,available_qty,defective_qty,updated_at) VALUES(?,?,?,?)
               ON CONFLICT(product_id) DO UPDATE SET
                 available_qty=excluded.available_qty,defective_qty=excluded.defective_qty,
                 updated_at=excluded.updated_at""",
            (product_id, format(collective_available.get(product_id, Decimal("0")), "f"),
             format(collective_defective.get(product_id, Decimal("0")), "f"), now),
        )

    legacy_available = {
        (row["product_id"], row["investor_id"]): _decimal(row["qty"])
        for row in conn.execute(
            """SELECT product_id,investor_id,COALESCE(SUM(remaining_quantity),0) AS qty
               FROM inventory_batches GROUP BY product_id,investor_id"""
        )
    }
    legacy_defective = {
        (row["product_id"], row["investor_id"]): _decimal(row["qty"])
        for row in conn.execute(
            """SELECT product_id,investor_id,COALESCE(SUM(quantity_returned),0) AS qty
               FROM sales_return_lines WHERE product_condition='DEFECTIVE'
               GROUP BY product_id,investor_id"""
        )
    }
    existing_pairs = {
        (row[0], row[1]) for row in conn.execute("SELECT product_id,investor_id FROM inventory_balances")
    }
    all_pairs = existing_pairs | set(legacy_available) | set(legacy_defective)
    for product_id, investor_id in all_pairs:
        conn.execute(
            """INSERT INTO inventory_balances
               (product_id,investor_id,available_qty,defective_qty,updated_at)
               VALUES(?,?,?,?,?)
               ON CONFLICT(product_id,investor_id) DO UPDATE SET
                 available_qty=excluded.available_qty,defective_qty=excluded.defective_qty,
                 updated_at=excluded.updated_at""",
            (product_id, investor_id,
             format(legacy_available.get((product_id, investor_id), Decimal("0")), "f"),
             format(legacy_defective.get((product_id, investor_id), Decimal("0")), "f"), now),
        )


def _rebuild_invoice_balances(conn: sqlite3.Connection, now: str) -> None:
    rows = conn.execute(
        "SELECT sale_id,net_receivable_paisa FROM collective_invoice_balances"
    ).fetchall()
    for row in rows:
        paid = int(conn.execute(
            """SELECT COALESCE(SUM(a.amount_allocated_paisa),0)
               FROM collective_payment_invoice_allocations a
               JOIN collective_customer_payments p ON p.id=a.payment_id
               WHERE a.sale_id=? AND p.allocation_status='ALLOCATED'""",
            (row["sale_id"],),
        ).fetchone()[0])
        net = int(row["net_receivable_paisa"])
        if paid > net:
            raise DataManagementError(f"Remaining receipts exceed invoice {row['sale_id']} after deletion.")
        conn.execute(
            """UPDATE collective_invoice_balances
               SET amount_paid_paisa=?,outstanding_amount_paisa=?,updated_at=?
               WHERE sale_id=?""",
            (paid, net - paid, now, row["sale_id"]),
        )


def _reset_sync_state(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT COUNT(*) FROM collective_sync_outbox").fetchone()[0] == 0:
        conn.execute(
            """UPDATE collective_sync_state
               SET last_successful_sync_at=NULL,last_attempt_at=NULL,
                   sync_status='IDLE',last_error=NULL WHERE id=1"""
        )
    if conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 0:
        conn.execute(
            """UPDATE sync_state
               SET last_successful_sync_at=NULL,last_attempt_at=NULL,
                   sync_status='IDLE',last_error=NULL WHERE id=1"""
        )


def _delete_selected_rows(conn: sqlite3.Connection, plan: DeletionPlan) -> None:
    for table, keys in sorted(plan.delete_rows.items()):
        pk = _primary_key_columns(conn, table)
        for key in keys:
            conn.execute(f"DELETE FROM {_q(table)} WHERE {_where(pk)}", key)


def _clear_full_reset(conn: sqlite3.Connection) -> None:
    for table in sorted(FULL_RESET_DELETE_TABLES):
        conn.execute(f"DELETE FROM {_q(table)}")
    for table in sorted(FULL_RESET_CLEAR_TABLES):
        conn.execute(f"DELETE FROM {_q(table)}")
    for table in sorted(FULL_RESET_ZERO_TABLES):
        if table == "collective_inventory_balances":
            now = _now()
            for product in conn.execute("SELECT id FROM products").fetchall():
                conn.execute(
                    """INSERT INTO collective_inventory_balances
                       (product_id,available_qty,defective_qty,updated_at) VALUES(?,0,0,?)
                       ON CONFLICT(product_id) DO UPDATE SET available_qty=0,defective_qty=0,updated_at=excluded.updated_at""",
                    (product[0], now),
                )
        elif table == "collective_sync_state":
            conn.execute(
                """UPDATE collective_sync_state SET last_successful_sync_at=NULL,
                   last_attempt_at=NULL,sync_status='IDLE',last_error=NULL WHERE id=1"""
            )
        elif table == "sync_state":
            conn.execute(
                """UPDATE sync_state SET last_successful_sync_at=NULL,
                   last_attempt_at=NULL,sync_status='IDLE',last_error=NULL WHERE id=1"""
            )


def _clear_complete_erasure(conn: sqlite3.Connection) -> None:
    # Trigger and FK enforcement are disabled only on the disposable candidate.
    # This is deliberately separate from Full Business Reset because the
    # catalogue and compatibility tables must also be removed here.
    for table in sorted(COMPLETE_ERASURE_DELETE_TABLES):
        conn.execute(f"DELETE FROM {_q(table)}")
    for table in sorted(COMPLETE_ERASURE_CLEAR_TABLES):
        conn.execute(f"DELETE FROM {_q(table)}")
    for table in sorted(COMPLETE_ERASURE_ZERO_TABLES):
        if table == "collective_sync_state":
            conn.execute(
                """UPDATE collective_sync_state SET last_successful_sync_at=NULL,
                   last_attempt_at=NULL,sync_status='IDLE',last_error=NULL WHERE id=1"""
            )
        elif table == "sync_state":
            conn.execute(
                """UPDATE sync_state SET last_successful_sync_at=NULL,
                   last_attempt_at=NULL,sync_status='IDLE',last_error=NULL WHERE id=1"""
            )


def _record_backup(conn: sqlite3.Connection, backup_path: Path) -> None:
    checksum = hashlib.sha256(backup_path.read_bytes()).hexdigest()
    conn.execute(
        """INSERT INTO backup_records
           (id,backup_type,file_location,created_at,integrity_verified,file_checksum,notes)
           VALUES(?,'MANUAL_LOCAL',?,?,1,?,?)""",
        (str(uuid.uuid4()), str(backup_path.resolve()), _now(), checksum,
         "Verified encrypted safety backup created before Data Management operation."),
    )


def _record_activity(conn: sqlite3.Connection, plan: DeletionPlan) -> None:
    operation_id = str(uuid.uuid4())
    details = {
        "operation_id": operation_id,
        "full_reset": plan.full_reset,
        "complete_erasure": plan.complete_erasure,
        "categories": list(plan.categories),
        "deleted_counts": plan.counts,
        "total_rows": plan.total_rows,
    }
    conn.execute(
        """INSERT INTO activity_logs
           (id,event_type,transaction_type,transaction_id,event_timestamp,details)
           VALUES(?,?,?,?,?,?)""",
        (
            str(uuid.uuid4()),
            "DATA_MANAGEMENT_COMPLETE_ERASURE" if plan.complete_erasure else (
                "DATA_MANAGEMENT_RESET" if plan.full_reset else "DATA_MANAGEMENT_DELETE"
            ),
            "DATA_MANAGEMENT", operation_id, _now(), json.dumps(details, sort_keys=True)
        ),
    )


def _delete_related_logs_and_outbox(conn: sqlite3.Connection, plan: DeletionPlan) -> None:
    if plan.full_reset:
        return  # Full Reset already clears both outboxes and all activity logs.
    ids = {str(value) for keys in plan.delete_rows.values() for key in keys for value in key if value is not None}
    if not ids:
        return
    # UUID identifiers are globally unique across transaction tables. Chunk to
    # stay below SQLite's variable limit on large shops.
    values = sorted(ids)
    for start in range(0, len(values), 400):
        chunk = values[start:start + 400]
        marks = ",".join("?" for _ in chunk)
        conn.execute(f"DELETE FROM activity_logs WHERE transaction_id IN ({marks})", chunk)
        conn.execute(f"DELETE FROM collective_sync_outbox WHERE entity_id IN ({marks})", chunk)
        conn.execute(f"DELETE FROM sync_outbox WHERE entity_id IN ({marks})", chunk)


def _validate_candidate(
    conn: sqlite3.Connection,
    before_protected: dict[str, tuple],
    before_schema: tuple,
    before_backup_records: tuple,
    preserve_tables: frozenset[str] | set[str] = PROTECTED_TABLES,
) -> None:
    if int(conn.execute("PRAGMA user_version").fetchone()[0]) != SCHEMA_VERSION:
        raise DataManagementError("The candidate database schema version changed unexpectedly.")
    if _schema_signature(conn) != before_schema:
        raise DataManagementError("Database schema objects changed during deletion. Candidate rejected.")
    after_protected = _protected_snapshot(conn, preserve_tables)
    if after_protected != before_protected:
        changed = sorted(table for table in before_protected if before_protected[table] != after_protected[table])
        raise DataManagementError("Protected data changed unexpectedly: " + ", ".join(changed))
    after_backup_records = set(_table_snapshot(conn, "backup_records"))
    if not set(before_backup_records).issubset(after_backup_records):
        raise DataManagementError("Existing backup history changed unexpectedly.")
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        raise DataManagementError("Candidate integrity check failed: " + str(integrity))
    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        sample = "; ".join(str(tuple(row)) for row in fk_errors[:5])
        raise DataManagementError(f"Candidate has {len(fk_errors)} foreign-key error(s): {sample}")

    inventory_snapshot(conn)
    payment_check = reconcile_customer_payments(conn)
    if not payment_check["passed"]:
        raise DataManagementError("Customer payment reconciliation failed after deletion: " + str(payment_check["issues"][:3]))
    return_check = reconcile_collective_returns(conn)
    if return_check["status"] != "PASS":
        raise DataManagementError("Returns/credit-note reconciliation failed after deletion: " + str(return_check["issues"][:3]))
    foundation = conn.execute(
        """SELECT COUNT(*) AS total,
                  COALESCE(SUM(CASE WHEN passed=0 THEN 1 ELSE 0 END),0) AS failed
           FROM collective_migration_reconciliation"""
    ).fetchone()
    if int(foundation["total"]) != 28 or int(foundation["failed"]) != 0:
        raise DataManagementError("The original migration foundation changed during deletion.")


def build_deletion_candidate(
    source_conn: sqlite3.Connection,
    *,
    backup_manager: BackupManager,
    categories: list[str] | tuple[str, ...] | set[str] = (),
    full_reset: bool = False,
    complete_erasure: bool = False,
    expected_plan: DeletionPlan | None = None,
) -> dict:
    """Create and verify a deletion candidate; the active database is never changed here."""
    if source_conn.in_transaction:
        raise DataManagementError("Finish the current database operation before starting Data Management.")
    _require_schema(source_conn)
    active_path = database_path(source_conn)
    if not backup_manager.is_setup():
        raise DataManagementError(
            "Encrypted backup protection is not configured. Set it up before deleting business data."
        )

    plan = plan_deletion(
        source_conn, categories, full_reset=full_reset,
        complete_erasure=complete_erasure,
    )
    if not plan.has_changes:
        raise DataManagementError("The selected categories contain no records. Nothing was deleted.")
    if expected_plan is not None and plan != expected_plan:
        raise DataManagementError(
            "The database changed after the deletion preview. Refresh the preview and confirm again."
        )

    # The backup is created only after the operation and table inventory have
    # been validated, avoiding unnecessary archives for invalid/empty plans.
    backup_path = backup_manager.create_backup(kind="before-data-deletion")
    fd, candidate_name = tempfile.mkstemp(
        prefix=".collective_delete_candidate_", suffix=".db", dir=str(active_path.parent)
    )
    os.close(fd)
    candidate_path = Path(candidate_name)
    candidate_conn = None
    try:
        candidate_conn = sqlite3.connect(candidate_path, timeout=30)
        candidate_conn.row_factory = sqlite3.Row
        source_conn.backup(candidate_conn, pages=256, sleep=0.01)
        candidate_conn.execute("PRAGMA foreign_keys=OFF")
        preserve_tables = (
            COMPLETE_ERASURE_PRESERVE_TABLES if complete_erasure
            else PROTECTED_TABLES
        )
        before_protected = _protected_snapshot(candidate_conn, preserve_tables)
        before_backup_records = _table_snapshot(candidate_conn, "backup_records")
        before_schema = _schema_signature(candidate_conn)
        triggers = candidate_conn.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='trigger' AND sql IS NOT NULL ORDER BY name"
        ).fetchall()
        if not triggers:
            raise DataManagementError("No schema triggers were found. Candidate deletion is blocked.")

        # Selective deletion relies on the existing FIFO movement ledger. Full
        # Reset clears every inventory movement and therefore does not need to
        # validate the historical batch arithmetic first.
        if not full_reset and not complete_erasure:
            _rebuild_inventory_ledgers(candidate_conn, now=_now(), verify_before=True)

        candidate_plan = plan_deletion(
            candidate_conn, categories, full_reset=full_reset,
            complete_erasure=complete_erasure,
        )
        if candidate_plan != plan:
            raise DataManagementError(
                "The database changed after the deletion preview or backup snapshot. "
                "Refresh the deletion preview and retry."
            )

        candidate_conn.execute("BEGIN IMMEDIATE")
        for trigger in triggers:
            candidate_conn.execute(f"DROP TRIGGER {_q(trigger['name'])}")

        if candidate_plan.full_reset:
            _clear_full_reset(candidate_conn)
        elif candidate_plan.complete_erasure:
            _clear_complete_erasure(candidate_conn)
        else:
            _delete_selected_rows(candidate_conn, candidate_plan)
            _delete_related_logs_and_outbox(candidate_conn, candidate_plan)
            _rebuild_inventory_ledgers(candidate_conn, now=_now(), verify_before=False)
            _rebuild_invoice_balances(candidate_conn, _now())
            _reset_sync_state(candidate_conn)

        for trigger in triggers:
            candidate_conn.execute(trigger["sql"])

        if candidate_plan.full_reset:
            # Keep zero rows for every catalog product and remove any legacy
            # stock summary rows that were not covered by the transaction list.
            candidate_conn.execute("DELETE FROM inventory_balances")

        _record_backup(candidate_conn, backup_path)
        _record_activity(candidate_conn, candidate_plan)

        _validate_candidate(
            candidate_conn, before_protected, before_schema,
            before_backup_records, preserve_tables,
        )
        candidate_conn.commit()
        candidate_conn.execute("PRAGMA foreign_keys=ON")
        if int(candidate_conn.execute("PRAGMA foreign_keys").fetchone()[0]) != 1:
            raise DataManagementError("Candidate foreign-key enforcement could not be re-enabled.")
        _validate_candidate(
            candidate_conn, before_protected, before_schema,
            before_backup_records, preserve_tables,
        )
        candidate_conn.close()
        candidate_conn = None
        return {
            "candidate_path": candidate_path,
            "database_path": active_path,
            "backup_path": backup_path,
            "plan": candidate_plan,
            "integrity_check": "ok",
            "foreign_key_errors": 0,
            "schema_version": SCHEMA_VERSION,
        }
    except Exception:
        if candidate_conn is not None:
            try:
                candidate_conn.rollback()
            except sqlite3.Error:
                pass
            candidate_conn.close()
        candidate_path.unlink(missing_ok=True)
        raise


def promote_deletion_candidate(candidate_path: Path, database_file: Path) -> None:
    """Atomically replace the active database after the caller closes its connection."""
    candidate_path = Path(candidate_path)
    database_file = Path(database_file)
    if not candidate_path.is_file() or candidate_path.stat().st_size == 0:
        raise DataManagementError("Verified deletion candidate is missing or empty.")
    if not database_file.is_file():
        raise DataManagementError("Active Business database is missing; promotion stopped.")
    os.replace(candidate_path, database_file)


def verify_application_password(conn: sqlite3.Connection, username: str, password: str) -> bool:
    if not username or not isinstance(password, str) or not password:
        return False
    return authenticate(conn, username, password)


def backup_manager_for_collective(database_file: Path) -> "BackupManager":
    # Import the optional AES-GCM dependency only when the protected area is
    # opened; ordinary Collective Edition startup does not need backup crypto.
    from .backup_service import BackupManager
    return BackupManager(
        db_path=Path(database_file), schema_version=SCHEMA_VERSION,
        required_tables=set(REQUIRED_TABLES),
    )


def _format_plan(plan: DeletionPlan) -> str:
    heading = (
        "COMPLETE DATA ERASURE" if plan.complete_erasure
        else ("FULL BUSINESS RESET" if plan.full_reset else "SELECTIVE DATA DELETION")
    )
    lines = [heading, ""]
    lines.append(f"Total records affected: {plan.total_rows:,}")
    lines.append("")
    lines.append("Records by table:")
    for table, count in sorted(plan.counts.items(), key=lambda item: (-item[1], item[0])):
        if count:
            lines.append(f"  {table}: {count:,}")
    if plan.warnings:
        lines.append("")
        lines.append("Important:")
        lines.extend("  - " + warning for warning in plan.warnings)
    return "\n".join(lines)


def preview_text(
    conn: sqlite3.Connection,
    categories=(),
    *,
    full_reset: bool = False,
    complete_erasure: bool = False,
) -> tuple[DeletionPlan, str]:
    plan = plan_deletion(
        conn, categories, full_reset=full_reset,
        complete_erasure=complete_erasure,
    )
    return plan, _format_plan(plan)
