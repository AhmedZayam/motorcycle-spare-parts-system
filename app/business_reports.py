"""SRS 19: read-only shop reports, correctly filtered on source transaction dates.

All money fields are integer paisa; no write SQL.  FIFO profit uses the same
accounting rules as Phase 3.3.1: sale allocations less investor-attributed credit
notes and cost reversals ONLY for linked, traceable good returns.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from .valuation import snapshot as valuation_snapshot
from .expenses import _filters as expense_filters
from .expense_ownership_schema import EXPENSE_SCOPE_ALL, EXPENSE_SCOPE_COLLECTIVE


# Standard units can be stored in either singular or plural form.
UNIT_PLURALS = {
    "piece": "pieces", "pair": "pairs", "set": "sets", "box": "boxes",
    "pack": "packs", "carton": "cartons", "unit": "units",
}


@dataclass(frozen=True)
class Column:
    key: str
    title: str
    kind: str = 'text'  # 'text', 'money', 'qty', 'count', 'unit_qty'


@dataclass
class Report:
    key: str
    title: str
    columns: tuple[Column, ...]
    rows: list[dict]
    note: str
    filters: dict
    generated_at: str
    company: str
    totals: dict
    company_details: tuple[str, ...] = ()


REPORTS = {
    'stock': 'Collective Stock Valuation',
    'investor_stock': 'Investor-wise Stock Valuation',
    'purchases': 'Incoming Stock / Purchases',
    'sales': 'Sales by Invoice, Product & Investor',
    'fifo_profit': 'Actual Purchase Cost & Gross Profit Activity',
    'customer_ledger': 'Customer Invoice & Payment Ledger',
    'factory': 'Collective Factory Register',
    'sales_returns': 'Sales Returns',
    'purchase_returns': 'Purchase Returns',
    'adjustments': 'Stock Adjustment Audit',
    'expenses': 'Business Expenses',
    'net_profit': 'Collective Net Business Profit',
}

# Only filters with a meaningful accounting interpretation can be selected.
FILTERS = {
    'stock': ('investor_id', 'product_id', 'model_id'),
    'investor_stock': ('investor_id', 'product_id', 'model_id'),
    'purchases': ('date', 'investor_id', 'product_id', 'model_id', 'supplier_id'),
    'sales': ('date', 'investor_id', 'product_id', 'model_id', 'customer_id'),
    'fifo_profit': ('date', 'investor_id', 'product_id', 'model_id', 'customer_id'),
    'customer_ledger': ('date', 'investor_id', 'customer_id'),
    'factory': ('date', 'supplier_id'),
    'sales_returns': ('date', 'investor_id', 'product_id', 'model_id', 'customer_id'),
    'purchase_returns': ('date', 'investor_id', 'product_id', 'model_id', 'supplier_id'),
    'adjustments': ('date', 'investor_id', 'product_id', 'model_id'),
    'expenses': ('date', 'investor_id'),
    'net_profit': ('date',),
}


def c(key, title, kind='text'):
    return Column(key, title, kind)


COLUMNS = {
    'stock': (c('sku','SKU'),c('product','Product'),c('unit','Unit'),c('available','Available','qty'),c('defective','Defective','qty'),c('value_paisa','Actual purchase cost','money'),c('models','Compatible motorcycles')),
    'investor_stock': (c('investor','Investor'),c('sku','SKU'),c('product','Product'),c('unit','Unit'),c('available','Available','qty'),c('defective','Defective','qty'),c('value_paisa','Actual purchase cost','money'),c('models','Compatible motorcycles')),
    'purchases': (c('date','Invoice date'),c('reference','Factory invoice'),c('supplier','Factory'),c('investor','Investor'),c('sku','SKU'),c('product','Product'),c('qty','Received','qty'),c('unit','Unit'),c('unit_cost_paisa','Unit cost','money'),c('amount_paisa','Purchase value','money')),
    'sales': (c('date','Actual sale date'),c('reference','Invoice'),c('customer','Customer'),c('investor','Investor'),c('sku','SKU'),c('product','Product'),c('qty','Sold','qty'),c('unit','Unit'),c('revenue_paisa','Net revenue','money'),c('cogs_paisa','Actual purchase cost','money'),c('profit_paisa','Gross profit','money')),
    'fifo_profit': (c('date','Event date'),c('event','Event'),c('reference','Reference'),c('customer','Customer'),c('investor','Investor'),c('sku','SKU'),c('product','Product'),c('revenue_paisa','Net revenue','money'),c('cogs_paisa','Actual purchase cost','money'),c('profit_paisa','Gross profit','money')),
    'customer_ledger': (c('date','Event date'),c('customer','Customer'),c('reference','Invoice / receipt'),c('event','Event'),c('investor','Investor scope'),c('debit_paisa','Invoice debit','money'),c('credit_paisa','Payment credit','money'),c('balance_paisa','Running balance','money')),
    'factory': (c('date','Date'),c('event','Event'),c('reference','Reference'),c('supplier','Factory'),c('description','Description'),c('purchases_paisa','Received value','money'),c('returns_paisa','Returned value','money'),c('payments_paisa','Paid','money')),
    'sales_returns': (c('date','Return date'),c('reference','Return no.'),c('invoice','Original invoice'),c('customer','Customer'),c('investor','Investor'),c('sku','SKU'),c('product','Product'),c('qty','Returned','qty'),c('condition','Condition'),c('cost_paisa','Cost basis','money')),
    'purchase_returns': (c('date','Return date'),c('reference','Return no.'),c('invoice','Factory invoice'),c('supplier','Factory'),c('investor','Investor'),c('sku','SKU'),c('product','Product'),c('qty','Returned','qty'),c('amount_paisa','Return value','money')),
    'adjustments': (c('date','Timestamp'),c('reference','Adjustment ID'),c('investor','Investor'),c('sku','SKU'),c('product','Product'),c('event','Type'),c('qty','Quantity','qty'),c('cost_paisa','Cost impact','money'),c('reason','Reason')),
    'expenses': (c('date','Date'),c('category','Category'),c('description','Description'),c('amount_paisa','Amount','money'),c('method','Method'),c('remarks','Remarks'),c('owner','Expense owner')),
    'net_profit': (c('date','Event date'),c('event','Activity'),c('reference','Reference'),c('revenue_paisa','Sales/credit','money'),c('cogs_paisa','Actual purchase cost','money'),c('expense_paisa','Expense','money'),c('profit_paisa','Net profit effect','money')),
}


NOTES = {
    'stock': 'Current available stock snapshot valued at actual purchase cost (not historical). Defective stock has no value. Quantities may combine pieces, pairs and sets.',
    'investor_stock': 'Current inventory batches valued at actual purchase cost and reconciled to inventory balances. Investor ownership is never merged before valuation.',
    'purchases': 'Received stock from factory invoice records; not factory procurement. Original invoice date determines the report period.',
    'sales': 'Finalized invoices only; actual sale date, not entry date. Investor allocations after discounts, before tax. Cancelled invoices excluded.',
    'fifo_profit': 'Activity-date report: sales on actual sale dates, credits on issue dates, and linked good-return cost reversals on return dates. Unmatched manual returns are excluded. Gross profit is calculated after actual purchase cost; profit may be positive after a physical return without a credit note.',
    'customer_ledger': 'Running balance includes earlier invoices/payments even if their events are outside the visible date filter. Credit notes do NOT settle receivables. Unsaved quick-sale customers stay separate by invoice.',
    'factory': 'Collective factory entries. Payments are not matched to invoices or allocated to investors. Supplier filter shows tagged activity only; untagged payments are excluded from that filtered view.',
    'sales_returns': 'Physical stock movement only. Financial credit and refund settlement are separate operations.',
    'purchase_returns': 'Returns to factory reduce original investor-owned inventory and collective factory purchases.',
    'adjustments': 'Manual stock adjustment audit. Positive cost impact indicates stocked value; negative indicates the actual purchase cost of stock removed. Profit is not altered by these entries.',
    'expenses': 'Expenses can be Collective or assigned to one investor. All expenses remain included in collective net business profit; ownership tags do not change investor gross-profit calculations.',
    'net_profit': 'Activity-date view: net sales minus credits minus adjusted actual purchase cost minus collective expenses. Unattributed credits are included in collective profit; not allocated to individual investors.',
}


def _date(v):
    if not v:
        return ''
    if not isinstance(v,str):
        raise ValueError('Date must use YYYY-MM-DD.')
    try:
        parsed=date.fromisoformat(v)
    except ValueError as exc:
        raise ValueError('Please select a valid date with the calendar.') from exc
    if parsed.isoformat()!=v:
        raise ValueError('Please select a valid date with the calendar.')
    return v


def validate_filters(key, args):
    if key not in REPORTS:
        raise ValueError('Unknown report type.')
    allowed = FILTERS[key]
    normalized = {'date_from':_date(args.get('date_from','')) if 'date' in allowed else '',
                  'date_to':_date(args.get('date_to','')) if 'date' in allowed else ''}
    if normalized['date_from'] and normalized['date_to'] and normalized['date_from'] > normalized['date_to']:
        raise ValueError('From date must not be after To date.')
    for field in ('investor_id','product_id','model_id','customer_id','supplier_id'):
        normalized[field] = args.get(field) if field in allowed else None
    if key == 'expenses' and normalized['investor_id'] in (None, ''):
        normalized['investor_id'] = EXPENSE_SCOPE_ALL
    return normalized


def selector_lists(conn):
    """Stable IDs, inactive historical entities remain selectable."""
    queries = {
        'investor_id': "SELECT id,investor_code||' - '||full_name label FROM investors ORDER BY investor_code",
        'product_id': "SELECT id,sku||' - '||product_name label FROM products ORDER BY sku",
        'model_id': "SELECT id,TRIM(COALESCE(make_name,'')||' '||model_name||' '||COALESCE(model_year,'')) label FROM motorcycle_models ORDER BY label",
        'customer_id': "SELECT id,COALESCE(NULLIF(shop_name,''),customer_name)||' ('||customer_name||')' label FROM customers ORDER BY label",
        'supplier_id': "SELECT id,supplier_name label FROM suppliers ORDER BY label",
    }
    return {k:[dict(r) for r in conn.execute(q)] for k,q in queries.items()}


def _where(f, *, date_col=None, investor_col=None, product_col=None, model_col=None, recorded_model_col=None, customer_col=None, supplier_col=None):
    parts=[];params=[]
    for name,col in (('date_from',date_col),('date_to',date_col)):
        if col and f[name]:
            parts.append(f'{col} '+('>=' if name=='date_from' else '<=')+' ?')
            params.append(f[name])
    for name,col in (('investor_id',investor_col),('product_id',product_col),('customer_id',customer_col),('supplier_id',supplier_col)):
        if col and f[name]:
            parts.append(f'{col}=?')
            params.append(f[name])
    if model_col and f['model_id']:
        # The purchase / stock / historic return record owns a product. Compatibility
        # represents all compatible models, not a forced single model per product.
        compatible = f'EXISTS (SELECT 1 FROM product_compatibility pc WHERE pc.product_id={model_col} AND pc.motorcycle_model_id=?)'
        if recorded_model_col:
            parts.append(f'({recorded_model_col}=? OR ({recorded_model_col} IS NULL AND {compatible}))')
            params.append(f['model_id'])
        else:
            parts.append(compatible)
        params.append(f['model_id'])
    return (' AND '.join(parts) if parts else '1=1'), params


def _company(conn):
    row=conn.execute('SELECT business_name FROM company_settings WHERE id=1').fetchone()
    return row[0] if row else 'Motorcycle Spare Parts'


def _qty(value):
    return Decimal(str(value or 0))


def _models_match(models, model_id):
    return not model_id or model_id in models


def _stock(conn, f, separate=False):
    data=valuation_snapshot(conn) # internally validates FIFO batches vs inventory balances
    products=defaultdict(lambda: {'available':Decimal(0),'defective':Decimal(0),'value_paisa':0})
    # Keep a strict compatible-model list from FK ids rather than matching display strings.
    allowed_products=None
    if f['model_id']:
        allowed_products={r[0] for r in conn.execute('SELECT product_id FROM product_compatibility WHERE motorcycle_model_id=?',(f['model_id'],))}
    rows=[]
    owners={r['id']:r['code']+' - '+r['name'] for r in data['investors']}
    for owner, details in data['products_by_investor'].items():
        if f['investor_id'] and f['investor_id']!=owner:
            continue
        for p in details:
            if f['product_id'] and f['product_id']!=p['id']:
                continue
            if allowed_products is not None and p['id'] not in allowed_products:
                continue
            row={'investor':owners.get(owner,owner), 'sku':p['sku'],'product':p['product_name'],
                 'unit':p['unit'],'available':p['available'],'defective':p['defective'],
                 'value_paisa':p['value_paisa'],'models':p['compatible_motorcycles']}
            if separate:
                rows.append(row)
            else:
                k=p['id'];tot=products[k]
                tot.update({n:row[n] for n in ('sku','product','unit','models')})
                tot['available']+=_qty(row['available'])
                tot['defective']+=_qty(row['defective'])
                tot['value_paisa']+=int(row['value_paisa'])
    if not separate:
        rows=list(products.values())
    return sorted(rows,key=lambda r:(r.get('investor',''),r['sku']))


def _purchases(conn,f):
    cond,args=_where(f,date_col='pe.supplier_invoice_date',investor_col='pl.investor_id',
                     product_col='pl.product_id',model_col='pl.product_id',supplier_col='pe.supplier_id')
    return [dict(r) for r in conn.execute(f'''SELECT pe.supplier_invoice_date date,pe.supplier_invoice_number reference,
       COALESCE(su.supplier_name,'Unspecified supplier') supplier, i.investor_code||' - '||i.full_name investor,
       p.sku sku,p.product_name product,pl.quantity_received qty,p.unit_name unit,
       pl.purchase_price_per_unit_paisa unit_cost_paisa,pl.line_total_paisa amount_paisa
       FROM purchase_lines pl JOIN purchase_entries pe ON pe.id=pl.purchase_entry_id
       JOIN products p ON p.id=pl.product_id JOIN investors i ON i.id=pl.investor_id
       LEFT JOIN suppliers su ON su.id=pe.supplier_id
       WHERE {cond} ORDER BY pe.supplier_invoice_date,pe.supplier_invoice_number,pl.id''',args)]


def _sales(conn,f):
    cond,args=_where(f,date_col='s.actual_sale_date',investor_col='sa.investor_id',
                     product_col='si.product_id',model_col='si.product_id',recorded_model_col='si.motorcycle_model_id',customer_col='s.customer_id')
    result=[]
    for r in conn.execute(f'''SELECT s.actual_sale_date date,s.invoice_number reference,
         COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),s.invoice_number) customer,
         i.investor_code||' - '||i.full_name investor,si.sku_snapshot sku,
         si.product_name_snapshot product,sa.quantity qty,si.unit_name_snapshot unit,
         sa.net_sales_revenue_paisa revenue_paisa,sa.fifo_cogs_paisa cogs_paisa,
         si.product_id product_id, s.customer_id customer_id,sa.investor_id investor_id,
         s.id sale_id,si.id sale_item_id
         FROM sale_allocations sa JOIN sale_items si ON si.id=sa.sale_item_id
         JOIN sales s ON s.id=si.sale_id AND s.status='FINALIZED'
         JOIN investors i ON i.id=sa.investor_id
         WHERE {cond} ORDER BY s.actual_sale_date,s.invoice_number,si.id,i.investor_code''',args):
        row=dict(r);row['profit_paisa']=row['revenue_paisa']-row['cogs_paisa'];result.append(row)
    return result


def _credit_rows(conn,f):
    cond,args=_where(f,date_col='cn.issue_date',investor_col='cnl.investor_id',
                     product_col='cnl.product_id',model_col='cnl.product_id',recorded_model_col='si.motorcycle_model_id',customer_col='s.customer_id')
    return [dict(r) for r in conn.execute(f'''SELECT cn.issue_date date,'CREDIT NOTE' event,
         cn.credit_note_number reference,
         COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),s.invoice_number) customer,
         COALESCE(i.investor_code||' - '||i.full_name,'Unattributed - review') investor,
         COALESCE(p.sku,'') sku,COALESCE(p.product_name,'') product,
         -cnl.amount_paisa revenue_paisa,0 cogs_paisa,-cnl.amount_paisa profit_paisa,
         cnl.product_id product_id,s.customer_id customer_id,cnl.investor_id investor_id
         FROM credit_note_lines cnl JOIN credit_notes cn ON cn.id=cnl.credit_note_id
         LEFT JOIN sale_items si ON si.id=cnl.sale_item_id
         JOIN sales s ON s.id=cn.original_sale_id AND s.status='FINALIZED'
         LEFT JOIN investors i ON i.id=cnl.investor_id
         LEFT JOIN products p ON p.id=cnl.product_id
         WHERE {cond} ORDER BY cn.issue_date,cn.credit_note_number,cnl.id''',args)]


def _return_profit_rows(conn,f):
    # Crucial Phase 3.3.1 rule: never reverse COGS of an unidentified return.
    cond,args=_where(f,date_col='sr.return_date',investor_col='rl.investor_id',
                     product_col='rl.product_id',model_col='rl.product_id',recorded_model_col='si.motorcycle_model_id',customer_col='s.customer_id')
    return [dict(r) for r in conn.execute(f'''SELECT sr.return_date date,'GOOD RETURN COST REVERSAL' event,
         sr.return_reference reference,
         COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),s.invoice_number) customer,
         i.investor_code||' - '||i.full_name investor,p.sku sku,p.product_name product,
         0 revenue_paisa,-rl.returned_cost_paisa cogs_paisa,
         rl.returned_cost_paisa profit_paisa,
         rl.product_id product_id,s.customer_id customer_id,rl.investor_id investor_id
         FROM sales_return_lines rl JOIN sales_returns sr ON sr.id=rl.sales_return_id
         JOIN sales s ON s.id=sr.original_sale_id AND s.status='FINALIZED'
         JOIN sale_items si ON si.id=rl.sale_item_id AND si.sale_id=s.id
         JOIN products p ON p.id=rl.product_id JOIN investors i ON i.id=rl.investor_id
         WHERE rl.product_condition='GOOD_RESELLABLE'
           AND rl.cost_trace_status IN ('SOURCE_BATCH','MANUAL_COST') AND {cond}
         ORDER BY sr.return_date,sr.return_reference,rl.id''',args)]


def _profit_activity(conn,f):
    rows=[{**r,'event':'SALE'} for r in _sales(conn,f)]
    rows += _credit_rows(conn,f)
    rows += _return_profit_rows(conn,f)
    return sorted(rows,key=lambda r:(r['date'],r['reference'],r['event'],r['investor']))


def _customer_ledger(conn,f):
    """Cumulative balances from beginning, then period-filter visible events.

    Invoice debits / payment credits are inventor-scoped if selected, and are
    whole-invoice amounts when no investor is selected. No joining a receipt to
    product lines: that would double count customer payments.
    """
    investor_id=f['investor_id']
    events=[]
    cust_condition=' AND s.customer_id=?' if f['customer_id'] else ''
    cust_args=[f['customer_id']] if f['customer_id'] else []
    if investor_id:
        inv=conn.execute('''SELECT s.id sale_id,s.customer_id,s.actual_sale_date date,s.invoice_number reference,
             COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),s.invoice_number) customer,
             b.net_receivable_paisa debit_paisa,i.investor_code investor
             FROM invoice_investor_balances b JOIN sales s ON s.id=b.sale_id AND s.status='FINALIZED'
             JOIN investors i ON i.id=b.investor_id
             WHERE b.investor_id=?'''+cust_condition, [investor_id]+cust_args)
        pays=conn.execute('''SELECT s.id sale_id,s.customer_id,cp.payment_date date,
             COALESCE(NULLIF(cp.reference_number,''),substr(cp.id,1,12)) reference,
             COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),s.invoice_number) customer,
             pia.amount_allocated_paisa credit_paisa,i.investor_code investor
             FROM payment_investor_allocations pia
             JOIN payment_invoice_allocations pa ON pa.id=pia.payment_invoice_allocation_id
             JOIN customer_payments cp ON cp.id=pa.payment_id AND cp.allocation_status='ALLOCATED'
             JOIN sales s ON s.id=pa.sale_id AND s.status='FINALIZED'
             JOIN investors i ON i.id=pia.investor_id
             WHERE pia.investor_id=?'''+cust_condition, [investor_id]+cust_args)
    else:
        inv=conn.execute('''SELECT s.id sale_id,s.customer_id,s.actual_sale_date date,s.invoice_number reference,
             COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),s.invoice_number) customer,
             s.grand_total_paisa debit_paisa,'All investors' investor
             FROM sales s WHERE s.status='FINALIZED' '''+cust_condition,cust_args)
        pays=conn.execute('''SELECT s.id sale_id,s.customer_id,cp.payment_date date,
             COALESCE(NULLIF(cp.reference_number,''),substr(cp.id,1,12)) reference,
             COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(s.customer_name_snapshot,''),s.invoice_number) customer,
             pa.amount_allocated_paisa credit_paisa,'All investors' investor
             FROM payment_invoice_allocations pa
             JOIN customer_payments cp ON cp.id=pa.payment_id AND cp.allocation_status='ALLOCATED'
             JOIN sales s ON s.id=pa.sale_id AND s.status='FINALIZED' '''+cust_condition,cust_args)
    for r in inv:
        d=dict(r);d.update(event='INVOICE',credit_paisa=0);events.append(d)
    for r in pays:
        d=dict(r);d.update(event='PAYMENT',debit_paisa=0);events.append(d)
    events.sort(key=lambda r:(r['customer_id'] or '~'+r['sale_id'],r['date'],0 if r['event']=='INVOICE' else 1,r['reference']))
    running=defaultdict(int); output=[]
    for r in events:
        # Quick sale customer is per-invoice even with the same display name.
        key=r['customer_id'] or 'quick:'+r['sale_id']
        running[key]+=int(r['debit_paisa'])-int(r['credit_paisa'])
        r['balance_paisa']=running[key]
        if f['date_from'] and r['date']<f['date_from']:continue
        if f['date_to'] and r['date']>f['date_to']:continue
        output.append(r)
    return output


def _factory(conn,f):
    # Do not filter payments by investor/product; factory payments are collective.
    supplier_id=f['supplier_id']
    when=lambda q: _where(f,date_col=q,supplier_col=None)
    cond,args=when('pe.supplier_invoice_date'); clause=' AND pe.supplier_id=?' if supplier_id else ''
    purchases=[dict(r) for r in conn.execute(f'''SELECT pe.supplier_invoice_date date,'INCOMING STOCK' event,
       pe.supplier_invoice_number reference,COALESCE(su.supplier_name,'Unspecified supplier') supplier,
       'Factory invoice' description,pl.line_total_paisa purchases_paisa,
       0 returns_paisa,0 payments_paisa
       FROM purchase_lines pl JOIN purchase_entries pe ON pe.id=pl.purchase_entry_id
       LEFT JOIN suppliers su ON su.id=pe.supplier_id WHERE {cond}{clause}''',args+([supplier_id] if supplier_id else []))]
    cond,args=when('pr.return_date'); clause=' AND pr.supplier_id=?' if supplier_id else ''
    returns=[dict(r) for r in conn.execute(f'''SELECT pr.return_date date,'PURCHASE RETURN' event,
       pr.return_reference reference,COALESCE(su.supplier_name,'Unspecified supplier') supplier,
       COALESCE(pr.reason,'Return to factory') description,0 purchases_paisa,
       prl.line_total_paisa returns_paisa,0 payments_paisa
       FROM purchase_return_lines prl JOIN purchase_returns pr ON pr.id=prl.purchase_return_id
       LEFT JOIN suppliers su ON su.id=pr.supplier_id WHERE {cond}{clause}''',args+([supplier_id] if supplier_id else []))]
    cond,args=when('sp.payment_date'); clause=' AND sp.supplier_id=?' if supplier_id else ''
    payments=[dict(r) for r in conn.execute(f'''SELECT sp.payment_date date,'PAYMENT' event,
       substr(sp.id,1,12) reference,COALESCE(su.supplier_name,'Collective / untagged') supplier,
       COALESCE(sp.remarks,'Manual factory payment') description,
       0 purchases_paisa,0 returns_paisa,sp.amount_paisa payments_paisa
       FROM supplier_payments sp LEFT JOIN suppliers su ON su.id=sp.supplier_id
       WHERE {cond}{clause}''',args+([supplier_id] if supplier_id else []))]
    return sorted(purchases+returns+payments,key=lambda r:(r['date'],r['event'],r['reference']))


def _sales_returns(conn,f):
    cond,args=_where(f,date_col='sr.return_date',investor_col='rl.investor_id',product_col='rl.product_id',
                     model_col='rl.product_id',recorded_model_col='si.motorcycle_model_id',customer_col='s.customer_id')
    return [dict(r) for r in conn.execute(f'''SELECT sr.return_date date,sr.return_reference reference,
       COALESCE(s.invoice_number,'Unidentified') invoice,
       COALESCE(NULLIF(s.customer_shop_snapshot,''),NULLIF(sr.customer_name_snapshot,''),'Unknown customer') customer,
       i.investor_code investor,p.sku sku,p.product_name product,rl.quantity_returned qty,
       rl.product_condition condition,rl.returned_cost_paisa cost_paisa
       FROM sales_return_lines rl JOIN sales_returns sr ON sr.id=rl.sales_return_id
       LEFT JOIN sales s ON s.id=sr.original_sale_id
       LEFT JOIN sale_items si ON si.id=rl.sale_item_id
       JOIN investors i ON i.id=rl.investor_id JOIN products p ON p.id=rl.product_id
       WHERE {cond} ORDER BY sr.return_date,sr.return_reference,rl.id''',args)]


def _purchase_returns(conn,f):
    cond,args=_where(f,date_col='pr.return_date',investor_col='rl.investor_id',
                     product_col='rl.product_id',model_col='rl.product_id',supplier_col='pr.supplier_id')
    return [dict(r) for r in conn.execute(f'''SELECT pr.return_date date,pr.return_reference reference,
       COALESCE(pe.supplier_invoice_number,'Unlinked') invoice,
       COALESCE(su.supplier_name,'Unspecified supplier') supplier,
       i.investor_code investor,p.sku sku,p.product_name product,
       rl.quantity_returned qty,rl.line_total_paisa amount_paisa
       FROM purchase_return_lines rl JOIN purchase_returns pr ON pr.id=rl.purchase_return_id
       LEFT JOIN purchase_entries pe ON pe.id=pr.purchase_entry_id
       LEFT JOIN suppliers su ON su.id=pr.supplier_id
       JOIN investors i ON i.id=rl.investor_id JOIN products p ON p.id=rl.product_id
       WHERE {cond} ORDER BY pr.return_date,pr.return_reference,rl.id''',args)]


def _adjustments(conn,f):
    cond,args=_where(f,date_col='substr(a.adjustment_timestamp,1,10)',investor_col='a.investor_id',
                     product_col='a.product_id',model_col='a.product_id')
    rows=[]
    for r in conn.execute(f'''SELECT a.adjustment_timestamp date,a.id reference,
         i.investor_code investor,p.sku sku,p.product_name product,
         a.adjustment_type event,a.quantity qty,a.unit_cost_paisa unit_cost_paisa,
         a.reason reason,
         (SELECT COALESCE(SUM(b.total_cost_paisa),0) FROM stock_adjustment_batch_consumptions b
          WHERE b.stock_adjustment_id=a.id) consumed_cost_paisa
         FROM stock_adjustments a JOIN investors i ON i.id=a.investor_id
         JOIN products p ON p.id=a.product_id WHERE {cond}
         ORDER BY a.adjustment_timestamp,a.id''',args):
        d=dict(r)
        if d['event']=='INCREASE':
            from scripts.money import line_total_paisa
            d['cost_paisa']=line_total_paisa(_qty(d['qty']),int(d['unit_cost_paisa']))
        else:
            d['cost_paisa']=-int(d['consumed_cost_paisa'])
        rows.append(d)
    return rows


def _expenses(conn,f):
    clauses,args=expense_filters(conn,f['date_from'],f['date_to'],None,'',f.get('investor_id'))
    return [dict(r) for r in conn.execute('''SELECT e.expense_date date,
       COALESCE(ec.category_name,'Uncategorized') category,e.description description,
       e.amount_paisa amount_paisa,COALESCE(e.payment_method,'') method,
       COALESCE(e.remarks,'') remarks,
       COALESCE(i.investor_code||' - '||i.full_name,'Collective') owner
       FROM business_expenses e LEFT JOIN expense_categories ec ON ec.id=e.category_id
       LEFT JOIN investors i ON i.id=e.investor_id
       WHERE '''+' AND '.join(clauses)+' ORDER BY e.expense_date,e.id',args)]


def _net_profit(conn,f):
    events=[]
    for r in _profit_activity(conn,f):
        events.append({'date':r['date'],'event':r['event'],'reference':r['reference'],
                       'revenue_paisa':r['revenue_paisa'],'cogs_paisa':r['cogs_paisa'],
                       'expense_paisa':0,'profit_paisa':r['profit_paisa']})
    for r in _expenses(conn,f):
        events.append({'date':r['date'],'event':'BUSINESS EXPENSE','reference':r['category'],
                       'revenue_paisa':0,'cogs_paisa':0,'expense_paisa':r['amount_paisa'],
                       'profit_paisa':-r['amount_paisa']})
    return sorted(events,key=lambda r:(r['date'],r['event'],r['reference']))


BUILDERS = {
    'stock':_stock,
    'investor_stock':lambda conn,f:_stock(conn,f,True),
    'purchases':_purchases,
    'sales':_sales,
    'fifo_profit':_profit_activity,
    'customer_ledger':_customer_ledger,
    'factory':_factory,
    'sales_returns':_sales_returns,
    'purchase_returns':_purchase_returns,
    'adjustments':_adjustments,
    'expenses':_expenses,
    'net_profit':_net_profit,
}


def build_report(conn,key,**raw_filters):
    f=validate_filters(key,raw_filters)
    rows=BUILDERS[key](conn,f)
    columns=COLUMNS[key]
    totals={k.key:0 if k.kind in ('money','count') else Decimal('0') for k in columns if k.kind in ('money','qty','count')}
    # Running balances are point-in-time values, and per-unit purchase costs
    # cannot be summed into meaningful business totals.
    totals.pop('balance_paisa',None)
    totals.pop('unit_cost_paisa',None)
    for row in rows:
        for column in columns:
            if column.key in totals:
                totals[column.key] += (int(row.get(column.key) or 0) if column.kind in ('money','count')
                                       else _qty(row.get(column.key)))
    # Resolve human-readable filter labels for PDF/Excel. Do not expose opaque
    # database UUIDs as the only filter description in printable reports.
    selected={name:f[name] for name in ('investor_id','product_id','model_id','customer_id','supplier_id') if f.get(name)}
    if selected:
        options=selector_lists(conn)
        for name,ident in selected.items():
            f[name+'_label']=next((r['label'] for r in options[name] if r['id']==ident),ident)
    if key == 'expenses':
        owner_id=f.get('investor_id')
        if owner_id == EXPENSE_SCOPE_ALL:
            f['investor_id_label']='All owners'
        elif owner_id == EXPENSE_SCOPE_COLLECTIVE:
            f['investor_id_label']='Collective'
    # Entries can have mixed product quantity units; keep the warning in reports.
    return Report(key,REPORTS[key],columns,rows,NOTES[key],f,
                  datetime.now().strftime('%Y-%m-%d %H:%M'),_company(conn),totals)
