"""Phase 3.3 -- immutable sales returns, separately authorized credit notes, unpaid cancellation.

Implements SRS §§14-15 against SQLite v1.1. All changes are one transaction,
all money is integer paisa, all stock is investor-owned. A physical return never
issues a financial credit/refund or changes customer receivables.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import json
import sqlite3
import uuid

from scripts.money import line_total_paisa
from .sales import quantity, price_paisa
from .store import _event, _text


def _day(value, label='Date'):
    value = _text(value, label, True, 10)
    try:
        result = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f'{label} must be a real YYYY-MM-DD date.') from exc
    if result.isoformat() != value:
        raise ValueError(f'{label} must be a real YYYY-MM-DD date.')
    return value


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def _next_number(conn, table, column, prefix):
    # Transaction caller holds BEGIN IMMEDIATE; never reuse numbers.
    used = conn.execute(f'SELECT {column} FROM {table}').fetchall()
    highest = max((int(x[0][len(prefix):]) for x in used
                   if x[0].startswith(prefix) and x[0][len(prefix):].isdigit()), default=0)
    return f'{prefix}{highest + 1:06d}'


def find_sales(conn, query='', limit=100):
    """Invoice number, customer/shop name, or phone; only finalized invoices."""
    q = _text(query, 'Search', size=150)
    wildcard = f'%{q}%'
    return conn.execute('''SELECT s.id,s.invoice_number,s.actual_sale_date,s.customer_id,
         COALESCE(NULLIF(s.customer_shop_snapshot,''),s.customer_name_snapshot,'') customer,
         s.customer_name_snapshot,s.customer_phone_snapshot,s.grand_total_paisa,
         (SELECT COALESCE(SUM(outstanding_amount_paisa),0) FROM invoice_investor_balances
           WHERE sale_id=s.id) AS outstanding_paisa
       FROM sales s WHERE s.status='FINALIZED' AND
        (s.invoice_number LIKE ? OR COALESCE(s.customer_shop_snapshot,'') LIKE ?
         OR COALESCE(s.customer_name_snapshot,'') LIKE ?
         OR COALESCE(s.customer_phone_snapshot,'') LIKE ?)
       ORDER BY s.actual_sale_date DESC,s.invoice_number DESC LIMIT ?''',
       (wildcard,wildcard,wildcard,wildcard,max(1,min(int(limit),500)))).fetchall()


def returnable_sources(conn, sale_id):
    """Purchase-cost layers and sold/returned quantities for a finalized invoice."""
    return conn.execute('''SELECT si.id AS sale_item_id,si.product_id,si.sku_snapshot,
      si.product_name_snapshot,si.unit_name_snapshot,si.quantity AS line_quantity,
      sa.investor_id,i.investor_code,i.full_name,
      fc.inventory_batch_id AS source_batch_id,ib.unit_cost_paisa,
      SUM(fc.quantity_consumed) sold_from_batch,
      COALESCE((SELECT SUM(srl.quantity_returned) FROM sales_return_lines srl
        WHERE srl.sale_item_id=si.id AND srl.investor_id=sa.investor_id
          AND srl.cost_source_batch_id=fc.inventory_batch_id),0) returned_from_batch
    FROM sale_items si
    JOIN sales s ON s.id=si.sale_id AND s.status='FINALIZED'
    JOIN sale_allocations sa ON sa.sale_item_id=si.id
    JOIN investors i ON i.id=sa.investor_id
    JOIN fifo_consumptions fc ON fc.sale_allocation_id=sa.id
    JOIN inventory_batches ib ON ib.id=fc.inventory_batch_id
    WHERE si.sale_id=?
    GROUP BY si.id,sa.investor_id,fc.inventory_batch_id,ib.unit_cost_paisa
    ORDER BY si.rowid,i.investor_code,ib.received_at,ib.id''',(sale_id,)).fetchall()


def return_history(conn, limit=100):
    return conn.execute('''SELECT sr.id,sr.return_reference,sr.return_date,
      COALESCE(s.invoice_number,'MANUAL') invoice_number,
      COALESCE(sr.customer_name_snapshot,'') customer,
      COALESCE(sr.return_reason,'') reason,
      COALESCE((SELECT SUM(quantity_returned) FROM sales_return_lines
                WHERE sales_return_id=sr.id),0) qty,
      (SELECT COUNT(*) FROM sales_return_lines WHERE sales_return_id=sr.id) lines
    FROM sales_returns sr LEFT JOIN sales s ON s.id=sr.original_sale_id
    ORDER BY sr.created_at DESC LIMIT ?''',(min(max(int(limit),1),500),)).fetchall()


def _positive_qty(value):
    return quantity(value)


def post_sales_return(conn, *, sale_id, return_date, lines,
                      customer_name='', customer_phone='', reason, remarks='',
                      manual_confirmed=False, idempotency_key=None):
    """Post return lines atomically. Invoice-linked lines require the original consumed stock batch.

    Manual unmatched returns explicitly require a verified product/investor and
    supplied manual unit cost, and are never counted as returned sales revenue.
    """
    return_date = _day(return_date, 'Return date')
    reason = _text(reason,'Return reason',True,500)
    remarks = _text(remarks,'Remarks',size=1000)
    customer_name=_text(customer_name,'Customer name',size=180)
    customer_phone=_text(customer_phone,'Customer phone',size=60)
    if not isinstance(lines,(tuple,list)) or not (1<=len(lines)<=75):
        raise ValueError('Add 1 to 75 physical return lines.')
    if not sale_id:
        if not manual_confirmed or not customer_name:
            raise ValueError('Manual return requires customer name and explicit verification.')
    sale_id=sale_id or None
    idempotency_key=_text(idempotency_key,'Return request ID',size=100) or str(uuid.uuid4())
    now=_now()
    record_id=str(uuid.uuid4())
    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            if sale_id:
                sale=conn.execute('''SELECT status,customer_name_snapshot,customer_phone_snapshot
                     FROM sales WHERE id=?''',(sale_id,)).fetchone()
                if not sale or sale['status']!='FINALIZED':
                    raise ValueError('Choose an existing finalized invoice for this return.')
                customer_name=customer_name or sale['customer_name_snapshot'] or ''
                customer_phone=customer_phone or sale['customer_phone_snapshot'] or ''
            conn.execute('''INSERT INTO sales_returns
              (id,return_reference,idempotency_key,original_sale_id,customer_name_snapshot,
               customer_phone_snapshot,return_date,return_reason,remarks,created_at)
              VALUES(?,?,?,?,?,?,?,?,?,?)''',
              (record_id,_next_number(conn,'sales_returns','return_reference','SR-'),idempotency_key,
               sale_id,customer_name or None,customer_phone or None,
               return_date,reason,remarks or None,now))
            posted=[]
            for row in lines:
                if not isinstance(row,dict):
                    raise ValueError('Each return line must have product and investor information.')
                qty=_positive_qty(row.get('quantity'))
                condition=row.get('condition')
                if condition not in ('GOOD_RESELLABLE','DEFECTIVE'):
                    raise ValueError('Select Good/Resalable or Defective condition.')
                source_batch_id=None
                if sale_id:
                    item_id=_text(row.get('sale_item_id'),'Sale line',True,80)
                    owner_id=_text(row.get('investor_id'),'Investor',True,80)
                    source_batch_id=_text(row.get('source_batch_id'),'Original stock batch',True,80)
                    sold=conn.execute('''SELECT si.product_id,sa.id as allocation_id,
                       ib.unit_cost_paisa,
                       (SELECT COALESCE(SUM(fc.quantity_consumed),0) FROM fifo_consumptions fc
                        WHERE fc.sale_allocation_id=sa.id AND fc.inventory_batch_id=?) sold_qty,
                       (SELECT COALESCE(SUM(srl.quantity_returned),0) FROM sales_return_lines srl
                        WHERE srl.sale_item_id=si.id AND srl.investor_id=sa.investor_id
                          AND srl.cost_source_batch_id=?) returned_qty
                       FROM sale_items si JOIN sale_allocations sa ON sa.sale_item_id=si.id
                       JOIN inventory_batches ib ON ib.id=? AND ib.product_id=si.product_id
                             AND ib.investor_id=sa.investor_id
                       WHERE si.id=? AND si.sale_id=? AND sa.investor_id=?''',
                       (source_batch_id,source_batch_id,source_batch_id,item_id,sale_id,owner_id)).fetchone()
                    if not sold or Decimal(str(sold['sold_qty']))<=0:
                        raise ValueError('This stock batch was not part of the original sale for this investor.')
                    available=Decimal(str(sold['sold_qty']))-Decimal(str(sold['returned_qty']))
                    if qty>available:
                        raise ValueError(f'Over-return: only {available} of this investor/batch remains returnable.')
                    product_id=sold['product_id']
                    unit_cost=int(sold['unit_cost_paisa'])
                    cost_status='SOURCE_BATCH'
                else:
                    item_id=None
                    product_id=_text(row.get('product_id'),'Product',True,80)
                    owner_id=_text(row.get('investor_id'),'Investor',True,80)
                    unit_cost=price_paisa(row.get('manual_unit_cost'),'Manual verified unit cost')
                    cost_status='MANUAL_COST'
                    if not conn.execute('SELECT 1 FROM products WHERE id=?',(product_id,)).fetchone():
                        raise ValueError('Unknown product for manual return.')
                    if not conn.execute('SELECT 1 FROM investors WHERE id=?',(owner_id,)).fetchone():
                        raise ValueError('Unknown investor for manual return.')
                returned_cost=line_total_paisa(qty,unit_cost)
                line_id=str(uuid.uuid4())
                restored_batch=None
                use_source=False
                if condition=='GOOD_RESELLABLE':
                    if source_batch_id:
                        batch=conn.execute('''SELECT original_quantity,remaining_quantity
                           FROM inventory_batches WHERE id=?''',(source_batch_id,)).fetchone()
                        use_source=batch is not None and (
                            Decimal(str(batch['original_quantity']))-Decimal(str(batch['remaining_quantity']))>=qty)
                    restored_batch=source_batch_id if use_source else str(uuid.uuid4())
                conn.execute('''INSERT INTO sales_return_lines
                  (id,sales_return_id,sale_item_id,product_id,investor_id,quantity_returned,
                   product_condition,cost_source_batch_id,restored_batch_id,unit_cost_paisa,
                   returned_cost_paisa,cost_trace_status,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                  (line_id,record_id,item_id,product_id,owner_id,str(qty),condition,
                   source_batch_id,restored_batch,unit_cost,returned_cost,cost_status,now))
                if condition=='GOOD_RESELLABLE':
                    if use_source:
                        conn.execute('''UPDATE inventory_batches
                           SET remaining_quantity=remaining_quantity+? WHERE id=?''',
                           (str(qty),restored_batch))
                    else:
                        conn.execute('''INSERT INTO inventory_batches
                          (id,sales_return_line_id,product_id,investor_id,batch_type,
                           original_quantity,remaining_quantity,unit_cost_paisa,received_at,source_reference)
                          VALUES(?,?,?,?,'RETURN',?,?,?,?,?)''',
                          (restored_batch,line_id,product_id,owner_id,str(qty),str(qty),unit_cost,
                           now,conn.execute('SELECT return_reference FROM sales_returns WHERE id=?',(record_id,)).fetchone()[0]))
                if restored_batch:
                    snapshot=dict(conn.execute('SELECT * FROM inventory_batches WHERE id=?',
                                               (restored_batch,)).fetchone())
                    _event(conn,'inventory_batches',restored_batch,
                           'UPDATE' if use_source else 'INSERT',snapshot,now)
                conn.execute('''INSERT OR IGNORE INTO inventory_balances
                  (product_id,investor_id,available_qty,defective_qty,updated_at)
                  VALUES(?,?,0,0,?)''',(product_id,owner_id,now))
                field='available_qty' if condition=='GOOD_RESELLABLE' else 'defective_qty'
                conn.execute(f'''UPDATE inventory_balances SET {field}={field}+?,updated_at=?
                      WHERE product_id=? AND investor_id=?''',(str(qty),now,product_id,owner_id))
                balance=dict(conn.execute('SELECT * FROM inventory_balances WHERE product_id=? AND investor_id=?',
                                          (product_id,owner_id)).fetchone())
                _event(conn,'inventory_balances',product_id+'::'+owner_id,'UPDATE',balance,now)
                posted.append({'id':line_id,'product_id':product_id,'investor_id':owner_id,
                               'quantity':str(qty),'condition':condition,'cost_paisa':returned_cost})
            payload={'id':record_id,'sale_id':sale_id,'return_date':return_date,
                     'reason':reason,'lines':posted}
            _event(conn,'sales_returns',record_id,'INSERT',payload,now)
            conn.execute('''INSERT INTO activity_logs(id,event_type,transaction_type,transaction_id,event_timestamp,details)
                 VALUES(?,?,?,?,?,?)''',(str(uuid.uuid4()),'SALES_RETURN','sales_returns',record_id,now,
                                    json.dumps({'return_date':return_date,'line_count':len(posted)})))
    except sqlite3.IntegrityError as exc:
        raise ValueError(f'Could not post return: {exc}') from exc
    return {'id':record_id,'return_reference':conn.execute('SELECT return_reference FROM sales_returns WHERE id=?',(record_id,)).fetchone()[0],
            'lines':len(posted)}


def credit_note_history(conn, limit=100):
    return conn.execute('''SELECT cn.id,cn.credit_note_number,cn.issue_date,
      s.invoice_number,cn.total_amount_paisa,COALESCE(cn.reason,'') reason
      FROM credit_notes cn JOIN sales s ON s.id=cn.original_sale_id
      ORDER BY cn.created_at DESC LIMIT ?''',(min(max(int(limit),1),500),)).fetchall()


def issue_credit_note(conn, *, sale_id, issue_date, sale_item_id, investor_id,
                      amount, reason, sales_return_line_id=None):
    """Separate manual financial correction, no stock movement or automatic refund.

    Existing v1.1 accounting model reduces reported investor net sales but does NOT
    auto-adjust the customer payment ledger: settlement is explicitly separate.
    """
    issued=_day(issue_date,'Issue date')
    reason=_text(reason,'Financial credit reason',True,500)
    sale_item_id=_text(sale_item_id,'Original sale item',True,80)
    investor_id=_text(investor_id,'Investor',True,80)
    amount_paisa=price_paisa(amount,'Credit amount')
    if amount_paisa<=0:
        raise ValueError('Credit amount must be positive.')
    if sales_return_line_id:
        sales_return_line_id=_text(sales_return_line_id,'Sales return line',True,80)
    now=_now(); record_id=str(uuid.uuid4())
    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            sale=conn.execute('SELECT status FROM sales WHERE id=?',(sale_id,)).fetchone()
            if not sale or sale['status']!='FINALIZED':
                raise ValueError('Financial credit requires a finalized invoice.')
            original=conn.execute('''SELECT si.product_id,si.id,sa.net_sales_revenue_paisa
                FROM sale_items si JOIN sale_allocations sa ON sa.sale_item_id=si.id
                WHERE si.id=? AND si.sale_id=? AND sa.investor_id=?''',
                (sale_item_id,sale_id,investor_id)).fetchone()
            if not original:
                raise ValueError('Investor and product must match the original invoice.')
            already=int(conn.execute('''SELECT COALESCE(SUM(cnl.amount_paisa),0)
                 FROM credit_note_lines cnl JOIN credit_notes cn ON cn.id=cnl.credit_note_id
                 WHERE cn.original_sale_id=? AND cnl.sale_item_id=? AND cnl.investor_id=?''',
                 (sale_id,sale_item_id,investor_id)).fetchone()[0])
            if amount_paisa>int(original['net_sales_revenue_paisa'])-already:
                raise ValueError('Credit exceeds the remaining net revenue for this investor allocation.')
            linked_return_id=None
            return_qty='0'
            if sales_return_line_id:
                link=conn.execute('''SELECT srl.sales_return_id,srl.quantity_returned
                    FROM sales_return_lines srl JOIN sales_returns sr ON sr.id=srl.sales_return_id
                    WHERE srl.id=? AND sr.original_sale_id=? AND srl.sale_item_id=?
                      AND srl.investor_id=? AND srl.product_id=?''',
                    (sales_return_line_id,sale_id,sale_item_id,investor_id,original['product_id'])).fetchone()
                if not link:
                    raise ValueError('Selected physical return line does not match this sale item and investor.')
                if conn.execute('''SELECT 1 FROM credit_note_lines WHERE sales_return_line_id=?''',
                                (sales_return_line_id,)).fetchone():
                    raise ValueError('A credit note has already been linked to this physical return line.')
                linked_return_id=link['sales_return_id'];return_qty=str(link['quantity_returned'])
            number=_next_number(conn,'credit_notes','credit_note_number','CN-')
            conn.execute('''INSERT INTO credit_notes
              (id,credit_note_number,original_sale_id,sales_return_id,issue_date,reason,total_amount_paisa,created_at)
              VALUES(?,?,?,?,?,?,?,?)''',(record_id,number,sale_id,linked_return_id,issued,reason,amount_paisa,now))
            cnl_id=str(uuid.uuid4())
            conn.execute('''INSERT INTO credit_note_lines
              (id,credit_note_id,sale_item_id,product_id,investor_id,sales_return_line_id,
               attribution_status,quantity,amount_paisa)
               VALUES(?,?,?,?,?,?,'CONFIRMED',?,?)''',
               (cnl_id,record_id,sale_item_id,original['product_id'],investor_id,
                sales_return_line_id,return_qty,amount_paisa))
            _event(conn,'credit_notes',record_id,'INSERT',
                   {'id':record_id,'credit_note_number':number,'sale_id':sale_id,
                    'sale_item_id':sale_item_id,'investor_id':investor_id,
                    'amount_paisa':amount_paisa,'sales_return_line_id':sales_return_line_id},now)
            conn.execute('''INSERT INTO activity_logs(id,event_type,transaction_type,transaction_id,event_timestamp,details)
              VALUES(?,?,?,?,?,?)''',(str(uuid.uuid4()),'CREDIT_NOTE','credit_notes',record_id,now,reason))
    except sqlite3.IntegrityError as exc:
        raise ValueError(f'Could not issue credit: {exc}') from exc
    return {'id':record_id,'credit_note_number':number,'amount_paisa':amount_paisa}


def cancel_unpaid_invoice(conn, *, sale_id, cancellation_date, reason):
    """Full cancellation only before ANY payment, return, or credit; no edits/deletes."""
    cancellation_date=_day(cancellation_date,'Cancellation date')
    reason=_text(reason,'Cancellation reason',True,500)
    now=_now(); record_id=str(uuid.uuid4())
    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            s=conn.execute('SELECT status,invoice_number FROM sales WHERE id=?',(sale_id,)).fetchone()
            if not s or s['status']!='FINALIZED':
                raise ValueError('Only a finalized, not-yet-cancelled invoice may be cancelled.')
            if conn.execute('SELECT 1 FROM payment_invoice_allocations WHERE sale_id=?',(sale_id,)).fetchone():
                raise ValueError('Cannot cancel invoice: customer payments are already allocated.')
            if conn.execute('SELECT 1 FROM sales_returns WHERE original_sale_id=?',(sale_id,)).fetchone():
                raise ValueError('Cannot cancel invoice: physical returns already exist.')
            if conn.execute('SELECT 1 FROM credit_notes WHERE original_sale_id=?',(sale_id,)).fetchone():
                raise ValueError('Cannot cancel invoice: financial credit notes already exist.')
            used=conn.execute('''SELECT fc.inventory_batch_id,fc.quantity_consumed,
                ib.original_quantity,ib.remaining_quantity,
                si.product_id,sa.investor_id FROM fifo_consumptions fc
                JOIN sale_allocations sa ON sa.id=fc.sale_allocation_id
                JOIN sale_items si ON si.id=sa.sale_item_id
                JOIN inventory_batches ib ON ib.id=fc.inventory_batch_id
                WHERE si.sale_id=?''',(sale_id,)).fetchall()
            for r in used:
                if Decimal(str(r['remaining_quantity']))+Decimal(str(r['quantity_consumed']))>Decimal(str(r['original_quantity'])):
                    raise ValueError('The stock batch already contains more stock than can be restored. Stop and review.')
            conn.execute('''INSERT INTO invoice_cancellations
              (id,sale_id,cancellation_date,reason,created_at) VALUES(?,?,?,?,?)''',
              (record_id,sale_id,cancellation_date,reason,now))
            conn.execute("UPDATE sales SET status='CANCELLED' WHERE id=?",(sale_id,))
            for r in used:
                qty=str(r['quantity_consumed'])
                conn.execute('UPDATE inventory_batches SET remaining_quantity=remaining_quantity+? WHERE id=?',
                            (qty,r['inventory_batch_id']))
                conn.execute('''UPDATE inventory_balances SET available_qty=available_qty+?,updated_at=?
                    WHERE product_id=? AND investor_id=?''',(qty,now,r['product_id'],r['investor_id']))
                if conn.execute('SELECT changes()').fetchone()[0]!=1:
                    raise ValueError('Inventory investor balance missing; cancellation rolled back.')
                batch_snapshot=dict(conn.execute('SELECT * FROM inventory_batches WHERE id=?',
                                                 (r['inventory_batch_id'],)).fetchone())
                _event(conn,'inventory_batches',r['inventory_batch_id'],'UPDATE',batch_snapshot,now)
                balance_snapshot=dict(conn.execute('SELECT * FROM inventory_balances WHERE product_id=? AND investor_id=?',
                                                  (r['product_id'],r['investor_id'])).fetchone())
                _event(conn,'inventory_balances',r['product_id']+'::'+r['investor_id'],'UPDATE',balance_snapshot,now)
            conn.execute('''UPDATE invoice_investor_balances
                  SET net_receivable_paisa=0,amount_paid_paisa=0,outstanding_amount_paisa=0
                  WHERE sale_id=?''',(sale_id,))
            _event(conn,'invoice_cancellations',record_id,'INSERT',
                   {'id':record_id,'sale_id':sale_id,'invoice_number':s['invoice_number'],
                    'reason':reason,'cancellation_date':cancellation_date},now)
            _event(conn,'sales',sale_id,'UPDATE',{'id':sale_id,'status':'CANCELLED'},now)
            conn.execute('''INSERT INTO activity_logs(id,event_type,transaction_type,transaction_id,event_timestamp,details)
              VALUES(?,?,?,?,?,?)''',(str(uuid.uuid4()),'INVOICE_CANCELLATION','sales',sale_id,now,reason))
    except sqlite3.IntegrityError as exc:
        raise ValueError(f'Cannot cancel invoice: {exc}') from exc
    return {'id':record_id,'invoice_number':s['invoice_number'],'status':'CANCELLED'}
