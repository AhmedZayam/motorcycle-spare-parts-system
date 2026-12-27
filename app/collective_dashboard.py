"""Read-only financial KPIs for the Collective Edition dashboard (schema 204)."""
from __future__ import annotations

from datetime import date
import sqlite3

from .collective_expenses import collective_expense_total


class CollectiveDashboardError(ValueError):
    """The collective dashboard cannot safely calculate its financial KPIs."""


def _scalar(conn: sqlite3.Connection, sql: str, params=()) -> int:
    row = conn.execute(sql, params).fetchone()
    return int(row[0] or 0)


def _day(value: str | None, label: str) -> str:
    if value in (None, ""):
        return ""
    if not isinstance(value, str):
        raise CollectiveDashboardError(f"{label} must use YYYY-MM-DD.")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise CollectiveDashboardError(f"{label} must be a valid YYYY-MM-DD date.") from exc
    if parsed.isoformat() != value:
        raise CollectiveDashboardError(f"{label} must use YYYY-MM-DD.")
    return value


def _date_clause(column: str, date_from: str, date_to: str) -> tuple[str, list]:
    parts, params = [], []
    if date_from:
        parts.append(f"{column}>=?")
        params.append(date_from)
    if date_to:
        parts.append(f"{column}<=?")
        params.append(date_to)
    return (" AND ".join(parts) if parts else "1=1"), params


def financial_snapshot(
    conn: sqlite3.Connection, *, date_from: str | None = None,
    date_to: str | None = None,
) -> dict:
    """Return period-aware financial KPIs and current-position balances.

    Sales and their Actual Purchase Cost are dated by actual sale date. Credit
    notes use issue date, physical returns use return date, expenses use expense
    date, purchases use supplier invoice date, purchase returns use return date,
    and customer receipts use payment date. Omitting both date bounds preserves
    the original all-time totals. Current stock and receivables are never
    period-filtered.

    Gross profit is net sale revenue less Actual Purchase Cost, less credit
    notes issued in the period, plus cost reversals for traceable good/resalable
    returns in the period. Tax is excluded. Net business profit then deducts
    collective expenses recorded in the same period.
    """
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version != 204:
        raise CollectiveDashboardError(f"Dashboard financial KPIs require schema 204; found {version}.")

    start = _day(date_from, "From date")
    end = _day(date_to, "To date")
    if start and end and start > end:
        raise CollectiveDashboardError("From date must not be after To date.")

    required = {
        "sales", "sale_items", "collective_sale_item_financials",
        "collective_credit_note_lines", "credit_notes", "collective_sales_return_lines",
        "sales_returns", "collective_invoice_balances", "collective_customer_payments",
        "collective_payment_invoice_allocations", "collective_purchase_lines",
        "purchase_entries", "collective_purchase_return_lines", "purchase_returns",
        "collective_business_expenses", "customers", "distributors",
    }
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    missing = sorted(required - tables)
    if missing:
        raise CollectiveDashboardError("Dashboard schema is incomplete: " + ", ".join(missing))

    sales_date_sql, sales_date_args = _date_clause("actual_sale_date", start, end)
    sales = conn.execute(
        f"""SELECT COUNT(*) AS invoice_count,
                  COALESCE(SUM(grand_total_paisa),0) AS total_invoiced_paisa,
                  COALESCE(SUM(taxable_amount_paisa),0) AS taxable_sales_paisa
           FROM sales WHERE status='FINALIZED' AND {sales_date_sql}""",
        sales_date_args,
    ).fetchone()
    financial_date_sql, financial_date_args = _date_clause("s.actual_sale_date", start, end)
    financial = conn.execute(
        f"""SELECT COALESCE(SUM(f.net_sales_revenue_paisa),0) AS revenue_paisa,
                  COALESCE(SUM(f.fifo_cogs_paisa),0) AS fifo_cogs_paisa
           FROM collective_sale_item_financials f
           JOIN sale_items si ON si.id=f.sale_item_id
           JOIN sales s ON s.id=si.sale_id
           WHERE s.status='FINALIZED' AND {financial_date_sql}""",
        financial_date_args,
    ).fetchone()

    credit_date_sql, credit_date_args = _date_clause("h.issue_date", start, end)
    credits = _scalar(conn, f"""SELECT COALESCE(SUM(l.amount_paisa),0)
        FROM collective_credit_note_lines l JOIN credit_notes h ON h.id=l.credit_note_id
        WHERE {credit_date_sql}""", credit_date_args)
    return_date_sql, return_date_args = _date_clause("h.return_date", start, end)
    returned_cost = _scalar(conn, f"""SELECT COALESCE(SUM(r.returned_cost_paisa),0)
        FROM collective_sales_return_lines r JOIN sales_returns h ON h.id=r.sales_return_id
        WHERE r.product_condition='GOOD_RESELLABLE'
          AND r.cost_trace_status IN ('SOURCE_BATCH','MANUAL_COST')
          AND {return_date_sql}""", return_date_args)
    physical_returns_cost = _scalar(conn, f"""SELECT COALESCE(SUM(r.returned_cost_paisa),0)
        FROM collective_sales_return_lines r JOIN sales_returns h ON h.id=r.sales_return_id
        WHERE {return_date_sql}""", return_date_args)
    gross_profit = int(financial["revenue_paisa"]) - int(financial["fifo_cogs_paisa"]) - credits + returned_cost

    expenses = collective_expense_total(conn, date_from=start or None, date_to=end or None)
    purchase_date_sql, purchase_date_args = _date_clause("pe.supplier_invoice_date", start, end)
    purchase_value = _scalar(conn, f"""SELECT COALESCE(SUM(pl.line_total_paisa),0)
        FROM collective_purchase_lines pl JOIN purchase_entries pe ON pe.id=pl.purchase_entry_id
        WHERE {purchase_date_sql}""", purchase_date_args)
    purchase_return_date_sql, purchase_return_date_args = _date_clause("h.return_date", start, end)
    purchase_returns = _scalar(conn, f"""SELECT COALESCE(SUM(l.line_total_paisa),0)
        FROM collective_purchase_return_lines l JOIN purchase_returns h ON h.id=l.purchase_return_id
        WHERE {purchase_return_date_sql}""", purchase_return_date_args)
    payment_date_sql, payment_date_args = _date_clause("payment_date", start, end)
    payments = _scalar(conn, f"""SELECT COALESCE(SUM(amount_paisa),0)
        FROM collective_customer_payments
        WHERE allocation_status='ALLOCATED' AND {payment_date_sql}""", payment_date_args)

    return {
        "finalized_invoice_count": int(sales["invoice_count"]),
        "total_invoiced_paisa": int(sales["total_invoiced_paisa"]),
        "taxable_sales_paisa": int(sales["taxable_sales_paisa"]),
        "gross_profit_paisa": gross_profit,
        "total_expenses_paisa": expenses,
        "net_business_profit_paisa": gross_profit - expenses,
        "purchase_received_paisa": purchase_value,
        "purchase_returns_paisa": purchase_returns,
        "net_purchase_value_paisa": purchase_value - purchase_returns,
        "physical_returns_cost_paisa": physical_returns_cost,
        "credit_notes_issued_paisa": credits,
        # Receivables and master-data counts describe the current position,
        # not activity within the selected reporting period.
        "customer_outstanding_paisa": _scalar(conn, """SELECT COALESCE(SUM(b.outstanding_amount_paisa),0)
            FROM collective_invoice_balances b JOIN sales s ON s.id=b.sale_id
            WHERE s.status='FINALIZED'"""),
        "customer_payments_received_paisa": payments,
        "customer_count": _scalar(conn, "SELECT COUNT(*) FROM customers WHERE is_active=1"),
        "distributor_count": _scalar(conn, "SELECT COUNT(*) FROM distributors WHERE is_active=1"),
    }
