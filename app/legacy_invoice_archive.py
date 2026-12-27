from __future__ import annotations

"""Read-only access to pre-Collective investor-linked invoices.

The archive deliberately reads the original v1.1 transaction tables and their
schema-202/203/204 collective reconciliation mirrors. It never assigns distributors,
posts stock, changes balances, or edits historical transaction rows.
"""

import sqlite3
from typing import Any

ARCHIVE_SCHEMA_VERSIONS = {202, 203, 204}

_REQUIRED_TABLES = {
    "sales",
    "sale_items",
    "sale_allocations",
    "fifo_consumptions",
    "investors",
    "invoice_investor_balances",
    "customer_payments",
    "payment_invoice_allocations",
    "payment_investor_allocations",
    "sales_returns",
    "sales_return_lines",
    "credit_notes",
    "credit_note_lines",
    "collective_invoice_balances",
    "collective_sale_item_financials",
    "collective_fifo_consumptions",
    "collective_sales_return_lines",
    "collective_credit_note_lines",
}


class LegacyInvoiceArchiveError(RuntimeError):
    """The historical invoice archive cannot safely read the supplied database."""


def _require_archive_schema(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version not in ARCHIVE_SCHEMA_VERSIONS:
        expected = ", ".join(str(value) for value in sorted(ARCHIVE_SCHEMA_VERSIONS))
        raise LegacyInvoiceArchiveError(
            f"Historical invoice archive requires schema {expected}; current schema is {version}."
        )
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    missing = sorted(_REQUIRED_TABLES - tables)
    if missing:
        raise LegacyInvoiceArchiveError(
            "Historical invoice archive is missing required tables: "
            + ", ".join(missing)
        )


def _legacy_sale(conn: sqlite3.Connection, sale_id: str):
    row = conn.execute(
        """SELECT *
           FROM sales
           WHERE id=?
             AND status IN ('FINALIZED','CANCELLED')
             AND distributor_attribution_status='LEGACY_UNASSIGNED'
             AND distributor_id IS NULL""",
        (sale_id,),
    ).fetchone()
    if row is None:
        raise ValueError(
            "Historical invoice not found, not finalized, or not marked Legacy / Unassigned."
        )
    return dict(row)


def _warnings_for_row(row: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    if int(row.get("item_count") or 0) == 0:
        warnings.append("Invoice has no preserved product lines.")
    if int(row.get("financial_line_count") or 0) != int(row.get("item_count") or 0):
        warnings.append("Collective line-financial mirror is incomplete.")
    if int(row.get("investor_allocation_count") or 0) == 0 and int(row.get("item_count") or 0) > 0:
        warnings.append("No original investor sale allocations were found.")
    if int(row.get("investor_allocation_count") or 0) != int(row.get("mirror_allocation_count") or 0):
        warnings.append("Collective line-financial mirrors do not preserve the original investor allocation count.")
    for legacy_key, mirror_key, label in (
        ("legacy_discount_paisa", "mirror_discount_paisa", "invoice discount allocation"),
        ("legacy_revenue_paisa", "mirror_revenue_paisa", "net sales revenue"),
        ("legacy_cogs_paisa", "mirror_cogs_paisa", "FIFO cost"),
    ):
        if int(row.get(legacy_key) or 0) != int(row.get(mirror_key) or 0):
            warnings.append(f"Original investor allocations do not match the collective {label} mirror.")
    if int(row.get("legacy_fifo_count") or 0) != int(row.get("mirror_fifo_count") or 0):
        warnings.append("Original FIFO consumption count does not match the collective FIFO mirror.")
    if int(row.get("legacy_return_line_count") or 0) != int(row.get("mirror_return_line_count") or 0):
        warnings.append("Original sales return lines do not match the collective return mirror.")
    if int(row.get("legacy_credit_line_count") or 0) != int(row.get("mirror_credit_line_count") or 0):
        warnings.append("Original credit note lines do not match the collective credit-note mirror.")
    if int(row.get("investor_balance_count") or 0) == 0:
        warnings.append("No original investor invoice-balance rows were found.")
    if int(row.get("legacy_balance_row_count") or 0) != int(row.get("investor_balance_count") or 0):
        warnings.append("Collective mirror does not preserve the original investor balance row count.")
    if row.get("net_receivable_paisa") is None:
        warnings.append("Collective invoice balance mirror is missing.")
    else:
        net = int(row["net_receivable_paisa"])
        paid = int(row["paid_paisa"] or 0)
        outstanding = int(row["outstanding_paisa"] or 0)
        if paid + outstanding != net:
            warnings.append("Collective invoice balance arithmetic does not reconcile.")
        if row["status"] == "FINALIZED" and net != int(row["grand_total_paisa"]):
            warnings.append("Historical receivable does not match the original invoice total.")
    if int(row.get("investor_balance_count") or 0) > 0 and row.get("net_receivable_paisa") is not None:
        if (
            int(row.get("investor_net_paisa") or 0) != int(row["net_receivable_paisa"])
            or int(row.get("investor_paid_paisa") or 0) != int(row["paid_paisa"] or 0)
            or int(row.get("investor_outstanding_paisa") or 0) != int(row["outstanding_paisa"] or 0)
        ):
            warnings.append("Investor balances do not match the collective historical balance mirror.")
    if int(row.get("payment_allocated_paisa") or 0) != int(row.get("paid_paisa") or 0):
        warnings.append("Payment-to-invoice allocations do not match the historical paid balance.")
    if int(row.get("payment_investor_split_paisa") or 0) != int(row.get("payment_allocated_paisa") or 0):
        warnings.append("Investor-level payment splits do not match the payment-to-invoice allocations.")
    if int(row.get("legacy_discount_paisa") or 0) != int(row.get("invoice_discount_total_paisa") or 0):
        warnings.append("Original investor invoice-discount allocations do not match the invoice discount total.")
    if int(row.get("legacy_revenue_paisa") or 0) != int(row.get("taxable_amount_paisa") or 0):
        warnings.append("Original investor net revenue does not match the invoice taxable amount.")
    if int(row.get("legacy_cogs_paisa") or 0) != int(row.get("legacy_fifo_cost_paisa") or 0):
        warnings.append("Original investor COGS does not match the original FIFO consumption cost.")
    if int(row.get("mirror_cogs_paisa") or 0) != int(row.get("mirror_fifo_cost_paisa") or 0):
        warnings.append("Collective COGS does not match the mirrored FIFO consumption cost.")
    if int(row.get("gross_lines_paisa") or 0) != int(row["subtotal_paisa"]):
        warnings.append("Product line gross totals do not match the original invoice subtotal.")
    if int(row.get("item_discounts_paisa") or 0) != int(row["item_discount_total_paisa"]):
        warnings.append("Product line discounts do not match the original invoice discount total.")
    return warnings


def list_legacy_invoices(
    conn: sqlite3.Connection,
    *,
    search: str = "",
    limit: int = 500,
) -> list[dict[str, Any]]:
    """List historical investor-linked invoices without changing any records."""
    _require_archive_schema(conn)
    limit = max(1, min(int(limit), 2000))
    term = str(search or "").strip()
    where_search = ""
    params: list[Any] = []
    if term:
        like = f"%{term}%"
        where_search = """
          AND (s.invoice_number LIKE ?
               OR COALESCE(s.customer_name_snapshot,'') LIKE ?
               OR COALESCE(s.customer_shop_snapshot,'') LIKE ?
               OR COALESCE(s.customer_phone_snapshot,'') LIKE ?)
        """
        params.extend((like, like, like, like))
    params.append(limit)

    rows = conn.execute(
        f"""SELECT
                s.id, s.invoice_number, s.actual_sale_date, s.entry_timestamp,
                s.sale_type, s.customer_name_snapshot, s.customer_shop_snapshot,
                s.customer_phone_snapshot, s.grand_total_paisa, s.status,
                s.subtotal_paisa, s.item_discount_total_paisa,
                s.invoice_discount_total_paisa, s.taxable_amount_paisa,
                s.tax_percentage, s.tax_amount_paisa, s.remarks,
                s.distributor_attribution_status,
                b.net_receivable_paisa,
                COALESCE(b.amount_paid_paisa,0) AS paid_paisa,
                COALESCE(b.outstanding_amount_paisa,0) AS outstanding_paisa,
                COALESCE(b.legacy_balance_row_count,0) AS legacy_balance_row_count,
                (SELECT COUNT(*) FROM sale_items si WHERE si.sale_id=s.id) AS item_count,
                (SELECT COUNT(*) FROM sale_items si
                   JOIN collective_sale_item_financials f ON f.sale_item_id=si.id
                 WHERE si.sale_id=s.id) AS financial_line_count,
                (SELECT COUNT(*) FROM sale_allocations sa
                   JOIN sale_items si ON si.id=sa.sale_item_id
                 WHERE si.sale_id=s.id) AS investor_allocation_count,
                (SELECT COALESCE(SUM(f.legacy_allocation_count),0)
                   FROM collective_sale_item_financials f
                   JOIN sale_items si ON si.id=f.sale_item_id
                 WHERE si.sale_id=s.id) AS mirror_allocation_count,
                (SELECT COALESCE(SUM(sa.allocated_invoice_discount_paisa),0)
                   FROM sale_allocations sa JOIN sale_items si ON si.id=sa.sale_item_id
                 WHERE si.sale_id=s.id) AS legacy_discount_paisa,
                (SELECT COALESCE(SUM(sa.net_sales_revenue_paisa),0)
                   FROM sale_allocations sa JOIN sale_items si ON si.id=sa.sale_item_id
                 WHERE si.sale_id=s.id) AS legacy_revenue_paisa,
                (SELECT COALESCE(SUM(sa.fifo_cogs_paisa),0)
                   FROM sale_allocations sa JOIN sale_items si ON si.id=sa.sale_item_id
                 WHERE si.sale_id=s.id) AS legacy_cogs_paisa,
                (SELECT COALESCE(SUM(f.allocated_invoice_discount_paisa),0)
                   FROM collective_sale_item_financials f JOIN sale_items si ON si.id=f.sale_item_id
                 WHERE si.sale_id=s.id) AS mirror_discount_paisa,
                (SELECT COALESCE(SUM(f.net_sales_revenue_paisa),0)
                   FROM collective_sale_item_financials f JOIN sale_items si ON si.id=f.sale_item_id
                 WHERE si.sale_id=s.id) AS mirror_revenue_paisa,
                (SELECT COALESCE(SUM(f.fifo_cogs_paisa),0)
                   FROM collective_sale_item_financials f JOIN sale_items si ON si.id=f.sale_item_id
                 WHERE si.sale_id=s.id) AS mirror_cogs_paisa,
                (SELECT COUNT(*) FROM fifo_consumptions fc
                   JOIN sale_allocations sa ON sa.id=fc.sale_allocation_id
                   JOIN sale_items si ON si.id=sa.sale_item_id
                 WHERE si.sale_id=s.id) AS legacy_fifo_count,
                (SELECT COUNT(*) FROM collective_fifo_consumptions fc
                   JOIN sale_items si ON si.id=fc.sale_item_id
                 WHERE si.sale_id=s.id) AS mirror_fifo_count,
                (SELECT COALESCE(SUM(fc.total_cost_paisa),0)
                   FROM fifo_consumptions fc
                   JOIN sale_allocations sa ON sa.id=fc.sale_allocation_id
                   JOIN sale_items si ON si.id=sa.sale_item_id
                 WHERE si.sale_id=s.id) AS legacy_fifo_cost_paisa,
                (SELECT COALESCE(SUM(fc.total_cost_paisa),0)
                   FROM collective_fifo_consumptions fc
                   JOIN sale_items si ON si.id=fc.sale_item_id
                 WHERE si.sale_id=s.id) AS mirror_fifo_cost_paisa,
                (SELECT COUNT(*) FROM sales_return_lines srl
                   JOIN sales_returns sr ON sr.id=srl.sales_return_id
                 WHERE sr.original_sale_id=s.id) AS legacy_return_line_count,
                (SELECT COUNT(*) FROM collective_sales_return_lines csrl
                   JOIN sales_returns sr ON sr.id=csrl.sales_return_id
                 WHERE sr.original_sale_id=s.id) AS mirror_return_line_count,
                (SELECT COUNT(*) FROM credit_note_lines cnl
                   JOIN credit_notes cn ON cn.id=cnl.credit_note_id
                 WHERE cn.original_sale_id=s.id) AS legacy_credit_line_count,
                (SELECT COUNT(*) FROM collective_credit_note_lines ccnl
                   JOIN credit_notes cn ON cn.id=ccnl.credit_note_id
                 WHERE cn.original_sale_id=s.id) AS mirror_credit_line_count,
                (SELECT COUNT(*) FROM invoice_investor_balances iib
                 WHERE iib.sale_id=s.id) AS investor_balance_count,
                (SELECT COALESCE(SUM(net_receivable_paisa),0)
                   FROM invoice_investor_balances iib WHERE iib.sale_id=s.id) AS investor_net_paisa,
                (SELECT COALESCE(SUM(amount_paid_paisa),0)
                   FROM invoice_investor_balances iib WHERE iib.sale_id=s.id) AS investor_paid_paisa,
                (SELECT COALESCE(SUM(outstanding_amount_paisa),0)
                   FROM invoice_investor_balances iib WHERE iib.sale_id=s.id) AS investor_outstanding_paisa,
                (SELECT COALESCE(SUM(amount_allocated_paisa),0)
                   FROM payment_invoice_allocations pia WHERE pia.sale_id=s.id) AS payment_allocated_paisa,
                (SELECT COALESCE(SUM(piaa.amount_allocated_paisa),0)
                   FROM payment_investor_allocations piaa
                   JOIN payment_invoice_allocations pia ON pia.id=piaa.payment_invoice_allocation_id
                 WHERE pia.sale_id=s.id) AS payment_investor_split_paisa,
                (SELECT COUNT(*) FROM payment_invoice_allocations pia
                   WHERE pia.sale_id=s.id) AS payment_count,
                (SELECT COUNT(*) FROM sales_returns sr WHERE sr.original_sale_id=s.id) AS return_count,
                (SELECT COUNT(*) FROM credit_notes cn WHERE cn.original_sale_id=s.id) AS credit_note_count,
                (SELECT COALESCE(SUM(gross_amount_paisa),0)
                   FROM sale_items si WHERE si.sale_id=s.id) AS gross_lines_paisa,
                (SELECT COALESCE(SUM(item_discount_amount_paisa),0)
                   FROM sale_items si WHERE si.sale_id=s.id) AS item_discounts_paisa
           FROM sales s
           LEFT JOIN collective_invoice_balances b ON b.sale_id=s.id
           WHERE s.status IN ('FINALIZED','CANCELLED')
             AND s.distributor_attribution_status='LEGACY_UNASSIGNED'
             AND s.distributor_id IS NULL
             {where_search}
           ORDER BY s.actual_sale_date DESC, s.entry_timestamp DESC, s.invoice_number DESC
           LIMIT ?""",
        params,
    ).fetchall()

    result = []
    for record in rows:
        row = dict(record)
        warnings = _warnings_for_row(row)
        row["archive_warnings"] = warnings
        row["archive_status"] = "REVIEW REQUIRED" if warnings else "OK"
        result.append(row)
    return result


def legacy_invoice_detail(conn: sqlite3.Connection, sale_id: str) -> dict[str, Any]:
    """Return full historical invoice evidence, including investor/payment splits."""
    _require_archive_schema(conn)
    sale = _legacy_sale(conn, sale_id)

    items = [
        dict(row)
        for row in conn.execute(
            """SELECT si.*,
                      f.allocated_invoice_discount_paisa,
                      f.net_sales_revenue_paisa,
                      f.fifo_cogs_paisa,
                      f.legacy_allocation_count
               FROM sale_items si
               LEFT JOIN collective_sale_item_financials f ON f.sale_item_id=si.id
               WHERE si.sale_id=?
               ORDER BY si.rowid""",
            (sale_id,),
        )
    ]

    investor_allocations = [
        dict(row)
        for row in conn.execute(
            """SELECT si.id AS sale_item_id, si.product_name_snapshot,
                      si.sku_snapshot, sa.id AS allocation_id,
                      i.id AS investor_id, i.investor_code, i.full_name AS investor_name,
                      sa.quantity, sa.allocated_invoice_discount_paisa,
                      sa.net_sales_revenue_paisa, sa.fifo_cogs_paisa,
                      sa.investor_consent_confirmed, sa.created_at
               FROM sale_allocations sa
               JOIN sale_items si ON si.id=sa.sale_item_id
               JOIN investors i ON i.id=sa.investor_id
               WHERE si.sale_id=?
               ORDER BY si.rowid, i.full_name COLLATE NOCASE, sa.id""",
            (sale_id,),
        )
    ]

    investor_balances = [
        dict(row)
        for row in conn.execute(
            """SELECT iib.id, i.investor_code, i.full_name AS investor_name,
                      iib.net_receivable_paisa, iib.amount_paid_paisa,
                      iib.outstanding_amount_paisa
               FROM invoice_investor_balances iib
               JOIN investors i ON i.id=iib.investor_id
               WHERE iib.sale_id=?
               ORDER BY i.full_name COLLATE NOCASE, iib.id""",
            (sale_id,),
        )
    ]

    payments = [
        dict(row)
        for row in conn.execute(
            """SELECT cp.id AS payment_id, cp.payment_date, cp.amount_paisa,
                      cp.allocation_status, cp.payment_method, cp.other_method_name,
                      cp.reference_number, cp.remarks AS payment_remarks,
                      cp.created_at, pia.id AS invoice_allocation_id,
                      pia.amount_allocated_paisa
               FROM payment_invoice_allocations pia
               JOIN customer_payments cp ON cp.id=pia.payment_id
               WHERE pia.sale_id=?
               ORDER BY cp.payment_date, cp.created_at, cp.id""",
            (sale_id,),
        )
    ]

    payment_investor_allocations = [
        dict(row)
        for row in conn.execute(
            """SELECT pia.id AS invoice_allocation_id, cp.payment_date,
                      i.investor_code, i.full_name AS investor_name,
                      piaa.amount_allocated_paisa
               FROM payment_invoice_allocations pia
               JOIN customer_payments cp ON cp.id=pia.payment_id
               JOIN payment_investor_allocations piaa
                 ON piaa.payment_invoice_allocation_id=pia.id
               JOIN investors i ON i.id=piaa.investor_id
               WHERE pia.sale_id=?
               ORDER BY cp.payment_date, i.full_name COLLATE NOCASE""",
            (sale_id,),
        )
    ]

    returns = [
        dict(row)
        for row in conn.execute(
            """SELECT sr.id AS return_id, sr.return_reference, sr.return_date,
                      sr.return_reason, sr.remarks AS return_remarks,
                      srl.id AS return_line_id, si.product_name_snapshot,
                      si.sku_snapshot, i.investor_code, i.full_name AS investor_name,
                      srl.quantity_returned, srl.product_condition,
                      srl.unit_cost_paisa, srl.returned_cost_paisa,
                      srl.cost_trace_status
               FROM sales_returns sr
               LEFT JOIN sales_return_lines srl ON srl.sales_return_id=sr.id
               LEFT JOIN sale_items si ON si.id=srl.sale_item_id
               LEFT JOIN investors i ON i.id=srl.investor_id
               WHERE sr.original_sale_id=?
               ORDER BY sr.return_date, sr.created_at, srl.created_at, srl.id""",
            (sale_id,),
        )
    ]

    credit_notes = [
        dict(row)
        for row in conn.execute(
            """SELECT cn.id AS credit_note_id, cn.credit_note_number,
                      cn.issue_date, cn.reason, cn.total_amount_paisa,
                      cnl.id AS credit_note_line_id,
                      si.product_name_snapshot, si.sku_snapshot,
                      i.investor_code, i.full_name AS investor_name,
                      cnl.quantity, cnl.amount_paisa,
                      cnl.attribution_status
               FROM credit_notes cn
               LEFT JOIN credit_note_lines cnl ON cnl.credit_note_id=cn.id
               LEFT JOIN sale_items si ON si.id=cnl.sale_item_id
               LEFT JOIN investors i ON i.id=cnl.investor_id
               WHERE cn.original_sale_id=?
               ORDER BY cn.issue_date, cn.created_at, cn.credit_note_number,
                        cnl.id""",
            (sale_id,),
        )
    ]

    fifo_consumptions = [
        dict(row)
        for row in conn.execute(
            """SELECT si.id AS sale_item_id, si.product_name_snapshot,
                      si.sku_snapshot, sa.investor_code, sa.investor_name,
                      fc.quantity_consumed, fc.unit_cost_paisa,
                      fc.total_cost_paisa, b.source_reference,
                      fc.legacy_sale_allocation_id
               FROM collective_fifo_consumptions fc
               JOIN sale_items si ON si.id=fc.sale_item_id
               LEFT JOIN sale_allocations legacy_sa
                 ON legacy_sa.id=fc.legacy_sale_allocation_id
               LEFT JOIN investors i ON i.id=legacy_sa.investor_id
               LEFT JOIN collective_inventory_batches b ON b.id=fc.inventory_batch_id
               LEFT JOIN (
                   SELECT sa2.id AS allocation_id, i2.investor_code, i2.full_name AS investor_name
                   FROM sale_allocations sa2
                   JOIN investors i2 ON i2.id=sa2.investor_id
               ) sa ON sa.allocation_id=fc.legacy_sale_allocation_id
               WHERE si.sale_id=?
               ORDER BY si.rowid, fc.rowid""",
            (sale_id,),
        )
    ]

    cancellation = conn.execute(
        """SELECT cancellation_date, reason, created_at
           FROM invoice_cancellations WHERE sale_id=?""",
        (sale_id,),
    ).fetchone()

    balance_row = conn.execute(
        """SELECT net_receivable_paisa, amount_paid_paisa,
                  outstanding_amount_paisa, legacy_balance_row_count
           FROM collective_invoice_balances WHERE sale_id=?""",
        (sale_id,),
    ).fetchone()
    balance = dict(balance_row) if balance_row else None

    # Reuse the same reconciliation summary as the archive list, then attach
    # the detailed rows. This remains SELECT-only.
    summary = next(
        (
            row for row in list_legacy_invoices(
                conn, search=sale["invoice_number"], limit=2000
            )
            if row["id"] == sale_id
        ),
        None,
    )
    if summary is None:
        raise ValueError("Historical invoice is no longer available in the legacy archive.")

    return {
        "sale": sale,
        "balance": balance,
        "archive_status": summary["archive_status"],
        "archive_warnings": summary["archive_warnings"],
        "summary": summary,
        "items": items,
        "investor_allocations": investor_allocations,
        "investor_balances": investor_balances,
        "payments": payments,
        "payment_investor_allocations": payment_investor_allocations,
        "returns": returns,
        "credit_notes": credit_notes,
        "fifo_consumptions": fifo_consumptions,
        "cancellation": dict(cancellation) if cancellation else None,
    }
