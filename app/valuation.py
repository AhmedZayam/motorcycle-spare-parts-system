"""Read-only purchase-cost stock valuation for the local shop dashboard.

Amounts in PKR are integer paisa, quantities are Decimal, and every positive
remaining inventory batch is valued independently using ROUND_HALF_UP (to 1 paisa).
Available stock is valued. Defective stock is shown but intentionally excluded.
No database writes occur here; schema v1.1 remains unchanged.
"""
from collections import defaultdict
from decimal import Decimal

from scripts.money import line_total_paisa


class StockValuationError(RuntimeError):
    """A stock/batch inconsistency must be fixed before valuations are trusted."""


def _qty(value):
    quantity = Decimal(str(value))
    if not quantity.is_finite() or quantity < 0:
        raise StockValuationError("Stock quantities must be finite and nonnegative.")
    return quantity


def quantity_text(value):
    quantity = Decimal(str(value))
    if not quantity.is_finite():
        return "Invalid"
    return format(quantity, "f").rstrip("0").rstrip(".") if "." in format(quantity, "f") else str(quantity)


def snapshot(conn):
    """Return one complete shop inventory snapshot, indexed by investor.

    We compare every inventory_balances.available_qty with sum of positive
    inventory_batches.remaining_quantity for the same investor and product.
    On disagreement we RAISE rather than display an apparently valid value.
    """
    investors = [dict(row) for row in conn.execute(
        "SELECT id, investor_code, full_name, is_active FROM investors "
        "ORDER BY investor_code COLLATE NOCASE, id"
    )]
    product_rows = [dict(row) for row in conn.execute(
        "SELECT id, sku, product_name, unit_name, minimum_stock_qty, is_active "
        "FROM products ORDER BY sku COLLATE NOCASE, id"
    )]
    products = {p["id"]: p for p in product_rows}
    owners = {i["id"]: i for i in investors}

    compatibility = defaultdict(list)
    for row in conn.execute("""
        SELECT pc.product_id, m.make_name, m.model_name, m.model_year
        FROM product_compatibility pc
        JOIN motorcycle_models m ON m.id=pc.motorcycle_model_id
        ORDER BY LOWER(COALESCE(m.make_name,'')), LOWER(m.model_name), m.model_year
    """):
        name = " ".join(x for x in (row[1] or "", row[2] or "") if x).strip()
        if row[3]:
            name += f" ({row[3]})"
        compatibility[row[0]].append(name)

    balances = {}
    for row in conn.execute(
        "SELECT product_id, investor_id, available_qty, defective_qty FROM inventory_balances"
    ):
        key = (row["investor_id"], row["product_id"])
        balances[key] = (_qty(row["available_qty"]), _qty(row["defective_qty"]))

    batch_quantities = defaultdict(lambda: Decimal("0"))
    batch_values = defaultdict(int)
    layers = defaultdict(list)
    for row in conn.execute("""
        SELECT id, product_id, investor_id, remaining_quantity,
               unit_cost_paisa, received_at, batch_type, source_reference
        FROM inventory_batches
        WHERE remaining_quantity > 0
        ORDER BY investor_id, product_id, received_at, id
    """):
        key = (row["investor_id"], row["product_id"])
        quantity = _qty(row["remaining_quantity"])
        unit_cost = row["unit_cost_paisa"]
        if not isinstance(unit_cost, int) or isinstance(unit_cost, bool) or unit_cost < 0:
            raise StockValuationError("A remaining inventory batch has an invalid unit cost.")
        if key[0] not in owners or key[1] not in products:
            raise StockValuationError("A remaining inventory batch refers to a missing investor/product.")
        value = line_total_paisa(quantity, unit_cost)
        batch_quantities[key] += quantity
        batch_values[key] += value
        layers[key].append({
            "id": row["id"], "quantity": quantity,
            "unit_cost_paisa": unit_cost, "value_paisa": value,
            "received_at": row["received_at"],
            "batch_type": row["batch_type"],
            "reference": row["source_reference"] or "—",
        })

    # Check both directions: missing batches AND orphan positive batches.
    for key in balances.keys() | batch_quantities.keys():
        expected = balances.get(key, (Decimal("0"), Decimal("0")))[0]
        actual = batch_quantities.get(key, Decimal("0"))
        if abs(expected - actual) > Decimal("0.000001"):
            investor = owners.get(key[0], {}).get("investor_code", key[0])
            product = products.get(key[1], {}).get("sku", key[1])
            raise StockValuationError(
                f"Stock mismatch for {investor} / {product}: "
                f"balance {quantity_text(expected)}, inventory batches {quantity_text(actual)}. "
                "Do not use stock valuation until inventory is reconciled."
            )

    details = defaultdict(list)
    investor_totals = defaultdict(int)
    investor_count = defaultdict(int)
    investor_defective = defaultdict(lambda: Decimal("0"))
    product_available = defaultdict(lambda: Decimal("0"))
    collective_value = 0
    active_product_ids_with_stock = set()
    # Display positive available or defective stock; preserve inactive investor history.
    for (investor_id, product_id), (available, defective) in balances.items():
        if available == 0 and defective == 0:
            continue
        product = products[product_id]
        value = batch_values[(investor_id, product_id)]
        details[investor_id].append({
            "id": product_id, "sku": product["sku"],
            "product_name": product["product_name"],
            "unit": product["unit_name"],
            "compatible_motorcycles": ", ".join(compatibility.get(product_id, [])) or "—",
            "available": available, "defective": defective,
            "value_paisa": value,
            "low_stock": bool(Decimal(str(product["minimum_stock_qty"])) > 0 and
                              available < Decimal(str(product["minimum_stock_qty"]))),
            "layers": layers[(investor_id, product_id)],
        })
        if available > 0:
            active_product_ids_with_stock.add(product_id)
            investor_count[investor_id] += 1
        investor_totals[investor_id] += value
        investor_defective[investor_id] += defective
        product_available[product_id] += available
        collective_value += value

    for investor_id in details:
        details[investor_id].sort(key=lambda x: (x["sku"].casefold(), x["id"]))

    owner_rows = []
    for owner in investors:
        ident = owner["id"]
        if not owner["is_active"] and not details[ident]:
            continue
        owner_rows.append({
            "id": ident, "code": owner["investor_code"],
            "name": owner["full_name"], "is_active": bool(owner["is_active"]),
            "value_paisa": investor_totals[ident],
            "product_count": investor_count[ident],
            "defective": investor_defective[ident],
        })
    low_stock = [p for p in product_rows if p["is_active"] and
                 Decimal(str(p["minimum_stock_qty"])) > 0 and
                 product_available[p["id"]] < Decimal(str(p["minimum_stock_qty"]))]
    return {
        "collective_value_paisa": collective_value,
        "catalog_product_count": len(product_rows),
        "active_stock_product_count": len(active_product_ids_with_stock),
        "investor_count": len(owner_rows),
        "low_stock_count": len(low_stock),
        "investors": owner_rows,
        "products_by_investor": dict(details),
        "defective_excluded": True,
    }


def investor_products(conn, investor_id, query=""):
    """A selected investor's product-level report. No other owner's values."""
    if not investor_id:
        raise ValueError("Select an investor.")
    data = snapshot(conn)
    investor = next((r for r in data["investors"] if r["id"] == investor_id), None)
    if investor is None:
        raise ValueError("Investor not found in the stock dashboard.")
    rows = data["products_by_investor"].get(investor_id, [])
    term = query.strip().casefold()
    if term:
        rows = [r for r in rows if term in " ".join((r["sku"], r["product_name"],
                  r["compatible_motorcycles"])).casefold()]
    return investor, rows
