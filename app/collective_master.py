"""Collective Edition product/customer master services (schema 201).

All writes use the protocol-v2 collective outbox. This module never writes
investor-era ownership records or the legacy sync_outbox.
"""
from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
import sqlite3
import uuid

from .collective_inventory import _emit, _stamp, _text, _price


def _minimum_quantity(value) -> str:
    try:
        amount = Decimal(str(value).strip())
        if (not amount.is_finite() or amount < 0 or
                amount > Decimal("999999999") or amount.as_tuple().exponent < -3):
            raise ValueError
        return format(amount, "f")
    except (InvalidOperation, ValueError, TypeError, AttributeError) as exc:
        raise ValueError("Minimum stock must be non-negative with up to 3 decimal places.") from exc


def list_products(conn: sqlite3.Connection, query: str = "", *, active_only: bool = False):
    term = f"%{(query or '').strip()}%"
    active = "AND p.is_active=1" if active_only else ""
    return conn.execute(
        f"""SELECT p.id,p.sku,p.product_name,p.unit_name,
                   p.default_selling_price_paisa,p.minimum_stock_qty,p.is_active,
                   p.created_at,p.updated_at
            FROM products p
            WHERE (p.sku LIKE ? OR p.product_name LIKE ? OR p.unit_name LIKE ?
                   OR EXISTS (
                     SELECT 1 FROM product_compatibility pc
                     JOIN motorcycle_models m ON m.id=pc.motorcycle_model_id
                     WHERE pc.product_id=p.id AND
                       (COALESCE(m.make_name,'') LIKE ? OR m.model_name LIKE ? OR
                        COALESCE(m.model_year,'') LIKE ? OR
                        (TRIM(COALESCE(m.make_name,'') || ' ' || m.model_name) ||
                         CASE WHEN TRIM(COALESCE(m.model_year,'')) = '' THEN ''
                         ELSE ' (' || TRIM(m.model_year) || ')' END) LIKE ?)
                   )) {active}
            ORDER BY p.is_active DESC,p.sku COLLATE NOCASE,p.id""",
        (term, term, term, term, term, term, term),
    ).fetchall()


def list_motorcycle_models(conn: sqlite3.Connection):
    return conn.execute(
        """SELECT id,make_name,model_name,model_year FROM motorcycle_models
           ORDER BY COALESCE(make_name,'') COLLATE NOCASE,
                    model_name COLLATE NOCASE,COALESCE(model_year,'')"""
    ).fetchall()


def motorcycle_model_label(row) -> str:
    make = (row["make_name"] or "").strip()
    model = (row["model_name"] or "").strip()
    year = (row["model_year"] or "").strip()
    return " ".join(part for part in (make, model) if part) + (f" ({year})" if year else "")


def product_model_labels(conn: sqlite3.Connection, product_ids: Iterable[str]) -> dict[str, list[str]]:
    """Load all models for matching products, even when only one model matched the search."""
    labels = {ident: [] for ident in product_ids}
    ids = list(labels)
    # Keep queries below the parameter limit on older SQLite builds.
    for start in range(0, len(ids), 800):
        batch = ids[start:start + 800]
        params = ",".join("?" for _ in batch)
        rows = conn.execute(
            f"""SELECT pc.product_id, m.make_name, m.model_name, m.model_year
                FROM product_compatibility pc
                JOIN motorcycle_models m ON m.id = pc.motorcycle_model_id
                WHERE pc.product_id IN ({params})
                ORDER BY pc.product_id, COALESCE(m.make_name,'') COLLATE NOCASE,
                         m.model_name COLLATE NOCASE, COALESCE(m.model_year,''), m.id""",
            batch,
        )
        for row in rows:
            labels[row["product_id"]].append(motorcycle_model_label(row))
    return labels


def product_model_ids(conn: sqlite3.Connection, product_id: str) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT motorcycle_model_id FROM product_compatibility WHERE product_id=? ORDER BY motorcycle_model_id",
        (product_id,),
    )]


def save_motorcycle_model(conn: sqlite3.Connection, *, make: str, model: str, year: str = "") -> str:
    make = _text(make, "Motorcycle manufacturer", True, 90)
    model = _text(model, "Motorcycle model", True, 90)
    year = _text(year, "Model year", size=25)
    ident = str(uuid.uuid4())
    now = _stamp()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            duplicate = conn.execute(
                """SELECT id FROM motorcycle_models
                   WHERE LOWER(TRIM(COALESCE(make_name,'')))=LOWER(?)
                     AND LOWER(TRIM(model_name))=LOWER(?)
                     AND TRIM(COALESCE(model_year,''))=?""",
                (make, model, year),
            ).fetchone()
            if duplicate:
                raise ValueError("This motorcycle make/model/year already exists.")
            conn.execute(
                "INSERT INTO motorcycle_models(id,make_name,model_name,model_year) VALUES(?,?,?,?)",
                (ident, make, model, year),
            )
            _emit(conn, "motorcycle_models", ident, "INSERT",
                  {"id": ident, "make_name": make, "model_name": model, "model_year": year}, now)
    except sqlite3.IntegrityError as exc:
        raise ValueError("This motorcycle model already exists or could not be saved.") from exc
    return ident


def save_product(conn: sqlite3.Connection, *, sku: str, name: str, unit: str,
                 selling_price, minimum_qty="0", active: bool = True,
                 model_ids: list[str] | tuple[str, ...] = (), row_id: str | None = None) -> str:
    sku = _text(sku, "SKU", True, 60)
    name = _text(name, "Product name", True, 180)
    unit = _text(unit, "Unit", True, 60)
    price_paisa = _price(selling_price)
    minimum = _minimum_quantity(minimum_qty)
    selected = list(model_ids or [])
    if len(selected) != len(set(selected)):
        raise ValueError("Duplicate motorcycle compatibility selection.")
    now = _stamp()
    ident = row_id or str(uuid.uuid4())
    operation = "UPDATE" if row_id else "INSERT"
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if selected:
                placeholders = ",".join("?" for _ in selected)
                found = conn.execute(
                    f"SELECT COUNT(*) FROM motorcycle_models WHERE id IN ({placeholders})", selected
                ).fetchone()[0]
                if found != len(selected):
                    raise ValueError("One or more selected motorcycle models no longer exist.")
            if row_id:
                existing = conn.execute("SELECT id FROM products WHERE id=?", (ident,)).fetchone()
                if existing is None:
                    raise ValueError("Selected product no longer exists. Refresh and try again.")
                conn.execute(
                    """UPDATE products SET sku=?,product_name=?,unit_name=?,
                       default_selling_price_paisa=?,minimum_stock_qty=?,is_active=?,updated_at=?
                       WHERE id=?""",
                    (sku, name, unit, price_paisa, minimum, 1 if active else 0, now, ident),
                )
            else:
                conn.execute(
                    """INSERT INTO products
                       (id,sku,product_name,unit_name,default_selling_price_paisa,
                        minimum_stock_qty,is_active,created_at,updated_at)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (ident, sku, name, unit, price_paisa, minimum, 1 if active else 0, now, now),
                )
            old_ids = set(product_model_ids(conn, ident))
            new_ids = set(selected)
            for model_id in old_ids - new_ids:
                conn.execute(
                    "DELETE FROM product_compatibility WHERE product_id=? AND motorcycle_model_id=?",
                    (ident, model_id),
                )
            for model_id in new_ids - old_ids:
                conn.execute(
                    "INSERT INTO product_compatibility(product_id,motorcycle_model_id,notes) VALUES(?,?,NULL)",
                    (ident, model_id),
                )
            payload = dict(conn.execute("SELECT * FROM products WHERE id=?", (ident,)).fetchone())
            payload["compatible_motorcycle_model_ids"] = sorted(new_ids)
            _emit(conn, "products", ident, operation, payload, now)
    except sqlite3.IntegrityError as exc:
        if "products.sku" in str(exc) or "UNIQUE constraint failed: products.sku" in str(exc):
            raise ValueError("This SKU is already registered.") from exc
        raise ValueError("Product was not saved: " + str(exc)) from exc
    return ident


def list_customers(conn: sqlite3.Connection, query: str = "", *, active_only: bool = False):
    term = f"%{(query or '').strip()}%"
    active = "AND is_active=1" if active_only else ""
    return conn.execute(
        f"""SELECT id,customer_name,shop_name,phone_number,address,is_active,created_at,updated_at
            FROM customers
            WHERE (customer_name LIKE ? OR COALESCE(shop_name,'') LIKE ?
                   OR COALESCE(phone_number,'') LIKE ? OR COALESCE(address,'') LIKE ?)
              {active}
            ORDER BY is_active DESC,customer_name COLLATE NOCASE,id""",
        (term, term, term, term),
    ).fetchall()


def save_customer(conn: sqlite3.Connection, *, name: str, shop: str = "", phone: str = "",
                  address: str = "", active: bool = True, row_id: str | None = None) -> str:
    name = _text(name, "Customer name", True, 180)
    shop = _text(shop, "Shop name", size=180)
    phone = _text(phone, "Mobile number", size=60)
    address = _text(address, "Address", size=500)
    now = _stamp()
    ident = row_id or str(uuid.uuid4())
    operation = "UPDATE" if row_id else "INSERT"
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if row_id and conn.execute("SELECT 1 FROM customers WHERE id=?", (ident,)).fetchone() is None:
            raise ValueError("Selected customer no longer exists. Refresh and try again.")
        if row_id:
            conn.execute(
                """UPDATE customers SET customer_name=?,shop_name=?,phone_number=?,address=?,
                   is_active=?,updated_at=? WHERE id=?""",
                (name, shop or None, phone or None, address or None, 1 if active else 0, now, ident),
            )
        else:
            conn.execute(
                """INSERT INTO customers
                   (id,customer_name,shop_name,phone_number,address,is_active,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (ident, name, shop or None, phone or None, address or None,
                 1 if active else 0, now, now),
            )
        payload = dict(conn.execute("SELECT * FROM customers WHERE id=?", (ident,)).fetchone())
        _emit(conn, "customers", ident, operation, payload, now)
    return ident
