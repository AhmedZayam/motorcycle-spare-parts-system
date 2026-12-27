"""SRS v1.0 §§7, 16, 19: linked purchase returns and collective factory payments.

No factory procurement, no investor-wise supplier payments, no invoice settlement.
All writes are atomic, recorded with integer-paisa values and sync outbox events.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import sqlite3
import uuid

from scripts.money import line_total_paisa
from .store import _event, _text, _price


def _today(value):
    value = _text(value, 'Date', True, 10)
    try:
        d = date.fromisoformat(value)
        if d.isoformat() != value:
            raise ValueError()
    except ValueError as exc:
        raise ValueError('Date must be a valid YYYY-MM-DD date.') from exc
    return value


def _qty(value):
    try:
        n=Decimal(str(value).strip())
        if not n.is_finite() or n <= 0 or n > Decimal('999999999') or n.as_tuple().exponent < -3:
            raise ValueError()
    except (ValueError,TypeError,InvalidOperation) as exc:
        raise ValueError('Quantity must be positive, with at most 3 decimal places.') from exc
    return n


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def factory_summary(conn):
    return dict(conn.execute('SELECT * FROM v_factory_payment_summary').fetchone())


def purchase_receipts(conn, query='', limit=200):
    text=_text(query,'Search',size=120)
    term=f'%{text}%'
    return conn.execute('''SELECT pe.id,pe.supplier_invoice_number,pe.supplier_invoice_date,
        COALESCE(s.supplier_name,'Unspecified supplier') supplier_name,
        (SELECT COUNT(*) FROM purchase_lines pl WHERE pl.purchase_entry_id=pe.id) product_lines,
        (SELECT COALESCE(SUM(line_total_paisa),0) FROM purchase_lines pl WHERE pl.purchase_entry_id=pe.id) total_paisa
      FROM purchase_entries pe LEFT JOIN suppliers s ON s.id=pe.supplier_id
      WHERE pe.supplier_invoice_number LIKE ? OR COALESCE(s.supplier_name,'') LIKE ?
      ORDER BY pe.supplier_invoice_date DESC,pe.entry_timestamp DESC LIMIT ?''',
      (term,term,max(1,min(int(limit),500)))).fetchall()


def returnable_purchase_batches(conn, purchase_entry_id):
    return conn.execute('''SELECT pl.id purchase_line_id,pe.id purchase_entry_id,
        ib.id batch_id,pl.product_id,pl.investor_id,
        p.sku,p.product_name,p.unit_name,i.investor_code,i.full_name,
        pl.quantity_received,ib.remaining_quantity,ib.unit_cost_paisa,
        pe.supplier_invoice_number,pe.supplier_invoice_date
      FROM purchase_lines pl
      JOIN purchase_entries pe ON pe.id=pl.purchase_entry_id
      JOIN inventory_batches ib ON ib.purchase_line_id=pl.id AND ib.batch_type='PURCHASE'
      JOIN products p ON p.id=pl.product_id
      JOIN investors i ON i.id=pl.investor_id
      WHERE pl.purchase_entry_id=? AND ib.remaining_quantity>0
      ORDER BY pl.rowid,ib.received_at''',(purchase_entry_id,)).fetchall()


def purchase_return_history(conn, limit=100):
    return conn.execute('''SELECT pr.id,pr.return_reference,pr.return_date,
       pe.supplier_invoice_number,COALESCE(s.supplier_name,'Unspecified supplier') supplier_name,
       COUNT(prl.id) line_count,COALESCE(SUM(prl.quantity_returned),0) returned_qty,
       COALESCE(SUM(prl.line_total_paisa),0) total_paisa
      FROM purchase_returns pr
      JOIN purchase_entries pe ON pe.id=pr.purchase_entry_id
      LEFT JOIN suppliers s ON s.id=pe.supplier_id
      JOIN purchase_return_lines prl ON prl.purchase_return_id=pr.id
      GROUP BY pr.id ORDER BY pr.created_at DESC LIMIT ?''',(max(1,min(int(limit),500)),)).fetchall()


def factory_payment_history(conn, limit=150):
    return conn.execute('''SELECT sp.id,sp.payment_date,sp.amount_paisa,sp.payment_method,
      COALESCE(s.supplier_name,'Collective / unspecified') supplier_name,
      COALESCE(sp.remarks,'') remarks
      FROM supplier_payments sp LEFT JOIN suppliers s ON s.id=sp.supplier_id
      ORDER BY sp.created_at DESC,sp.id DESC LIMIT ?''',(max(1,min(int(limit),500)),)).fetchall()


def _new_reference(conn):
    previous=conn.execute("SELECT return_reference FROM purchase_returns WHERE return_reference LIKE 'PR-%'").fetchall()
    seq=max((int(r[0][3:]) for r in previous if r[0][3:].isdigit()),default=0)+1
    return f'PR-{seq:06d}'


def post_purchase_return(conn, *, purchase_entry_id, return_date, lines, reason='', remarks='', idempotency_key=None):
    """Return part of received stock to factory, always from its original purchase batch.

    Does NOT create supplier payment or refund, or touch investor sales/profit.
    """
    purchase_entry_id=_text(purchase_entry_id,'Incoming stock invoice',True)
    return_date=_today(return_date)
    reason=_text(reason,'Return reason',True,400)
    remarks=_text(remarks,'Remarks',size=1000)
    if not lines or len(lines)>150:
        raise ValueError('Select 1 to 150 original purchase batches for the return.')
    checked=[]; seen=set()
    for item in lines:
        batch_id=_text(item.get('batch_id'),'Original stock batch',True)
        if batch_id in seen:
            raise ValueError('The same purchase batch is selected more than once.')
        seen.add(batch_id)
        checked.append((batch_id,_qty(item.get('quantity'))))
    result_id=idempotency_key or str(uuid.uuid4())
    if len(result_id)>128 or not result_id.strip():
        raise ValueError('Invalid return transaction identifier.')
    now=_now()
    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            pe=conn.execute('''SELECT id,supplier_id,supplier_invoice_date FROM purchase_entries
                               WHERE id=?''',(purchase_entry_id,)).fetchone()
            if pe is None:
                raise ValueError('Original factory invoice not found.')
            if return_date<pe['supplier_invoice_date']:
                raise ValueError('A return date cannot precede the original factory invoice date.')
            batches=[]
            for batch_id,quantity in checked:
                batch=conn.execute('''SELECT ib.id,ib.purchase_line_id,ib.product_id,ib.investor_id,
                                 ib.unit_cost_paisa,ib.remaining_quantity,pl.purchase_entry_id,
                                 COALESCE(ibal.available_qty,0) available_qty
                 FROM inventory_batches ib JOIN purchase_lines pl ON pl.id=ib.purchase_line_id
                 LEFT JOIN inventory_balances ibal
                   ON ibal.product_id=ib.product_id AND ibal.investor_id=ib.investor_id
                 WHERE ib.id=? AND ib.batch_type='PURCHASE' ''',(batch_id,)).fetchone()
                if batch is None or batch['purchase_entry_id'] != purchase_entry_id:
                    raise ValueError('The selected stock batch does not belong to the original invoice.')
                if quantity > Decimal(str(batch['remaining_quantity'])):
                    raise ValueError('Return quantity exceeds the available stock in the original invoice.')
                if quantity > Decimal(str(batch['available_qty'])):
                    raise ValueError('Insufficient investor stock available for purchase return.')
                batches.append((batch,quantity))
            reference=_new_reference(conn)
            conn.execute('''INSERT INTO purchase_returns
                (id,return_reference,purchase_entry_id,supplier_id,return_date,reason,remarks,created_at)
                VALUES(?,?,?,?,?,?,?,?)''',(result_id,reference,purchase_entry_id,pe['supplier_id'],
                     return_date,reason,remarks,now))
            _event(conn,'purchase_returns',result_id,'INSERT',
                   dict(conn.execute('SELECT * FROM purchase_returns WHERE id=?',(result_id,)).fetchone()),now)
            total=0
            for batch,qty in batches:
                line_id=str(uuid.uuid4())
                cost=int(batch['unit_cost_paisa']);value=line_total_paisa(qty,cost)
                # Triggers guard original invoice, batch ownership/cost and stock,
                # then apply stock and inventory-balance reductions atomically.
                conn.execute('''INSERT INTO purchase_return_lines
                 (id,purchase_return_id,purchase_line_id,inventory_batch_id,product_id,investor_id,
                  quantity_returned,unit_cost_paisa,line_total_paisa,created_at)
                 VALUES(?,?,?,?,?,?,?,?,?,?)''',(line_id,result_id,batch['purchase_line_id'],batch['id'],
                   batch['product_id'],batch['investor_id'],float(qty),cost,value,now))
                _event(conn,'purchase_return_lines',line_id,'INSERT',dict(conn.execute(
                    'SELECT * FROM purchase_return_lines WHERE id=?',(line_id,)).fetchone()),now)
                _event(conn,'inventory_batches',batch['id'],'UPDATE',dict(conn.execute(
                    'SELECT * FROM inventory_batches WHERE id=?',(batch['id'],)).fetchone()),now)
                pair=batch['product_id']+'::'+batch['investor_id']
                _event(conn,'inventory_balances',pair,'UPDATE',dict(conn.execute(
                    'SELECT * FROM inventory_balances WHERE product_id=? AND investor_id=?',
                    (batch['product_id'],batch['investor_id'])).fetchone()),now)
                total+=value
            return {'id':result_id,'return_reference':reference,'total_paisa':total,'lines':len(batches)}
    except sqlite3.IntegrityError as exc:
        raise ValueError('Purchase return was rejected: '+str(exc)) from exc


def post_factory_payment(conn, *, payment_date, amount, payment_method='CASH',
                         supplier_id=None, remarks='', idempotency_key=None):
    """Manual payment towards collective factory balance. Not tied to invoices/investors."""
    payment_date=_today(payment_date)
    paisa=_price(amount)
    if paisa<=0:
        raise ValueError('Factory payment amount must be greater than zero.')
    method=_text(payment_method,'Payment method',True,50).upper()
    if method not in ('CASH','BANK_TRANSFER','EASYPAISA','JAZZCASH','CHEQUE','OTHER'):
        raise ValueError('Unsupported factory payment method.')
    remarks=_text(remarks,'Remarks',size=1000)
    supplier_id=supplier_id or None
    transaction_id=idempotency_key or str(uuid.uuid4())
    if not transaction_id.strip() or len(transaction_id)>128:
        raise ValueError('Invalid factory payment identifier.')
    now=_now()
    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            if supplier_id is not None and not conn.execute('SELECT 1 FROM suppliers WHERE id=?',(supplier_id,)).fetchone():
                raise ValueError('Selected factory/supplier does not exist.')
            # Manual register supports an excess payment as a separately visible
            # collective factory credit, as in the v1.1 summary view.
            conn.execute('''INSERT INTO supplier_payments
              (id,supplier_id,payment_date,amount_paisa,payment_method,remarks,created_at)
              VALUES(?,?,?,?,?,?,?)''',(transaction_id,supplier_id,payment_date,paisa,method,remarks,now))
            _event(conn,'supplier_payments',transaction_id,'INSERT',dict(conn.execute(
                'SELECT * FROM supplier_payments WHERE id=?',(transaction_id,)).fetchone()),now)
            return {'id':transaction_id,'amount_paisa':paisa,'summary':factory_summary(conn)}
    except sqlite3.IntegrityError as exc:
        raise ValueError('Duplicate or invalid factory payment: '+str(exc)) from exc
