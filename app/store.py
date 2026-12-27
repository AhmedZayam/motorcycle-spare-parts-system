"""Shop master-data operations. All modifications create outbox events atomically.

No direct inventory, sales or payment writes are exposed in this module.
"""
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
import json
import sqlite3
import uuid
from scripts.money import to_paisa, format_pkr


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text(v, label, required=False, size=180):
    v = (v or "").strip()
    if required and not v:
        raise ValueError(f"{label} is required.")
    if len(v) > size:
        raise ValueError(f"{label} must be {size} characters or fewer.")
    return v


def _price(value):
    try:
        d = Decimal(str(value).strip())
        if not d.is_finite() or d < 0 or d.as_tuple().exponent < -2:
            raise ValueError("Price must be nonnegative with at most 2 decimal places.")
        if d > Decimal("999999999999.99"):
            raise ValueError("Price is too large.")
        return to_paisa(d)
    except (InvalidOperation, ValueError, TypeError) as e:
        raise ValueError("Enter a valid nonnegative price in PKR (up to 2 decimal places).") from e


def _quantity(value):
    try:
        d = Decimal(str(value).strip())
        if not d.is_finite() or d < 0 or d.as_tuple().exponent < -3 or d > Decimal("999999999"):
            raise ValueError
        return float(d)
    except (InvalidOperation, ValueError, TypeError) as e:
        raise ValueError("Minimum stock must be nonnegative with up to 3 decimal places.") from e


def _event(conn, entity_type, entity_id, operation, payload, now):
    event_id = str(uuid.uuid4())
    conn.execute("""
        INSERT INTO sync_outbox
        (id, idempotency_key, entity_type, entity_id, operation, payload_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (event_id, event_id, entity_type, entity_id, operation, json.dumps(payload, sort_keys=True), now))


def _write(conn, table, data, row_id=None, related_model_ids=None):
    """Permit only a fixed allowlist; do not accept untrusted table names."""
    if table not in ("products", "investors", "customers"):
        raise ValueError("Unsupported master-data table.")
    now = stamp()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if row_id is None:
            entity_id = str(uuid.uuid4())
            data = {"id": entity_id, **data, "created_at": now, "updated_at": now}
            keys = list(data)
            sql = f"INSERT INTO {table} ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})"
            conn.execute(sql, tuple(data.values()))
            operation = "INSERT"
        else:
            exists = conn.execute(f"SELECT id FROM {table} WHERE id=?", (row_id,)).fetchone()
            if not exists:
                raise ValueError("Selected record no longer exists. Refresh and try again.")
            entity_id = row_id
            data = {**data, "updated_at": now}
            keys = list(data)
            sql = f"UPDATE {table} SET {','.join(k+'=?' for k in keys)} WHERE id=?"
            conn.execute(sql, (*data.values(), entity_id))
            operation = "UPDATE"
        # Keep product registration and compatible motorcycle links in one transaction.
        if related_model_ids is not None:
            if table != "products":
                raise ValueError("Motorcycle compatibility is only for products.")
            ids = list(related_model_ids)
            if len(ids) != len(set(ids)):
                raise ValueError("Duplicate motorcycle model selection.")
            if ids:
                placeholders = ','.join('?' for _ in ids)
                count = conn.execute(f"SELECT COUNT(*) FROM motorcycle_models WHERE id IN ({placeholders})", ids).fetchone()[0]
                if count != len(ids):
                    raise ValueError("One of the selected motorcycle models no longer exists.")
            old_ids = {row[0] for row in conn.execute(
                "SELECT motorcycle_model_id FROM product_compatibility WHERE product_id=?", (entity_id,))}
            new_ids = set(ids)
            for model_id in old_ids - new_ids:
                conn.execute("DELETE FROM product_compatibility WHERE product_id=? AND motorcycle_model_id=?", (entity_id, model_id))
            for model_id in new_ids - old_ids:
                conn.execute("INSERT INTO product_compatibility(product_id,motorcycle_model_id,notes) VALUES (?,?,NULL)", (entity_id, model_id))
        # Current state is the sync payload; no investor secrets or hashes in these tables.
        snapshot = dict(conn.execute(f"SELECT * FROM {table} WHERE id=?", (entity_id,)).fetchone())
        if table == "products":
            snapshot['compatible_motorcycle_model_ids'] = sorted(
                row[0] for row in conn.execute("SELECT motorcycle_model_id FROM product_compatibility WHERE product_id=?", (entity_id,)))
        _event(conn, table, entity_id, operation, snapshot, now)
    return entity_id


def save_product(conn, *, sku, name, unit, selling_price, minimum_qty="0", active=True, row_id=None, model_ids=None):
    data = {
        "sku": _text(sku, "SKU", True, 60),
        "product_name": _text(name, "Product name", True),
        "unit_name": _text(unit, "Unit", True, 60),
        "default_selling_price_paisa": _price(selling_price),
        "minimum_stock_qty": _quantity(minimum_qty),
        "is_active": 1 if active else 0,
    }
    return _write(conn, "products", data, row_id, related_model_ids=model_ids)


def save_investor(conn, *, code, name, phone="", email="", active=True, row_id=None):
    data = {
        "investor_code": _text(code, "Investor code", True, 60),
        "full_name": _text(name, "Investor name", True),
        "phone": _text(phone, "Phone", size=60),
        "email": _text(email, "Email", size=180),
        "is_active": 1 if active else 0,
    }
    return _write(conn, "investors", data, row_id)


def save_customer(conn, *, name, shop="", phone="", address="", active=True, row_id=None):
    data = {
        "customer_name": _text(name, "Customer name", True),
        "shop_name": _text(shop, "Shop name"),
        "phone_number": _text(phone, "Phone", size=60),
        "address": _text(address, "Address", size=500),
        "is_active": 1 if active else 0,
    }
    return _write(conn, "customers", data, row_id)


def list_records(conn, table, query=""):
    if table not in ("products", "investors", "customers"):
        raise ValueError("Unsupported table")
    cols = {
        "products": ("sku", "product_name", "unit_name"),
        "investors": ("investor_code", "full_name", "phone"),
        "customers": ("customer_name", "shop_name", "phone_number"),
    }[table]
    term = f"%{query.strip()}%"
    predicate = " OR ".join(f"{col} LIKE ?" for col in cols)
    order = cols[0]
    return conn.execute(f"SELECT * FROM {table} WHERE {predicate} ORDER BY is_active DESC, {order} COLLATE NOCASE", (term,) * len(cols)).fetchall()


def inventory_collective(conn, query=""):
    term = f"%{query.strip()}%"
    return conn.execute("""
        SELECT p.id, p.sku, p.product_name, p.unit_name,
               COALESCE(SUM(b.available_qty),0) available,
               COALESCE(SUM(b.defective_qty),0) defective
        FROM products p LEFT JOIN inventory_balances b ON b.product_id=p.id
        WHERE p.sku LIKE ? OR p.product_name LIKE ?
           OR EXISTS (
               SELECT 1 FROM product_compatibility pc
               JOIN motorcycle_models m ON m.id=pc.motorcycle_model_id
               WHERE pc.product_id=p.id AND (m.make_name LIKE ? OR m.model_name LIKE ?)
           )
        GROUP BY p.id ORDER BY p.product_name COLLATE NOCASE
    """, (term, term, term, term)).fetchall()


def inventory_by_investor(conn, query=""):
    term = f"%{query.strip()}%"
    return conn.execute("""
        SELECT p.id AS product_id, i.id AS investor_id,
               p.sku, p.product_name, p.unit_name, i.investor_code, i.full_name,
               b.available_qty, b.defective_qty
        FROM inventory_balances b
        JOIN products p ON p.id=b.product_id
        JOIN investors i ON i.id=b.investor_id
        WHERE p.sku LIKE ? OR p.product_name LIKE ?
           OR i.full_name LIKE ? OR i.investor_code LIKE ?
           OR EXISTS (
               SELECT 1 FROM product_compatibility pc
               JOIN motorcycle_models m ON m.id=pc.motorcycle_model_id
               WHERE pc.product_id=p.id AND (m.make_name LIKE ? OR m.model_name LIKE ?)
           )
        ORDER BY p.product_name COLLATE NOCASE, i.investor_code
    """, (term, term, term, term, term, term)).fetchall()
