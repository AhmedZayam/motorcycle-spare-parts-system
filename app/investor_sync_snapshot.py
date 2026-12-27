"""SRS 3.3/20: construct minimized, read-only investor-specific cloud snapshots.

No password hashes, phone numbers, addresses, expense lines, activity logs,
raw outbox payloads, or other investors' private records leave the laptop.
The receiver stores snapshots but exposes no investor-facing read API yet.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from .valuation import snapshot as stock_snapshot, quantity_text
from .sales_reporting import sales_snapshot
from .purchase_factory import factory_summary


def qty_string(number):
    return quantity_text(Decimal(str(number or 0)))


def _money_sum(conn, sql: str, parameters=()):
    return int(conn.execute(sql, parameters).fetchone()[0] or 0)


def collect_investor_snapshots(conn):
    """Build investor-scoped payloads in the caller's SQLite read transaction.

    A single original invoice may belong to multiple investors; item sales,
    invoice receivables and receipts must never be duplicated by joins.
    """
    stock = stock_snapshot(conn)  # Reject stock/FIFO inconsistencies before upload.
    financial = sales_snapshot(conn)
    owners = {r['id']: r for r in financial['investors']}
    factory = factory_summary(conn)
    factory_safe = {key: int(value) if isinstance(value, int) else value
                    for key, value in factory.items() if key in {
                        'gross_purchase_value_paisa', 'purchase_returns_paisa',
                        'net_purchase_value_paisa', 'total_factory_payments_paisa',
                        'remaining_to_pay_paisa', 'factory_credit_paisa'}}
    # Never transmit the full view indiscriminately; explicitly allow names only.
    if not factory_safe:
        # The schema view has fixed names, but fail closed if it is changed.
        raise ValueError('Factory summary columns have changed; synchronization is blocked.')
    snapshots = []
    for investor in conn.execute('SELECT id,investor_code,full_name,is_active FROM investors ORDER BY id'):
        ident = investor['id']
        profit = owners.get(ident)
        if profit is None:
            raise ValueError('Investor gross-profit summary is missing; synchronization blocked.')
        inventory = [
            {'sku': p['sku'], 'product_name': p['product_name'], 'unit': p['unit'],
             'available_qty': qty_string(p['available']), 'defective_qty': qty_string(p['defective']),
             'stock_value_paisa': int(p['value_paisa'])}
            for p in stock['products_by_investor'].get(ident, [])
        ]
        stock_value = sum(p['stock_value_paisa'] for p in inventory)
        available = sum((Decimal(p['available_qty']) for p in inventory), Decimal('0'))
        defective = sum((Decimal(p['defective_qty']) for p in inventory), Decimal('0'))
        purchased = _money_sum(conn, 'SELECT COALESCE(SUM(line_total_paisa),0) FROM purchase_lines WHERE investor_id=?', (ident,))
        purchase_returned = _money_sum(conn,
            'SELECT COALESCE(SUM(line_total_paisa),0) FROM purchase_return_lines WHERE investor_id=?', (ident,))
        invoice_rows = [dict(r) for r in conn.execute('''
            SELECT s.invoice_number,s.actual_sale_date,COALESCE(s.customer_shop_snapshot,
              s.customer_name_snapshot, 'Walk-in customer') AS customer,
              b.net_receivable_paisa,b.amount_paid_paisa,b.outstanding_amount_paisa
            FROM invoice_investor_balances b JOIN sales s ON s.id=b.sale_id
            WHERE b.investor_id=? AND s.status='FINALIZED'
            ORDER BY s.actual_sale_date DESC,s.invoice_number DESC
            LIMIT 100''',(ident,))]
        outstanding = _money_sum(conn, '''
            SELECT COALESCE(SUM(b.outstanding_amount_paisa),0)
            FROM invoice_investor_balances b JOIN sales s ON s.id=b.sale_id
            WHERE b.investor_id=? AND s.status='FINALIZED' ''',(ident,))
        collected = _money_sum(conn, '''
            SELECT COALESCE(SUM(b.amount_paid_paisa),0)
            FROM invoice_investor_balances b JOIN sales s ON s.id=b.sale_id
            WHERE b.investor_id=? AND s.status='FINALIZED' ''',(ident,))
        # Base monthly revenue by actual sale date. Label BEFORE CREDIT NOTES
        # because a credit note can be issued on a different accounting date.
        monthly = [dict(r) for r in conn.execute('''
            SELECT substr(s.actual_sale_date,1,7) month,
              COUNT(DISTINCT s.id) invoice_count,
              SUM(sa.net_sales_revenue_paisa) allocated_sales_before_credits_paisa
            FROM sale_allocations sa JOIN sale_items si ON si.id=sa.sale_item_id
            JOIN sales s ON s.id=si.sale_id
            WHERE sa.investor_id=? AND s.status='FINALIZED'
            GROUP BY substr(s.actual_sale_date,1,7)
            ORDER BY month DESC LIMIT 24''',(ident,))]
        recent_sales = [dict(r) for r in conn.execute('''
            SELECT s.invoice_number,s.actual_sale_date,
             COALESCE(s.customer_shop_snapshot,s.customer_name_snapshot,'Walk-in customer') customer,
             si.sku_snapshot sku,si.product_name_snapshot product,
             sa.quantity,sa.net_sales_revenue_paisa
            FROM sale_allocations sa JOIN sale_items si ON si.id=sa.sale_item_id
            JOIN sales s ON s.id=si.sale_id
            WHERE sa.investor_id=? AND s.status='FINALIZED'
            ORDER BY s.entry_timestamp DESC,sa.id DESC LIMIT 50''',(ident,))]
        for row in recent_sales:
            row['quantity'] = qty_string(row['quantity'])
        snapshot = {
            'investor_id': ident,
            'investor_code': investor['investor_code'],
            'investor_name': investor['full_name'],
            'is_active': bool(investor['is_active']),
            'metrics': {
                'stock_value_paisa': stock_value,
                'available_qty': qty_string(available), 'defective_qty': qty_string(defective),
                'purchase_value_paisa': purchased,
                'purchase_returns_paisa': purchase_returned,
                'net_purchase_value_paisa': purchased - purchase_returned,
                'sales_revenue_after_credits_paisa': int(profit['net_sales_paisa']),
                'fifo_cogs_paisa': int(profit['fifo_cogs_paisa']),
                'gross_profit_paisa': int(profit['gross_profit_paisa']),
                'customer_outstanding_paisa': outstanding,
                'customer_collected_paisa': collected,
                'quantity_sold': qty_string(profit['quantity_sold']),
            },
            'inventory': inventory,
            'recent_invoice_receivables': invoice_rows,
            'monthly_sales_before_credits': monthly,
            'recent_sales': recent_sales,
        }
        snapshots.append(snapshot)
    # SRS 20.3: collective factory figures deliberately shared with all investors.
    return {'schema_version': 1,
            'generated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'investors': snapshots,
            'collective_factory': factory_safe}
