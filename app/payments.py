"""Phase 3.2: atomic customer receipts and investor-wise settlement, SQLite v1.1.

No customer advance account, cross-customer payments, or automatic refunds.
All amounts are integer paisa. A receipt is posted ONLY after its full value has
been assigned to existing outstanding invoices. The current SQLite triggers
apply allocated investor shares to the permanent invoice receivable balances.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import sqlite3
import uuid

from scripts.money import allocate_proportionally_paisa, format_pkr
from .sales import price_paisa
from .store import _event, _text

PAYMENT_METHODS = ('CASH', 'BANK_TRANSFER', 'EASYPAISA', 'JAZZCASH', 'CHEQUE', 'OTHER')
MAX_PAYMENT_PAISE = 99999999999999


def _date(value):
    value = _text(value, 'Payment date', True, 10)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError('Payment date must use YYYY-MM-DD.') from exc
    if parsed.isoformat() != value:
        raise ValueError('Payment date must use YYYY-MM-DD.')
    return value


def _money_positive(value, label):
    amount = price_paisa(value, label)
    if not (0 < amount <= MAX_PAYMENT_PAISE):
        raise ValueError(f'{label} must be greater than zero and within the allowed PKR range.')
    return amount


def _identity(sale):
    """Group on saved customer ID; unsaved quick invoices remain individually identified."""
    return 'S:' + str(sale['customer_id']) if sale['customer_id'] else 'Q:' + str(sale['id'])


def _validated_key(key):
    key = _text(key, 'Customer selection', True, 100)
    if not (key.startswith('S:') or key.startswith('Q:')) or not key[2:]:
        raise ValueError('Select a customer or individual quick invoice.')
    return key


def _sale_info(conn, sale_id):
    return conn.execute('''SELECT s.id,s.customer_id,s.invoice_number,s.actual_sale_date,
       s.customer_shop_snapshot,s.customer_name_snapshot,s.customer_phone_snapshot,s.status,
       s.grand_total_paisa,
       COALESCE(SUM(b.outstanding_amount_paisa),0) AS outstanding_paisa,
       COALESCE(SUM(b.amount_paid_paisa),0) AS paid_paisa
       FROM sales s LEFT JOIN invoice_investor_balances b ON b.sale_id=s.id
       WHERE s.id=? GROUP BY s.id''', (sale_id,)).fetchone()


def customer_groups(conn, include_fully_paid=False):
    """Present saved customers together; quick invoices separately (identity unverified)."""
    invoices = conn.execute('''SELECT s.id,s.customer_id,s.customer_shop_snapshot,
      s.customer_name_snapshot,s.customer_phone_snapshot,s.invoice_number,s.status,
      COALESCE(SUM(b.outstanding_amount_paisa),0) outstanding_paisa
      FROM sales s LEFT JOIN invoice_investor_balances b ON b.sale_id=s.id
      WHERE s.status='FINALIZED' GROUP BY s.id
      ORDER BY COALESCE(s.customer_shop_snapshot,s.customer_name_snapshot,s.invoice_number) COLLATE NOCASE,
               s.invoice_number''').fetchall()
    grouped = {}
    for row in invoices:
        if not include_fully_paid and int(row['outstanding_paisa']) <= 0:
            continue
        key = _identity(row)
        entry = grouped.setdefault(key, {
            'key':key,
            'customer':row['customer_shop_snapshot'] or row['customer_name_snapshot'] or row['invoice_number'],
            'contact':row['customer_name_snapshot'] or '',
            'phone':row['customer_phone_snapshot'] or '',
            'saved':row['customer_id'] is not None,
            'outstanding_paisa':0, 'invoice_count':0,
        })
        entry['outstanding_paisa'] += int(row['outstanding_paisa'])
        entry['invoice_count'] += 1
    return sorted(grouped.values(), key=lambda r:(r['customer'].casefold(),r['key']))


def customer_invoices(conn, customer_key, *, include_paid=True):
    customer_key = _validated_key(customer_key)
    if customer_key.startswith('S:'):
        rows=conn.execute('''SELECT s.id FROM sales s WHERE s.customer_id=?
            AND s.status='FINALIZED' ORDER BY s.actual_sale_date,s.invoice_number''',
            (customer_key[2:],)).fetchall()
    else:
        rows=conn.execute('''SELECT id FROM sales WHERE id=? AND customer_id IS NULL AND status='FINALIZED' ''',
                          (customer_key[2:],)).fetchall()
    result=[]
    for row in rows:
        sale=_sale_info(conn,row['id'])
        if sale and (include_paid or int(sale['outstanding_paisa'])>0):
            result.append(dict(sale))
    return result


def investor_split(conn, sale_id, amount_paisa):
    """Distribute by remaining investor receivables (largest remainder, exact paisa)."""
    owners=conn.execute('''SELECT investor_id,outstanding_amount_paisa
        FROM invoice_investor_balances WHERE sale_id=?
        ORDER BY investor_id''', (sale_id,)).fetchall()
    weights=[(r['investor_id'],int(r['outstanding_amount_paisa'])) for r in owners
             if int(r['outstanding_amount_paisa'])>0]
    if amount_paisa<=0 or sum(w for _,w in weights)<amount_paisa:
        raise ValueError('Payment allocation exceeds the outstanding invoice balance.')
    allocations=allocate_proportionally_paisa(amount_paisa,weights)
    if sum(amount for _,amount in allocations)!=amount_paisa:
        raise ValueError('Investor payment split did not reconcile exactly.')
    for investor_id,amount in allocations:
        if amount>dict(weights)[investor_id]:
            raise ValueError('Investor payment allocation exceeds their outstanding balance.')
    return [(investor_id, amount) for investor_id, amount in allocations if amount>0]


def preview_receipt(conn, *, customer_key, amount, invoice_allocations):
    """Validate a proposed payment without modifying the database."""
    customer_key=_validated_key(customer_key)
    total=_money_positive(amount,'Payment amount')
    if not isinstance(invoice_allocations,(list,tuple)) or not invoice_allocations:
        raise ValueError('Allocate the payment to at least one outstanding invoice.')
    if len(invoice_allocations)>100:
        raise ValueError('One payment can be assigned to at most 100 invoices.')
    seen=set(); checked=[]; total_assigned=0
    for idx,allocation in enumerate(invoice_allocations):
        if not isinstance(allocation,dict):
            raise ValueError('An invoice payment allocation is invalid.')
        sale_id=_text(allocation.get('sale_id'),'Invoice',True,80)
        if sale_id in seen:
            raise ValueError('The same invoice cannot appear twice in one payment.')
        seen.add(sale_id)
        amount_paisa=_money_positive(allocation.get('amount'),'Invoice payment amount')
        sale=_sale_info(conn,sale_id)
        if not sale or sale['status']!='FINALIZED':
            raise ValueError('Selected invoice is no longer finalized.')
        if _identity(sale)!=customer_key:
            raise ValueError('All invoices on one payment must belong to the selected customer.')
        if amount_paisa>int(sale['outstanding_paisa']):
            raise ValueError(f"Payment for invoice {sale['invoice_number']} exceeds its outstanding amount.")
        split=investor_split(conn,sale_id,amount_paisa)
        checked.append({'sale_id':sale_id,'invoice_number':sale['invoice_number'],
                        'amount_paisa':amount_paisa,'investor_shares':split})
        total_assigned+=amount_paisa
    if total_assigned!=total:
        raise ValueError('Payment amount must equal the sum assigned to invoices; advances are not supported.')
    return {'customer_key':customer_key,'total_paisa':total,'allocations':checked}


def post_payment(conn, *, customer_key, payment_date, amount, payment_method,
                 invoice_allocations, reference_number='',remarks='', other_method_name=''):
    """Finalize one receipt atomically; trigger-maintained investor balances.

    The connection must be dedicated to the local shop process. BEGIN IMMEDIATE
    serializes the revalidation, receipt creation and balance changes. A failure
    rolls back the receipt, allocations, investor updates and sync events.
    """
    day=_date(payment_date)
    if payment_method not in PAYMENT_METHODS:
        raise ValueError('Choose a supported payment method.')
    other=_text(other_method_name,'Other payment method',size=100)
    if payment_method=='OTHER' and not other:
        raise ValueError('Enter a name for the Other payment method.')
    if payment_method!='OTHER':
        other=''
    ref=_text(reference_number,'Payment reference',size=180)
    remarks=_text(remarks,'Remarks',size=1000)
    stamp=datetime.now(timezone.utc).isoformat(timespec='microseconds')
    payment_id=str(uuid.uuid4())
    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            plan=preview_receipt(conn,customer_key=customer_key,amount=amount,
                                 invoice_allocations=invoice_allocations)
            conn.execute('''INSERT INTO customer_payments
                (id,payment_date,amount_paisa,allocation_status,payment_method,
                 other_method_name,reference_number,remarks,created_at)
                 VALUES (?,?,?,'DRAFT',?,?,?,?,?)''',
                 (payment_id,day,plan['total_paisa'],payment_method,other or None,ref or None,remarks or None,stamp))
            for a in plan['allocations']:
                alloc_id=str(uuid.uuid4())
                conn.execute('''INSERT INTO payment_invoice_allocations
                    (id,payment_id,sale_id,amount_allocated_paisa) VALUES(?,?,?,?)''',
                    (alloc_id,payment_id,a['sale_id'],a['amount_paisa']))
                for investor_id,share in a['investor_shares']:
                    conn.execute('''INSERT INTO payment_investor_allocations
                        (id,payment_invoice_allocation_id,investor_id,amount_allocated_paisa)
                        VALUES(?,?,?,?)''',
                        (str(uuid.uuid4()),alloc_id,investor_id,share))
            conn.execute('''UPDATE customer_payments SET allocation_status='ALLOCATED'
                WHERE id=?''',(payment_id,))
            final=conn.execute('SELECT allocation_status FROM customer_payments WHERE id=?',(payment_id,)).fetchone()
            if not final or final['allocation_status']!='ALLOCATED':
                raise ValueError('Payment could not be finalized.')
            event={'id':payment_id,'payment_date':day,'amount_paisa':plan['total_paisa'],
                   'payment_method':payment_method,'reference_number':ref or None,
                   'allocation_status':'ALLOCATED',
                   'invoice_allocations':[
                       {'sale_id':a['sale_id'],'amount_paisa':a['amount_paisa'],
                        'investor_shares':a['investor_shares']} for a in plan['allocations']]}
            _event(conn,'customer_payments',payment_id,'INSERT',event,stamp)
            conn.execute('''INSERT INTO activity_logs
                (id,event_type,transaction_type,transaction_id,event_timestamp,details)
                VALUES(?,?,?,?,?,?)''',
                (str(uuid.uuid4()),'CUSTOMER_PAYMENT_RECORDED','CUSTOMER_PAYMENT',payment_id,stamp,
                 f"Payment {payment_id[:8]} recorded: {format_pkr(plan['total_paisa'])}"))
    except sqlite3.IntegrityError as exc:
        raise ValueError('Could not record payment: '+str(exc)) from exc
    return {'payment_id':payment_id,'payment_date':day,'amount_paisa':plan['total_paisa'],
            'invoice_count':len(plan['allocations']), 'allocations':plan['allocations']}


def customer_payment_history(conn, customer_key, limit=100):
    customer_key=_validated_key(customer_key)
    invoices=customer_invoices(conn,customer_key,include_paid=True)
    if not invoices:
        return []
    invoice_ids=[row['id'] for row in invoices]
    placeholders=','.join('?' for _ in invoice_ids)
    rows=conn.execute(f'''SELECT cp.id,cp.payment_date,cp.amount_paisa,cp.payment_method,
        cp.reference_number,cp.allocation_status,cp.created_at,
        pia.sale_id,pia.amount_allocated_paisa,s.invoice_number
        FROM payment_invoice_allocations pia
        JOIN customer_payments cp ON cp.id=pia.payment_id
        JOIN sales s ON s.id=pia.sale_id
        WHERE pia.sale_id IN ({placeholders}) AND cp.allocation_status='ALLOCATED'
        ORDER BY cp.created_at DESC, cp.id DESC, s.invoice_number LIMIT ?''',
        [*invoice_ids,int(limit)]).fetchall()
    return [dict(row) for row in rows]


def investor_receivables(conn, customer_key):
    invoices=customer_invoices(conn,customer_key,include_paid=True)
    ids=[row['id'] for row in invoices]
    if not ids: return []
    placeholders=','.join('?' for _ in ids)
    return [dict(row) for row in conn.execute(f'''
        SELECT i.id,i.investor_code,i.full_name,
        SUM(b.net_receivable_paisa) net_receivable_paisa,
        SUM(b.amount_paid_paisa) amount_paid_paisa,
        SUM(b.outstanding_amount_paisa) outstanding_paisa
        FROM invoice_investor_balances b JOIN investors i ON i.id=b.investor_id
        WHERE b.sale_id IN ({placeholders})
        GROUP BY i.id ORDER BY i.investor_code COLLATE NOCASE''', ids).fetchall()]
