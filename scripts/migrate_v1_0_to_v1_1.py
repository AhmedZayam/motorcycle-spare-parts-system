from __future__ import annotations

"""Create a v1.1 candidate database from a v1.0 SQLite database.

The source database is opened read-only. The original is never replaced.
The candidate is created as a separate file and must pass integrity checks
before any later promotion step is considered.
"""
import argparse
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
DB_DIR = ROOT / "database"
SOURCE_DEFAULT = DB_DIR / "shop.db"
SCHEMA_V10 = DB_DIR / "schema_v1_0.sql"
SCHEMA_V11 = DB_DIR / "schema.sql"
BACKUP_DIR = DB_DIR / "backups"

MONEY_COLUMNS = {
    "default_selling_price": "default_selling_price_paisa",
    "purchase_price_per_unit": "purchase_price_per_unit_paisa",
    "line_total": "line_total_paisa",
    "unit_cost": "unit_cost_paisa",
    "subtotal": "subtotal_paisa",
    "item_discount_total": "item_discount_total_paisa",
    "invoice_discount_total": "invoice_discount_total_paisa",
    "taxable_amount": "taxable_amount_paisa",
    "tax_amount": "tax_amount_paisa",
    "grand_total": "grand_total_paisa",
    "selling_price_per_unit": "selling_price_per_unit_paisa",
    "gross_amount": "gross_amount_paisa",
    "item_discount_amount": "item_discount_amount_paisa",
    "line_net_before_invoice_discount": "line_net_before_invoice_discount_paisa",
    "allocated_invoice_discount": "allocated_invoice_discount_paisa",
    "net_sales_revenue": "net_sales_revenue_paisa",
    "fifo_cogs": "fifo_cogs_paisa",
    "total_cost": "total_cost_paisa",
    "net_receivable": "net_receivable_paisa",
    "amount_paid": "amount_paid_paisa",
    "outstanding_amount": "outstanding_amount_paisa",
    "amount_allocated": "amount_allocated_paisa",
    "total_amount": "total_amount_paisa",
    "amount": "amount_paisa",
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def money_to_paisa(value, table: str, column: str, row_id: str) -> int | None:
    if value is None:
        return None
    amount = Decimal(str(value))
    if not amount.is_finite():
        raise ValueError(f"{table}.{column} contains a non-finite amount at row {row_id}.")
    rounded = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if abs(amount - rounded) > Decimal("0.0000001"):
        raise ValueError(
            f"{table}.{column} has more than two PKR decimals at row {row_id}: {value!r}. "
            "Reconcile this amount manually before migration."
        )
    return int(rounded * 100)


def read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)


def structure(conn: sqlite3.Connection) -> dict:
    result = {}
    names = [
        r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    for name in names:
        q = '"' + name.replace('"', '""') + '"'
        cols = conn.execute(f"PRAGMA table_info({q})").fetchall()
        fks = conn.execute(f"PRAGMA foreign_key_list({q})").fetchall()
        idx = []
        for row in conn.execute(f"PRAGMA index_list({q})").fetchall():
            idx.append((row[1], bool(row[2]), tuple(
                x[2] for x in conn.execute(f'PRAGMA index_info("{row[1]}")').fetchall()
            )))
        result[name] = {
            "columns": tuple((c[1], c[2].upper(), c[3], c[5]) for c in cols),
            "foreign_keys": tuple(sorted((f[2], f[3], f[4], f[6]) for f in fks)),
            "indexes": tuple(sorted(idx)),
        }
    return result


def assert_v10_source(source: sqlite3.Connection, schema10_text: str) -> None:
    if source.execute("PRAGMA user_version").fetchone()[0] != 0:
        raise ValueError("Expected a v1.0 source database with PRAGMA user_version=0.")
    expected = sqlite3.connect(":memory:")
    expected.executescript(schema10_text)
    if structure(source) != structure(expected):
        raise ValueError(
            "The source database structure does not exactly match database/schema_v1_0.sql. "
            "Do not migrate; first reconcile the schema difference."
        )
    integrity = source.execute("PRAGMA integrity_check").fetchone()[0]
    fk = source.execute("PRAGMA foreign_key_check").fetchall()
    if integrity != "ok" or fk:
        raise ValueError(f"Source database checks failed: integrity={integrity}, foreign_keys={fk[:10]}")


def get_single_investor_for_sale_item(source: sqlite3.Connection, sale_item_id):
    if not sale_item_id:
        return None
    rows = source.execute(
        "SELECT DISTINCT investor_id FROM sale_allocations WHERE sale_item_id=?",
        (sale_item_id,),
    ).fetchall()
    return rows[0][0] if len(rows) == 1 else None


def migrate(source_path: Path, candidate_path: Path) -> dict:
    if not source_path.is_file():
        raise FileNotFoundError(f"Source database not found: {source_path}")
    if not SCHEMA_V10.is_file() or not SCHEMA_V11.is_file():
        raise FileNotFoundError("Both schema_v1_0.sql and schema.sql (v1.1) must exist.")

    source_schema = SCHEMA_V10.read_text(encoding="utf-8")
    target_schema = SCHEMA_V11.read_text(encoding="utf-8")
    candidate_path.parent.mkdir(parents=True, exist_ok=True)
    if candidate_path.exists():
        raise FileExistsError(
            f"Candidate already exists: {candidate_path}. Choose another --output path; no file was overwritten."
        )

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup_path = BACKUP_DIR / f"shop_pre_v1_1_migration_{run_id}.db"
    report_path = BACKUP_DIR / f"migration_v1_0_to_v1_1_{run_id}.json"

    source = read_only(source_path)
    target = None
    try:
        assert_v10_source(source, source_schema)

        # SQLite online backup API: source remains read-only.
        backup = sqlite3.connect(backup_path)
        try:
            source.backup(backup, pages=256, sleep=0.1)
            backup.commit()
        finally:
            backup.close()

        target = sqlite3.connect(candidate_path)
        target.execute("PRAGMA foreign_keys=ON")
        target.executescript(target_schema)

        # Drop triggers during data copy. They are recreated from the schema below.
        trigger_names = [
            r[0] for r in target.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            ).fetchall()
        ]
        for trigger_name in trigger_names:
            target.execute(f'DROP TRIGGER IF EXISTS "{trigger_name}"')

        target.execute("PRAGMA foreign_keys=OFF")
        target.execute("BEGIN IMMEDIATE")

        source_tables = [
            r[0] for r in source.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        target_tables = {
            r[0] for r in target.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        missing = sorted(set(source_tables) - target_tables)
        if missing:
            raise ValueError(f"v1.1 schema is missing legacy tables: {missing}")

        # Preload lookup information from the immutable v1.0 source.
        products = {
            row[0]: row[1:]
            for row in source.execute("SELECT id,product_name,sku FROM products").fetchall()
        }
        models = {
            row[0]: row[1:]
            for row in source.execute("SELECT id,make_name,model_name,model_year FROM motorcycle_models").fetchall()
        }
        stock_adjustments = {
            row[0]: row[1:]
            for row in source.execute(
                "SELECT id,product_id,investor_id,adjustment_type,quantity,unit_cost,reason,adjustment_timestamp,created_at FROM stock_adjustments"
            ).fetchall()
        }
        source_return_line_ids = {
            row[0] for row in source.execute("SELECT id FROM sales_return_lines").fetchall()
        }
        source_batches = {
            row[0]: row[1:]
            for row in source.execute(
                "SELECT id,product_id,investor_id,batch_type,unit_cost FROM inventory_batches"
            ).fetchall()
        }

        old_counts = {}
        new_counts = {}
        warnings = []
        legacy_stock_return_flags = 0
        legacy_stock_return_flags_linked = 0
        legacy_stock_return_flags_unlinked = 0
        legacy_credit_lines_review = 0
        legacy_return_cost_review = 0

        for table in source_tables:
            old_cols = [r[1] for r in source.execute(f'PRAGMA table_info("{table}")').fetchall()]
            new_cols = {r[1] for r in target.execute(f'PRAGMA table_info("{table}")').fetchall()}
            rows = source.execute(f'SELECT * FROM "{table}"').fetchall()
            old_counts[table] = len(rows)

            for row in rows:
                values = dict(zip(old_cols, row))
                new_values = {}
                row_id = str(values.get("id", "unknown"))

                for old_col, value in values.items():
                    new_col = MONEY_COLUMNS.get(old_col, old_col)
                    if new_col not in new_cols:
                        continue
                    if old_col in MONEY_COLUMNS:
                        value = money_to_paisa(value, table, old_col, row_id)
                    new_values[new_col] = value

                if table == "sale_items":
                    product = products.get(values["product_id"])
                    if product is None:
                        raise ValueError(f"Sale item {row_id} references a missing product.")
                    new_values["product_name_snapshot"] = product[0]
                    new_values["sku_snapshot"] = product[1]
                    new_values["snapshot_quality"] = "MIGRATED_CURRENT_CATALOG"
                    model = models.get(values.get("motorcycle_model_id"))
                    new_values["motorcycle_make_snapshot"] = model[0] if model else None
                    new_values["motorcycle_model_snapshot"] = model[1] if model else None
                    new_values["motorcycle_year_snapshot"] = model[2] if model else None

                elif table == "sales_returns":
                    new_values["idempotency_key"] = values["id"]

                elif table == "sync_outbox":
                    new_values["idempotency_key"] = values["id"]

                elif table == "stock_adjustments":
                    new_values["cost_trace_status"] = (
                        "NOT_REQUIRED" if values["adjustment_type"] == "INCREASE"
                        else "REVIEW_REQUIRED"
                    )

                elif table == "sales_return_lines":
                    qty = Decimal(str(values["quantity_returned"]))
                    source_batch_id = values.get("restored_batch_id")
                    unit_cost_paisa = None
                    trace_status = "REVIEW_REQUIRED"

                    if source_batch_id and source_batch_id in source_batches:
                        unit_cost_paisa = money_to_paisa(
                            source_batches[source_batch_id][3],
                            "inventory_batches", "unit_cost", row_id
                        )
                        trace_status = "SOURCE_BATCH"
                    elif values.get("sale_item_id"):
                        allocations = source.execute(
                            "SELECT id FROM sale_allocations WHERE sale_item_id=? AND investor_id=?",
                            (values["sale_item_id"], values["investor_id"]),
                        ).fetchall()
                        if len(allocations) == 1:
                            fifo_rows = source.execute(
                                """SELECT inventory_batch_id,quantity_consumed,unit_cost,total_cost
                                   FROM fifo_consumptions WHERE sale_allocation_id=?""",
                                (allocations[0][0],),
                            ).fetchall()
                            if len(fifo_rows) == 1 and qty <= Decimal(str(fifo_rows[0][1])):
                                source_batch_id = fifo_rows[0][0]
                                unit_cost_paisa = money_to_paisa(
                                    fifo_rows[0][2], "fifo_consumptions", "unit_cost", row_id
                                )
                                trace_status = "SOURCE_BATCH"
                            elif fifo_rows:
                                total_qty = sum((Decimal(str(x[1])) for x in fifo_rows), Decimal("0"))
                                total_cost = sum((
                                    Decimal(money_to_paisa(x[3], "fifo_consumptions", "total_cost", row_id))
                                    for x in fifo_rows
                                ), Decimal("0"))
                                if total_qty > 0:
                                    unit_cost_paisa = int(
                                        (total_cost / total_qty).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                                    )
                                    trace_status = "REVIEW_REQUIRED"

                    if unit_cost_paisa is None:
                        unit_cost_paisa = 0
                    returned_cost_paisa = int(
                        (qty * Decimal(unit_cost_paisa)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                    )
                    new_values["cost_source_batch_id"] = source_batch_id
                    new_values["unit_cost_paisa"] = unit_cost_paisa
                    new_values["returned_cost_paisa"] = returned_cost_paisa
                    new_values["cost_trace_status"] = trace_status
                    if trace_status == "REVIEW_REQUIRED":
                        legacy_return_cost_review += 1

                elif table == "inventory_batches":
                    if values["batch_type"] == "ADJUSTMENT":
                        reference = values.get("source_reference")
                        if reference in stock_adjustments:
                            new_values["stock_adjustment_id"] = reference
                    elif values["batch_type"] == "RETURN":
                        reference = values.get("source_reference")
                        if reference in source_return_line_ids:
                            new_values["sales_return_line_id"] = reference

                elif table == "credit_note_lines":
                    investor_id = get_single_investor_for_sale_item(source, values.get("sale_item_id"))
                    return_line_id = None
                    if values.get("sale_item_id") and values.get("quantity") is not None:
                        original_sale = source.execute(
                            "SELECT original_sale_id FROM credit_notes WHERE id=?",
                            (values["credit_note_id"],),
                        ).fetchone()[0]
                        candidates = source.execute(
                            """SELECT srl.id,srl.investor_id
                               FROM sales_return_lines srl
                               JOIN sales_returns sr ON sr.id=srl.sales_return_id
                               WHERE srl.sale_item_id=? AND srl.product_id=?
                                 AND ABS(srl.quantity_returned-?) < 0.000001
                                 AND sr.original_sale_id=?""",
                            (values["sale_item_id"], values["product_id"],
                             values["quantity"], original_sale),
                        ).fetchall()
                        if len(candidates) == 1:
                            return_line_id, investor_id = candidates[0]
                    new_values["investor_id"] = investor_id
                    new_values["sales_return_line_id"] = return_line_id
                    new_values["attribution_status"] = "CONFIRMED" if investor_id else "REVIEW_REQUIRED"
                    if values.get("stock_return_processed"):
                        legacy_stock_return_flags += 1
                        if return_line_id:
                            legacy_stock_return_flags_linked += 1
                        else:
                            legacy_stock_return_flags_unlinked += 1
                    if not investor_id:
                        legacy_credit_lines_review += 1

                # v1.1 payment rows are reviewed after all invoice allocation rows are copied.
                if table == "customer_payments":
                    new_values["allocation_status"] = "REVIEW_REQUIRED"

                insert_cols = [c for c in new_values if c in new_cols]
                if insert_cols:
                    placeholders = ",".join("?" for _ in insert_cols)
                    col_sql = ",".join('"' + c.replace('"', '""') + '"' for c in insert_cols)
                    target.execute(
                        f'INSERT INTO "{table}" ({col_sql}) VALUES ({placeholders})',
                        [new_values[c] for c in insert_cols],
                    )

            new_counts[table] = target.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]

        # Migrate structured FIFO decrease details from the v1.0 activity log JSON.
        activity_rows = source.execute(
            """SELECT id,transaction_id,event_timestamp,details
               FROM activity_logs
               WHERE event_type='STOCK_ADJUSTMENT_DECREASE'
                 AND transaction_type='STOCK_ADJUSTMENT'"""
        ).fetchall()
        completed_adjustments = set()
        for log_id, adjustment_id, event_time, details_text in activity_rows:
            try:
                details = json.loads(details_text or "{}")
                batch_items = details.get("fifo_batches")
                if not isinstance(batch_items, list) or not batch_items:
                    continue
                qty_sum = Decimal("0")
                for index, item in enumerate(batch_items, start=1):
                    batch_id = item["batch_id"]
                    qty = Decimal(str(item["quantity"]))
                    unit_cost = money_to_paisa(item["unit_cost"], "activity_logs", "unit_cost", log_id)
                    total_cost = money_to_paisa(item["total_cost"], "activity_logs", "total_cost", log_id)
                    target.execute(
                        """INSERT INTO stock_adjustment_batch_consumptions
                           (id,stock_adjustment_id,inventory_batch_id,quantity_consumed,
                            unit_cost_paisa,total_cost_paisa,created_at)
                           VALUES(?,?,?,?,?,?,?)""",
                        (f"legacy-{log_id}-{index}", adjustment_id, batch_id,
                         str(qty), unit_cost, total_cost, event_time),
                    )
                    qty_sum += qty
                adjustment = stock_adjustments.get(adjustment_id)
                if adjustment and qty_sum == Decimal(str(adjustment[3])):
                    completed_adjustments.add(adjustment_id)
            except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                warnings.append(
                    f"Could not reconstruct FIFO batch detail for stock adjustment {adjustment_id}; review required."
                )

        for adjustment_id, values in stock_adjustments.items():
            if values[2] == "DECREASE":
                status = "COMPLETE" if adjustment_id in completed_adjustments else "REVIEW_REQUIRED"
                target.execute(
                    "UPDATE stock_adjustments SET cost_trace_status=? WHERE id=?",
                    (status, adjustment_id),
                )

        # Infer a credit note's return link only when all linked lines point to one unique return.
        for credit_note_id, in target.execute("SELECT id FROM credit_notes").fetchall():
            linked_returns = target.execute(
                """SELECT DISTINCT sr.id
                   FROM credit_note_lines cnl
                   JOIN sales_return_lines srl ON srl.id=cnl.sales_return_line_id
                   JOIN sales_returns sr ON sr.id=srl.sales_return_id
                   WHERE cnl.credit_note_id=?""",
                (credit_note_id,),
            ).fetchall()
            if len(linked_returns) == 1:
                target.execute(
                    "UPDATE credit_notes SET sales_return_id=? WHERE id=?",
                    (linked_returns[0][0], credit_note_id),
                )

        # Existing payment history is preserved. Only mark fully reconciled records ALLOCATED.
        payment_rows = target.execute(
            "SELECT id,amount_paisa FROM customer_payments"
        ).fetchall()
        for payment_id, amount in payment_rows:
            invoice_allocs = target.execute(
                """SELECT id,amount_allocated_paisa FROM payment_invoice_allocations
                   WHERE payment_id=?""",
                (payment_id,),
            ).fetchall()
            invoice_total = sum(row[1] for row in invoice_allocs)
            investor_complete = True
            for allocation_id, allocation_amount in invoice_allocs:
                investor_total = target.execute(
                    """SELECT COALESCE(SUM(amount_allocated_paisa),0)
                       FROM payment_investor_allocations WHERE payment_invoice_allocation_id=?""",
                    (allocation_id,),
                ).fetchone()[0]
                if investor_total != allocation_amount:
                    investor_complete = False
                    break
            status = "ALLOCATED" if invoice_total == amount and investor_complete else "REVIEW_REQUIRED"
            target.execute(
                "UPDATE customer_payments SET allocation_status=? WHERE id=?",
                (status, payment_id),
            )

        if legacy_stock_return_flags_unlinked:
            warnings.append(
                f"{legacy_stock_return_flags_unlinked} legacy credit-note stock flag(s) could not be linked "
                "unambiguously to a physical return line. Review them manually; migration did not change stock."
            )
        if legacy_credit_lines_review:
            warnings.append(
                f"{legacy_credit_lines_review} legacy credit-note line(s) need investor attribution review."
            )
        if legacy_return_cost_review:
            warnings.append(
                f"{legacy_return_cost_review} legacy sales-return line(s) need FIFO cost review."
            )

        # Recreate schema triggers and views after the legacy data has been copied.
        target.executescript(target_schema)

        schema_checksum = hashlib.sha256(target_schema.encode("utf-8")).hexdigest()
        applied_at = datetime.now().astimezone().isoformat(timespec="seconds")
        target.execute(
            """INSERT INTO schema_migrations(version,version_name,applied_at,checksum_sha256)
               VALUES(101,'1.1',?,?)""",
            (applied_at, schema_checksum),
        )
        target.execute("PRAGMA user_version=101")
        target.commit()

        target.execute("PRAGMA foreign_keys=ON")
        integrity = target.execute("PRAGMA integrity_check").fetchall()
        fk_errors = target.execute("PRAGMA foreign_key_check").fetchall()

        final_counts = {
            table: target.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            for table in source_tables
        }
        row_counts_match = all(final_counts[t] == old_counts[t] for t in source_tables)
        expected_tables = structure(target)
        legacy_stock_adjustments_review = target.execute(
            "SELECT COUNT(*) FROM stock_adjustments WHERE cost_trace_status='REVIEW_REQUIRED'"
        ).fetchone()[0]
        legacy_payments_review = target.execute(
            "SELECT COUNT(*) FROM customer_payments WHERE allocation_status='REVIEW_REQUIRED'"
        ).fetchone()[0]
        if legacy_stock_adjustments_review:
            warnings.append(
                f"{legacy_stock_adjustments_review} legacy stock decrease(s) need FIFO detail review."
            )
        if legacy_payments_review:
            warnings.append(
                f"{legacy_payments_review} legacy customer payment(s) need allocation reconciliation."
            )
        if integrity != [("ok",)] or fk_errors or not row_counts_match:
            raise ValueError(
                f"Candidate validation failed: integrity={integrity}, "
                f"foreign_keys={fk_errors[:10]}, row_counts_match={row_counts_match}"
            )

        # Ensure all source tables were carried over one-for-one.
        target.close()
        target = None

        backup_hash = sha256_file(backup_path)
        candidate_hash = sha256_file(candidate_path)
        report = {
            "migration": "v1.0_to_v1.1",
            "completed_at": applied_at,
            "source_database": str(source_path),
            "source_was_opened_read_only": True,
            "candidate_database": str(candidate_path),
            "candidate_sha256": candidate_hash,
            "source_backup": str(backup_path),
            "source_backup_sha256": backup_hash,
            "source_row_counts": old_counts,
            "candidate_legacy_row_counts": final_counts,
            "legacy_row_counts_match": row_counts_match,
            "candidate_table_count": len(expected_tables),
            "candidate_user_version": 101,
            "integrity_check": "ok",
            "foreign_key_errors": 0,
            "legacy_credit_note_lines_requiring_investor_review": legacy_credit_lines_review,
            "legacy_credit_note_stock_flags_found": legacy_stock_return_flags,
            "legacy_credit_note_stock_flags_linked": legacy_stock_return_flags_linked,
            "legacy_credit_note_stock_flags_unlinked": legacy_stock_return_flags_unlinked,
            "legacy_sales_return_lines_cost_review": legacy_return_cost_review,
            "legacy_stock_adjustments_review": legacy_stock_adjustments_review,
            "legacy_payments_review": legacy_payments_review,
            "requires_manual_review": bool(
                legacy_credit_lines_review or legacy_stock_return_flags_unlinked
                or legacy_return_cost_review or legacy_stock_adjustments_review
                or legacy_payments_review
            ),
            "warnings": warnings,
            "original_database_replaced": False,
        }
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report

    except Exception:
        if target is not None:
            try:
                target.rollback()
                target.close()
            except Exception:
                pass
        if candidate_path.exists():
            candidate_path.unlink()
        raise
    finally:
        source.close()


def main():
    parser = argparse.ArgumentParser(description="Safely create a v1.1 candidate database from v1.0.")
    parser.add_argument("--source", type=Path, default=SOURCE_DEFAULT)
    parser.add_argument("--output", type=Path, default=DB_DIR / "shop_v1_1_candidate.db")
    args = parser.parse_args()

    try:
        report = migrate(args.source, args.output)
    except Exception as exc:
        print(f"MIGRATION STOPPED: {exc}")
        print("The original database was not modified.")
        sys.exit(2)

    print("=== DATABASE MIGRATION CANDIDATE CREATED ===")
    print(f"Source: {report['source_database']}")
    print(f"Candidate: {report['candidate_database']}")
    print(f"Source backup: {report['source_backup']}")
    print(f"Legacy tables copied: {len(report['source_row_counts'])}")
    print(f"Candidate tables: {report['candidate_table_count']}")
    print(f"PRAGMA user_version: {report['candidate_user_version']}")
    print(f"Row counts preserved: {report['legacy_row_counts_match']}")
    print(f"Integrity: {report['integrity_check']}")
    print(f"Foreign key errors: {report['foreign_key_errors']}")
    print(f"Legacy credit-note lines needing investor review: {report['legacy_credit_note_lines_requiring_investor_review']}")
    print(f"Legacy stock-return flags found: {report['legacy_credit_note_stock_flags_found']}")
    print(f"Legacy stock-return flags linked: {report['legacy_credit_note_stock_flags_linked']}")
    print(f"Legacy stock-return flags needing review: {report['legacy_credit_note_stock_flags_unlinked']}")
    print(f"Legacy sales-return lines needing cost review: {report['legacy_sales_return_lines_cost_review']}")
    print(f"Legacy stock adjustments needing review: {report['legacy_stock_adjustments_review']}")
    print(f"Legacy payments needing review: {report['legacy_payments_review']}")
    print(f"Manual review required before promotion: {report['requires_manual_review']}")
    for warning in report["warnings"]:
        print(f"WARNING: {warning}")
    print("\nRESULT: CANDIDATE MIGRATION PASSED")
    print("The original shop.db was NOT replaced. Test the candidate before any promotion.")


if __name__ == "__main__":
    main()
