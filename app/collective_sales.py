"""Collective Edition sales, invoice and FIFO posting services (schemas 202-204).

A finalized invoice is assigned to exactly one active distributor (Sold By).
Stock is deducted from the central collective FIFO ledger; no investor tables
are read or written. Monetary values are integer paisa throughout.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import sqlite3
import uuid

from scripts.money import (
    allocate_proportionally_paisa,
    calculate_tax_paisa,
    line_total_paisa,
    to_paisa,
    from_paisa,
)
from .business_profile import business_name, get_business_profile
from .collective_inventory import (
    COLLECTIVE_SCHEMA_VERSION,
    CollectiveDatabaseNotReady,
    CollectiveInventoryError,
    _emit,
    _stamp,
    _text,
    _price,
    inventory_snapshot,
)

SALES_SCHEMA_VERSIONS = {202, 203, 204}
MAX_LINES = 150
CHECKOUT_STATUSES = ("Pending", "Paid in full", "Partially paid")


def _require_sales_schema(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version not in SALES_SCHEMA_VERSIONS:
        expected = ", ".join(str(value) for value in sorted(SALES_SCHEMA_VERSIONS))
        raise CollectiveDatabaseNotReady(
            f"Sales require database schema {expected}; current schema is {version}. "
            "Run the applicable database migration first."
        )


def quantity(value) -> Decimal:
    try:
        result = Decimal(str(value).strip())
        if (not result.is_finite() or result <= 0 or
                result > Decimal("999999999") or result.as_tuple().exponent < -3):
            raise ValueError
        return result
    except (InvalidOperation, ValueError, TypeError, AttributeError) as exc:
        raise ValueError("Quantity must be positive with no more than 3 decimal places.") from exc


def price_paisa(value, label="Amount") -> int:
    try:
        amount = Decimal(str(value).strip())
        if (not amount.is_finite() or amount < 0 or
                amount > Decimal("999999999999.99") or amount.as_tuple().exponent < -2):
            raise ValueError
        return to_paisa(amount)
    except (InvalidOperation, ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"{label} must be a non-negative PKR amount with up to 2 decimal places.") from exc


def sale_date(value) -> str:
    value = _text(value, "Actual sale date", True, 10)
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError
        return value
    except ValueError as exc:
        raise ValueError("Actual sale date must be a real date in YYYY-MM-DD format.") from exc


def tax_rate(value) -> Decimal:
    try:
        rate = Decimal(str(value).strip())
        if (not rate.is_finite() or rate < 0 or rate > 100 or
                rate.as_tuple().exponent < -2):
            raise ValueError
        return rate
    except (InvalidOperation, ValueError, TypeError, AttributeError) as exc:
        raise ValueError("Tax percentage must be between 0 and 100 with up to 2 decimal places.") from exc


def sale_products(conn: sqlite3.Connection) -> list[dict]:
    """Return in-stock sale products with the default selling price required by the UI."""
    snapshot = inventory_snapshot(conn)
    selling_prices = {
        row["id"]: int(row["default_selling_price_paisa"])
        for row in conn.execute(
            "SELECT id,default_selling_price_paisa FROM products WHERE is_active=1"
        ).fetchall()
    }
    result = []
    for row in snapshot["products"]:
        if not row["is_active"] or row["available_qty"] <= 0:
            continue
        if row["id"] not in selling_prices:
            raise CollectiveInventoryError(
                f"Default selling price is unavailable for product {row['sku']}. "
                "Refresh product records before creating an invoice."
            )
        result.append({
            **row,
            "available_qty": row["available_qty"],
            "default_selling_price_paisa": selling_prices[row["id"]],
        })
    return result


def sale_customers(conn: sqlite3.Connection):
    return conn.execute(
        """SELECT id,customer_name,shop_name,phone_number,address
           FROM customers WHERE is_active=1
           ORDER BY COALESCE(shop_name,customer_name) COLLATE NOCASE,customer_name COLLATE NOCASE"""
    ).fetchall()


def sale_distributors(conn: sqlite3.Connection):
    return conn.execute(
        """SELECT id,distributor_name,mobile_number,contact_person,address
           FROM distributors WHERE is_active=1
           ORDER BY distributor_name COLLATE NOCASE,id"""
    ).fetchall()


def models_for_sale(conn: sqlite3.Connection, product_id: str):
    return conn.execute(
        """SELECT m.id,m.make_name,m.model_name,m.model_year
           FROM product_compatibility pc JOIN motorcycle_models m ON m.id=pc.motorcycle_model_id
           WHERE pc.product_id=?
           ORDER BY COALESCE(m.make_name,'') COLLATE NOCASE,m.model_name COLLATE NOCASE,m.model_year""",
        (product_id,),
    ).fetchall()


def _checked_lines(lines) -> list[dict]:
    if not isinstance(lines, (tuple, list)) or not 1 <= len(lines) <= MAX_LINES:
        raise ValueError(f"Add 1 to {MAX_LINES} product lines to the invoice.")
    checked = []
    for index, line in enumerate(lines, 1):
        if not isinstance(line, dict):
            raise ValueError(f"Invalid product line #{index}.")
        product_id = _text(line.get("product_id"), "Product", True, 80)
        model_id = line.get("model_id") or None
        if model_id is not None:
            model_id = _text(model_id, "Motorcycle model", True, 80)
        qty = quantity(line.get("quantity"))
        original = price_paisa(line.get("unit_price"), "Original selling price")
        discounted_value = line.get("discounted_price", line.get("unit_price"))
        discounted = price_paisa(discounted_value, "Discounted Price")
        if discounted > original:
            raise ValueError(f"Discounted Price cannot exceed the original selling price on line #{index}.")
        gross = line_total_paisa(qty, original)
        net = line_total_paisa(qty, discounted)
        checked.append({
            "product_id": product_id,
            "model_id": model_id,
            "quantity": qty,
            "unit_price_paisa": original,
            "discounted_unit_price_paisa": discounted,
            "gross_paisa": gross,
            "discount_paisa": gross - net,
            "net_paisa": net,
        })
    return checked


def preview_collective_sale(lines, invoice_discount="0", tax_percentage="0") -> dict:
    checked = _checked_lines(lines)
    invoice_discount_paisa = price_paisa(invoice_discount, "Invoice discount")
    subtotal = sum(row["gross_paisa"] for row in checked)
    item_discount = sum(row["discount_paisa"] for row in checked)
    net_before_invoice_discount = subtotal - item_discount
    if invoice_discount_paisa > net_before_invoice_discount:
        raise ValueError("Invoice discount cannot exceed the net subtotal after product discounts.")
    taxable = net_before_invoice_discount - invoice_discount_paisa
    rate = tax_rate(tax_percentage)
    tax = calculate_tax_paisa(taxable, rate)
    return {
        "subtotal_paisa": subtotal,
        "item_discount_total_paisa": item_discount,
        "invoice_discount_total_paisa": invoice_discount_paisa,
        "taxable_amount_paisa": taxable,
        "tax_percentage": str(rate),
        "tax_amount_paisa": tax,
        "grand_total_paisa": taxable + tax,
        "lines": checked,
    }


def checkout_paid_paisa(total_paisa: int, status: str, amount="") -> int:
    """Resolve the payment on this invoice from its final discounted and taxed total."""
    if status == "Pending":
        return 0
    if status == "Paid in full":
        if total_paisa <= 0:
            raise ValueError("There is no payment due on a zero-total invoice. Choose Pending.")
        return total_paisa
    if status == "Partially paid":
        paid = price_paisa(amount, "Amount paid")
        if not 0 < paid < total_paisa:
            raise ValueError("A partial payment must be greater than zero and less than the invoice total.")
        return paid
    raise ValueError("Choose Pending, Paid in full, or Partially paid.")


def next_invoice_number(conn: sqlite3.Connection) -> str:
    seen = {row[0] for row in conn.execute("SELECT invoice_number FROM sales")}
    largest = 0
    for number in seen:
        if number.startswith("INV-") and number[4:].isdigit():
            largest = max(largest, int(number[4:]))
    while True:
        largest += 1
        candidate = f"INV-{largest:06d}"
        if candidate not in seen:
            return candidate


def _distributor_snapshot(conn: sqlite3.Connection, distributor_id: str) -> dict:
    ident = _text(distributor_id, "Distributor", True, 80)
    row = conn.execute(
        """SELECT id,distributor_name,mobile_number,contact_person,address,is_active
           FROM distributors WHERE id=?""", (ident,)
    ).fetchone()
    if row is None or row["is_active"] != 1:
        raise ValueError("Select an active distributor for the Sold By field.")
    name = _text(row["distributor_name"], "Distributor name", True, 180)
    mobile = _text(row["mobile_number"], "Distributor mobile number", True, 60)
    return {
        "id": ident,
        "name": name,
        "mobile": mobile,
        "contact_person": row["contact_person"] or "",
        "address": row["address"] or "",
    }


def post_collective_sale(
    conn: sqlite3.Connection,
    *,
    sale_type: str,
    actual_sale_date: str,
    lines: list[dict],
    distributor_id: str,
    customer_id: str | None = None,
    customer_name: str = "",
    customer_shop: str = "",
    customer_phone: str = "",
    customer_address: str = "",
    save_customer: bool = False,
    invoice_discount: str = "0",
    tax_percentage: str = "0",
    remarks: str = "",
    payment_status: str = "Pending",
    amount_paid: str = "",
    payment_date: str | None = None,
    payment_method: str = "CASH",
    other_method_name: str = "",
) -> dict:
    """Finalize an invoice, optionally posting its opening receipt in the same transaction."""
    _require_sales_schema(conn)
    if sale_type not in ("PRE_ORDER", "DISTRIBUTION_RUN"):
        raise ValueError("Choose Pre-Order or Distribution Run.")
    day = sale_date(actual_sale_date)
    checked = _checked_lines(lines)
    totals = preview_collective_sale(lines, invoice_discount, tax_percentage)
    paid = checkout_paid_paisa(totals["grand_total_paisa"], payment_status, amount_paid)
    receipt = None
    remarks = _text(remarks, "Remarks", size=1000)
    customer_name = _text(customer_name, "Customer name", size=180)
    customer_shop = _text(customer_shop, "Customer shop", size=180)
    customer_phone = _text(customer_phone, "Customer phone", size=60)
    customer_address = _text(customer_address, "Customer address", size=500)
    if not customer_name and not customer_shop:
        raise ValueError("Provide a customer name or shop/dealership name.")
    if customer_id and save_customer:
        raise ValueError("An existing customer is selected; uncheck Save this new customer.")
    if customer_id:
        customer_id = _text(customer_id, "Customer", True, 80)

    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    sale_id = str(uuid.uuid4())
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            # Refuse to sell against any stock/batch mismatch, not just the selected product.
            inventory_snapshot(conn)
            distributor = _distributor_snapshot(conn, distributor_id)

            if customer_id:
                customer = conn.execute(
                    "SELECT is_active FROM customers WHERE id=?", (customer_id,)
                ).fetchone()
                if customer is None or customer["is_active"] != 1:
                    raise ValueError("Selected customer is not active. Refresh the customer list.")
            elif save_customer:
                customer_id = str(uuid.uuid4())
                conn.execute(
                    """INSERT INTO customers
                       (id,customer_name,shop_name,phone_number,address,is_active,created_at,updated_at)
                       VALUES(?,?,?,?,?,1,?,?)""",
                    (customer_id, customer_name or customer_shop, customer_shop or None,
                     customer_phone or None, customer_address or None, now, now),
                )
                _emit(conn, "customers", customer_id, "INSERT",
                      dict(conn.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone()), now)

            invoice_number = next_invoice_number(conn)
            conn.execute(
                """INSERT INTO sales
                   (id,invoice_number,sale_type,actual_sale_date,entry_timestamp,customer_id,
                    customer_name_snapshot,customer_shop_snapshot,customer_phone_snapshot,
                    customer_address_snapshot,subtotal_paisa,item_discount_total_paisa,
                    invoice_discount_total_paisa,taxable_amount_paisa,tax_percentage,
                    tax_amount_paisa,grand_total_paisa,status,remarks,created_at,
                    distributor_id,distributor_name_snapshot,distributor_mobile_snapshot,
                    distributor_contact_person_snapshot,distributor_address_snapshot,
                    distributor_attribution_status)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'DRAFT',?,?,?,?,?,?,?,'ASSIGNED')""",
                (sale_id, invoice_number, sale_type, day, now, customer_id,
                 customer_name or None, customer_shop or None, customer_phone or None,
                 customer_address or None, totals["subtotal_paisa"],
                 totals["item_discount_total_paisa"], totals["invoice_discount_total_paisa"],
                 totals["taxable_amount_paisa"], totals["tax_percentage"],
                 totals["tax_amount_paisa"], totals["grand_total_paisa"], remarks or None, now,
                 distributor["id"], distributor["name"], distributor["mobile"],
                 distributor["contact_person"] or None, distributor["address"] or None),
            )

            item_rows = []
            for line in checked:
                product = conn.execute(
                    """SELECT id,sku,product_name,unit_name,is_active
                       FROM products WHERE id=?""", (line["product_id"],)
                ).fetchone()
                if product is None or product["is_active"] != 1:
                    raise ValueError("One product is inactive or missing. Refresh the product list.")
                model = None
                if line["model_id"]:
                    model = conn.execute(
                        """SELECT m.id,m.make_name,m.model_name,m.model_year
                           FROM motorcycle_models m JOIN product_compatibility pc
                             ON pc.motorcycle_model_id=m.id
                           WHERE m.id=? AND pc.product_id=?""",
                        (line["model_id"], line["product_id"]),
                    ).fetchone()
                    if model is None:
                        raise ValueError("Selected motorcycle is not compatible with the product.")

                # Recheck the balance and FIFO layers under the write lock.
                balance = conn.execute(
                    "SELECT available_qty FROM collective_inventory_balances WHERE product_id=?",
                    (line["product_id"],),
                ).fetchone()
                available = Decimal(str(balance["available_qty"])) if balance else Decimal("0")
                if available < line["quantity"]:
                    raise ValueError(
                        f"Insufficient stock for {product['sku']}: "
                        f"available {available}, requested {line['quantity']}."
                    )

                item_id = str(uuid.uuid4())
                conn.execute(
                    """INSERT INTO sale_items
                       (id,sale_id,product_id,motorcycle_model_id,product_name_snapshot,sku_snapshot,
                        snapshot_quality,motorcycle_make_snapshot,motorcycle_model_snapshot,
                        motorcycle_year_snapshot,quantity,unit_name_snapshot,
                        selling_price_per_unit_paisa,gross_amount_paisa,item_discount_amount_paisa,
                        line_net_before_invoice_discount_paisa,created_at)
                       VALUES(?,?,?,?,? ,?,'CAPTURED_AT_SALE',?,?,?,?,?,?,?,?,?,?)""",
                    (item_id, sale_id, line["product_id"], line["model_id"],
                     product["product_name"], product["sku"],
                     model["make_name"] if model else None,
                     model["model_name"] if model else None,
                     model["model_year"] if model else None,
                     format(line["quantity"], "f"), product["unit_name"],
                     line["unit_price_paisa"], line["gross_paisa"],
                     line["discount_paisa"], line["net_paisa"], now),
                )
                item_rows.append({
                    "id": item_id,
                    "product_id": line["product_id"],
                    "sku": product["sku"],
                    "product_name": product["product_name"],
                    "unit_name": product["unit_name"],
                    "quantity": line["quantity"],
                    "gross_paisa": line["gross_paisa"],
                    "item_discount_paisa": line["discount_paisa"],
                    "net_before_invoice_discount_paisa": line["net_paisa"],
                    "unit_price_paisa": line["unit_price_paisa"],
                    "model": dict(model) if model else None,
                })

            discount_allocations = dict(allocate_proportionally_paisa(
                totals["invoice_discount_total_paisa"],
                [(row["id"], row["net_before_invoice_discount_paisa"]) for row in item_rows],
            ))

            all_fifo = []
            for item in item_rows:
                item_discount = discount_allocations[item["id"]]
                net_revenue = item["net_before_invoice_discount_paisa"] - item_discount
                remaining = item["quantity"]
                cogs = 0
                fifo_rows = conn.execute(
                    """SELECT id,remaining_quantity,unit_cost_paisa,received_at
                       FROM collective_inventory_batches
                       WHERE product_id=? AND remaining_quantity>0
                       ORDER BY received_at,id""",
                    (item["product_id"],),
                ).fetchall()
                for batch in fifo_rows:
                    if remaining <= 0:
                        break
                    layer_qty = Decimal(str(batch["remaining_quantity"]))
                    take = min(layer_qty, remaining)
                    cost = line_total_paisa(take, int(batch["unit_cost_paisa"]))
                    consumption_id = str(uuid.uuid4())
                    conn.execute(
                        """INSERT INTO collective_fifo_consumptions
                           (id,sale_item_id,inventory_batch_id,quantity_consumed,
                            unit_cost_paisa,total_cost_paisa,legacy_sale_allocation_id,
                            legacy_fifo_consumption_id)
                           VALUES(?,?,?,?,?, ?,NULL,NULL)""",
                        (consumption_id, item["id"], batch["id"], format(take, "f"),
                         int(batch["unit_cost_paisa"]), cost),
                    )
                    cur = conn.execute(
                        """UPDATE collective_inventory_batches
                           SET remaining_quantity=remaining_quantity-?
                           WHERE id=? AND remaining_quantity>=?""",
                        (format(take, "f"), batch["id"], format(take, "f")),
                    )
                    if cur.rowcount != 1:
                        raise CollectiveInventoryError("A stock batch changed while the sale was being posted.")
                    cogs += cost
                    remaining -= take
                    all_fifo.append({
                        "id": consumption_id,
                        "sale_item_id": item["id"],
                        "inventory_batch_id": batch["id"],
                        "quantity_consumed": format(take, "f"),
                        "unit_cost_paisa": int(batch["unit_cost_paisa"]),
                        "total_cost_paisa": cost,
                    })
                if remaining != 0:
                    raise CollectiveInventoryError(
                        f"Available stock batches could not fulfill {item['sku']} quantity {item['quantity']}."
                    )

                cur = conn.execute(
                    """UPDATE collective_inventory_balances
                       SET available_qty=available_qty-?,updated_at=?
                       WHERE product_id=? AND available_qty>=?""",
                    (format(item["quantity"], "f"), now, item["product_id"], format(item["quantity"], "f")),
                )
                if cur.rowcount != 1:
                    raise CollectiveInventoryError("Available stock balance could not be decreased safely.")

                conn.execute(
                    """INSERT INTO collective_sale_item_financials
                       (sale_item_id,allocated_invoice_discount_paisa,net_sales_revenue_paisa,
                        fifo_cogs_paisa,legacy_allocation_count,created_at)
                       VALUES(?,?,?,?,0,?)""",
                    (item["id"], item_discount, net_revenue, cogs, now),
                )
                item["allocated_invoice_discount_paisa"] = item_discount
                item["net_sales_revenue_paisa"] = net_revenue
                item["fifo_cogs_paisa"] = cogs

            # Finalization triggers validate customer invoice totals, distributor snapshots,
            # line-level revenue, and complete collective FIFO consumption.
            conn.execute("UPDATE sales SET status='FINALIZED' WHERE id=?", (sale_id,))
            conn.execute(
                """INSERT INTO collective_invoice_balances
                   (sale_id,net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa,
                    legacy_balance_row_count,updated_at)
                   VALUES(?,?,0,?,1,?)""",
                (sale_id, totals["grand_total_paisa"], totals["grand_total_paisa"], now),
            )

            # Verify every affected product balance still equals its remaining FIFO layers.
            for product_id in {row["product_id"] for row in checked}:
                balance = Decimal(str(conn.execute(
                    "SELECT available_qty FROM collective_inventory_balances WHERE product_id=?",
                    (product_id,),
                ).fetchone()[0]))
                layers = sum((Decimal(str(r[0])) for r in conn.execute(
                    "SELECT remaining_quantity FROM collective_inventory_batches WHERE product_id=?",
                    (product_id,),
                )), Decimal("0"))
                if balance != layers:
                    raise CollectiveInventoryError(
                        f"Post-sale stock reconciliation failed for product {product_id}: "
                        f"balance {balance}, stock batch quantities {layers}."
                    )

            sale_payload = dict(conn.execute("SELECT * FROM sales WHERE id=?", (sale_id,)).fetchone())
            payload = {
                "sale": sale_payload,
                "items": [
                    {**item,
                     "quantity": format(item["quantity"], "f"),
                     "fifo_consumptions": [r for r in all_fifo if r["sale_item_id"] == item["id"]]}
                    for item in item_rows
                ],
                "invoice_balance": {
                    "net_receivable_paisa": totals["grand_total_paisa"],
                    "amount_paid_paisa": 0,
                    "outstanding_amount_paisa": totals["grand_total_paisa"],
                },
            }
            _emit(conn, "sales", sale_id, "INSERT", payload, now)
            conn.execute(
                """INSERT INTO activity_logs
                   (id,event_type,transaction_type,transaction_id,event_timestamp,details)
                   VALUES(?,?,?,?,?,?)""",
                (str(uuid.uuid4()), "SALE_FINALIZED", "SALES", sale_id, now,
                 f"Invoice {invoice_number} finalized; Sold By {distributor['name']}"),
            )
            if paid:
                # The receipt service already owns allocation validation, balance
                # triggers and audit events. Let the sale own the commit.
                from .collective_payments import post_payment

                receipt = post_payment(
                    conn, customer_key=f"S:{customer_id}" if customer_id else f"Q:{sale_id}",
                    payment_date=day if payment_date is None else payment_date,
                    amount=from_paisa(paid), payment_method=payment_method,
                    other_method_name=other_method_name,
                    invoice_allocations=[{"sale_id": sale_id, "amount": from_paisa(paid)}],
                    remarks="Received when finalizing the invoice", _within_sale=True,
                )
    except sqlite3.IntegrityError as exc:
        raise ValueError(f"Invoice could not be finalized: {exc}") from exc

    return {
        "sale_id": sale_id,
        "invoice_number": invoice_number,
        "distributor_name": distributor["name"],
        "distributor_mobile": distributor["mobile"],
        "line_count": len(item_rows),
        **{key: totals[key] for key in (
            "subtotal_paisa", "item_discount_total_paisa", "invoice_discount_total_paisa",
            "taxable_amount_paisa", "tax_percentage", "tax_amount_paisa", "grand_total_paisa",
        )},
        "total_fifo_cogs_paisa": sum(row["fifo_cogs_paisa"] for row in item_rows),
        "paid_paisa": paid,
        "outstanding_paisa": totals["grand_total_paisa"] - paid,
        "payment_id": receipt["payment_id"] if receipt else None,
    }


def invoice_list(conn: sqlite3.Connection, limit: int = 200):
    _require_sales_schema(conn)
    return conn.execute(
        """SELECT s.id,s.invoice_number,s.actual_sale_date,s.sale_type,
                  COALESCE(s.customer_shop_snapshot,s.customer_name_snapshot,'') AS customer,
                  COALESCE(s.distributor_name_snapshot,'Legacy / Unassigned') AS distributor,
                  s.grand_total_paisa,s.status,
                  s.distributor_id,s.distributor_attribution_status,
                  COALESCE(b.amount_paid_paisa,0) AS paid_paisa,
                  COALESCE(b.outstanding_amount_paisa,0) AS outstanding_paisa
           FROM sales s LEFT JOIN collective_invoice_balances b ON b.sale_id=s.id
           WHERE s.status IN ('FINALIZED','CANCELLED')
           ORDER BY s.entry_timestamp DESC,s.invoice_number DESC LIMIT ?""",
        (max(1, min(int(limit), 1000)),),
    ).fetchall()


def invoice_quantities(conn: sqlite3.Connection, sale_ids) -> dict:
    ids = list(sale_ids)
    result = {}
    for start in range(0, len(ids), 300):
        chunk = ids[start:start + 300]
        if not chunk:
            continue
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT sale_id,quantity FROM sale_items WHERE sale_id IN ({marks})", chunk
        ):
            count, qty = result.get(row["sale_id"], (0, Decimal("0")))
            result[row["sale_id"]] = (count + 1, qty + Decimal(str(row["quantity"])))
    return result


def invoice_detail(conn: sqlite3.Connection, sale_id: str) -> dict:
    _require_sales_schema(conn)
    sale = conn.execute(
        "SELECT * FROM sales WHERE id=? AND status IN ('FINALIZED','CANCELLED')", (sale_id,)
    ).fetchone()
    if sale is None:
        raise ValueError("Invoice not found or not finalized.")
    items = conn.execute(
        "SELECT * FROM sale_items WHERE sale_id=? ORDER BY rowid", (sale_id,)
    ).fetchall()
    balance = conn.execute(
        """SELECT net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa
           FROM collective_invoice_balances WHERE sale_id=?""", (sale_id,)
    ).fetchone()
    if balance is None:
        raise CollectiveInventoryError("Invoice balance is missing. Do not print this invoice until reconciled.")
    company = get_business_profile(conn)
    return {
        "sale": dict(sale),
        "items": [dict(row) for row in items],
        "paid_paisa": int(balance["amount_paid_paisa"]),
        "outstanding_paisa": int(balance["outstanding_amount_paisa"]),
        "company": {**company, "business_name": business_name(company)},
    }


def invoice_detail_summary(conn: sqlite3.Connection, sale_id: str) -> dict:
    detail = invoice_detail(conn, sale_id)
    sale = detail["sale"]
    lines = conn.execute(
        """SELECT si.id,si.product_name_snapshot,si.sku_snapshot,si.quantity,
                  si.unit_name_snapshot,si.line_net_before_invoice_discount_paisa,
                  f.allocated_invoice_discount_paisa,f.net_sales_revenue_paisa,f.fifo_cogs_paisa
           FROM sale_items si JOIN collective_sale_item_financials f ON f.sale_item_id=si.id
           WHERE si.sale_id=? ORDER BY si.rowid""", (sale_id,)
    ).fetchall()
    detail["financial_items"] = [dict(row) for row in lines]
    detail["total_fifo_cogs_paisa"] = sum(int(row["fifo_cogs_paisa"]) for row in lines)
    detail["total_gross_profit_paisa"] = int(sale["taxable_amount_paisa"]) - detail["total_fifo_cogs_paisa"]
    return detail
