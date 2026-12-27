"""Phase 3.7: SRS 8.3 manual stock corrections, owned by one investor.

Delegates inventory changes to the existing v1.1 inventory business rules. This
module adds operator input validation, one atomic transaction, cloud outbox
records, and a read-only adjustment ledger. It never writes sales or payments.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import sqlite3
import uuid

from scripts.business_rules import apply_stock_increase, apply_stock_decrease
from scripts.money import line_total_paisa
from .store import _event, _price, _text

MAX_QTY = Decimal('999999999')


def _quantity(value):
    try:
        qty = Decimal(str(value).strip())
        if (not qty.is_finite() or qty <= 0 or qty > MAX_QTY
                or qty.as_tuple().exponent < -3):
            raise ValueError
        return qty
    except (TypeError, ValueError, InvalidOperation) as exc:
        raise ValueError('Enter a positive quantity with at most three decimal places.') from exc


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def adjustment_options(conn, *, include_inactive=False):
    """Active products/investors are selectable; historic inactive rows still report."""
    where = '' if include_inactive else 'WHERE is_active=1'
    products = conn.execute('SELECT id,sku,product_name,unit_name,is_active FROM products '+where+
                            ' ORDER BY sku COLLATE NOCASE').fetchall()
    investors = conn.execute('SELECT id,investor_code,full_name,is_active FROM investors '+where+
                             ' ORDER BY investor_code COLLATE NOCASE').fetchall()
    return {'products': [dict(r) for r in products], 'investors': [dict(r) for r in investors]}


def stock_position(conn, *, product_id, investor_id):
    r = conn.execute('''SELECT p.id product_id,p.sku,p.product_name,p.unit_name,
       i.id investor_id,i.investor_code,i.full_name,
       COALESCE(b.available_qty,0) available_qty,COALESCE(b.defective_qty,0) defective_qty
       FROM products p JOIN investors i ON i.id=?
       LEFT JOIN inventory_balances b ON b.product_id=p.id AND b.investor_id=i.id
       WHERE p.id=?''',(investor_id,product_id)).fetchone()
    if r is None: raise ValueError('Selected product or investor does not exist.')
    result=dict(r)
    layers=conn.execute('''SELECT remaining_quantity,unit_cost_paisa FROM inventory_batches
        WHERE product_id=? AND investor_id=? AND remaining_quantity>0
        ORDER BY received_at,rowid''',(product_id,investor_id)).fetchall()
    batch_qty=sum((Decimal(str(l['remaining_quantity'])) for l in layers), Decimal('0'))
    available=Decimal(str(result['available_qty']))
    if batch_qty!=available:
        raise ValueError('Stock balance and inventory batches do not reconcile. Do not post an adjustment.')
    result['fifo_stock_value_paisa']=sum(line_total_paisa(Decimal(str(l['remaining_quantity'])),int(l['unit_cost_paisa'])) for l in layers)
    return result


def post_stock_adjustment(conn, *, product_id, investor_id, adjustment_type,
                          quantity, reason, unit_cost=None, idempotency_key=None):
    """Post a durable, inventory-traceable stock change with sync events.

    - INCREASE requires a manually specified PKR unit cost.
    - DECREASE uses the recorded purchase costs of existing stock; the operator cannot override cost.
    - No sales, profit, customer balance, or factory payment posting.
    """
    product_id=_text(product_id,'Product',True)
    investor_id=_text(investor_id,'Investor',True)
    movement=_text(adjustment_type,'Adjustment type',True,8).upper()
    if movement not in ('INCREASE','DECREASE'):
        raise ValueError('Select a stock increase or decrease.')
    qty=_quantity(quantity)
    reason=_text(reason,'Adjustment reason',True,400)
    if movement=='INCREASE':
        if unit_cost is None or not str(unit_cost).strip():
            raise ValueError('A manual unit purchase cost is required for stock increases.')
        manual_cost_paisa=_price(unit_cost)
    else:
        if unit_cost is not None and str(unit_cost).strip():
            raise ValueError('Stock decreases use the recorded purchase costs of existing stock; do not enter a manual cost.')
        manual_cost_paisa=None
    key=idempotency_key or str(uuid.uuid4())
    if len(key)>128 or not key.strip():raise ValueError('Invalid adjustment transaction identifier.')
    stamp=_now()
    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            for table,ident,label in (('products',product_id,'Product'),('investors',investor_id,'Investor')):
                match=conn.execute(f'SELECT is_active FROM {table} WHERE id=?',(ident,)).fetchone()
                if match is None:raise ValueError(f'{label} does not exist.')
                if not match['is_active']:raise ValueError(f'{label} is inactive and cannot be adjusted.')
            before=stock_position(conn,product_id=product_id,investor_id=investor_id)
            if movement=='INCREASE':
                cost_paisa=apply_stock_increase(conn,adjustment_id=key,product_id=product_id,
                    investor_id=investor_id,quantity=qty,manual_unit_cost_paisa=manual_cost_paisa,
                    reason=reason,timestamp=stamp)
                signed_cost_paisa=cost_paisa
            else:
                if qty>Decimal(str(before['available_qty'])):
                    raise ValueError('Stock decrease exceeds this investor\'s available stock.')
                cost_paisa,_=apply_stock_decrease(conn,adjustment_id=key,product_id=product_id,
                    investor_id=investor_id,quantity=qty,reason=reason,timestamp=stamp)
                signed_cost_paisa=-cost_paisa
            row=dict(conn.execute('SELECT * FROM stock_adjustments WHERE id=?',(key,)).fetchone())
            _event(conn,'stock_adjustments',key,'INSERT',row,stamp)
            if movement=='INCREASE':
                batch_id='adjustment-batch-'+key
                _event(conn,'inventory_batches',batch_id,'INSERT',dict(conn.execute(
                    'SELECT * FROM inventory_batches WHERE id=?',(batch_id,)).fetchone()),stamp)
            else:
                for consumed in conn.execute('SELECT * FROM stock_adjustment_batch_consumptions WHERE stock_adjustment_id=? ORDER BY rowid',(key,)):
                    _event(conn,'stock_adjustment_batch_consumptions',consumed['id'],'INSERT',dict(consumed),stamp)
                    batch_id=consumed['inventory_batch_id']
                    _event(conn,'inventory_batches',batch_id,'UPDATE',dict(conn.execute(
                        'SELECT * FROM inventory_batches WHERE id=?',(batch_id,)).fetchone()),stamp)
            balance=dict(conn.execute('SELECT * FROM inventory_balances WHERE investor_id=? AND product_id=?',
                         (investor_id,product_id)).fetchone())
            _event(conn,'inventory_balances',product_id+'::'+investor_id,'UPDATE',balance,stamp)
            after=stock_position(conn,product_id=product_id,investor_id=investor_id)
            return {'id':key,'adjustment_type':movement,'quantity':str(qty),
                    'signed_stock_value_paisa':signed_cost_paisa,
                    'before_qty':str(before['available_qty']),'after_qty':str(after['available_qty']),
                    'timestamp':stamp}
    except sqlite3.IntegrityError as exc:
        raise ValueError('Stock correction rejected; no inventory was changed: '+str(exc)) from exc


def adjustment_history(conn, *, search='', limit=200):
    text=_text(search,'Search',size=120)
    pattern='%'+text+'%'
    return conn.execute('''SELECT a.id,a.adjustment_timestamp,a.adjustment_type,a.quantity,
           a.unit_cost_paisa,a.reason,a.cost_trace_status,
           p.sku,p.product_name,p.unit_name,i.investor_code,i.full_name,
           (SELECT COALESCE(SUM(sc.total_cost_paisa),0)
              FROM stock_adjustment_batch_consumptions sc
              WHERE sc.stock_adjustment_id=a.id) consumed_cost_paisa
           FROM stock_adjustments a
           JOIN products p ON p.id=a.product_id JOIN investors i ON i.id=a.investor_id
           WHERE ?='' OR p.sku LIKE ? OR p.product_name LIKE ? OR i.investor_code LIKE ?
               OR i.full_name LIKE ? OR a.reason LIKE ? OR a.id LIKE ?
           ORDER BY a.adjustment_timestamp DESC,a.id DESC LIMIT ?''',
           (text,pattern,pattern,pattern,pattern,pattern,pattern,max(1,min(int(limit),1000)))).fetchall()


def adjustment_totals(conn):
    row=conn.execute('''SELECT COUNT(*) adjustment_count,
              COALESCE(SUM(CASE WHEN adjustment_type='INCREASE' THEN quantity ELSE 0 END),0) increased_qty,
              COALESCE(SUM(CASE WHEN adjustment_type='DECREASE' THEN quantity ELSE 0 END),0) decreased_qty
              FROM stock_adjustments''').fetchone()
    return dict(row)
