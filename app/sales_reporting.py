"""Read-only, all-time shop sales, quantity and investor-profit reporting.

All monetary values are integer paisa. Tax is excluded from net sales revenue
and gross profit. Cancelled invoices are excluded, and investor profit uses the
v1.1 view to account for credit notes and traceable returns.
"""
from __future__ import annotations

from decimal import Decimal


def _qty(value):
    return Decimal(str(value or '0'))


def quantity_label(value):
    q = _qty(value)
    return format(q, 'f').rstrip('0').rstrip('.') if '.' in format(q, 'f') else format(q, 'f')


def sales_snapshot(conn):
    header = conn.execute('''
        SELECT COUNT(*) invoice_count,
               COALESCE(SUM(subtotal_paisa), 0) gross_sales_paisa,
               COALESCE(SUM(item_discount_total_paisa), 0) product_discounts_paisa,
               COALESCE(SUM(invoice_discount_total_paisa), 0) invoice_discounts_paisa,
               COALESCE(SUM(taxable_amount_paisa), 0) net_sales_before_credits_paisa,
               COALESCE(SUM(tax_amount_paisa), 0) tax_collected_paisa,
               COALESCE(SUM(grand_total_paisa), 0) invoiced_total_paisa
        FROM sales WHERE status='FINALIZED'
    ''').fetchone()
    sale_items=list(conn.execute("""SELECT si.product_id,si.quantity
        FROM sale_items si JOIN sales s ON s.id=si.sale_id
        WHERE s.status='FINALIZED'"""))
    quantity_sold=sum((_qty(row['quantity']) for row in sale_items),Decimal('0'))
    product_types_sold=len({row['product_id'] for row in sale_items})
    stock_rows=list(conn.execute('SELECT product_id,available_qty,defective_qty FROM inventory_balances'))
    collective_available=sum((_qty(row['available_qty']) for row in stock_rows),Decimal('0'))
    collective_defective=sum((_qty(row['defective_qty']) for row in stock_rows),Decimal('0'))
    stock_product_types=len({row['product_id'] for row in stock_rows if _qty(row['available_qty'])>0})
    owner_qty={}
    for row in conn.execute('''SELECT sa.investor_id,sa.quantity FROM sale_allocations sa
        JOIN sale_items si ON si.id=sa.sale_item_id
        JOIN sales s ON s.id=si.sale_id WHERE s.status='FINALIZED' '''):
        ident=row['investor_id']
        owner_qty[ident]=owner_qty.get(ident,Decimal('0'))+_qty(row['quantity'])
    investors = []
    for row in conn.execute('''
        SELECT i.id, i.investor_code, i.full_name, i.is_active,
               COALESCE(p.net_sales_revenue_before_credit_paisa,0) pre_credit_sales_paisa,
               COALESCE(p.credit_note_total_paisa,0) credits_paisa,
               COALESCE(p.adjusted_net_sales_revenue_paisa,0) net_sales_paisa,
               -- The v1.1 legacy view includes *all* good physical returns in
               -- cost-of-goods-sold reversals, including manual/unidentified
               -- receipts that cannot be tied to a sale. Those receipts are
               -- inventory acquisitions, NOT reversals of sold goods.
               -- Add their cost back to FIFO COGS (and subtract from profit).
               COALESCE(p.adjusted_fifo_cogs_paisa,0)
                 + COALESCE(unmatched.unmatched_good_cost_paisa,0) fifo_cogs_paisa,
               COALESCE(p.adjusted_gross_profit_paisa,0)
                 - COALESCE(unmatched.unmatched_good_cost_paisa,0) gross_profit_paisa,
               0 quantity_sold
        FROM investors i
        LEFT JOIN v_investor_sales_profit p ON p.investor_id=i.id
        LEFT JOIN (
            SELECT srl.investor_id,
                   SUM(srl.returned_cost_paisa) unmatched_good_cost_paisa
            FROM sales_return_lines srl
            JOIN sales_returns sr ON sr.id=srl.sales_return_id
            WHERE srl.product_condition='GOOD_RESELLABLE'
              AND srl.cost_trace_status IN ('SOURCE_BATCH','MANUAL_COST')
              AND (sr.original_sale_id IS NULL OR srl.sale_item_id IS NULL)
            GROUP BY srl.investor_id
        ) unmatched ON unmatched.investor_id=i.id
        ORDER BY i.investor_code COLLATE NOCASE
    '''):
        d=dict(row)
        d['quantity_sold'] = owner_qty.get(d['id'],Decimal('0'))
        investors.append(d)
    expense = int(conn.execute('SELECT COALESCE(SUM(amount_paisa),0) FROM business_expenses').fetchone()[0])
    gross_profit = sum(int(i['gross_profit_paisa']) for i in investors)
    investor_net = sum(int(i['net_sales_paisa']) for i in investors)
    credited = sum(int(i['credits_paisa']) for i in investors)
    data = dict(header)
    data.update({
        'product_lines': len(sale_items),
        'quantity_sold': quantity_sold,
        'product_types_sold': product_types_sold,
        'collective_available_qty': collective_available,
        'collective_defective_qty': collective_defective,
        'stock_product_types': stock_product_types,
        'credited_paisa': credited,
        'adjusted_net_sales_paisa': investor_net,
        'combined_gross_profit_paisa': gross_profit,
        'business_expenses_paisa': expense,
        'net_business_profit_paisa': gross_profit-expense,
        'investors': investors,
    })
    # The all-time net sales of finalised invoices reconciles to investor view
    # after credit-note attribution. Stop rather than silently display nonsense.
    if investor_net != int(header['net_sales_before_credits_paisa'])-credited:
        raise ValueError('Sales and investor-revenue ledgers do not reconcile. Review credit attribution.')
    return data


def invoice_quantities(conn, sale_ids):
    """Return (line_count, quantity) per invoice without using SKU counts."""
    ids=list(sale_ids)
    if not ids:
        return {}
    # Limit query parameters and avoid string interpolation of identifiers.
    results = {}
    for pos in range(0,len(ids),300):
        chunk=ids[pos:pos+300]
        qs=','.join('?' for _ in chunk)
        rows=conn.execute(f"""SELECT sale_id,quantity FROM sale_items
                         WHERE sale_id IN ({qs})""",chunk)
        for r in rows:
            count,qty=results.get(r['sale_id'],(0,Decimal('0')))
            results[r['sale_id']] = (count+1,qty+_qty(r['quantity']))
    return results


def discounted_line(original_price_pkr, discounted_price_pkr, qty):
    """Return precise integer-paisa (total discount, net line value).

    Both prices are per unit. Round each extended total once, consistently with
    the rest of the sales engine; never multiply binary floats.
    """
    from scripts.money import line_total_paisa
    from .sales import quantity, price_paisa
    count=quantity(qty)
    original=price_paisa(original_price_pkr,'Original selling price')
    discounted=price_paisa(discounted_price_pkr,'Discounted price')
    if discounted>original:
        raise ValueError('Discounted Price -- PKR cannot exceed the original selling price.')
    gross=line_total_paisa(count,original)
    net=line_total_paisa(count,discounted)
    return gross-net,net


def remaining_allocation(total_qty, allocations):
    """Investor allocation remaining; positive means still to assign."""
    from .sales import quantity
    total=quantity(total_qty)
    assigned=sum((quantity(v) for v in allocations),Decimal('0'))
    if assigned>total:
        raise ValueError('Assigned investor quantities exceed quantity to sell.')
    return total-assigned
