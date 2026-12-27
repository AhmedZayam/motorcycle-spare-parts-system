"""Collective Edition sales returns, credit notes and unpaid invoice cancellation (schema 204).

This module uses only collective inventory/financial records for new transactions.
The legacy investor-owned return and credit-note tables remain read-only historical
provenance. Physical returns never create refunds or automatically settle invoices.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
import sqlite3
import uuid

from scripts.money import line_total_paisa
from .collective_inventory import _emit, _stamp, _text, inventory_snapshot
from .collective_sales import price_paisa, quantity


RETURNS_SCHEMA_VERSION = 204
MAX_RETURN_LINES = 75
MAX_CREDIT_PAISE = 99_999_999_999_999


class CollectiveReturnError(ValueError):
    """A collective return, credit note or cancellation cannot safely be posted."""


def _require_schema(conn: sqlite3.Connection) -> None:
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version != RETURNS_SCHEMA_VERSION:
        raise CollectiveReturnError(
            f"Returns and credit notes require database schema {RETURNS_SCHEMA_VERSION}; "
            f"current schema is {version}. Run the Phase 2.6 schema migration first."
        )
    required = {
        "sales", "sale_items", "sales_returns", "collective_sales_return_lines",
        "credit_notes", "collective_credit_note_lines", "collective_fifo_consumptions",
        "collective_inventory_batches", "collective_inventory_balances",
        "collective_sale_item_financials", "invoice_cancellations",
        "collective_invoice_balances", "collective_sync_outbox",
    }
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}
    missing = sorted(required - tables)
    if missing:
        raise CollectiveReturnError(
            "Returns schema is incomplete: " + ", ".join(missing)
        )


def _day(value, label="Date") -> str:
    value = _text(value, label, True, 10)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be a real date in YYYY-MM-DD format.") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{label} must be a real date in YYYY-MM-DD format.")
    return value


def _positive_quantity(value, label="Quantity") -> Decimal:
    try:
        result = quantity(value)
    except ValueError as exc:
        raise ValueError(f"{label}: {exc}") from exc
    return result


def _positive_paisa(value, label="Amount") -> int:
    result = price_paisa(value, label)
    if not 0 < result <= MAX_CREDIT_PAISE:
        raise ValueError(f"{label} must be greater than zero and within the supported PKR range.")
    return result


def _next_number(conn: sqlite3.Connection, table: str, column: str, prefix: str) -> str:
    # Called while the caller holds BEGIN IMMEDIATE.
    used = [str(r[0]) for r in conn.execute(f'SELECT "{column}" FROM "{table}"')]
    largest = max(
        (int(value[len(prefix):]) for value in used
         if value.startswith(prefix) and value[len(prefix):].isdigit()),
        default=0,
    )
    return f"{prefix}{largest + 1:06d}"


def _collective_sale(conn: sqlite3.Connection, sale_id: str):
    row = conn.execute(
        """SELECT id,invoice_number,status,distributor_attribution_status,
                  customer_id,customer_name_snapshot,customer_shop_snapshot,
                  customer_phone_snapshot,grand_total_paisa
           FROM sales WHERE id=?""",
        (sale_id,),
    ).fetchone()
    if row is None or row["status"] != "FINALIZED":
        raise ValueError("Choose an existing finalized invoice.")
    if row["distributor_attribution_status"] != "ASSIGNED":
        raise ValueError(
            "Historical investor-linked invoices are read-only. "
            "Only assigned invoices can be returned or credited here."
        )
    return row


def find_collective_invoices(conn: sqlite3.Connection, query: str = "", limit: int = 150) -> list[dict]:
    """Search only finalized invoices assigned to a distributor."""
    _require_schema(conn)
    q = _text(query, "Invoice search", size=150)
    wildcard = f"%{q}%"
    rows = conn.execute(
        """SELECT s.id,s.invoice_number,s.actual_sale_date,
                  COALESCE(NULLIF(s.customer_shop_snapshot,''),s.customer_name_snapshot,'') AS customer,
                  COALESCE(s.customer_phone_snapshot,'') AS phone,
                  COALESCE(s.distributor_name_snapshot,'') AS distributor,
                  s.grand_total_paisa,
                  COALESCE(b.amount_paid_paisa,0) AS paid_paisa,
                  COALESCE(b.outstanding_amount_paisa,0) AS outstanding_paisa
           FROM sales s
           LEFT JOIN collective_invoice_balances b ON b.sale_id=s.id
           WHERE s.status='FINALIZED'
             AND s.distributor_attribution_status='ASSIGNED'
             AND (?='' OR s.invoice_number LIKE ? OR
                  COALESCE(s.customer_shop_snapshot,'') LIKE ? OR
                  COALESCE(s.customer_name_snapshot,'') LIKE ? OR
                  COALESCE(s.customer_phone_snapshot,'') LIKE ?)
           ORDER BY s.actual_sale_date DESC,s.invoice_number DESC
           LIMIT ?""",
        (q, wildcard, wildcard, wildcard, wildcard, max(1, min(int(limit), 500))),
    ).fetchall()
    return [dict(row) for row in rows]


def returnable_sources(conn: sqlite3.Connection, sale_id: str) -> list[dict]:
    """Return sold FIFO source layers and quantities still physically returnable."""
    _require_schema(conn)
    sale = _collective_sale(conn, _text(sale_id, "Invoice", True, 80))
    rows = conn.execute(
        """SELECT si.id AS sale_item_id,si.sale_id,si.product_id,
                  si.sku_snapshot,si.product_name_snapshot,si.unit_name_snapshot,
                  si.quantity AS line_quantity,
                  fc.inventory_batch_id AS source_batch_id,
                  ib.unit_cost_paisa,ib.received_at,
                  SUM(fc.quantity_consumed) AS sold_from_batch,
                  COALESCE((
                    SELECT SUM(r.quantity_returned)
                    FROM collective_sales_return_lines r
                    JOIN sales_returns rh ON rh.id=r.sales_return_id
                    WHERE r.sale_item_id=si.id
                      AND r.cost_source_batch_id=fc.inventory_batch_id
                  ),0) AS returned_from_batch
           FROM sale_items si
           JOIN collective_fifo_consumptions fc ON fc.sale_item_id=si.id
           JOIN collective_inventory_batches ib ON ib.id=fc.inventory_batch_id
           WHERE si.sale_id=?
           GROUP BY si.id,fc.inventory_batch_id,ib.unit_cost_paisa,ib.received_at
           ORDER BY si.rowid,ib.received_at,ib.id""",
        (sale["id"],),
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        sold = Decimal(str(item["sold_from_batch"]))
        returned = Decimal(str(item["returned_from_batch"]))
        remaining = sold - returned
        if remaining < 0:
            raise CollectiveReturnError(
                f"Return history exceeds the quantity sold on {sale['invoice_number']}. "
                "Stop and reconcile before posting another return."
            )
        item["returnable_quantity"] = remaining
        if remaining > 0:
            result.append(item)
    return result


def creditable_items(conn: sqlite3.Connection, sale_id: str) -> list[dict]:
    """Return collective invoice lines and the revenue remaining for separate credits."""
    _require_schema(conn)
    sale = _collective_sale(conn, _text(sale_id, "Invoice", True, 80))
    rows = conn.execute(
        """SELECT si.id AS sale_item_id,si.product_id,si.sku_snapshot,
                  si.product_name_snapshot,si.unit_name_snapshot,si.quantity,
                  f.net_sales_revenue_paisa,
                  COALESCE((
                    SELECT SUM(c.amount_paisa)
                    FROM collective_credit_note_lines c
                    JOIN credit_notes h ON h.id=c.credit_note_id
                    WHERE h.original_sale_id=si.sale_id AND c.sale_item_id=si.id
                  ),0) AS already_credited_paisa
           FROM sale_items si
           JOIN collective_sale_item_financials f ON f.sale_item_id=si.id
           WHERE si.sale_id=?
           ORDER BY si.rowid""",
        (sale["id"],),
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["remaining_credit_paisa"] = (
            int(item["net_sales_revenue_paisa"]) - int(item["already_credited_paisa"])
        )
        if item["remaining_credit_paisa"] < 0:
            raise CollectiveReturnError(
                f"Credit-note history exceeds original revenue for {sale['invoice_number']}."
            )
        if item["remaining_credit_paisa"] > 0:
            result.append(item)
    return result


def return_history(conn: sqlite3.Connection, limit: int = 150) -> list[dict]:
    _require_schema(conn)
    return [dict(row) for row in conn.execute(
        """SELECT h.id,h.return_reference,h.return_date,
                  COALESCE(s.invoice_number,'MANUAL') AS invoice_number,
                  COALESCE(h.customer_name_snapshot,'') AS customer,
                  COALESCE(h.return_reason,'') AS reason,
                  COUNT(r.id) AS line_count,
                  COALESCE(SUM(r.quantity_returned),0) AS quantity_returned,
                  COALESCE(SUM(r.returned_cost_paisa),0) AS returned_cost_paisa
           FROM sales_returns h
           JOIN collective_sales_return_lines r ON r.sales_return_id=h.id
           LEFT JOIN sales s ON s.id=h.original_sale_id
           WHERE r.legacy_sales_return_line_id IS NULL
           GROUP BY h.id
           ORDER BY h.created_at DESC,h.return_reference DESC
           LIMIT ?""",
        (max(1, min(int(limit), 500)),),
    ).fetchall()]


def credit_note_history(conn: sqlite3.Connection, limit: int = 150) -> list[dict]:
    _require_schema(conn)
    return [dict(row) for row in conn.execute(
        """SELECT h.id,h.credit_note_number,h.issue_date,s.invoice_number,
                  h.total_amount_paisa,COALESCE(h.reason,'') AS reason,
                  COALESCE(r.return_reference,'') AS return_reference
           FROM credit_notes h
           JOIN collective_credit_note_lines c ON c.credit_note_id=h.id
           JOIN sales s ON s.id=h.original_sale_id
           LEFT JOIN sales_returns r ON r.id=h.sales_return_id
           WHERE c.legacy_credit_note_line_id IS NULL
           GROUP BY h.id
           ORDER BY h.created_at DESC,h.credit_note_number DESC
           LIMIT ?""",
        (max(1, min(int(limit), 500)),),
    ).fetchall()]


def cancellation_history(conn: sqlite3.Connection, limit: int = 150) -> list[dict]:
    _require_schema(conn)
    return [dict(row) for row in conn.execute(
        """SELECT c.id,c.cancellation_date,c.reason,s.invoice_number,
                  COALESCE(s.customer_shop_snapshot,s.customer_name_snapshot,'') AS customer
           FROM invoice_cancellations c
           JOIN sales s ON s.id=c.sale_id
           JOIN collective_invoice_balances b ON b.sale_id=s.id
           WHERE s.distributor_attribution_status='ASSIGNED'
           ORDER BY c.created_at DESC,s.invoice_number DESC
           LIMIT ?""",
        (max(1, min(int(limit), 500)),),
    ).fetchall()]


def post_collective_sales_return(
    conn: sqlite3.Connection,
    *,
    sale_id: str | None,
    return_date: str,
    lines: list[dict],
    reason: str,
    customer_name: str = "",
    customer_phone: str = "",
    remarks: str = "",
    manual_confirmed: bool = False,
    idempotency_key: str | None = None,
) -> dict:
    """Post linked or explicitly verified manual physical returns atomically.

    Linked returns must identify the original sale line and FIFO batch. Manual
    unmatched returns require a customer name, explicit confirmation and a
    manually verified unit cost. Good items return to available stock; defective
    items go only to defective stock. No credit note or refund is generated.
    """
    _require_schema(conn)
    day = _day(return_date, "Return date")
    reason = _text(reason, "Return reason", True, 500)
    remarks = _text(remarks, "Remarks", size=1000)
    customer_name = _text(customer_name, "Customer name", size=180)
    customer_phone = _text(customer_phone, "Customer phone", size=60)
    if not isinstance(lines, (tuple, list)) or not 1 <= len(lines) <= MAX_RETURN_LINES:
        raise ValueError(f"Add 1 to {MAX_RETURN_LINES} physical return lines.")
    if sale_id:
        sale_id = _text(sale_id, "Invoice", True, 80)
    elif not manual_confirmed or not customer_name:
        raise ValueError(
            "A manual return without an invoice requires a customer name and explicit verification."
        )
    request_key = _text(idempotency_key or str(uuid.uuid4()), "Return request ID", True, 100)
    now = _stamp()
    return_id = str(uuid.uuid4())

    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            sale = _collective_sale(conn, sale_id) if sale_id else None
            if conn.execute(
                "SELECT 1 FROM sales_returns WHERE idempotency_key=?", (request_key,)
            ).fetchone():
                raise ValueError(
                    "This return request ID has already been used. Refresh return history before retrying."
                )
            if sale:
                customer_name = customer_name or sale["customer_name_snapshot"] or ""
                customer_phone = customer_phone or sale["customer_phone_snapshot"] or ""

            return_reference = _next_number(conn, "sales_returns", "return_reference", "SR-")
            conn.execute(
                """INSERT INTO sales_returns
                   (id,return_reference,idempotency_key,original_sale_id,
                    customer_name_snapshot,customer_phone_snapshot,return_date,
                    return_reason,remarks,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (return_id, return_reference, request_key, sale_id,
                 customer_name or None, customer_phone or None, day, reason,
                 remarks or None, now),
            )

            posted_lines = []
            seen_sources: set[tuple[str, str]] = set()
            for index, row in enumerate(lines, 1):
                if not isinstance(row, dict):
                    raise ValueError(f"Return line #{index} is invalid.")
                qty = _positive_quantity(row.get("quantity"), f"Return line #{index} quantity")
                condition = _text(row.get("condition"), "Product condition", True, 30).upper()
                if condition not in ("GOOD_RESELLABLE", "DEFECTIVE"):
                    raise ValueError("Select Good/Resalable or Defective for every return line.")

                source_batch_id = None
                sale_item_id = None
                if sale:
                    sale_item_id = _text(row.get("sale_item_id"), "Original invoice line", True, 80)
                    source_batch_id = _text(row.get("source_batch_id"), "Original stock batch", True, 80)
                    pair = (sale_item_id, source_batch_id)
                    if pair in seen_sources:
                        raise ValueError("The same invoice line and stock batch cannot be added twice to one return.")
                    seen_sources.add(pair)
                    source = conn.execute(
                        """SELECT si.product_id,si.product_name_snapshot,si.sku_snapshot,
                                  si.unit_name_snapshot,ib.unit_cost_paisa,
                                  COALESCE(SUM(fc.quantity_consumed),0) AS sold_qty,
                                  COALESCE((
                                    SELECT SUM(r.quantity_returned)
                                    FROM collective_sales_return_lines r
                                    WHERE r.sale_item_id=si.id
                                      AND r.cost_source_batch_id=?
                                  ),0) AS returned_qty
                           FROM sale_items si
                           JOIN collective_fifo_consumptions fc
                             ON fc.sale_item_id=si.id AND fc.inventory_batch_id=?
                           JOIN collective_inventory_batches ib
                             ON ib.id=fc.inventory_batch_id AND ib.product_id=si.product_id
                           WHERE si.id=? AND si.sale_id=?
                           GROUP BY si.id,ib.id""",
                        (source_batch_id, source_batch_id, sale_item_id, sale_id),
                    ).fetchone()
                    if source is None or Decimal(str(source["sold_qty"])) <= 0:
                        raise ValueError(
                            "The selected stock batch was not consumed by this invoice line."
                        )
                    sold = Decimal(str(source["sold_qty"]))
                    already = Decimal(str(source["returned_qty"]))
                    remaining = sold - already
                    if remaining <= 0 or qty > remaining:
                        raise ValueError(
                            f"Over-return: only {remaining} of this invoice line and stock batch remains returnable."
                        )
                    product_id = source["product_id"]
                    unit_cost = int(source["unit_cost_paisa"])
                    product_name = source["product_name_snapshot"]
                    sku = source["sku_snapshot"]
                    unit_name = source["unit_name_snapshot"]
                    cost_status = "SOURCE_BATCH"
                else:
                    sale_item_id = None
                    source_batch_id = None
                    product_id = _text(row.get("product_id"), "Product", True, 80)
                    unit_cost = price_paisa(row.get("manual_unit_cost"), "Verified manual unit cost")
                    if not conn.execute(
                        "SELECT 1 FROM products WHERE id=?", (product_id,)
                    ).fetchone():
                        raise ValueError("The selected product does not exist.")
                    product = conn.execute(
                        "SELECT product_name,sku,unit_name FROM products WHERE id=?",
                        (product_id,),
                    ).fetchone()
                    product_name, sku, unit_name = product["product_name"], product["sku"], product["unit_name"]
                    cost_status = "MANUAL_COST"

                returned_cost = line_total_paisa(qty, unit_cost)
                line_id = str(uuid.uuid4())
                restored_batch_id = None
                reuse_source_batch = False
                if condition == "GOOD_RESELLABLE":
                    if source_batch_id:
                        batch = conn.execute(
                            """SELECT original_quantity,remaining_quantity,product_id,unit_cost_paisa
                               FROM collective_inventory_batches WHERE id=?""",
                            (source_batch_id,),
                        ).fetchone()
                        if batch is None or batch["product_id"] != product_id or int(batch["unit_cost_paisa"]) != unit_cost:
                            raise CollectiveReturnError("The original stock batch no longer matches this return.")
                        capacity = (
                            Decimal(str(batch["original_quantity"]))
                            - Decimal(str(batch["remaining_quantity"]))
                        )
                        if capacity >= qty:
                            restored_batch_id = source_batch_id
                            reuse_source_batch = True
                    if restored_batch_id is None:
                        restored_batch_id = str(uuid.uuid4())

                conn.execute(
                    """INSERT INTO collective_sales_return_lines
                       (id,sales_return_id,sale_item_id,product_id,quantity_returned,
                        product_condition,cost_source_batch_id,restored_batch_id,
                        unit_cost_paisa,returned_cost_paisa,cost_trace_status,created_at,
                        legacy_sales_return_line_id)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,NULL)""",
                    (line_id, return_id, sale_item_id, product_id, format(qty, "f"),
                     condition, source_batch_id, restored_batch_id, unit_cost,
                     returned_cost, cost_status, now),
                )

                if condition == "GOOD_RESELLABLE":
                    if reuse_source_batch:
                        conn.execute(
                            """UPDATE collective_inventory_batches
                               SET remaining_quantity=remaining_quantity+?
                               WHERE id=? AND remaining_quantity+?<=original_quantity""",
                            (format(qty, "f"), restored_batch_id, format(qty, "f")),
                        )
                        if conn.execute("SELECT changes()").fetchone()[0] != 1:
                            raise CollectiveReturnError(
                                "The original stock batch changed while this return was being posted."
                            )
                        batch_snapshot = dict(conn.execute(
                            "SELECT * FROM collective_inventory_batches WHERE id=?",
                            (restored_batch_id,),
                        ).fetchone())
                        _emit(conn, "collective_inventory_batches", restored_batch_id, "UPDATE", batch_snapshot, now)
                    else:
                        conn.execute(
                            """INSERT INTO collective_inventory_batches
                               (id,purchase_line_id,stock_adjustment_id,sales_return_line_id,
                                product_id,batch_type,original_quantity,remaining_quantity,
                                unit_cost_paisa,received_at,source_reference,legacy_inventory_batch_id)
                               VALUES(?,NULL,NULL,?,?,'RETURN',?,?,?,?,?,NULL)""",
                            (restored_batch_id, line_id, product_id, format(qty, "f"),
                             format(qty, "f"), unit_cost, now, return_reference),
                        )
                        batch_snapshot = dict(conn.execute(
                            "SELECT * FROM collective_inventory_batches WHERE id=?",
                            (restored_batch_id,),
                        ).fetchone())
                        _emit(conn, "collective_inventory_batches", restored_batch_id, "INSERT", batch_snapshot, now)

                conn.execute(
                    """INSERT OR IGNORE INTO collective_inventory_balances
                       (product_id,available_qty,defective_qty,updated_at)
                       VALUES(?,0,0,?)""",
                    (product_id, now),
                )
                field = "available_qty" if condition == "GOOD_RESELLABLE" else "defective_qty"
                conn.execute(
                    f"""UPDATE collective_inventory_balances
                        SET {field}={field}+?,updated_at=? WHERE product_id=?""",
                    (format(qty, "f"), now, product_id),
                )
                balance_snapshot = dict(conn.execute(
                    "SELECT * FROM collective_inventory_balances WHERE product_id=?",
                    (product_id,),
                ).fetchone())
                _emit(conn, "collective_inventory_balances", product_id, "UPDATE", balance_snapshot, now)

                line_payload = {
                    "id": line_id, "sales_return_id": return_id, "sale_item_id": sale_item_id,
                    "product_id": product_id, "sku": sku, "product_name": product_name,
                    "quantity_returned": format(qty, "f"), "product_condition": condition,
                    "cost_source_batch_id": source_batch_id, "restored_batch_id": restored_batch_id,
                    "unit_cost_paisa": unit_cost, "returned_cost_paisa": returned_cost,
                    "cost_trace_status": cost_status,
                }
                posted_lines.append(line_payload)
                _emit(conn, "collective_sales_return_lines", line_id, "INSERT", line_payload, now)

            header_payload = {
                "id": return_id, "return_reference": return_reference,
                "original_sale_id": sale_id, "return_date": day,
                "customer_name_snapshot": customer_name,
                "reason": reason, "remarks": remarks,
                "lines": posted_lines,
            }
            _emit(conn, "sales_returns", return_id, "INSERT", header_payload, now)
            conn.execute(
                """INSERT INTO activity_logs
                   (id,event_type,transaction_type,transaction_id,event_timestamp,details)
                   VALUES(?,?,?,?,?,?)""",
                (str(uuid.uuid4()), "COLLECTIVE_SALES_RETURN", "sales_returns",
                 return_id, now, json.dumps({
                     "return_reference": return_reference,
                     "invoice_number": sale["invoice_number"] if sale else None,
                     "line_count": len(posted_lines),
                 }, sort_keys=True)),
            )
            # Fail closed if any product's available balance no longer matches its FIFO layers.
            inventory_snapshot(conn)
    except sqlite3.IntegrityError as exc:
        raise CollectiveReturnError(f"Could not post physical return: {exc}") from exc

    return {
        "id": return_id,
        "return_reference": return_reference,
        "invoice_number": sale["invoice_number"] if sale else "MANUAL",
        "line_count": len(posted_lines),
        "quantity_returned": sum((Decimal(row["quantity_returned"]) for row in posted_lines), Decimal("0")),
        "returned_cost_paisa": sum(row["returned_cost_paisa"] for row in posted_lines),
    }


def issue_collective_credit_note(
    conn: sqlite3.Connection,
    *,
    sale_id: str,
    issue_date: str,
    sale_item_id: str,
    amount,
    reason: str,
    sales_return_line_id: str | None = None,
) -> dict:
    """Issue a separate immutable financial credit; no stock or receivable adjustment."""
    _require_schema(conn)
    day = _day(issue_date, "Credit-note issue date")
    sale_id = _text(sale_id, "Invoice", True, 80)
    sale_item_id = _text(sale_item_id, "Invoice product line", True, 80)
    amount_paisa = _positive_paisa(amount, "Credit-note amount")
    reason = _text(reason, "Credit-note reason", True, 500)
    if sales_return_line_id:
        sales_return_line_id = _text(sales_return_line_id, "Physical return line", True, 80)

    now = _stamp()
    credit_id = str(uuid.uuid4())
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            sale = _collective_sale(conn, sale_id)
            original = conn.execute(
                """SELECT si.id,si.product_id,si.product_name_snapshot,
                          f.net_sales_revenue_paisa
                   FROM sale_items si
                   JOIN collective_sale_item_financials f ON f.sale_item_id=si.id
                   WHERE si.id=? AND si.sale_id=?""",
                (sale_item_id, sale_id),
            ).fetchone()
            if original is None:
                raise ValueError("Choose a product line from this invoice.")
            already = int(conn.execute(
                """SELECT COALESCE(SUM(c.amount_paisa),0)
                   FROM collective_credit_note_lines c
                   JOIN credit_notes h ON h.id=c.credit_note_id
                   WHERE h.original_sale_id=? AND c.sale_item_id=?""",
                (sale_id, sale_item_id),
            ).fetchone()[0])
            remaining = int(original["net_sales_revenue_paisa"]) - already
            if amount_paisa > remaining:
                raise ValueError(
                    f"Credit exceeds the remaining invoice-line revenue ({remaining} paisa)."
                )

            return_id = None
            return_quantity = Decimal("0")
            if sales_return_line_id:
                returned = conn.execute(
                    """SELECT r.id,r.sales_return_id,r.quantity_returned,
                              h.original_sale_id,h.return_reference
                       FROM collective_sales_return_lines r
                       JOIN sales_returns h ON h.id=r.sales_return_id
                       WHERE r.id=? AND r.sale_item_id=? AND r.product_id=?
                         AND h.original_sale_id=? AND r.legacy_sales_return_line_id IS NULL""",
                    (sales_return_line_id, sale_item_id, original["product_id"], sale_id),
                ).fetchone()
                if returned is None:
                    raise ValueError(
                        "The selected physical return does not match this invoice product line."
                    )
                if conn.execute(
                    "SELECT 1 FROM collective_credit_note_lines WHERE sales_return_line_id=?",
                    (sales_return_line_id,),
                ).fetchone():
                    raise ValueError("A separate credit note has already been linked to this return line.")
                return_id = returned["sales_return_id"]
                return_quantity = Decimal(str(returned["quantity_returned"]))

            number = _next_number(conn, "credit_notes", "credit_note_number", "CN-")
            conn.execute(
                """INSERT INTO credit_notes
                   (id,credit_note_number,original_sale_id,sales_return_id,
                    issue_date,reason,total_amount_paisa,created_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (credit_id, number, sale_id, return_id, day, reason, amount_paisa, now),
            )
            line_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO collective_credit_note_lines
                   (id,credit_note_id,sale_item_id,product_id,sales_return_line_id,
                    quantity,amount_paisa,legacy_attribution_status,legacy_credit_note_line_id)
                   VALUES(?,?,?,?,?,?,?,?,NULL)""",
                (line_id, credit_id, sale_item_id, original["product_id"],
                 sales_return_line_id, format(return_quantity, "f"),
                 amount_paisa, None),
            )
            header_payload = {
                "id": credit_id, "credit_note_number": number, "original_sale_id": sale_id,
                "sales_return_id": return_id, "issue_date": day,
                "reason": reason, "total_amount_paisa": amount_paisa,
            }
            line_payload = {
                "id": line_id, "credit_note_id": credit_id, "sale_item_id": sale_item_id,
                "product_id": original["product_id"], "sales_return_line_id": sales_return_line_id,
                "quantity": format(return_quantity, "f"), "amount_paisa": amount_paisa,
            }
            _emit(conn, "credit_notes", credit_id, "INSERT",
                  {**header_payload, "lines": [line_payload]}, now)
            _emit(conn, "collective_credit_note_lines", line_id, "INSERT", line_payload, now)
            conn.execute(
                """INSERT INTO activity_logs
                   (id,event_type,transaction_type,transaction_id,event_timestamp,details)
                   VALUES(?,?,?,?,?,?)""",
                (str(uuid.uuid4()), "COLLECTIVE_CREDIT_NOTE", "credit_notes",
                 credit_id, now, reason),
            )
    except sqlite3.IntegrityError as exc:
        raise CollectiveReturnError(f"Could not issue credit note: {exc}") from exc

    return {
        "id": credit_id,
        "credit_note_number": number,
        "invoice_number": sale["invoice_number"],
        "amount_paisa": amount_paisa,
        "sales_return_id": return_id,
    }


def cancel_collective_unpaid_invoice(
    conn: sqlite3.Connection,
    *,
    sale_id: str,
    cancellation_date: str,
    reason: str,
) -> dict:
    """Cancel an unpaid assigned invoice and restore its collective FIFO stock."""
    _require_schema(conn)
    sale_id = _text(sale_id, "Invoice", True, 80)
    day = _day(cancellation_date, "Cancellation date")
    reason = _text(reason, "Cancellation reason", True, 500)
    now = _stamp()
    cancellation_id = str(uuid.uuid4())

    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            sale = _collective_sale(conn, sale_id)
            balance = conn.execute(
                """SELECT net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa
                   FROM collective_invoice_balances WHERE sale_id=?""",
                (sale_id,),
            ).fetchone()
            if balance is None:
                raise CollectiveReturnError("Invoice has no recorded balance; reconcile before cancellation.")
            if int(balance["amount_paid_paisa"]) != 0:
                raise ValueError("This invoice has received a payment and cannot be cancelled.")
            if int(balance["outstanding_amount_paisa"]) != int(balance["net_receivable_paisa"]):
                raise CollectiveReturnError("Invoice balance does not reconcile; cancellation is blocked.")
            if conn.execute(
                "SELECT 1 FROM payment_invoice_allocations WHERE sale_id=? LIMIT 1", (sale_id,)
            ).fetchone() or conn.execute(
                "SELECT 1 FROM collective_payment_invoice_allocations WHERE sale_id=? LIMIT 1",
                (sale_id,),
            ).fetchone():
                raise ValueError("This invoice has payment allocations and cannot be cancelled.")
            if conn.execute(
                "SELECT 1 FROM sales_returns WHERE original_sale_id=? LIMIT 1", (sale_id,)
            ).fetchone():
                raise ValueError("This invoice has a physical return and cannot be cancelled.")
            if conn.execute(
                "SELECT 1 FROM credit_notes WHERE original_sale_id=? LIMIT 1", (sale_id,)
            ).fetchone():
                raise ValueError("This invoice has a credit note and cannot be cancelled.")

            fifo_rows = conn.execute(
                """SELECT fc.inventory_batch_id,si.product_id,
                          SUM(fc.quantity_consumed) AS quantity_to_restore
                   FROM collective_fifo_consumptions fc
                   JOIN sale_items si ON si.id=fc.sale_item_id
                   WHERE si.sale_id=?
                   GROUP BY fc.inventory_batch_id,si.product_id
                   ORDER BY fc.inventory_batch_id""",
                (sale_id,),
            ).fetchall()
            if not fifo_rows:
                raise CollectiveReturnError("Invoice has no recorded stock batch history; cancellation is blocked.")

            restore_plan = []
            for row in fifo_rows:
                batch = conn.execute(
                    """SELECT original_quantity,remaining_quantity,product_id
                       FROM collective_inventory_batches WHERE id=?""",
                    (row["inventory_batch_id"],),
                ).fetchone()
                qty = Decimal(str(row["quantity_to_restore"]))
                if batch is None or batch["product_id"] != row["product_id"]:
                    raise CollectiveReturnError("Original stock batch is missing or belongs to another product.")
                if Decimal(str(batch["remaining_quantity"])) + qty > Decimal(str(batch["original_quantity"])):
                    raise CollectiveReturnError(
                        "Restoring this invoice would exceed an original stock batch quantity. Stop and review."
                    )
                restore_plan.append({
                    "batch_id": row["inventory_batch_id"],
                    "product_id": row["product_id"],
                    "quantity": qty,
                })

            conn.execute(
                """INSERT INTO invoice_cancellations
                   (id,sale_id,cancellation_date,reason,created_at)
                   VALUES(?,?,?,?,?)""",
                (cancellation_id, sale_id, day, reason, now),
            )
            conn.execute("UPDATE sales SET status='CANCELLED' WHERE id=?", (sale_id,))

            for row in restore_plan:
                qty_text = format(row["quantity"], "f")
                conn.execute(
                    """UPDATE collective_inventory_batches
                       SET remaining_quantity=remaining_quantity+?
                       WHERE id=? AND remaining_quantity+?<=original_quantity""",
                    (qty_text, row["batch_id"], qty_text),
                )
                if conn.execute("SELECT changes()").fetchone()[0] != 1:
                    raise CollectiveReturnError("A stock batch changed while cancellation was being posted.")
                batch_snapshot = dict(conn.execute(
                    "SELECT * FROM collective_inventory_batches WHERE id=?",
                    (row["batch_id"],),
                ).fetchone())
                _emit(conn, "collective_inventory_batches", row["batch_id"], "UPDATE", batch_snapshot, now)
                conn.execute(
                    """UPDATE collective_inventory_balances
                       SET available_qty=available_qty+?,updated_at=?
                       WHERE product_id=?""",
                    (qty_text, now, row["product_id"]),
                )
                if conn.execute("SELECT changes()").fetchone()[0] != 1:
                    raise CollectiveReturnError("Product balance is missing; cancellation rolled back.")
                balance_snapshot = dict(conn.execute(
                    "SELECT * FROM collective_inventory_balances WHERE product_id=?",
                    (row["product_id"],),
                ).fetchone())
                _emit(conn, "collective_inventory_balances", row["product_id"], "UPDATE", balance_snapshot, now)

            conn.execute(
                """UPDATE collective_invoice_balances
                   SET net_receivable_paisa=0,amount_paid_paisa=0,
                       outstanding_amount_paisa=0,updated_at=?
                   WHERE sale_id=?""",
                (now, sale_id),
            )
            invoice_balance = dict(conn.execute(
                "SELECT * FROM collective_invoice_balances WHERE sale_id=?", (sale_id,)
            ).fetchone())
            _emit(conn, "collective_invoice_balances", sale_id, "UPDATE", invoice_balance, now)
            _emit(conn, "invoice_cancellations", cancellation_id, "INSERT", {
                "id": cancellation_id, "sale_id": sale_id,
                "invoice_number": sale["invoice_number"],
                "cancellation_date": day, "reason": reason,
            }, now)
            _emit(conn, "sales", sale_id, "UPDATE", {
                "id": sale_id, "invoice_number": sale["invoice_number"], "status": "CANCELLED",
            }, now)
            conn.execute(
                """INSERT INTO activity_logs
                   (id,event_type,transaction_type,transaction_id,event_timestamp,details)
                   VALUES(?,?,?,?,?,?)""",
                (str(uuid.uuid4()), "COLLECTIVE_INVOICE_CANCELLATION", "sales",
                 sale_id, now, reason),
            )
            inventory_snapshot(conn)
    except sqlite3.IntegrityError as exc:
        raise CollectiveReturnError(f"Could not cancel invoice: {exc}") from exc

    return {
        "id": cancellation_id,
        "invoice_number": sale["invoice_number"],
        "status": "CANCELLED",
        "restored_fifo_batches": len(restore_plan),
    }


def reconcile_collective_returns(conn: sqlite3.Connection) -> dict:
    """Read-only consistency check for collective return and credit-note records."""
    _require_schema(conn)
    issues = []
    return_lines = conn.execute(
        """SELECT r.id,r.quantity_returned,r.unit_cost_paisa,r.returned_cost_paisa,
                  r.product_condition,r.restored_batch_id,r.cost_trace_status,
                  r.sale_item_id,r.product_id,r.cost_source_batch_id
           FROM collective_sales_return_lines r
           WHERE r.legacy_sales_return_line_id IS NULL"""
    ).fetchall()
    for row in return_lines:
        expected = line_total_paisa(Decimal(str(row["quantity_returned"])), int(row["unit_cost_paisa"]))
        if expected != int(row["returned_cost_paisa"]):
            issues.append(f"Return line {row['id']} has a cost mismatch.")
        if row["product_condition"] == "GOOD_RESELLABLE" and not row["restored_batch_id"]:
            issues.append(f"Good return line {row['id']} has no restored batch.")
        if row["product_condition"] == "DEFECTIVE" and row["restored_batch_id"]:
            issues.append(f"Defective return line {row['id']} incorrectly restores available stock.")
        if row["sale_item_id"]:
            original = conn.execute(
                "SELECT product_id,sale_id FROM sale_items WHERE id=?", (row["sale_item_id"],)
            ).fetchone()
            header = conn.execute(
                "SELECT original_sale_id FROM sales_returns WHERE id=("
                "SELECT sales_return_id FROM collective_sales_return_lines WHERE id=?)",
                (row["id"],),
            ).fetchone()
            if not original or original["product_id"] != row["product_id"] or not header or original["sale_id"] != header["original_sale_id"]:
                issues.append(f"Return line {row['id']} does not match its original invoice product.")
    credit_headers = conn.execute(
        """SELECT h.id,h.total_amount_paisa,
                  COALESCE(SUM(c.amount_paisa),0) AS line_total
           FROM credit_notes h
           JOIN collective_credit_note_lines c ON c.credit_note_id=h.id
           WHERE c.legacy_credit_note_line_id IS NULL
           GROUP BY h.id"""
    ).fetchall()
    for row in credit_headers:
        if int(row["total_amount_paisa"]) != int(row["line_total"]):
            issues.append(f"Credit note {row['id']} header and line totals do not match.")
    try:
        inventory_snapshot(conn)
    except (ValueError, sqlite3.Error) as exc:
        issues.append("Stock reconciliation failed: " + str(exc))
    return {
        "status": "PASS" if not issues else "REVIEW_REQUIRED",
        "return_line_count": len(return_lines),
        "credit_note_count": len(credit_headers),
        "issues": issues,
    }
