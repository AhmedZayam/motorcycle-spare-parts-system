"""SRS 18 shop daily pulse, traceable recent activity, and low-stock detail.

Read-only, local-first queries. Money is stored/returned as integer paisa;
stock quantities are Decimal to avoid binary-float surprises in the UI.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal


def _day(day):
    if day is None:
        return date.today().isoformat()
    if not isinstance(day, str) or not (len(day) == 10 and date.fromisoformat(day).isoformat() == day):
        raise ValueError('Date must be a real day in YYYY-MM-DD format.')
    return day


def daily_pulse(conn, on_date=None):
    """Today sales = actual sale date, purchases = original factory invoice date.

    Sales are the value of FINALIZED invoices, including tax. Historical
    cancellations are excluded rather than being re-recorded as daily sales.
    Purchase totals represent gross received factory-invoice lines; returns
    have their own separate register and are not falsely counted as purchases.
    """
    day = _day(on_date)
    sales = conn.execute('''
        SELECT COUNT(*) invoice_count,
               COALESCE(SUM(grand_total_paisa),0) invoiced_paisa,
               COALESCE(SUM(taxable_amount_paisa),0) net_sales_paisa
        FROM sales WHERE status='FINALIZED' AND actual_sale_date=?
    ''', (day,)).fetchone()
    purchases = conn.execute('''
        SELECT COUNT(DISTINCT pe.id) invoice_count,
               COALESCE(SUM(pl.line_total_paisa),0) purchase_value_paisa
        FROM purchase_entries pe JOIN purchase_lines pl ON pl.purchase_entry_id=pe.id
        WHERE pe.supplier_invoice_date=?
    ''', (day,)).fetchone()
    return {
        'day': day,
        'sales_invoices': int(sales['invoice_count']),
        'sales_invoiced_paisa': int(sales['invoiced_paisa']),
        'sales_net_paisa': int(sales['net_sales_paisa']),
        'purchase_invoices': int(purchases['invoice_count']),
        'purchase_value_paisa': int(purchases['purchase_value_paisa']),
    }


def recent_invoices(conn, limit=8):
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 100:
        raise ValueError('Invoice preview limit must be between 1 and 100.')
    return [dict(row) for row in conn.execute('''
        SELECT s.invoice_number, s.actual_sale_date, s.entry_timestamp,
               COALESCE(NULLIF(s.customer_shop_snapshot,''),
                        NULLIF(s.customer_name_snapshot,''), 'Walk-in customer') customer,
               s.grand_total_paisa, s.status
        FROM sales s
        ORDER BY s.entry_timestamp DESC, s.invoice_number DESC
        LIMIT ?
    ''', (limit,))]


def recent_transactions(conn, limit=10):
    """Recent real business events, independent of 60-day disposable audit logs."""
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 100:
        raise ValueError('Transaction preview limit must be between 1 and 100.')
    return [dict(row) for row in conn.execute('''
        SELECT event_time, action, reference, detail FROM (
            SELECT entry_timestamp event_time, 'Invoice' action,
                   invoice_number reference,
                   COALESCE(NULLIF(customer_shop_snapshot,''),
                            NULLIF(customer_name_snapshot,''),'Walk-in customer') detail
            FROM sales
            UNION ALL
            SELECT entry_timestamp, 'Incoming stock', supplier_invoice_number,
                   COALESCE((SELECT supplier_name FROM suppliers WHERE id=pe.supplier_id), 'Factory invoice')
            FROM purchase_entries pe
            UNION ALL
            SELECT created_at, 'Customer payment', id,
                   COALESCE(NULLIF(remarks,''),payment_method,'Customer payment')
            FROM customer_payments
            UNION ALL
            SELECT created_at, 'Sales return', return_reference,
                   COALESCE(NULLIF(return_reason,''),'Sales return')
            FROM sales_returns
            UNION ALL
            SELECT created_at, 'Factory return', return_reference,
                   COALESCE(NULLIF(reason,''),'Factory return')
            FROM purchase_returns
            UNION ALL
            SELECT created_at, 'Stock adjustment', id,
                   COALESCE(NULLIF(reason,''),'Stock correction')
            FROM stock_adjustments
            UNION ALL
            SELECT created_at, 'Factory payment', id,
                   COALESCE(NULLIF(remarks,''),'Factory payment')
            FROM supplier_payments
            UNION ALL
            SELECT created_at, 'Expense', id,
                   COALESCE(NULLIF(description,''),'Business expense')
            FROM business_expenses
            UNION ALL
            SELECT created_at, 'Credit note', credit_note_number,
                   COALESCE(NULLIF(reason,''),'Credit note')
            FROM credit_notes
            UNION ALL
            SELECT created_at, 'Invoice cancellation', sale_id,
                   COALESCE(NULLIF(reason,''),'Invoice cancelled')
            FROM invoice_cancellations
        )
        ORDER BY event_time DESC, action, reference DESC
        LIMIT ?
    ''', (limit,))]


def _qty(x):
    return Decimal(str(x if x is not None else '0'))


def low_stock_details(conn):
    """Two separate warnings; don't duplicate stock over compatible models.

    Collective warnings cover all active products with a configured threshold,
    including products with zero stock. Investor warnings cover active owners
    with an inventory balance row (including zero after selling out), but not
    unrelated investors who never carried a particular product.
    """
    products = [dict(row) for row in conn.execute('''
        SELECT id,sku,product_name,unit_name,minimum_stock_qty
        FROM products WHERE is_active=1 AND minimum_stock_qty>0
        ORDER BY sku COLLATE NOCASE, product_name COLLATE NOCASE
    ''')]
    balances = {}
    all_stock = {}
    owners = {}
    for row in conn.execute('''
        SELECT b.product_id,b.investor_id,b.available_qty,
               i.investor_code, i.full_name, i.is_active
        FROM inventory_balances b JOIN investors i ON i.id=b.investor_id
    '''):
        key = (row['product_id'], row['investor_id'])
        all_stock[key] = _qty(row['available_qty'])
        if row['is_active']:
            balances[key] = _qty(row['available_qty'])
            owners[key] = (row['investor_code'], row['full_name'])
    collective = []
    per_investor = []
    for p in products:
        minimum = _qty(p['minimum_stock_qty'])
        total = sum((v for (product,_),v in all_stock.items() if product==p['id']), Decimal(0))
        common = {'sku':p['sku'],'product_name':p['product_name'], 'unit':p['unit_name'],
                  'minimum':minimum}
        if total < minimum:
            collective.append({**common, 'available': total, 'shortage': minimum-total})
        for (product,investor), available in balances.items():
            if product==p['id'] and available < minimum:
                code,name = owners[(product,investor)]
                per_investor.append({**common, 'available':available,
                    'shortage': minimum-available, 'investor_code':code,
                    'investor_name':name,'investor_id':investor})
    per_investor.sort(key=lambda a:(a['sku'].casefold(),a['investor_code'].casefold()))
    return {'collective':collective, 'investors':per_investor}
