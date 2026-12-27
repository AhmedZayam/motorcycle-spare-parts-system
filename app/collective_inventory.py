"""Collective Edition inventory services for schema versions 201-204.

These services operate exclusively on the collective_* operational tables.
They never read or write investor ownership tables. The legacy v1.1 tables
remain preserved as read-only migration provenance.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sqlite3
import uuid

from scripts.money import line_total_paisa, weighted_unit_cost_paisa
from .store import _price, _text, stamp

from .runtime_paths import active_collective_database_path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_COLLECTIVE_DB = active_collective_database_path()
COLLECTIVE_SCHEMA_VERSION = 201
SUPPORTED_COLLECTIVE_SCHEMA_VERSIONS = {201, 202, 203, 204}

REQUIRED_TABLES = {
    "products", "suppliers", "purchase_entries", "collective_purchase_lines",
    "collective_inventory_batches", "collective_inventory_balances",
    "collective_stock_adjustments", "collective_stock_adjustment_batch_consumptions",
    "collective_sync_outbox", "collective_sync_state", "distributors",
}


class CollectiveDatabaseNotReady(RuntimeError):
    """The supplied database is not a validated Collective Edition candidate."""


class CollectiveInventoryError(RuntimeError):
    """A stock/batch inconsistency must be resolved before posting or valuation."""


def connect_collective(path: str | Path | None = None) -> sqlite3.Connection:
    """Open an existing supported Collective candidate. Never creates or migrates a database."""
    db = Path(path) if path is not None else DEFAULT_COLLECTIVE_DB
    if not db.is_file():
        raise CollectiveDatabaseNotReady(f"Business database not found: {db}")
    conn = None
    try:
        conn = sqlite3.connect(db.resolve().as_uri() + "?mode=rw", uri=True, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in SUPPORTED_COLLECTIVE_SCHEMA_VERSIONS:
            expected = ", ".join(str(v) for v in sorted(SUPPORTED_COLLECTIVE_SCHEMA_VERSIONS))
            raise CollectiveDatabaseNotReady(
                f"Wrong database version {version}; supported versions are {expected}."
            )
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        missing = sorted(REQUIRED_TABLES - tables)
        if missing:
            raise CollectiveDatabaseNotReady(
                "Business database is missing required tables: " + ", ".join(missing)
            )
        if version >= 203:
            financial_required = {
                "collective_customer_payments",
                "collective_payment_invoice_allocations",
            }
            financial_missing = sorted(financial_required - tables)
            if financial_missing:
                raise CollectiveDatabaseNotReady(
                    "Business database is missing customer payment tables: "
                    + ", ".join(financial_missing)
                )
        if version >= 204:
            returns_required = {
                "collective_sales_return_lines",
                "collective_credit_note_lines",
            }
            returns_missing = sorted(returns_required - tables)
            if returns_missing:
                raise CollectiveDatabaseNotReady(
                    "Schema-204 database is missing returns and credit note tables: "
                    + ", ".join(returns_missing)
                )
            required_triggers = {
                "trg_collective_sales_return_line_guard",
                "trg_collective_sales_return_condition_guard",
                "trg_collective_return_batch_guard",
                "trg_collective_credit_note_line_guard",
            }
            trigger_names = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )}
            missing_triggers = sorted(required_triggers - trigger_names)
            if missing_triggers:
                raise CollectiveDatabaseNotReady(
                    "Schema-204 database is missing integrity guards: "
                    + ", ".join(missing_triggers)
                )
        return conn
    except Exception:
        if conn is not None:
            conn.close()
        raise


def _quantity(value) -> Decimal:
    try:
        result = Decimal(str(value).strip())
        if (not result.is_finite() or result <= 0 or
                result > Decimal("999999999") or result.as_tuple().exponent < -3):
            raise ValueError
        return result
    except (ValueError, InvalidOperation, TypeError, AttributeError) as exc:
        raise ValueError("Quantity must be positive with no more than 3 decimal places.") from exc


def _date(value) -> str:
    value = _text(value, "Factory invoice date", True, 10)
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError
        return value
    except ValueError as exc:
        raise ValueError("Factory invoice date must be a real date in YYYY-MM-DD format.") from exc


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _emit(conn: sqlite3.Connection, entity_type: str, entity_id: str,
          operation: str, payload: dict, now: str) -> None:
    event_id = str(uuid.uuid4())
    conn.execute(
        """INSERT INTO collective_sync_outbox
           (id,idempotency_key,protocol_version,entity_type,entity_id,operation,
            payload_json,created_at,sync_status,retry_count)
           VALUES(?,?,2,?,?,?,?,?,'PENDING',0)""",
        (event_id, event_id, entity_type, entity_id, operation,
         json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str), now),
    )


def active_products(conn: sqlite3.Connection):
    return conn.execute(
        """SELECT id,sku,product_name,unit_name,minimum_stock_qty
           FROM products WHERE is_active=1 ORDER BY sku COLLATE NOCASE,id"""
    ).fetchall()


def list_suppliers(conn: sqlite3.Connection, *, only_active: bool = True):
    where = "WHERE is_active=1" if only_active else ""
    return conn.execute(
        f"""SELECT id,supplier_name,phone,is_active FROM suppliers {where}
            ORDER BY supplier_name COLLATE NOCASE,id"""
    ).fetchall()


def add_supplier(conn: sqlite3.Connection, *, name: str, phone: str = "") -> str:
    name = _text(name, "Factory/supplier name", True, 180)
    phone = _text(phone, "Supplier phone", size=60)
    ident, now = str(uuid.uuid4()), _stamp()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """INSERT INTO suppliers
               (id,supplier_name,phone,is_primary,is_active,created_at,updated_at)
               VALUES(?,?,?,0,1,?,?)""",
            (ident, name, phone, now, now),
        )
        _emit(conn, "suppliers", ident, "INSERT",
              dict(conn.execute("SELECT * FROM suppliers WHERE id=?", (ident,)).fetchone()), now)
    return ident


def list_distributors(conn: sqlite3.Connection, *, only_active: bool = True, query: str = ""):
    term = f"%{(query or '').strip()}%"
    active_clause = "AND is_active=1" if only_active else ""
    return conn.execute(
        f"""SELECT id,distributor_name,mobile_number,contact_person,address,is_active,
                   registration_date,notes,created_at,updated_at
            FROM distributors
            WHERE (distributor_name LIKE ? OR mobile_number LIKE ?
                   OR COALESCE(contact_person,'') LIKE ?)
              {active_clause}
            ORDER BY is_active DESC,distributor_name COLLATE NOCASE,id""",
        (term, term, term),
    ).fetchall()


def save_distributor(conn: sqlite3.Connection, *, name: str, mobile: str,
                     contact_person: str = "", address: str = "", notes: str = "",
                     active: bool = True, distributor_id: str | None = None) -> str:
    name = _text(name, "Distributor name", True, 180)
    mobile = _text(mobile, "Distributor mobile number", True, 60)
    contact_person = _text(contact_person, "Contact person", size=180)
    address = _text(address, "Address", size=500)
    notes = _text(notes, "Notes", size=1000)
    now = _stamp()
    if distributor_id is None:
        ident = str(uuid.uuid4())
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """INSERT INTO distributors
                   (id,distributor_name,mobile_number,contact_person,address,is_active,
                    registration_date,notes,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?, ?,?,?)""",
                (ident, name, mobile, contact_person or None, address or None,
                 1 if active else 0, date.today().isoformat(), notes or None, now, now),
            )
            payload = dict(conn.execute(
                "SELECT * FROM distributors WHERE id=?", (ident,)
            ).fetchone())
            _emit(conn, "distributors", ident, "INSERT", payload, now)
        return ident

    ident = _text(distributor_id, "Distributor ID", True, 80)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        exists = conn.execute("SELECT id FROM distributors WHERE id=?", (ident,)).fetchone()
        if exists is None:
            raise ValueError("Selected distributor no longer exists. Refresh and try again.")
        conn.execute(
            """UPDATE distributors SET distributor_name=?,mobile_number=?,contact_person=?,
               address=?,is_active=?,notes=?,updated_at=? WHERE id=?""",
            (name, mobile, contact_person or None, address or None,
             1 if active else 0, notes or None, now, ident),
        )
        payload = dict(conn.execute(
            "SELECT * FROM distributors WHERE id=?", (ident,)
        ).fetchone())
        _emit(conn, "distributors", ident, "UPDATE", payload, now)
    return ident


def receive_stock(conn: sqlite3.Connection, *, invoice_number: str, invoice_date: str,
                  supplier_id: str | None, lines: list[dict], remarks: str = "") -> dict:
    """Post an incoming factory invoice into one collective inventory/FIFO ledger."""
    invoice_number = _text(invoice_number, "Factory invoice number", True, 120)
    invoice_date = _date(invoice_date)
    remarks = _text(remarks, "Remarks", size=1000)
    supplier_id = supplier_id or None
    if not lines:
        raise ValueError("Add at least one stock line before saving the invoice.")
    if len(lines) > 300:
        raise ValueError("Too many stock lines for one incoming invoice.")

    checked = []
    for line in lines:
        product_id = _text(line.get("product_id"), "Product", True, 80)
        qty = _quantity(line.get("quantity"))
        cost = _price(line.get("unit_cost"))
        checked.append({
            "product_id": product_id, "quantity": qty,
            "unit_cost_paisa": cost, "line_total_paisa": line_total_paisa(qty, cost),
        })

    now = _stamp()
    header_id = str(uuid.uuid4())
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if supplier_id is not None:
                supplier = conn.execute(
                    "SELECT is_active FROM suppliers WHERE id=?", (supplier_id,)
                ).fetchone()
                if supplier is None or supplier["is_active"] != 1:
                    raise ValueError("The selected factory/supplier is no longer active.")
            duplicate = conn.execute(
                """SELECT 1 FROM purchase_entries
                   WHERE supplier_id IS ? AND supplier_invoice_number=? AND supplier_invoice_date=?""",
                (supplier_id, invoice_number, invoice_date),
            ).fetchone()
            if duplicate:
                raise ValueError("This factory invoice number and date are already recorded for this supplier.")
            for line in checked:
                product = conn.execute(
                    "SELECT is_active FROM products WHERE id=?", (line["product_id"],)
                ).fetchone()
                if product is None or product["is_active"] != 1:
                    raise ValueError("An incoming stock line uses an unknown or inactive product.")

            conn.execute(
                """INSERT INTO purchase_entries
                   (id,supplier_id,supplier_invoice_number,supplier_invoice_date,
                    entry_timestamp,remarks,created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (header_id, supplier_id, invoice_number, invoice_date, now, remarks or None, now),
            )
            _emit(conn, "purchase_entries", header_id, "INSERT",
                  dict(conn.execute("SELECT * FROM purchase_entries WHERE id=?", (header_id,)).fetchone()), now)

            base = datetime.fromisoformat(now)
            total_paisa = 0
            line_ids = []
            for index, line in enumerate(checked):
                line_id, batch_id = str(uuid.uuid4()), str(uuid.uuid4())
                qty_text = format(line["quantity"], "f")
                received_at = (base + timedelta(microseconds=index)).isoformat(timespec="microseconds")
                conn.execute(
                    """INSERT INTO collective_purchase_lines
                       (id,purchase_entry_id,product_id,quantity_received,
                        purchase_price_per_unit_paisa,line_total_paisa,created_at,legacy_purchase_line_id)
                       VALUES(?,?,?,?,?,?,?,NULL)""",
                    (line_id, header_id, line["product_id"], qty_text,
                     line["unit_cost_paisa"], line["line_total_paisa"], now),
                )
                conn.execute(
                    """INSERT INTO collective_inventory_batches
                       (id,purchase_line_id,stock_adjustment_id,sales_return_line_id,product_id,
                        batch_type,original_quantity,remaining_quantity,unit_cost_paisa,
                        received_at,source_reference,legacy_inventory_batch_id)
                       VALUES(?,?,NULL,NULL,?,'PURCHASE',?,?,?,?,?,NULL)""",
                    (batch_id, line_id, line["product_id"], qty_text, qty_text,
                     line["unit_cost_paisa"], received_at, invoice_number),
                )
                conn.execute(
                    """INSERT INTO collective_inventory_balances
                       (product_id,available_qty,defective_qty,updated_at)
                       VALUES(?,?,0,?)
                       ON CONFLICT(product_id) DO UPDATE SET
                         available_qty=collective_inventory_balances.available_qty+excluded.available_qty,
                         updated_at=excluded.updated_at""",
                    (line["product_id"], qty_text, now),
                )
                line_payload = dict(conn.execute(
                    "SELECT * FROM collective_purchase_lines WHERE id=?", (line_id,)
                ).fetchone())
                batch_payload = dict(conn.execute(
                    "SELECT * FROM collective_inventory_batches WHERE id=?", (batch_id,)
                ).fetchone())
                balance_payload = dict(conn.execute(
                    "SELECT * FROM collective_inventory_balances WHERE product_id=?",
                    (line["product_id"],),
                ).fetchone())
                _emit(conn, "collective_purchase_lines", line_id, "INSERT", line_payload, now)
                _emit(conn, "collective_inventory_batches", batch_id, "INSERT", batch_payload, now)
                _emit(conn, "collective_inventory_balances", line["product_id"], "UPDATE", balance_payload, now)
                line_ids.append(line_id)
                total_paisa += line["line_total_paisa"]

            return {
                "id": header_id, "invoice_number": invoice_number,
                "line_count": len(checked), "line_ids": line_ids,
                "total_paisa": total_paisa,
            }
    except sqlite3.IntegrityError as exc:
        message = str(exc)
        if "UNIQUE constraint failed: purchase_entries.supplier_id" in message:
            raise ValueError(
                "This factory invoice number and date are already recorded for this supplier."
            ) from exc
        raise ValueError("Incoming stock was not saved: " + message) from exc


def recent_receipts(conn: sqlite3.Connection, limit: int = 50):
    limit = max(1, min(int(limit), 500))
    return conn.execute(
        """SELECT pe.id,pe.supplier_invoice_number,pe.supplier_invoice_date,
                  COALESCE(s.supplier_name,'Unspecified supplier') AS supplier_name,
                  COUNT(pl.id) AS line_count,COALESCE(SUM(pl.line_total_paisa),0) AS total_paisa
           FROM purchase_entries pe
           LEFT JOIN suppliers s ON s.id=pe.supplier_id
           LEFT JOIN collective_purchase_lines pl ON pl.purchase_entry_id=pe.id
           GROUP BY pe.id ORDER BY pe.entry_timestamp DESC,pe.id DESC LIMIT ?""",
        (limit,),
    ).fetchall()


def receipt_lines(conn: sqlite3.Connection, receipt_id: str):
    return conn.execute(
        """SELECT pl.id,p.sku,p.product_name,pl.quantity_received,
                  pl.purchase_price_per_unit_paisa,pl.line_total_paisa
           FROM collective_purchase_lines pl
           JOIN products p ON p.id=pl.product_id
           WHERE pl.purchase_entry_id=? ORDER BY pl.rowid""",
        (receipt_id,),
    ).fetchall()


def inventory_snapshot(conn: sqlite3.Connection, *, include_details: bool = True) -> dict:
    """Return exact stock totals, with product rows and FIFO layers when requested."""
    connection_products = conn.execute(
        """SELECT id,sku,product_name,unit_name,minimum_stock_qty,is_active
           FROM products ORDER BY sku COLLATE NOCASE,id"""
    )
    products = {r["id"]: dict(r) for r in connection_products}
    balances = {
        r["product_id"]: (Decimal(str(r["available_qty"])), Decimal(str(r["defective_qty"])))
        for r in conn.execute(
            "SELECT product_id,available_qty,defective_qty FROM collective_inventory_balances"
        )
    }
    zero = Decimal("0")
    batch_qty: dict[str, Decimal] = {}
    batch_value: dict[str, int] = {}
    layers: dict[str, list[dict]] = {}
    fields = "id,received_at,batch_type,source_reference," if include_details else ""
    ordering = "ORDER BY product_id,received_at,id" if include_details else ""
    for row in conn.execute(
        f"""SELECT {fields} product_id,remaining_quantity,unit_cost_paisa
            FROM collective_inventory_batches WHERE remaining_quantity>0 {ordering}"""
    ):
        product_id = row["product_id"]
        qty = Decimal(str(row["remaining_quantity"]))
        cost = row["unit_cost_paisa"]
        if not qty.is_finite() or qty <= 0:
            raise CollectiveInventoryError("A remaining inventory batch has an invalid quantity.")
        if isinstance(cost, bool) or not isinstance(cost, int) or cost < 0:
            raise CollectiveInventoryError("A remaining inventory batch has an invalid Actual Purchase Cost.")
        amount = line_total_paisa(qty, cost)
        batch_qty[product_id] = batch_qty.get(product_id, zero) + qty
        batch_value[product_id] = batch_value.get(product_id, 0) + amount
        if include_details:
            layers.setdefault(product_id, []).append({
                "id": row["id"], "quantity": qty, "unit_cost_paisa": cost, "value_paisa": amount,
                "received_at": row["received_at"], "batch_type": row["batch_type"],
                "source_reference": row["source_reference"] or "—",
            })

    for product_id in balances.keys() | batch_qty.keys():
        expected = balances.get(product_id, (zero, zero))[0]
        actual = batch_qty.get(product_id, zero)
        if expected != actual:
            label = products[product_id]["sku"] if product_id in products else product_id
            raise CollectiveInventoryError(
                f"Stock mismatch for {label}: balance {expected}, stock batches {actual}. "
                "Do not post stock transactions until reconciled."
            )

    rows = []
    total_value = 0
    total_available = total_defective = zero
    active_stock_count = low_stock_count = 0
    for ident, product in products.items():
        available, defective = balances.get(ident, (zero, zero))
        value = batch_value.get(ident, 0)
        minimum = Decimal(str(product["minimum_stock_qty"]))
        low_stock = bool(product["is_active"] and minimum > 0 and minimum > available)
        if product["is_active"] and available > 0:
            active_stock_count += 1
        low_stock_count += int(low_stock)
        total_value += value
        total_available += available
        total_defective += defective
        if include_details:
            rows.append({
                **product, "available_qty": available, "defective_qty": defective,
                "actual_purchase_cost_paisa": value, "layers": layers.get(ident, []),
                "low_stock": low_stock,
            })
    return {
        "products": rows, "collective_value_paisa": total_value,
        "total_available_qty": total_available, "total_defective_qty": total_defective,
        "active_stock_product_count": active_stock_count, "low_stock_count": low_stock_count,
        "defective_excluded_from_valuation": True,
    }


def stock_position(conn: sqlite3.Connection, product_id: str) -> dict:
    snapshot = inventory_snapshot(conn)
    row = next((r for r in snapshot["products"] if r["id"] == product_id), None)
    if row is None:
        raise ValueError("Selected product does not exist.")
    return row


def post_stock_adjustment(conn: sqlite3.Connection, *, product_id: str,
                          adjustment_type: str, quantity, reason: str,
                          unit_cost=None, adjustment_id: str | None = None) -> dict:
    product_id = _text(product_id, "Product", True, 80)
    movement = _text(adjustment_type, "Adjustment type", True, 12).upper()
    if movement not in ("INCREASE", "DECREASE"):
        raise ValueError("Select a stock increase or decrease.")
    qty = _quantity(quantity)
    reason = _text(reason, "Adjustment reason", True, 400)
    if movement == "INCREASE":
        if unit_cost is None or not str(unit_cost).strip():
            raise ValueError("A manual unit purchase cost is required for stock increases.")
        manual_cost_paisa = _price(unit_cost)
    else:
        if unit_cost is not None and str(unit_cost).strip():
            raise ValueError(
                "Stock decreases use the recorded costs of the oldest available stock. Leave the manual cost blank."
            )
        manual_cost_paisa = None

    ident = adjustment_id or str(uuid.uuid4())
    now = _stamp()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            product = conn.execute(
                "SELECT is_active FROM products WHERE id=?", (product_id,)
            ).fetchone()
            if product is None or product["is_active"] != 1:
                raise ValueError("The selected product is missing or inactive.")
            before = stock_position(conn, product_id)
            if movement == "DECREASE" and qty > before["available_qty"]:
                raise ValueError("Stock decrease exceeds available stock.")

            fifo_plan = []
            total_cost = 0
            if movement == "DECREASE":
                remaining = qty
                batches = conn.execute(
                    """SELECT id,remaining_quantity,unit_cost_paisa
                       FROM collective_inventory_batches
                       WHERE product_id=? AND remaining_quantity>0
                       ORDER BY received_at,id""",
                    (product_id,),
                ).fetchall()
                for batch in batches:
                    if remaining <= 0:
                        break
                    layer_qty = Decimal(str(batch["remaining_quantity"]))
                    used = min(layer_qty, remaining)
                    layer_cost = line_total_paisa(used, int(batch["unit_cost_paisa"]))
                    fifo_plan.append((batch["id"], layer_qty, used,
                                      int(batch["unit_cost_paisa"]), layer_cost))
                    total_cost += layer_cost
                    remaining -= used
                if remaining != 0:
                    raise CollectiveInventoryError(
                        "Available stock batches could not fulfill the requested decrease."
                    )
                effective_cost_paisa = weighted_unit_cost_paisa(total_cost, qty)
                trace_status = "COMPLETE"
            else:
                effective_cost_paisa = manual_cost_paisa
                trace_status = "NOT_REQUIRED"

            # Create the adjustment header before child FIFO-consumption rows
            # because the candidate schema enforces their foreign key.
            conn.execute(
                """INSERT INTO collective_stock_adjustments
                   (id,product_id,adjustment_type,quantity,unit_cost_paisa,reason,
                    adjustment_timestamp,created_at,cost_trace_status,legacy_stock_adjustment_id)
                   VALUES(?,?,?,?,?,?,?,?,?,NULL)""",
                (ident, product_id, movement, format(qty, "f"), effective_cost_paisa,
                 reason, now, now, trace_status),
            )

            if movement == "INCREASE":
                batch_id = str(uuid.uuid4())
                conn.execute(
                    """INSERT INTO collective_inventory_batches
                       (id,purchase_line_id,stock_adjustment_id,sales_return_line_id,product_id,
                        batch_type,original_quantity,remaining_quantity,unit_cost_paisa,
                        received_at,source_reference,legacy_inventory_batch_id)
                       VALUES(?,NULL,?,NULL,?,'ADJUSTMENT',?,?,?,?,?,NULL)""",
                    (batch_id, ident, product_id, format(qty, "f"), format(qty, "f"),
                     effective_cost_paisa, now, ident),
                )
                batch = dict(conn.execute(
                    "SELECT * FROM collective_inventory_batches WHERE id=?", (batch_id,)
                ).fetchone())
                _emit(conn, "collective_inventory_batches", batch_id, "INSERT", batch, now)
                total_cost = line_total_paisa(qty, effective_cost_paisa)
                conn.execute(
                    """INSERT INTO collective_inventory_balances
                       (product_id,available_qty,defective_qty,updated_at)
                       VALUES(?,?,0,?)
                       ON CONFLICT(product_id) DO UPDATE SET
                         available_qty=collective_inventory_balances.available_qty+excluded.available_qty,
                         updated_at=excluded.updated_at""",
                    (product_id, format(qty, "f"), now),
                )
            else:
                for batch_id, layer_qty, used, unit_cost_paisa, layer_cost in fifo_plan:
                    conn.execute(
                        """UPDATE collective_inventory_batches
                           SET remaining_quantity=? WHERE id=?""",
                        (format(layer_qty - used, "f"), batch_id),
                    )
                    consumption_id = str(uuid.uuid4())
                    conn.execute(
                        """INSERT INTO collective_stock_adjustment_batch_consumptions
                           (id,stock_adjustment_id,inventory_batch_id,quantity_consumed,
                            unit_cost_paisa,total_cost_paisa,created_at,legacy_consumption_id)
                           VALUES(?,?,?,?,?,?,?,NULL)""",
                        (consumption_id, ident, batch_id, format(used, "f"),
                         unit_cost_paisa, layer_cost, now),
                    )
                    batch = dict(conn.execute(
                        "SELECT * FROM collective_inventory_batches WHERE id=?", (batch_id,)
                    ).fetchone())
                    _emit(conn, "collective_inventory_batches", batch_id, "UPDATE", batch, now)
                    consumption = dict(conn.execute(
                        "SELECT * FROM collective_stock_adjustment_batch_consumptions WHERE id=?",
                        (consumption_id,),
                    ).fetchone())
                    _emit(conn, "collective_stock_adjustment_batch_consumptions",
                          consumption_id, "INSERT", consumption, now)
                conn.execute(
                    """UPDATE collective_inventory_balances
                       SET available_qty=available_qty-?,updated_at=? WHERE product_id=?""",
                    (format(qty, "f"), now, product_id),
                )

            adjustment = dict(conn.execute(
                "SELECT * FROM collective_stock_adjustments WHERE id=?", (ident,)
            ).fetchone())
            balance = dict(conn.execute(
                "SELECT * FROM collective_inventory_balances WHERE product_id=?", (product_id,)
            ).fetchone())
            _emit(conn, "collective_stock_adjustments", ident, "INSERT", adjustment, now)
            _emit(conn, "collective_inventory_balances", product_id, "UPDATE", balance, now)
            after = stock_position(conn, product_id)
            return {
                "id": ident, "adjustment_type": movement, "quantity": format(qty, "f"),
                "before_qty": str(before["available_qty"]), "after_qty": str(after["available_qty"]),
                "signed_stock_value_paisa": total_cost if movement == "INCREASE" else -total_cost,
            }
    except sqlite3.IntegrityError as exc:
        raise ValueError("Stock correction rejected; no inventory was changed: " + str(exc)) from exc


def adjustment_history(conn: sqlite3.Connection, *, search: str = "", limit: int = 200):
    term = f"%{(search or '').strip()}%"
    limit = max(1, min(int(limit), 1000))
    return conn.execute(
        """SELECT a.id,a.adjustment_timestamp,a.adjustment_type,a.quantity,a.unit_cost_paisa,
                  a.reason,a.cost_trace_status,p.sku,p.product_name,p.unit_name,
                  COALESCE(SUM(c.total_cost_paisa),0) AS consumed_cost_paisa
           FROM collective_stock_adjustments a
           JOIN products p ON p.id=a.product_id
           LEFT JOIN collective_stock_adjustment_batch_consumptions c ON c.stock_adjustment_id=a.id
           WHERE p.sku LIKE ? OR p.product_name LIKE ? OR a.reason LIKE ? OR a.id LIKE ?
           GROUP BY a.id
           ORDER BY a.adjustment_timestamp DESC,a.id DESC LIMIT ?""",
        (term, term, term, term, limit),
    ).fetchall()


def adjustment_totals(conn: sqlite3.Connection) -> dict:
    row = conn.execute(
        """SELECT COUNT(*) AS adjustment_count,
                  COALESCE(SUM(CASE WHEN adjustment_type='INCREASE' THEN quantity ELSE 0 END),0) AS increased_qty,
                  COALESCE(SUM(CASE WHEN adjustment_type='DECREASE' THEN quantity ELSE 0 END),0) AS decreased_qty
           FROM collective_stock_adjustments"""
    ).fetchone()
    return dict(row)
