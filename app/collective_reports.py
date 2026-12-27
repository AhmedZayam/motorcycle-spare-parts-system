"""Read-only Collective Edition reports and dashboard drill-down data (schema 204).

All financial values are integer paisa. This module deliberately reads the
collective transaction ledgers and never derives reports from investor-owned
allocation tables. Legacy transaction rows are included only through their
collective migration mirrors.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
import sqlite3

from .business_profile import business_name, contact_lines, get_business_profile
from .business_reports import Column, Report, UNIT_PLURALS
from .collective_dashboard import financial_snapshot
from .collective_inventory import inventory_snapshot
from scripts.money import line_total_paisa


def c(key: str, title: str, kind: str = "text") -> Column:
    return Column(key, title, kind)


UNIT_SINGULARS = {plural: unit for unit, plural in UNIT_PLURALS.items()}

REPORTS = {
    "collective_stock": "Stock Value at Actual Purchase Cost",
    "collective_incoming_stock": "Stock Received by Purchase Invoice",
    "collective_sales_invoice": "Sales Invoice Summary",
    "collective_sales_product": "Products Sold by Invoice",
    "collective_sales_distributor": "Distributor Sales Summary",
    "collective_gross_profit": "Gross Profit by Transaction",
    "collective_customer_ledger": "Customer Invoices, Payments & Balances",
    "collective_factory": "Supplier Purchases, Returns & Payments",
    "collective_sales_returns": "Customer Returns & Credit Notes",
    "collective_purchase_returns": "Stock Returned to Suppliers",
    "collective_adjustments": "Manual Stock Change History",
    "collective_expenses": "Recorded Business Expenses",
    "collective_net_profit": "Net Profit After Expenses",
    "collective_outstanding": "Current Invoice Balances",
    "collective_payments": "Customer Payment Receipts",
    "collective_low_stock": "Products Below Minimum Stock",
    "collective_active_customers": "Active Customer List",
    "collective_active_distributors": "Active Distributor List",
}

FILTERS = {
    "collective_stock": ("product_id",),
    "collective_incoming_stock": ("date", "product_id", "supplier_id"),
    "collective_sales_invoice": ("date", "distributor_id", "customer_id"),
    "collective_sales_product": ("date", "distributor_id", "customer_id", "product_id"),
    "collective_sales_distributor": ("date", "distributor_id"),
    "collective_gross_profit": ("date", "distributor_id", "customer_id", "product_id"),
    "collective_customer_ledger": ("date", "customer_id", "distributor_id"),
    "collective_factory": ("date", "supplier_id"),
    "collective_sales_returns": ("date", "distributor_id", "customer_id", "product_id"),
    "collective_purchase_returns": ("date", "supplier_id", "product_id"),
    "collective_adjustments": ("date", "product_id"),
    "collective_expenses": ("date", "category_id"),
    "collective_net_profit": ("date", "distributor_id", "customer_id", "product_id"),
    "collective_outstanding": ("distributor_id", "customer_id"),
    "collective_payments": ("date", "customer_id", "distributor_id"),
    "collective_low_stock": ("product_id",),
    "collective_active_customers": (),
    "collective_active_distributors": (),
}

COLUMNS = {
    "collective_stock": (
        c("sku", "SKU / Product Code"), c("product", "Product"), c("unit", "Unit"),
        c("available_qty", "Available", "qty"), c("defective_qty", "Defective", "qty"),
        c("value_paisa", "Actual Purchase Cost", "money"), c("minimum_qty", "Minimum stock", "qty"),
        c("compatible_models", "Compatible motorcycles"),
    ),
    "collective_incoming_stock": (
        c("date", "Invoice date"), c("reference", "Factory invoice"), c("supplier", "Factory / supplier"),
        c("sku", "SKU / Product Code"), c("product", "Product"), c("qty", "Received", "qty"),
        c("unit", "Unit"), c("unit_cost_paisa", "Unit cost", "money"),
        c("amount_paisa", "Purchase value", "money"),
    ),
    "collective_sales_invoice": (
        c("date", "Actual sale date"), c("invoice", "Invoice"), c("customer", "Customer / shop"),
        c("distributor", "Sold By"), c("quantity_sold", "Quantity Sold", "unit_qty"),
        c("total_paisa", "Invoice total incl. tax", "money"), c("paid_paisa", "Paid", "money"),
        c("outstanding_paisa", "Outstanding", "money"), c("gross_profit_paisa", "Gross profit", "money"),
    ),
    "collective_sales_product": (
        c("date", "Actual sale date"), c("invoice", "Invoice"), c("customer", "Customer / shop"),
        c("distributor", "Sold By"), c("sku", "SKU / Product Code"), c("product", "Product"),
        c("qty", "Sold", "qty"), c("unit", "Unit"), c("revenue_paisa", "Net revenue", "money"),
        c("cost_paisa", "Actual Purchase Cost", "money"), c("profit_paisa", "Gross profit", "money"),
    ),
    "collective_sales_distributor": (
        c("distributor", "Distributor / Sold By"), c("invoices", "Invoices", "count"),
        c("sales_paisa", "Sales incl. tax", "money"), c("gross_profit_paisa", "Gross profit", "money"),
        c("outstanding_paisa", "Current outstanding", "money"),
    ),
    "collective_gross_profit": (
        c("date", "Activity date"), c("event", "Activity"), c("reference", "Reference"),
        c("invoice", "Original invoice"), c("customer", "Customer"), c("distributor", "Sold By"),
        c("sku", "SKU / Product Code"), c("product", "Product"), c("revenue_paisa", "Net sales / credit", "money"),
        c("cost_paisa", "Actual Purchase Cost", "money"), c("profit_effect_paisa", "Gross profit effect", "money"),
    ),
    "collective_customer_ledger": (
        c("date", "Date"), c("customer", "Customer / shop"), c("reference", "Invoice / receipt"),
        c("event", "Activity"), c("distributor", "Sold By"), c("debit_paisa", "Invoice debit", "money"),
        c("credit_paisa", "Payment credit", "money"), c("balance_paisa", "Running balance", "money"),
    ),
    "collective_factory": (
        c("date", "Date"), c("event", "Activity"), c("reference", "Reference"),
        c("supplier", "Factory / supplier"), c("description", "Description"),
        c("purchases_paisa", "Incoming stock", "money"), c("returns_paisa", "Purchase returns", "money"),
        c("payments_paisa", "Payments recorded", "money"),
    ),
    "collective_sales_returns": (
        c("date", "Date"), c("event", "Record type"), c("reference", "Return / credit note"),
        c("invoice", "Original invoice"), c("customer", "Customer"), c("distributor", "Sold By"),
        c("sku", "SKU / Product Code"), c("product", "Product"), c("qty", "Quantity", "qty"),
        c("condition", "Condition"), c("returned_cost_paisa", "Returned stock cost", "money"),
        c("credit_paisa", "Credit note amount", "money"),
    ),
    "collective_purchase_returns": (
        c("date", "Return date"), c("reference", "Return reference"), c("invoice", "Factory invoice"),
        c("supplier", "Factory / supplier"), c("sku", "SKU / Product Code"), c("product", "Product"),
        c("qty", "Returned", "qty"), c("amount_paisa", "Return value", "money"),
    ),
    "collective_adjustments": (
        c("date", "Timestamp"), c("reference", "Adjustment ID"), c("sku", "SKU / Product Code"),
        c("product", "Product"), c("event", "Type"), c("qty", "Quantity", "qty"),
        c("unit_cost_paisa", "Unit cost", "money"), c("cost_impact_paisa", "Cost impact", "money"),
        c("reason", "Reason"),
    ),
    "collective_expenses": (
        c("date", "Date"), c("category", "Category"), c("description", "Description"),
        c("amount_paisa", "Amount", "money"), c("method", "Payment method"), c("remarks", "Remarks"),
    ),
    "collective_net_profit": (
        c("date", "Activity date"), c("event", "Activity"), c("reference", "Reference"),
        c("invoice", "Invoice"), c("customer", "Customer"), c("distributor", "Sold By"),
        c("revenue_paisa", "Net sales / credit", "money"), c("cost_paisa", "Actual Purchase Cost", "money"),
        c("expense_paisa", "Business expense", "money"), c("profit_effect_paisa", "Net profit effect", "money"),
    ),
    "collective_outstanding": (
        c("invoice_date", "Invoice date"), c("invoice", "Invoice"), c("customer", "Customer / shop"),
        c("distributor", "Sold By"), c("invoice_total_paisa", "Invoice total", "money"),
        c("paid_paisa", "Paid", "money"), c("outstanding_paisa", "Outstanding", "money"),
    ),
    "collective_payments": (
        c("date", "Payment date"), c("receipt", "Receipt reference"), c("customer", "Customer / shop"),
        c("distributor", "Sold By"), c("amount_paisa", "Payment received", "money"),
        c("allocations_paisa", "Allocated", "money"), c("invoice_count", "Invoices", "count"),
        c("method", "Payment method"), c("reference", "Reference / remarks"),
    ),
    "collective_low_stock": (
        c("sku", "SKU / Product Code"), c("product", "Product"), c("unit", "Unit"),
        c("available_qty", "Available", "qty"), c("minimum_qty", "Minimum stock", "qty"),
        c("defective_qty", "Defective", "qty"), c("value_paisa", "Actual Purchase Cost", "money"),
    ),
    "collective_active_customers": (
        c("customer", "Customer"), c("shop", "Shop / dealership"), c("phone", "Mobile"), c("address", "Address"),
    ),
    "collective_active_distributors": (
        c("distributor", "Distributor"), c("mobile", "Mobile"), c("contact", "Contact person"),
        c("address", "Address"), c("registration_date", "Registration date"),
    ),
}

NOTES = {
    "collective_stock": "Current stock valued at Actual Purchase Cost. Defective stock is excluded from stock valuation. Quantities may combine pieces, pairs and sets.",
    "collective_incoming_stock": "Stock received, grouped by the supplier invoice reference. Purchase value totals the products on the invoice.",
    "collective_sales_invoice": "Finalized invoices only. Total sales includes tax. Sold By is the distributor snapshot recorded on the invoice. Quantity sold is grouped by the units recorded on the invoice. Legacy / Unassigned identifies older invoices without a distributor.",
    "collective_sales_product": "Finalized invoice items with net revenue and Actual Purchase Cost from the stock batches used for the sale. Gross profit reflects linked credit notes and traceable good-return cost reversals.",
    "collective_sales_distributor": "Sales by distributor. Historical invoices without distributor attribution are grouped under Legacy / Unassigned.",
    "collective_gross_profit": "Activity-date gross profit: finalized sale-line net revenue less Actual Purchase Cost, less issued credit notes, plus cost reversals for traceable good/resalable returns. Business expenses are excluded.",
    "collective_customer_ledger": "Invoice debits and allocated customer-payment credits. Running balances include prior activity before the visible date range. Credit notes do not settle receivables.",
    "collective_factory": "Review purchases and returns alongside recorded payments to each supplier. Payments are listed separately from individual invoices.",
    "collective_sales_returns": "Physical stock returns and financial credit notes are shown as separate events. A physical return does not automatically mean a refund or credit note.",
    "collective_purchase_returns": "Purchase returns reduce recorded incoming stock value. They are shown independently from supplier payments.",
    "collective_adjustments": "Stock corrections and their effect on stock value. Removals use the purchase costs of the oldest available stock.",
    "collective_expenses": "Recorded operating expenses reduce the shop’s net profit.",
    "collective_net_profit": "Net profit by activity date is gross profit less business expenses. Tax is excluded from gross profit. Expenses never alter gross profit.",
    "collective_outstanding": "Current outstanding invoice balances for finalized invoices. The report shows the current balance, not a historical balance as at the selected date.",
    "collective_payments": "Customer receipts applied to invoices. Receipt totals and allocations are shown separately; advance/unallocated drafts are excluded.",
    "collective_low_stock": "Active products whose available stock is below their configured minimum stock quantity.",
    "collective_active_customers": "Currently active saved customers.",
    "collective_active_distributors": "Currently active distributors. Inactive distributors remain visible on historical invoices but are not listed here.",
}


def _require_schema(conn: sqlite3.Connection) -> None:
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version != 204:
        raise ValueError(f"Business reports require database schema 204; found {version}.")


def _day(value: str, label: str) -> str:
    if not value:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{label} must use YYYY-MM-DD.")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be a valid YYYY-MM-DD date.") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{label} must use YYYY-MM-DD.")
    return value


def validate_filters(key: str, args: dict) -> dict:
    if key not in REPORTS:
        raise ValueError("Unknown business report.")
    active = FILTERS[key]
    result = {
        "date_from": _day(args.get("date_from", ""), "From date") if "date" in active else "",
        "date_to": _day(args.get("date_to", ""), "To date") if "date" in active else "",
        "distributor_id": args.get("distributor_id") if "distributor_id" in active else None,
        "product_id": args.get("product_id") if "product_id" in active else None,
        "customer_id": args.get("customer_id") if "customer_id" in active else None,
        "supplier_id": args.get("supplier_id") if "supplier_id" in active else None,
        "category_id": args.get("category_id") if "category_id" in active else None,
    }
    if result["date_from"] and result["date_to"] and result["date_from"] > result["date_to"]:
        raise ValueError("From date must not be after To date.")
    return result


def selector_lists(conn: sqlite3.Connection) -> dict:
    return {
        "distributor_id": [dict(r) for r in conn.execute(
            "SELECT id,distributor_name AS label FROM distributors ORDER BY distributor_name COLLATE NOCASE,id")],
        "product_id": [dict(r) for r in conn.execute(
            "SELECT id,sku||' - '||product_name AS label FROM products ORDER BY sku COLLATE NOCASE,id")],
        "customer_id": [dict(r) for r in conn.execute(
            "SELECT id,COALESCE(NULLIF(shop_name,''),customer_name)||' ('||customer_name||')' AS label FROM customers ORDER BY label")],
        "supplier_id": [dict(r) for r in conn.execute(
            "SELECT id,supplier_name AS label FROM suppliers ORDER BY supplier_name COLLATE NOCASE,id")],
        "category_id": [dict(r) for r in conn.execute(
            "SELECT id,category_name AS label FROM expense_categories ORDER BY category_name COLLATE NOCASE,id")],
    }


def _date_clause(filters: dict, column: str) -> tuple[str, list]:
    parts, params = [], []
    if filters.get("date_from"):
        parts.append(f"{column}>=?")
        params.append(filters["date_from"])
    if filters.get("date_to"):
        parts.append(f"{column}<=?")
        params.append(filters["date_to"])
    return (" AND ".join(parts) if parts else "1=1"), params


def _filter_clause(filters: dict, mapping: dict) -> tuple[str, list]:
    parts, params = [], []
    for key, column in mapping.items():
        if filters.get(key):
            parts.append(f"{column}=?")
            params.append(filters[key])
    return (" AND ".join(parts) if parts else "1=1"), params


def _stock_rows(conn, f):
    snapshot = inventory_snapshot(conn)
    result = []
    for p in snapshot["products"]:
        if f.get("product_id") and p["id"] != f["product_id"]:
            continue
        models = [r[0] for r in conn.execute(
            "SELECT TRIM(COALESCE(m.make_name,'')||' '||m.model_name||' '||COALESCE(m.model_year,'')) "
            "FROM product_compatibility pc JOIN motorcycle_models m ON m.id=pc.motorcycle_model_id "
            "WHERE pc.product_id=? ORDER BY 1", (p["id"],))]
        result.append({
            "sku": p["sku"], "product": p["product_name"], "unit": p["unit_name"],
            "available_qty": p["available_qty"], "defective_qty": p["defective_qty"],
            "value_paisa": p["actual_purchase_cost_paisa"], "minimum_qty": Decimal(str(p["minimum_stock_qty"])),
            "compatible_models": ", ".join(models), "is_active": int(p["is_active"]),
            "product_id": p["id"], "low_stock": bool(p["low_stock"]),
        })
    return result


def _incoming_stock(conn, f):
    date_sql, date_args = _date_clause(f, "pe.supplier_invoice_date")
    other_sql, other_args = _filter_clause(f, {"product_id": "pl.product_id", "supplier_id": "pe.supplier_id"})
    return [dict(r) for r in conn.execute(f"""
        SELECT pe.supplier_invoice_date AS date,pe.supplier_invoice_number AS reference,
               COALESCE(su.supplier_name,'Unspecified supplier') AS supplier,
               p.sku,p.product_name AS product,pl.quantity_received AS qty,p.unit_name AS unit,
               pl.purchase_price_per_unit_paisa AS unit_cost_paisa,pl.line_total_paisa AS amount_paisa,
               pl.product_id,pe.supplier_id
        FROM collective_purchase_lines pl
        JOIN purchase_entries pe ON pe.id=pl.purchase_entry_id
        JOIN products p ON p.id=pl.product_id
        LEFT JOIN suppliers su ON su.id=pe.supplier_id
        WHERE {date_sql} AND {other_sql}
        ORDER BY pe.supplier_invoice_date,pe.supplier_invoice_number,pl.id
    """, date_args + other_args)]


def _sale_profit_by_sale(conn, sale_id: str) -> int:
    base = conn.execute("""SELECT COALESCE(SUM(f.net_sales_revenue_paisa-f.fifo_cogs_paisa),0)
        FROM collective_sale_item_financials f JOIN sale_items si ON si.id=f.sale_item_id
        WHERE si.sale_id=?""", (sale_id,)).fetchone()[0]
    credits = conn.execute("""SELECT COALESCE(SUM(l.amount_paisa),0)
        FROM collective_credit_note_lines l JOIN credit_notes h ON h.id=l.credit_note_id
        WHERE h.original_sale_id=?""", (sale_id,)).fetchone()[0]
    returns = conn.execute("""SELECT COALESCE(SUM(r.returned_cost_paisa),0)
        FROM collective_sales_return_lines r JOIN sales_returns h ON h.id=r.sales_return_id
        WHERE h.original_sale_id=? AND r.product_condition='GOOD_RESELLABLE'
          AND r.cost_trace_status IN ('SOURCE_BATCH','MANUAL_COST')""", (sale_id,)).fetchone()[0]
    return int(base or 0) - int(credits or 0) + int(returns or 0)


def _sales_invoice(conn, f):
    date_sql, date_args = _date_clause(f, "s.actual_sale_date")
    other_sql, other_args = _filter_clause(f, {"distributor_id": "s.distributor_id", "customer_id": "s.customer_id"})
    rows = []
    for r in conn.execute(f"""
        SELECT s.id AS sale_id,s.actual_sale_date AS date,s.invoice_number AS invoice,
               COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),'Quick sale') AS customer,
               CASE WHEN s.distributor_attribution_status='ASSIGNED'
                    THEN COALESCE(NULLIF(s.distributor_name_snapshot,''),d.distributor_name,'Unknown distributor')
                    ELSE 'Legacy / Unassigned' END AS distributor,
               s.grand_total_paisa AS total_paisa,
               COALESCE(b.amount_paid_paisa,0) AS paid_paisa,
               COALESCE(b.outstanding_amount_paisa,0) AS outstanding_paisa,
               s.customer_id,s.distributor_id
        FROM sales s
        LEFT JOIN collective_invoice_balances b ON b.sale_id=s.id
        LEFT JOIN distributors d ON d.id=s.distributor_id
        WHERE s.status='FINALIZED' AND {date_sql} AND {other_sql}
        ORDER BY s.actual_sale_date,s.invoice_number,s.id
    """, date_args + other_args):
        row = dict(r)
        row["gross_profit_paisa"] = _sale_profit_by_sale(conn, row["sale_id"])
        rows.append(row)

    quantities = defaultdict(lambda: defaultdict(Decimal))
    for line in conn.execute(f"""
        SELECT si.sale_id,si.quantity,si.unit_name_snapshot
        FROM sales s JOIN sale_items si ON si.sale_id=s.id
        WHERE s.status='FINALIZED' AND {date_sql} AND {other_sql}
    """, date_args + other_args):
        unit = line["unit_name_snapshot"].strip().casefold() or "unit"
        unit = UNIT_SINGULARS.get(unit, unit)
        quantities[line["sale_id"]][unit] += Decimal(str(line["quantity"]))
    for row in rows:
        row["quantity_sold"] = dict(quantities[row["sale_id"]])
    return rows


def _sales_product(conn, f):
    date_sql, date_args = _date_clause(f, "s.actual_sale_date")
    other_sql, other_args = _filter_clause(f, {
        "distributor_id": "s.distributor_id", "customer_id": "s.customer_id", "product_id": "si.product_id"})
    rows = []
    for r in conn.execute(f"""
        SELECT s.actual_sale_date AS date,s.invoice_number AS invoice,
               COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),'Quick sale') AS customer,
               CASE WHEN s.distributor_attribution_status='ASSIGNED'
                    THEN COALESCE(NULLIF(s.distributor_name_snapshot,''),d.distributor_name,'Unknown distributor')
                    ELSE 'Legacy / Unassigned' END AS distributor,
               si.sku_snapshot AS sku,si.product_name_snapshot AS product,si.quantity AS qty,
               si.unit_name_snapshot AS unit,f.net_sales_revenue_paisa AS revenue_paisa,
               f.fifo_cogs_paisa AS cost_paisa,
               si.id AS sale_item_id,s.customer_id,s.distributor_id,si.product_id
        FROM sale_items si JOIN sales s ON s.id=si.sale_id
        JOIN collective_sale_item_financials f ON f.sale_item_id=si.id
        LEFT JOIN distributors d ON d.id=s.distributor_id
        WHERE s.status='FINALIZED' AND {date_sql} AND {other_sql}
        ORDER BY s.actual_sale_date,s.invoice_number,si.rowid
    """, date_args + other_args):
        row = dict(r)
        credits = conn.execute("SELECT COALESCE(SUM(amount_paisa),0) FROM collective_credit_note_lines WHERE sale_item_id=?", (row["sale_item_id"],)).fetchone()[0]
        returns = conn.execute("""SELECT COALESCE(SUM(returned_cost_paisa),0)
            FROM collective_sales_return_lines WHERE sale_item_id=? AND product_condition='GOOD_RESELLABLE'
              AND cost_trace_status IN ('SOURCE_BATCH','MANUAL_COST')""", (row["sale_item_id"],)).fetchone()[0]
        row["profit_paisa"] = int(row["revenue_paisa"]) - int(row["cost_paisa"]) - int(credits or 0) + int(returns or 0)
        rows.append(row)
    return rows


def _sales_distributor(conn, f):
    invoice_rows = _sales_invoice(conn, f)
    grouped = {}
    for row in invoice_rows:
        key = row["distributor"]
        g = grouped.setdefault(key, {"distributor": key, "invoices": 0, "sales_paisa": 0,
                                     "gross_profit_paisa": 0, "outstanding_paisa": 0})
        g["invoices"] += 1
        g["sales_paisa"] += int(row["total_paisa"])
        g["gross_profit_paisa"] += int(row["gross_profit_paisa"])
        g["outstanding_paisa"] += int(row["outstanding_paisa"])
    return sorted(grouped.values(), key=lambda r: (r["distributor"].casefold(), r["distributor"]))


def _gross_profit_activity(conn, f):
    rows = []
    date_sql, date_args = _date_clause(f, "s.actual_sale_date")
    other_sql, other_args = _filter_clause(f, {
        "distributor_id": "s.distributor_id", "customer_id": "s.customer_id", "product_id": "si.product_id"})
    for r in conn.execute(f"""
        SELECT s.actual_sale_date AS date,'SALE' AS event,s.invoice_number AS reference,
               s.invoice_number AS invoice,
               COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),'Quick sale') AS customer,
               CASE WHEN s.distributor_attribution_status='ASSIGNED'
                    THEN COALESCE(NULLIF(s.distributor_name_snapshot,''),d.distributor_name,'Unknown distributor')
                    ELSE 'Legacy / Unassigned' END AS distributor,
               si.sku_snapshot AS sku,si.product_name_snapshot AS product,
               f.net_sales_revenue_paisa AS revenue_paisa,f.fifo_cogs_paisa AS cost_paisa,
               f.net_sales_revenue_paisa-f.fifo_cogs_paisa AS profit_effect_paisa,
               si.id AS sale_item_id,s.id AS sale_id
        FROM collective_sale_item_financials f JOIN sale_items si ON si.id=f.sale_item_id
        JOIN sales s ON s.id=si.sale_id LEFT JOIN distributors d ON d.id=s.distributor_id
        WHERE s.status='FINALIZED' AND {date_sql} AND {other_sql}
        ORDER BY s.actual_sale_date,s.invoice_number,si.rowid
    """, date_args + other_args):
        rows.append(dict(r))

    date_sql, date_args = _date_clause(f, "h.issue_date")
    other_sql, other_args = _filter_clause(f, {
        "distributor_id": "s.distributor_id", "customer_id": "s.customer_id", "product_id": "l.product_id"})
    for r in conn.execute(f"""
        SELECT h.issue_date AS date,'CREDIT NOTE' AS event,h.credit_note_number AS reference,
               s.invoice_number AS invoice,
               COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),'Quick sale') AS customer,
               CASE WHEN s.distributor_attribution_status='ASSIGNED'
                    THEN COALESCE(NULLIF(s.distributor_name_snapshot,''),d.distributor_name,'Unknown distributor')
                    ELSE 'Legacy / Unassigned' END AS distributor,
               COALESCE(p.sku,'') AS sku,COALESCE(p.product_name,'') AS product,
               -l.amount_paisa AS revenue_paisa,0 AS cost_paisa,-l.amount_paisa AS profit_effect_paisa,
               l.sale_item_id,s.id AS sale_id
        FROM collective_credit_note_lines l JOIN credit_notes h ON h.id=l.credit_note_id
        JOIN sales s ON s.id=h.original_sale_id LEFT JOIN distributors d ON d.id=s.distributor_id
        LEFT JOIN products p ON p.id=l.product_id
        WHERE s.status='FINALIZED' AND {date_sql} AND {other_sql}
        ORDER BY h.issue_date,h.credit_note_number,l.id
    """, date_args + other_args):
        rows.append(dict(r))

    date_sql, date_args = _date_clause(f, "h.return_date")
    other_sql, other_args = _filter_clause(f, {
        "distributor_id": "s.distributor_id", "customer_id": "s.customer_id", "product_id": "r.product_id"})
    for r in conn.execute(f"""
        SELECT h.return_date AS date,'GOOD RETURN COST REVERSAL' AS event,h.return_reference AS reference,
               COALESCE(s.invoice_number,'Manual / unlinked return') AS invoice,
               COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(h.customer_name_snapshot,''),'Unspecified customer') AS customer,
               CASE WHEN s.distributor_attribution_status='ASSIGNED'
                    THEN COALESCE(NULLIF(s.distributor_name_snapshot,''),d.distributor_name,'Unknown distributor')
                    ELSE 'Legacy / Unassigned' END AS distributor,
               COALESCE(p.sku,'') AS sku,COALESCE(p.product_name,'') AS product,
               0 AS revenue_paisa,-r.returned_cost_paisa AS cost_paisa,r.returned_cost_paisa AS profit_effect_paisa,
               r.sale_item_id,s.id AS sale_id
        FROM collective_sales_return_lines r JOIN sales_returns h ON h.id=r.sales_return_id
        LEFT JOIN sales s ON s.id=h.original_sale_id LEFT JOIN distributors d ON d.id=s.distributor_id
        LEFT JOIN products p ON p.id=r.product_id
        WHERE r.product_condition='GOOD_RESELLABLE'
          AND r.cost_trace_status IN ('SOURCE_BATCH','MANUAL_COST')
          AND {date_sql} AND {other_sql}
        ORDER BY h.return_date,h.return_reference,r.id
    """, date_args + other_args):
        rows.append(dict(r))
    return sorted(rows, key=lambda r: (r.get("date") or "", r.get("reference") or "", r.get("event") or ""))


def _expenses(conn, f):
    date_sql, date_args = _date_clause(f, "e.expense_date")
    category_sql, category_args = _filter_clause(f, {"category_id": "e.category_id"})
    return [dict(r) for r in conn.execute(f"""
        SELECT e.expense_date AS date,COALESCE(c.category_name,'Uncategorized') AS category,
               e.description,e.amount_paisa,COALESCE(e.payment_method,'') AS method,
               COALESCE(e.remarks,'') AS remarks,e.id AS expense_id,e.category_id
        FROM collective_business_expenses e LEFT JOIN expense_categories c ON c.id=e.category_id
        WHERE {date_sql} AND {category_sql} ORDER BY e.expense_date,e.created_at,e.id
    """, date_args + category_args)]


def _net_profit(conn, f):
    events = []
    for r in _gross_profit_activity(conn, f):
        events.append({"date": r["date"], "event": r["event"], "reference": r["reference"],
                       "invoice": r["invoice"], "customer": r["customer"], "distributor": r["distributor"],
                       "revenue_paisa": r["revenue_paisa"], "cost_paisa": r["cost_paisa"],
                       "expense_paisa": 0, "profit_effect_paisa": r["profit_effect_paisa"]})
    for r in _expenses(conn, f):
        events.append({"date": r["date"], "event": "BUSINESS EXPENSE", "reference": r["category"],
                       "invoice": "", "customer": "", "distributor": "Business expenses",
                       "revenue_paisa": 0, "cost_paisa": 0, "expense_paisa": r["amount_paisa"],
                       "profit_effect_paisa": -int(r["amount_paisa"])})
    return sorted(events, key=lambda r: (r["date"], r["event"], r["reference"]))


def _customer_ledger(conn, f):
    # Build complete running balances first; apply visible period after the running total.
    events = []
    cust_clause = " AND s.customer_id=?" if f.get("customer_id") else ""
    dist_clause = " AND s.distributor_id=?" if f.get("distributor_id") else ""
    extra = (f["customer_id"],) if f.get("customer_id") else ()
    extra += (f["distributor_id"],) if f.get("distributor_id") else ()
    invoices = conn.execute(f"""
        SELECT s.id AS sale_id,s.actual_sale_date AS date,s.invoice_number AS reference,
               COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),'Quick sale') AS customer,
               CASE WHEN s.distributor_attribution_status='ASSIGNED' THEN COALESCE(s.distributor_name_snapshot,'Unknown distributor')
                    ELSE 'Legacy / Unassigned' END AS distributor,
               s.grand_total_paisa AS debit_paisa,0 AS credit_paisa,s.customer_id
        FROM sales s WHERE s.status='FINALIZED' {cust_clause}{dist_clause}
    """, extra).fetchall()
    for r in invoices:
        d = dict(r); d.update(event="INVOICE", balance_key=d["customer_id"] or "quick:"+d["sale_id"])
        events.append(d)
    payments = conn.execute(f"""
        SELECT p.payment_date AS date,COALESCE(NULLIF(p.reference_number,''),substr(p.id,1,12)) AS reference,
               COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),'Quick sale') AS customer,
               CASE WHEN s.distributor_attribution_status='ASSIGNED' THEN COALESCE(s.distributor_name_snapshot,'Unknown distributor')
                    ELSE 'Legacy / Unassigned' END AS distributor,
               0 AS debit_paisa,a.amount_allocated_paisa AS credit_paisa,s.customer_id,s.id AS sale_id
        FROM collective_payment_invoice_allocations a
        JOIN collective_customer_payments p ON p.id=a.payment_id AND p.allocation_status='ALLOCATED'
        JOIN sales s ON s.id=a.sale_id AND s.status='FINALIZED'
        WHERE 1=1 {cust_clause}{dist_clause}
    """, extra).fetchall()
    for r in payments:
        d = dict(r); d.update(event="PAYMENT", balance_key=d["customer_id"] or "quick:"+d["sale_id"])
        events.append(d)

    # The migration preserves pre-Collective receipts in the original payment
    # tables. Include them in the historical ledger so the running balance
    # reconciles to the migrated collective invoice balance. They are not
    # counted as new Collective Edition receipts in the dashboard KPI.
    legacy_payments = conn.execute(f"""
        SELECT cp.payment_date AS date,
               COALESCE(NULLIF(cp.reference_number,''),substr(cp.id,1,12)) AS reference,
               COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),'Quick sale') AS customer,
               'Legacy / Unassigned' AS distributor,
               0 AS debit_paisa,pia.amount_allocated_paisa AS credit_paisa,
               s.customer_id,s.id AS sale_id
        FROM payment_invoice_allocations pia
        JOIN customer_payments cp ON cp.id=pia.payment_id AND cp.allocation_status='ALLOCATED'
        JOIN sales s ON s.id=pia.sale_id AND s.status='FINALIZED'
        WHERE 1=1 {cust_clause}{dist_clause}
    """, extra).fetchall()
    for r in legacy_payments:
        d = dict(r); d.update(event="LEGACY PAYMENT", balance_key=d["customer_id"] or "quick:"+d["sale_id"])
        events.append(d)

    events.sort(key=lambda r: (r["balance_key"], r["date"], 0 if r["event"] == "INVOICE" else 1, r["reference"]))
    running = defaultdict(int)
    visible = []
    for row in events:
        running[row["balance_key"]] += int(row["debit_paisa"]) - int(row["credit_paisa"])
        row["balance_paisa"] = running[row["balance_key"]]
        if f.get("date_from") and row["date"] < f["date_from"]:
            continue
        if f.get("date_to") and row["date"] > f["date_to"]:
            continue
        visible.append(row)
    return visible


def _factory(conn, f):
    events = []
    date_sql, date_args = _date_clause(f, "pe.supplier_invoice_date")
    supplier_sql, supplier_args = _filter_clause(f, {"supplier_id": "pe.supplier_id"})
    for r in conn.execute(f"""
        SELECT pe.supplier_invoice_date AS date,'INCOMING STOCK' AS event,pe.supplier_invoice_number AS reference,
               COALESCE(s.supplier_name,'Unspecified supplier') AS supplier,'Factory invoice' AS description,
               pl.line_total_paisa AS purchases_paisa,0 AS returns_paisa,0 AS payments_paisa
        FROM collective_purchase_lines pl JOIN purchase_entries pe ON pe.id=pl.purchase_entry_id
        LEFT JOIN suppliers s ON s.id=pe.supplier_id
        WHERE {date_sql} AND {supplier_sql}
        ORDER BY pe.supplier_invoice_date,pe.supplier_invoice_number,pl.id
    """, date_args + supplier_args): events.append(dict(r))
    date_sql, date_args = _date_clause(f, "pr.return_date")
    supplier_sql, supplier_args = _filter_clause(f, {"supplier_id": "pr.supplier_id"})
    for r in conn.execute(f"""
        SELECT pr.return_date AS date,'PURCHASE RETURN' AS event,pr.return_reference AS reference,
               COALESCE(s.supplier_name,'Unspecified supplier') AS supplier,COALESCE(pr.reason,'Return to factory') AS description,
               0 AS purchases_paisa,rl.line_total_paisa AS returns_paisa,0 AS payments_paisa
        FROM collective_purchase_return_lines rl JOIN purchase_returns pr ON pr.id=rl.purchase_return_id
        LEFT JOIN suppliers s ON s.id=pr.supplier_id
        WHERE {date_sql} AND {supplier_sql}
        ORDER BY pr.return_date,pr.return_reference,rl.id
    """, date_args + supplier_args): events.append(dict(r))
    date_sql, date_args = _date_clause(f, "sp.payment_date")
    supplier_sql, supplier_args = _filter_clause(f, {"supplier_id": "sp.supplier_id"})
    for r in conn.execute(f"""
        SELECT sp.payment_date AS date,'SUPPLIER PAYMENT' AS event,substr(sp.id,1,12) AS reference,
               COALESCE(s.supplier_name,'Supplier unspecified') AS supplier,
               COALESCE(sp.remarks,'Manual supplier payment') AS description,
               0 AS purchases_paisa,0 AS returns_paisa,sp.amount_paisa AS payments_paisa
        FROM supplier_payments sp LEFT JOIN suppliers s ON s.id=sp.supplier_id
        WHERE {date_sql} AND {supplier_sql}
        ORDER BY sp.payment_date,sp.id
    """, date_args + supplier_args): events.append(dict(r))
    return sorted(events, key=lambda r: (r["date"], r["event"], r["reference"]))


def _sales_returns(conn, f):
    rows = []
    date_sql, date_args = _date_clause(f, "h.return_date")
    other_sql, other_args = _filter_clause(f, {"distributor_id": "s.distributor_id", "customer_id": "s.customer_id", "product_id": "r.product_id"})
    for r in conn.execute(f"""
        SELECT h.return_date AS date,'PHYSICAL RETURN' AS event,h.return_reference AS reference,
               COALESCE(s.invoice_number,'Manual / unlinked') AS invoice,
               COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),NULLIF(h.customer_name_snapshot,''),'Unknown') AS customer,
               CASE WHEN s.distributor_attribution_status='ASSIGNED' THEN COALESCE(s.distributor_name_snapshot,'Unknown distributor')
                    WHEN s.id IS NULL THEN 'Manual / unassigned' ELSE 'Legacy / Unassigned' END AS distributor,
               COALESCE(p.sku,'') AS sku,COALESCE(p.product_name,'') AS product,r.quantity_returned AS qty,
               r.product_condition AS condition,r.returned_cost_paisa AS returned_cost_paisa,0 AS credit_paisa
        FROM collective_sales_return_lines r JOIN sales_returns h ON h.id=r.sales_return_id
        LEFT JOIN sales s ON s.id=h.original_sale_id LEFT JOIN products p ON p.id=r.product_id
        WHERE {date_sql} AND {other_sql}
        ORDER BY h.return_date,h.return_reference,r.id
    """, date_args + other_args): rows.append(dict(r))
    date_sql, date_args = _date_clause(f, "h.issue_date")
    other_sql, other_args = _filter_clause(f, {"distributor_id": "s.distributor_id", "customer_id": "s.customer_id", "product_id": "l.product_id"})
    for r in conn.execute(f"""
        SELECT h.issue_date AS date,'CREDIT NOTE' AS event,h.credit_note_number AS reference,
               s.invoice_number AS invoice,
               COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),'Unknown') AS customer,
               CASE WHEN s.distributor_attribution_status='ASSIGNED' THEN COALESCE(s.distributor_name_snapshot,'Unknown distributor')
                    ELSE 'Legacy / Unassigned' END AS distributor,
               COALESCE(p.sku,'') AS sku,COALESCE(p.product_name,'') AS product,COALESCE(l.quantity,0) AS qty,
               'FINANCIAL CREDIT' AS condition,0 AS returned_cost_paisa,l.amount_paisa AS credit_paisa
        FROM collective_credit_note_lines l JOIN credit_notes h ON h.id=l.credit_note_id
        JOIN sales s ON s.id=h.original_sale_id LEFT JOIN products p ON p.id=l.product_id
        WHERE {date_sql} AND {other_sql}
        ORDER BY h.issue_date,h.credit_note_number,l.id
    """, date_args + other_args): rows.append(dict(r))
    return sorted(rows, key=lambda r: (r["date"], r["event"], r["reference"]))


def _purchase_returns(conn, f):
    date_sql, date_args = _date_clause(f, "pr.return_date")
    other_sql, other_args = _filter_clause(f, {"supplier_id": "pr.supplier_id", "product_id": "rl.product_id"})
    return [dict(r) for r in conn.execute(f"""
        SELECT pr.return_date AS date,pr.return_reference AS reference,
               COALESCE(pe.supplier_invoice_number,'Unlinked') AS invoice,
               COALESCE(s.supplier_name,'Unspecified supplier') AS supplier,p.sku,p.product_name AS product,
               rl.quantity_returned AS qty,rl.line_total_paisa AS amount_paisa,
               pr.supplier_id,rl.product_id
        FROM collective_purchase_return_lines rl JOIN purchase_returns pr ON pr.id=rl.purchase_return_id
        LEFT JOIN purchase_entries pe ON pe.id=pr.purchase_entry_id
        LEFT JOIN suppliers s ON s.id=pr.supplier_id JOIN products p ON p.id=rl.product_id
        WHERE {date_sql} AND {other_sql}
        ORDER BY pr.return_date,pr.return_reference,rl.id
    """, date_args + other_args)]


def _adjustments(conn, f):
    date_sql, date_args = _date_clause(f, "substr(a.adjustment_timestamp,1,10)")
    product_sql, product_args = _filter_clause(f, {"product_id": "a.product_id"})
    rows = []
    for r in conn.execute(f"""
        SELECT a.id AS reference,a.adjustment_timestamp AS date,a.adjustment_type AS event,a.quantity AS qty,
               a.unit_cost_paisa,p.sku,p.product_name AS product,a.reason,a.id AS adjustment_id
        FROM collective_stock_adjustments a JOIN products p ON p.id=a.product_id
        WHERE {date_sql} AND {product_sql}
        ORDER BY a.adjustment_timestamp,a.id
    """, date_args + product_args):
        row = dict(r)
        if row["event"] == "INCREASE":
            row["cost_impact_paisa"] = line_total_paisa(row["qty"], int(row["unit_cost_paisa"]))
        else:
            row["cost_impact_paisa"] = -int(conn.execute(
                "SELECT COALESCE(SUM(total_cost_paisa),0) FROM collective_stock_adjustment_batch_consumptions WHERE stock_adjustment_id=?",
                (row["adjustment_id"],)).fetchone()[0])
        rows.append(row)
    return rows


def _outstanding(conn, f):
    other_sql, other_args = _filter_clause(f, {"distributor_id": "s.distributor_id", "customer_id": "s.customer_id"})
    return [dict(r) for r in conn.execute(f"""
        SELECT s.actual_sale_date AS invoice_date,s.invoice_number AS invoice,
               COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),'Quick sale') AS customer,
               CASE WHEN s.distributor_attribution_status='ASSIGNED' THEN COALESCE(s.distributor_name_snapshot,'Unknown distributor')
                    ELSE 'Legacy / Unassigned' END AS distributor,
               s.grand_total_paisa AS invoice_total_paisa,COALESCE(b.amount_paid_paisa,0) AS paid_paisa,
               COALESCE(b.outstanding_amount_paisa,0) AS outstanding_paisa
        FROM collective_invoice_balances b JOIN sales s ON s.id=b.sale_id
        WHERE s.status='FINALIZED' AND {other_sql}
        ORDER BY s.actual_sale_date,s.invoice_number
    """, other_args)]


def _payments(conn, f):
    date_sql, date_args = _date_clause(f, "p.payment_date")
    rows = []
    for r in conn.execute(f"""
        SELECT p.id,p.payment_date AS date,COALESCE(NULLIF(p.reference_number,''),substr(p.id,1,12)) AS receipt,
               p.amount_paisa,COALESCE(p.payment_method,'') AS method,
               COALESCE(p.reference_number,p.remarks,'') AS reference,
               COALESCE(SUM(a.amount_allocated_paisa),0) AS allocations_paisa,
               COUNT(DISTINCT a.sale_id) AS invoice_count,
               GROUP_CONCAT(DISTINCT COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),'Quick sale')) AS customer,
               GROUP_CONCAT(DISTINCT CASE WHEN s.distributor_attribution_status='ASSIGNED'
                     THEN COALESCE(s.distributor_name_snapshot,'Unknown distributor') ELSE 'Legacy / Unassigned' END) AS distributor
        FROM collective_customer_payments p
        LEFT JOIN collective_payment_invoice_allocations a ON a.payment_id=p.id
        LEFT JOIN sales s ON s.id=a.sale_id AND s.status='FINALIZED'
        WHERE p.allocation_status='ALLOCATED' AND {date_sql}
        GROUP BY p.id
        ORDER BY p.payment_date,p.id
    """, date_args):
        row = dict(r)
        if f.get("customer_id") or f.get("distributor_id"):
            clauses, params = ["a.payment_id=?"], [row["id"]]
            if f.get("customer_id"):
                clauses.append("s.customer_id=?"); params.append(f["customer_id"])
            if f.get("distributor_id"):
                clauses.append("s.distributor_id=?"); params.append(f["distributor_id"])
            match = conn.execute(f"""SELECT COUNT(DISTINCT a.sale_id) AS n,
                    COALESCE(SUM(a.amount_allocated_paisa),0) AS amount,
                    GROUP_CONCAT(DISTINCT COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),'Quick sale')) AS customer,
                    GROUP_CONCAT(DISTINCT CASE WHEN s.distributor_attribution_status='ASSIGNED'
                         THEN COALESCE(s.distributor_name_snapshot,'Unknown distributor') ELSE 'Legacy / Unassigned' END) AS distributor
                FROM collective_payment_invoice_allocations a JOIN sales s ON s.id=a.sale_id
                WHERE {' AND '.join(clauses)}""", params).fetchone()
            if int(match["n"]) == 0:
                continue
            # With a customer/distributor filter, report only the allocated
            # amount attributable to that scope, not the whole mixed receipt.
            row["amount_paisa"] = int(match["amount"])
            row["allocations_paisa"] = int(match["amount"])
            row["invoice_count"] = int(match["n"])
            row["customer"] = match["customer"] or ""
            row["distributor"] = match["distributor"] or ""
        rows.append(row)
    return rows


def _low_stock(conn, f):
    return [r for r in _stock_rows(conn, f) if r["is_active"] and r["low_stock"]]


def _active_customers(conn, f):
    return [dict(r) for r in conn.execute("""
        SELECT customer_name AS customer,COALESCE(shop_name,'') AS shop,
               COALESCE(phone_number,'') AS phone,COALESCE(address,'') AS address
        FROM customers WHERE is_active=1 ORDER BY COALESCE(NULLIF(shop_name,''),customer_name),customer_name
    """)]


def _active_distributors(conn, f):
    return [dict(r) for r in conn.execute("""
        SELECT distributor_name AS distributor,mobile_number AS mobile,
               COALESCE(contact_person,'') AS contact,COALESCE(address,'') AS address,
               COALESCE(registration_date,'') AS registration_date
        FROM distributors WHERE is_active=1 ORDER BY distributor_name COLLATE NOCASE,id
    """)]


BUILDERS = {
    "collective_stock": _stock_rows,
    "collective_incoming_stock": _incoming_stock,
    "collective_sales_invoice": _sales_invoice,
    "collective_sales_product": _sales_product,
    "collective_sales_distributor": _sales_distributor,
    "collective_gross_profit": _gross_profit_activity,
    "collective_customer_ledger": _customer_ledger,
    "collective_factory": _factory,
    "collective_sales_returns": _sales_returns,
    "collective_purchase_returns": _purchase_returns,
    "collective_adjustments": _adjustments,
    "collective_expenses": _expenses,
    "collective_net_profit": _net_profit,
    "collective_outstanding": _outstanding,
    "collective_payments": _payments,
    "collective_low_stock": _low_stock,
    "collective_active_customers": _active_customers,
    "collective_active_distributors": _active_distributors,
}


def _totals(columns, rows):
    totals = {}
    for col in columns:
        if col.kind == "unit_qty":
            by_unit = defaultdict(Decimal)
            for row in rows:
                for unit, quantity in row[col.key].items():
                    by_unit[unit] += quantity
            totals[col.key] = dict(by_unit)
            continue
        if col.kind not in ("money", "qty", "count"):
            continue
        if col.key == "balance_paisa":
            continue  # running balances are point-in-time values, not additive
        if col.kind == "qty":
            totals[col.key] = sum((Decimal(str(r.get(col.key) or 0)) for r in rows), Decimal("0"))
        else:
            totals[col.key] = sum(int(r.get(col.key) or 0) for r in rows)
    return totals


def build_report(conn: sqlite3.Connection, key: str, **raw_filters) -> Report:
    _require_schema(conn)
    filters = validate_filters(key, raw_filters)
    rows = BUILDERS[key](conn, filters)
    columns = COLUMNS[key]
    totals = _totals(columns, rows)
    labels = selector_lists(conn)
    for field in ("distributor_id", "product_id", "customer_id", "supplier_id", "category_id"):
        ident = filters.get(field)
        if ident:
            filters[field + "_label"] = next((r["label"] for r in labels[field] if r["id"] == ident), ident)
    profile = get_business_profile(conn)
    return Report(
        key=key, title=REPORTS[key], columns=columns, rows=rows, note=NOTES[key],
        filters=filters, generated_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
        company=business_name(profile), totals=totals, company_details=contact_lines(profile),
    )


DASHBOARD_DETAIL_REPORTS = {
    "total_invoiced": "collective_sales_invoice",
    "gross_profit": "collective_gross_profit",
    "expenses": "collective_expenses",
    "net_profit": "collective_net_profit",
    "stock_value": "collective_stock",
    "purchase_received": "collective_incoming_stock",
    "purchase_returns": "collective_purchase_returns",
    "outstanding": "collective_outstanding",
    "payments_received": "collective_payments",
    "sales_returns": "collective_sales_returns",
    "available": "collective_stock",
    "defective": "collective_stock",
    "products": "collective_stock",
    "low": "collective_low_stock",
    "invoices": "collective_sales_invoice",
    "customers": "collective_active_customers",
    "distributors": "collective_active_distributors",
}

DASHBOARD_DETAIL_TITLES = {
    "total_invoiced": "Total Sales Details", "gross_profit": "Gross Profit Details",
    "expenses": "Business Expenses Details", "net_profit": "Net Business Profit Details",
    "stock_value": "Current Stock Value Details", "purchase_received": "Incoming Stock Purchase Details",
    "purchase_returns": "Purchase Returns Details", "outstanding": "Customer Outstanding Details",
    "payments_received": "Customer Payment Details", "sales_returns": "Sales Returns & Credit Notes Details",
    "available": "Available Stock Details", "defective": "Defective Stock Details",
    "products": "Products with Stock Details",
    "low": "Low-stock Product Details", "invoices": "Finalized Invoice Details",
    "customers": "Active Customer Details", "distributors": "Active Distributor Details",
}


PERIOD_DASHBOARD_METRICS = {
    "total_invoiced", "gross_profit", "expenses", "net_profit",
    "purchase_received", "purchase_returns", "payments_received",
    "sales_returns", "invoices",
}


def build_dashboard_detail(
    conn: sqlite3.Connection, metric_key: str, *, date_from: str | None = None,
    date_to: str | None = None, period_label: str = "All Time",
) -> Report:
    if metric_key not in DASHBOARD_DETAIL_REPORTS:
        raise ValueError("Unknown dashboard metric.")
    key = DASHBOARD_DETAIL_REPORTS[metric_key]
    period_filters = {}
    if metric_key in PERIOD_DASHBOARD_METRICS:
        period_filters = {"date_from": date_from or "", "date_to": date_to or ""}
    report = build_report(conn, key, **period_filters)
    report.title = DASHBOARD_DETAIL_TITLES[metric_key]
    snapshot = financial_snapshot(conn, date_from=date_from, date_to=date_to)
    stock = inventory_snapshot(conn)
    metric_values = {
        "total_invoiced": snapshot["total_invoiced_paisa"],
        "gross_profit": snapshot["gross_profit_paisa"],
        "expenses": snapshot["total_expenses_paisa"],
        "net_profit": snapshot["net_business_profit_paisa"],
        "stock_value": stock["collective_value_paisa"],
        "purchase_received": snapshot["purchase_received_paisa"],
        "purchase_returns": snapshot["purchase_returns_paisa"],
        "outstanding": snapshot["customer_outstanding_paisa"],
        "payments_received": snapshot["customer_payments_received_paisa"],
        "sales_returns": {
            "physical_returns_cost_paisa": snapshot["physical_returns_cost_paisa"],
            "credit_notes_issued_paisa": snapshot["credit_notes_issued_paisa"],
        },
        "available": stock["total_available_qty"],
        "defective": stock["total_defective_qty"],
        "products": stock["active_stock_product_count"],
        "low": stock["low_stock_count"],
        "invoices": snapshot["finalized_invoice_count"],
        "customers": snapshot["customer_count"],
        "distributors": snapshot["distributor_count"],
    }
    report.metric_key = metric_key
    report.metric_total = metric_values[metric_key]
    report.metric_kind = "split_money" if metric_key == "sales_returns" else (
        "qty" if metric_key in ("available", "defective") else (
            "count" if metric_key in ("products", "low", "invoices", "customers", "distributors") else "money"))
    report.period_label = period_label if metric_key in PERIOD_DASHBOARD_METRICS else "Current Position"
    scope = f"the {report.period_label.lower()}" if metric_key in PERIOD_DASHBOARD_METRICS else "the current position"
    report.note = f"Read-only detail view for {scope}. Its KPI must reconcile to the dashboard. " + report.note
    if metric_key == "products":
        report.rows = [r for r in report.rows if r["is_active"] and Decimal(str(r["available_qty"])) > 0]
    elif metric_key == "stock_value":
        report.rows = [r for r in report.rows if int(r["value_paisa"]) != 0]
    elif metric_key == "outstanding":
        report.rows = [r for r in report.rows if int(r["outstanding_paisa"]) > 0]
    elif metric_key == "available":
        report.rows = [r for r in report.rows if Decimal(str(r["available_qty"])) != 0]
    elif metric_key == "defective":
        report.rows = [r for r in report.rows if Decimal(str(r["defective_qty"])) != 0]
    report.totals = _totals(report.columns, report.rows)
    return report
