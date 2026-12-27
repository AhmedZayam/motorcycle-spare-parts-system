"""Transactional business operations for the v1.1 database.

These functions are the tested persistence layer for critical inventory and finance rules.
The desktop UI and cloud API should call these functions/services rather than writing
business tables directly.
"""
from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal
import json
import sqlite3
import uuid

try:
    from .money import (
        allocate_proportionally_paisa,
        line_total_paisa,
        weighted_unit_cost_paisa,
    )
except ImportError:
    from money import (
        allocate_proportionally_paisa,
        line_total_paisa,
        weighted_unit_cost_paisa,
    )


@contextmanager
def _savepoint(conn: sqlite3.Connection, label: str):
    name = "sp_" + "".join(ch for ch in label if ch.isalnum() or ch == "_") + "_" + uuid.uuid4().hex[:8]
    conn.execute(f"SAVEPOINT {name}")
    try:
        yield
        conn.execute(f"RELEASE SAVEPOINT {name}")
    except Exception:
        conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
        conn.execute(f"RELEASE SAVEPOINT {name}")
        raise


def _log(conn, log_id, event_type, transaction_type, transaction_id, timestamp, details):
    conn.execute(
        """INSERT INTO activity_logs
           (id,event_type,transaction_type,transaction_id,event_timestamp,details)
           VALUES (?,?,?,?,?,?)""",
        (log_id, event_type, transaction_type, transaction_id, timestamp,
         json.dumps(details, sort_keys=True)),
    )


def cancel_invoice(conn: sqlite3.Connection, sale_id: str, reason: str,
                   cancellation_date: str, timestamp: str) -> None:
    """Cancel an unpaid finalized invoice and restore exactly its FIFO consumption."""
    if not reason or not reason.strip():
        raise ValueError("A cancellation reason is required.")

    with _savepoint(conn, "cancel_invoice"):
        sale = conn.execute(
            "SELECT invoice_number,status FROM sales WHERE id=?", (sale_id,)
        ).fetchone()
        if sale is None:
            raise ValueError("Invoice not found.")
        invoice_number, status = sale
        if status != "FINALIZED":
            raise ValueError("Only a finalized invoice can be cancelled.")

        if conn.execute(
            "SELECT 1 FROM payment_invoice_allocations WHERE sale_id=? LIMIT 1",
            (sale_id,),
        ).fetchone():
            raise ValueError(
                "This invoice cannot be cancelled because a customer payment has been allocated."
            )

        paid_balance = conn.execute(
            "SELECT COALESCE(SUM(amount_paid_paisa),0) FROM invoice_investor_balances WHERE sale_id=?",
            (sale_id,),
        ).fetchone()[0]
        if paid_balance:
            raise ValueError(
                "This invoice has a recorded paid balance and cannot be cancelled. Reconcile payment history first."
            )

        if conn.execute(
            "SELECT 1 FROM sales_returns WHERE original_sale_id=? LIMIT 1",
            (sale_id,),
        ).fetchone() or conn.execute(
            """SELECT 1 FROM sales_return_lines srl
               JOIN sale_items si ON si.id=srl.sale_item_id
               WHERE si.sale_id=? LIMIT 1""",
            (sale_id,),
        ).fetchone():
            raise ValueError(
                "This invoice cannot be cancelled because a physical product return has already been recorded."
            )

        if conn.execute(
            "SELECT 1 FROM credit_notes WHERE original_sale_id=? LIMIT 1",
            (sale_id,),
        ).fetchone():
            raise ValueError(
                "This invoice cannot be cancelled because a credit note has already been issued."
            )

        consumptions = conn.execute(
            """SELECT si.product_id,sa.investor_id,fc.inventory_batch_id,fc.quantity_consumed
               FROM sale_items si
               JOIN sale_allocations sa ON sa.sale_item_id=si.id
               JOIN fifo_consumptions fc ON fc.sale_allocation_id=sa.id
               WHERE si.sale_id=?
               ORDER BY fc.inventory_batch_id,fc.id""",
            (sale_id,),
        ).fetchall()
        if not consumptions:
            raise ValueError("No FIFO consumption history exists; safe stock restoration is not possible.")

        restored = []
        for product_id, investor_id, batch_id, qty_value in consumptions:
            qty = Decimal(str(qty_value))
            batch = conn.execute(
                "SELECT product_id,investor_id FROM inventory_batches WHERE id=?",
                (batch_id,),
            ).fetchone()
            if batch != (product_id, investor_id):
                raise ValueError("Original FIFO batch ownership does not match the sale allocation.")

            conn.execute(
                "UPDATE inventory_batches SET remaining_quantity=remaining_quantity+? WHERE id=?",
                (str(qty), batch_id),
            )
            updated = conn.execute(
                """UPDATE inventory_balances
                   SET available_qty=available_qty+?,updated_at=?
                   WHERE product_id=? AND investor_id=?""",
                (str(qty), timestamp, product_id, investor_id),
            )
            if updated.rowcount != 1:
                raise ValueError("Investor inventory balance is missing; cancellation was rolled back.")
            restored.append({
                "product_id": product_id,
                "investor_id": investor_id,
                "batch_id": batch_id,
                "quantity": str(qty),
            })

        cancellation_id = "cancel-" + uuid.uuid4().hex
        conn.execute(
            """INSERT INTO invoice_cancellations
               (id,sale_id,cancellation_date,reason,created_at)
               VALUES (?,?,?,?,?)""",
            (cancellation_id, sale_id, cancellation_date, reason.strip(), timestamp),
        )
        conn.execute(
            "UPDATE sales SET status='CANCELLED' WHERE id=? AND status='FINALIZED'",
            (sale_id,),
        )
        if conn.execute("SELECT changes()").fetchone()[0] != 1:
            raise ValueError("Invoice status could not be changed to CANCELLED.")

        conn.execute(
            """UPDATE invoice_investor_balances
               SET net_receivable_paisa=0,outstanding_amount_paisa=0
               WHERE sale_id=?""",
            (sale_id,),
        )

        _log(
            conn, "log-" + uuid.uuid4().hex, "INVOICE_CANCELLED",
            "INVOICE_CANCELLATION", sale_id, timestamp,
            {"invoice_number": invoice_number, "reason": reason.strip(),
             "restored_fifo_consumptions": restored},
        )


def record_sales_return(conn: sqlite3.Connection, *, return_id: str,
                        return_reference: str, idempotency_key: str,
                        original_sale_id: str | None, return_date: str,
                        timestamp: str, lines: list[dict]) -> None:
    """Record physical goods only. This function NEVER creates a credit note/refund."""
    if not lines:
        raise ValueError("At least one return line is required.")

    with _savepoint(conn, "record_sales_return"):
        conn.execute(
            """INSERT INTO sales_returns
               (id,return_reference,idempotency_key,original_sale_id,
                customer_name_snapshot,customer_phone_snapshot,return_date,
                return_reason,remarks,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (return_id, return_reference, idempotency_key, original_sale_id,
             None, None, return_date, None, None, timestamp),
        )

        for line in lines:
            line_id = line["id"]
            product_id = line["product_id"]
            investor_id = line["investor_id"]
            qty = Decimal(str(line["quantity"]))
            condition = line["condition"]
            sale_item_id = line.get("sale_item_id")
            restored_batch_id = line.get("restored_batch_id")
            cost_source_batch_id = line.get("cost_source_batch_id")
            manual_unit_cost_paisa = line.get("unit_cost_paisa")

            if qty <= 0:
                raise ValueError("Return quantity must be greater than zero.")
            if condition not in ("GOOD_RESELLABLE", "DEFECTIVE"):
                raise ValueError("Return condition must be GOOD_RESELLABLE or DEFECTIVE.")

            if sale_item_id:
                sale_item = conn.execute(
                    "SELECT sale_id,product_id FROM sale_items WHERE id=?",
                    (sale_item_id,),
                ).fetchone()
                if sale_item is None or sale_item[1] != product_id:
                    raise ValueError("Return line does not match an original sale item.")
                if original_sale_id and sale_item[0] != original_sale_id:
                    raise ValueError("Return line belongs to a different original invoice.")

            if condition == "DEFECTIVE" and restored_batch_id:
                raise ValueError("Defective returns cannot be restored to an available FIFO batch.")

            if condition == "GOOD_RESELLABLE" and restored_batch_id and not cost_source_batch_id:
                cost_source_batch_id = restored_batch_id

            if cost_source_batch_id:
                source_batch = conn.execute(
                    "SELECT product_id,investor_id,unit_cost_paisa FROM inventory_batches WHERE id=?",
                    (cost_source_batch_id,),
                ).fetchone()
                if source_batch is None or source_batch[:2] != (product_id, investor_id):
                    raise ValueError("Return cost source batch must belong to the same product and investor.")
                unit_cost_paisa = int(source_batch[2])
                cost_trace_status = "SOURCE_BATCH"
            else:
                if not isinstance(manual_unit_cost_paisa, int) or manual_unit_cost_paisa < 0:
                    raise ValueError(
                        "When the original FIFO cost batch cannot be identified, enter a verified manual unit cost in paisa."
                    )
                unit_cost_paisa = manual_unit_cost_paisa
                cost_trace_status = "MANUAL_COST"

            returned_cost_paisa = line_total_paisa(qty, unit_cost_paisa)

            if condition == "GOOD_RESELLABLE":
                if restored_batch_id:
                    batch = conn.execute(
                        "SELECT product_id,investor_id FROM inventory_batches WHERE id=?",
                        (restored_batch_id,),
                    ).fetchone()
                    if batch != (product_id, investor_id):
                        raise ValueError("Restored FIFO batch must belong to the same product and investor.")
                elif cost_source_batch_id:
                    # If the original FIFO batch is identifiable, restore that exact batch.
                    restored_batch_id = cost_source_batch_id
                else:
                    restored_batch_id = "return-batch-" + uuid.uuid4().hex

            conn.execute(
                """INSERT INTO sales_return_lines
                   (id,sales_return_id,sale_item_id,product_id,investor_id,
                    quantity_returned,product_condition,cost_source_batch_id,
                    restored_batch_id,unit_cost_paisa,returned_cost_paisa,
                    cost_trace_status,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (line_id, return_id, sale_item_id, product_id, investor_id,
                 str(qty), condition, cost_source_batch_id, restored_batch_id,
                 unit_cost_paisa, returned_cost_paisa, cost_trace_status, timestamp),
            )

            if condition == "GOOD_RESELLABLE":
                if conn.execute(
                    "SELECT 1 FROM inventory_batches WHERE id=?",
                    (restored_batch_id,),
                ).fetchone():
                    conn.execute(
                        "UPDATE inventory_batches SET remaining_quantity=remaining_quantity+? WHERE id=?",
                        (str(qty), restored_batch_id),
                    )
                else:
                    # Both line/batch references are deferred until this savepoint commits.
                    conn.execute(
                        """INSERT INTO inventory_batches
                           (id,purchase_line_id,stock_adjustment_id,sales_return_line_id,
                            product_id,investor_id,batch_type,original_quantity,
                            remaining_quantity,unit_cost_paisa,received_at,source_reference)
                           VALUES (?,NULL,NULL,?,?,?,'RETURN',?,?,?,?,?)""",
                        (restored_batch_id, line_id, product_id, investor_id,
                         str(qty), str(qty), unit_cost_paisa, timestamp, return_reference),
                    )
                conn.execute(
                    """INSERT INTO inventory_balances
                       (product_id,investor_id,available_qty,defective_qty,updated_at)
                       VALUES (?,?,?,0,?)
                       ON CONFLICT(product_id,investor_id)
                       DO UPDATE SET available_qty=available_qty+excluded.available_qty,
                                     updated_at=excluded.updated_at""",
                    (product_id, investor_id, str(qty), timestamp),
                )
            else:
                conn.execute(
                    """INSERT INTO inventory_balances
                       (product_id,investor_id,available_qty,defective_qty,updated_at)
                       VALUES (?,?,0,?,?)
                       ON CONFLICT(product_id,investor_id)
                       DO UPDATE SET defective_qty=defective_qty+excluded.defective_qty,
                                     updated_at=excluded.updated_at""",
                    (product_id, investor_id, str(qty), timestamp),
                )

        _log(
            conn, "log-" + uuid.uuid4().hex, "SALES_RETURN_RECORDED",
            "SALES_RETURN", return_id, timestamp,
            {"return_reference": return_reference,
             "line_count": len(lines),
             "credit_note_created": False,
             "refund_created": False},
        )


def record_purchase_return(conn: sqlite3.Connection, *, return_id: str,
                           return_reference: str, purchase_entry_id: str | None,
                           supplier_id: str | None, return_date: str,
                           timestamp: str, reason: str,
                           lines: list[dict]) -> int:
    """Record goods physically returned to the factory; never refunds or changes supplier payments."""
    if not purchase_entry_id:
        raise ValueError("A factory purchase return must reference its original purchase entry.")
    if not lines:
        raise ValueError("At least one purchase return line is required.")
    total_return_paisa = 0

    with _savepoint(conn, "record_purchase_return"):
        conn.execute(
            """INSERT INTO purchase_returns
               (id,return_reference,purchase_entry_id,supplier_id,return_date,reason,remarks,created_at)
               VALUES (?,?,?,?,?,?,NULL,?)""",
            (return_id, return_reference, purchase_entry_id, supplier_id,
             return_date, reason, timestamp),
        )
        for index, line in enumerate(lines, start=1):
            batch_id = line["inventory_batch_id"]
            batch = conn.execute(
                """SELECT purchase_line_id,product_id,investor_id,unit_cost_paisa
                   FROM inventory_batches WHERE id=?""",
                (batch_id,),
            ).fetchone()
            if batch is None:
                raise ValueError("Original purchase FIFO batch was not found.")
            purchase_line_id, batch_product, batch_investor, unit_cost = batch
            product_id = line.get("product_id", batch_product)
            investor_id = line.get("investor_id", batch_investor)
            if (product_id, investor_id) != (batch_product, batch_investor):
                raise ValueError("Purchase return product/investor does not match the original FIFO batch.")
            if line.get("purchase_line_id", purchase_line_id) != purchase_line_id:
                raise ValueError("Purchase return line does not match the original purchase line.")
            qty = Decimal(str(line["quantity"]))
            if qty <= 0:
                raise ValueError("Purchase return quantity must be positive.")
            line_total = line_total_paisa(qty, int(unit_cost))
            conn.execute(
                """INSERT INTO purchase_return_lines
                   (id,purchase_return_id,purchase_line_id,inventory_batch_id,
                    product_id,investor_id,quantity_returned,unit_cost_paisa,line_total_paisa,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (line.get("id", f"{return_id}-line-{index}"), return_id,
                 purchase_line_id, batch_id, product_id, investor_id,
                 str(qty), int(unit_cost), line_total, timestamp),
            )
            total_return_paisa += line_total

        _log(
            conn, "log-" + uuid.uuid4().hex, "PURCHASE_RETURN_RECORDED",
            "PURCHASE_RETURN", return_id, timestamp,
            {"return_reference": return_reference,
             "return_value_paisa": total_return_paisa,
             "supplier_payment_refund_created": False},
        )
    return total_return_paisa


def issue_credit_note(conn: sqlite3.Connection, *, credit_note_id: str,
                      credit_note_number: str, original_sale_id: str,
                      issue_date: str, timestamp: str, reason: str,
                      lines: list[dict], sales_return_id: str | None = None) -> int:
    """Issue a separate financial correction; never changes physical inventory or payments."""
    if not lines:
        raise ValueError("At least one credit note line is required.")
    total = sum(int(line["amount_paisa"]) for line in lines)
    if total <= 0:
        raise ValueError("Credit note total must be greater than zero.")

    with _savepoint(conn, "issue_credit_note"):
        conn.execute(
            """INSERT INTO credit_notes
               (id,credit_note_number,original_sale_id,sales_return_id,
                issue_date,reason,total_amount_paisa,created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (credit_note_id, credit_note_number, original_sale_id, sales_return_id,
             issue_date, reason, total, timestamp),
        )
        for line in lines:
            conn.execute(
                """INSERT INTO credit_note_lines
                   (id,credit_note_id,sale_item_id,product_id,investor_id,
                    sales_return_line_id,attribution_status,quantity,amount_paisa)
                   VALUES (?,?,?,?,?,?, 'CONFIRMED',?,?)""",
                (line["id"], credit_note_id, line.get("sale_item_id"),
                 line["product_id"], line["investor_id"],
                 line.get("sales_return_line_id"), str(line.get("quantity", 0)),
                 int(line["amount_paisa"])),
            )

        _log(
            conn, "log-" + uuid.uuid4().hex, "CREDIT_NOTE_ISSUED",
            "CREDIT_NOTE", credit_note_id, timestamp,
            {"credit_note_number": credit_note_number,
             "original_sale_id": original_sale_id,
             "sales_return_id": sales_return_id,
             "total_amount_paisa": total,
             "inventory_changed": False,
             "payment_refund_created": False},
        )
    return total


def record_customer_payment(conn: sqlite3.Connection, *, payment_id: str,
                            payment_date: str, amount_paisa: int,
                            payment_method: str, timestamp: str,
                            invoice_allocations: list[dict],
                            other_method_name: str | None = None,
                            reference_number: str | None = None,
                            remarks: str | None = None) -> None:
    """Record a fully allocated payment across one or more existing invoices."""
    if not isinstance(amount_paisa, int) or amount_paisa <= 0:
        raise ValueError("Payment must be a positive integer number of paisa.")
    if not invoice_allocations:
        raise ValueError("Customer advance/unallocated payments are not supported.")
    if sum(int(x["amount_paisa"]) for x in invoice_allocations) != amount_paisa:
        raise ValueError("Payment must be fully allocated across existing invoices.")

    with _savepoint(conn, "record_customer_payment"):
        conn.execute(
            """INSERT INTO customer_payments
               (id,payment_date,amount_paisa,allocation_status,payment_method,
                other_method_name,reference_number,remarks,created_at)
               VALUES (?,?,?,'DRAFT',?,?,?,?,?)""",
            (payment_id, payment_date, amount_paisa, payment_method,
             other_method_name, reference_number, remarks, timestamp),
        )
        for invoice in invoice_allocations:
            sale_id = invoice["sale_id"]
            amount = int(invoice["amount_paisa"])
            allocation_id = "pia-" + uuid.uuid4().hex
            conn.execute(
                """INSERT INTO payment_invoice_allocations
                   (id,payment_id,sale_id,amount_allocated_paisa)
                   VALUES (?,?,?,?)""",
                (allocation_id, payment_id, sale_id, amount),
            )
            balances = conn.execute(
                """SELECT investor_id,outstanding_amount_paisa
                   FROM invoice_investor_balances
                   WHERE sale_id=? ORDER BY investor_id""",
                (sale_id,),
            ).fetchall()
            shares = allocate_proportionally_paisa(amount, balances)
            for investor_id, share in shares:
                if share == 0:
                    continue
                conn.execute(
                    """INSERT INTO payment_investor_allocations
                       (id,payment_invoice_allocation_id,investor_id,amount_allocated_paisa)
                       VALUES (?,?,?,?)""",
                    ("pia-investor-" + uuid.uuid4().hex, allocation_id, investor_id, share),
                )

        conn.execute(
            "UPDATE customer_payments SET allocation_status='ALLOCATED' WHERE id=?",
            (payment_id,),
        )
        if conn.execute("SELECT changes()").fetchone()[0] != 1:
            raise ValueError("Payment could not be finalized.")


def apply_stock_increase(conn: sqlite3.Connection, *, adjustment_id: str,
                         product_id: str, investor_id: str, quantity,
                         manual_unit_cost_paisa: int, reason: str,
                         timestamp: str) -> int:
    """Add stock using a manually entered cost and create a permanent FIFO batch."""
    qty = Decimal(str(quantity))
    if qty <= 0:
        raise ValueError("Stock increase quantity must be positive.")
    if not isinstance(manual_unit_cost_paisa, int) or manual_unit_cost_paisa < 0:
        raise ValueError("Stock increase requires a manually entered non-negative unit cost in paisa.")
    if not reason or not reason.strip():
        raise ValueError("A stock adjustment reason is required.")
    value = line_total_paisa(qty, manual_unit_cost_paisa)

    with _savepoint(conn, "stock_increase"):
        conn.execute(
            """INSERT INTO stock_adjustments
               (id,product_id,investor_id,adjustment_type,quantity,unit_cost_paisa,
                reason,adjustment_timestamp,created_at,cost_trace_status)
               VALUES (?,?,?,'INCREASE',?,?,?,?,?,'NOT_REQUIRED')""",
            (adjustment_id, product_id, investor_id, str(qty),
             manual_unit_cost_paisa, reason, timestamp, timestamp),
        )
        batch_id = "adjustment-batch-" + adjustment_id
        conn.execute(
            """INSERT INTO inventory_batches
               (id,purchase_line_id,stock_adjustment_id,sales_return_line_id,
                product_id,investor_id,batch_type,original_quantity,remaining_quantity,
                unit_cost_paisa,received_at,source_reference)
               VALUES (?,NULL,?,NULL,?,?,'ADJUSTMENT',?,?,?,?,?)""",
            (batch_id, adjustment_id, product_id, investor_id, str(qty), str(qty),
             manual_unit_cost_paisa, timestamp, adjustment_id),
        )
        conn.execute(
            """INSERT INTO inventory_balances
               (product_id,investor_id,available_qty,defective_qty,updated_at)
               VALUES (?,?,?,0,?)
               ON CONFLICT(product_id,investor_id)
               DO UPDATE SET available_qty=available_qty+excluded.available_qty,
                             updated_at=excluded.updated_at""",
            (product_id, investor_id, str(qty), timestamp),
        )
        _log(conn, "log-" + uuid.uuid4().hex, "STOCK_ADJUSTMENT_INCREASE",
             "STOCK_ADJUSTMENT", adjustment_id, timestamp,
             {"quantity_added": str(qty), "manual_unit_cost_paisa": manual_unit_cost_paisa,
              "value_added_paisa": value, "batch_id": batch_id, "reason": reason})
    return value


def apply_stock_decrease(conn: sqlite3.Connection, *, adjustment_id: str,
                         product_id: str, investor_id: str, quantity,
                         reason: str, timestamp: str) -> tuple[int, int]:
    """Remove stock by FIFO and persist every batch-level consumption."""
    qty = Decimal(str(quantity))
    if qty <= 0:
        raise ValueError("Stock decrease quantity must be positive.")
    if not reason or not reason.strip():
        raise ValueError("A stock adjustment reason is required.")

    with _savepoint(conn, "stock_decrease"):
        balance = conn.execute(
            "SELECT available_qty FROM inventory_balances WHERE product_id=? AND investor_id=?",
            (product_id, investor_id),
        ).fetchone()
        if balance is None or qty > Decimal(str(balance[0])):
            raise ValueError("Insufficient investor stock for this adjustment.")

        batches = conn.execute(
            """SELECT id,remaining_quantity,unit_cost_paisa
               FROM inventory_batches
               WHERE product_id=? AND investor_id=? AND remaining_quantity>0
               ORDER BY received_at,rowid""",
            (product_id, investor_id),
        ).fetchall()
        if sum((Decimal(str(row[1])) for row in batches), Decimal("0")) < qty:
            raise ValueError("Inventory balance and FIFO batches do not reconcile.")

        plan = []
        left = qty
        total_cost = 0
        for batch_id, remaining, unit_cost in batches:
            if left <= 0:
                break
            take = min(left, Decimal(str(remaining)))
            batch_cost = line_total_paisa(take, int(unit_cost))
            plan.append((batch_id, take, int(unit_cost), batch_cost))
            total_cost += batch_cost
            left -= take
        if left > 0:
            raise ValueError("FIFO batches cannot satisfy the requested decrease.")

        weighted_cost = weighted_unit_cost_paisa(total_cost, qty)
        conn.execute(
            """INSERT INTO stock_adjustments
               (id,product_id,investor_id,adjustment_type,quantity,unit_cost_paisa,
                reason,adjustment_timestamp,created_at,cost_trace_status)
               VALUES (?,?,?,'DECREASE',?,?,?,?,?,'COMPLETE')""",
            (adjustment_id, product_id, investor_id, str(qty), weighted_cost,
             reason, timestamp, timestamp),
        )

        for index, (batch_id, take, unit_cost, batch_cost) in enumerate(plan, start=1):
            conn.execute(
                """INSERT INTO stock_adjustment_batch_consumptions
                   (id,stock_adjustment_id,inventory_batch_id,quantity_consumed,
                    unit_cost_paisa,total_cost_paisa,created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (f"{adjustment_id}-batch-{index}", adjustment_id, batch_id,
                 str(take), unit_cost, batch_cost, timestamp),
            )

        conn.execute(
            """UPDATE inventory_balances
               SET available_qty=available_qty-?,updated_at=?
               WHERE product_id=? AND investor_id=? AND available_qty>=?""",
            (str(qty), timestamp, product_id, investor_id, str(qty)),
        )
        if conn.execute("SELECT changes()").fetchone()[0] != 1:
            raise ValueError("Inventory balance update failed.")

        _log(conn, "log-" + uuid.uuid4().hex, "STOCK_ADJUSTMENT_DECREASE",
             "STOCK_ADJUSTMENT", adjustment_id, timestamp,
             {"quantity_removed": str(qty), "total_fifo_cost_paisa": total_cost,
              "weighted_unit_cost_paisa": weighted_cost,
              "fifo_batches": [
                  {"batch_id": b, "quantity": str(q), "unit_cost_paisa": c,
                   "total_cost_paisa": cost} for b, q, c, cost in plan
              ], "reason": reason})
    return total_cost, weighted_cost
