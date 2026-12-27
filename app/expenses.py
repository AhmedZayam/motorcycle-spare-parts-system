"""SRS 17: collective and investor-tagged business expense ledger.

Amounts are integer paisa. New expenses default to Collective (investor_id NULL).
Changes are written atomically with sync-outbox events; no entry is silently deleted.
Investor tagging is for expense reporting only: all expenses remain included in
collective net business profit and do not change investor gross-profit calculations.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import sqlite3
import uuid

from .store import _event, _text, _price
from .expense_ownership_schema import (
    EXPENSE_SCOPE_ALL, EXPENSE_SCOPE_COLLECTIVE, ensure_expense_ownership_schema,
)

METHODS = ('CASH', 'BANK_TRANSFER', 'EASYPAISA', 'JAZZCASH', 'CHEQUE', 'OTHER')
SUGGESTED_CATEGORIES = ('Rent', 'Electricity', 'Salaries', 'Transportation', 'Packaging', 'Miscellaneous')


def _iso_date(value, label='Expense date'):
    value = _text(value, label, required=True, size=10)
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError
    except ValueError as exc:
        raise ValueError(f'{label} must be a valid YYYY-MM-DD date.') from exc
    return value


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def expense_owner_options(conn, *, active_only=True):
    """Return active investors for new entries, or all investors for historical filters."""
    ensure_expense_ownership_schema(conn)
    predicate = 'WHERE is_active=1' if active_only else ''
    return conn.execute(f'''SELECT id,investor_code,full_name,is_active FROM investors
        {predicate} ORDER BY investor_code COLLATE NOCASE,full_name COLLATE NOCASE''').fetchall()


def expense_owner_label(conn, investor_id):
    if investor_id in (None, EXPENSE_SCOPE_ALL):
        return 'All owners'
    if investor_id == EXPENSE_SCOPE_COLLECTIVE:
        return 'Collective'
    row = conn.execute('SELECT investor_code,full_name FROM investors WHERE id=?', (investor_id,)).fetchone()
    if not row:
        raise ValueError('Selected expense owner no longer exists. Refresh and try again.')
    return f"{row['investor_code']} - {row['full_name']}"


def _owner_filter(conn, investor_id):
    if investor_id in (None, EXPENSE_SCOPE_ALL):
        return None
    if investor_id == EXPENSE_SCOPE_COLLECTIVE:
        return EXPENSE_SCOPE_COLLECTIVE
    ident = _text(investor_id, 'Expense owner', required=True, size=128)
    if not conn.execute('SELECT 1 FROM investors WHERE id=?', (ident,)).fetchone():
        raise ValueError('Selected expense owner does not exist.')
    return ident


def expense_categories(conn, active_only=False):
    predicate = 'WHERE is_active=1' if active_only else ''
    return conn.execute(f'''SELECT id,category_name,is_active FROM expense_categories
        {predicate} ORDER BY category_name COLLATE NOCASE''').fetchall()


def add_expense_category(conn, name, *, idempotency_key=None):
    ensure_expense_ownership_schema(conn)
    name = _text(name, 'Expense category', required=True, size=80)
    key = idempotency_key or str(uuid.uuid4())
    now = _now()
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        matched = conn.execute('SELECT id,is_active FROM expense_categories WHERE category_name=? COLLATE NOCASE', (name,)).fetchone()
        if matched:
            raise ValueError('This expense category already exists. Select it from the list.')
        conn.execute('INSERT INTO expense_categories(id,category_name,is_active) VALUES (?,?,1)', (key,name))
        _event(conn,'expense_categories',key,'INSERT',{'id':key,'category_name':name,'is_active':1},now)
    return key


def post_expense(conn, *, expense_date, category_id, description, amount,
                 payment_method='CASH', remarks='', investor_id=None, idempotency_key=None):
    ensure_expense_ownership_schema(conn)
    expense_date = _iso_date(expense_date)
    category_id = _text(category_id, 'Expense category', required=True)
    description = _text(description, 'Description', required=True, size=400)
    remarks = _text(remarks, 'Remarks', size=1000)
    payment_method = _text(payment_method, 'Payment method', required=True, size=30)
    if payment_method not in METHODS:
        raise ValueError('Select a valid expense payment method.')
    amount_paisa = _price(amount)
    if amount_paisa <= 0:
        raise ValueError('Expense amount must be greater than zero.')
    owner_id = None
    if investor_id not in (None, '', EXPENSE_SCOPE_COLLECTIVE):
        owner_id = _text(investor_id, 'Expense owner', required=True, size=128)
        if not conn.execute('SELECT 1 FROM investors WHERE id=? AND is_active=1', (owner_id,)).fetchone():
            raise ValueError('Select an active investor or Collective for this expense.')
    key = idempotency_key or str(uuid.uuid4())
    if len(key)>128 or not key.strip():
        raise ValueError('Invalid expense transaction identifier.')
    now = _now()
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        if not conn.execute('SELECT 1 FROM expense_categories WHERE id=? AND is_active=1', (category_id,)).fetchone():
            raise ValueError('Selected expense category is not available.')
        conn.execute('''INSERT INTO business_expenses
             (id,expense_date,category_id,description,amount_paisa,payment_method,remarks,created_at,investor_id)
             VALUES (?,?,?,?,?,?,?,?,?)''',
             (key,expense_date,category_id,description,amount_paisa,payment_method,remarks,now,owner_id))
        payload={'id':key,'expense_date':expense_date,'category_id':category_id,
                 'description':description,'amount_paisa':amount_paisa,
                 'payment_method':payment_method,'remarks':remarks,'investor_id':owner_id,'created_at':now}
        _event(conn,'business_expenses',key,'INSERT',payload,now)
    return {'id':key,'amount_paisa':amount_paisa,'investor_id':owner_id}


def expense_summary(conn, *, date_from='', date_to='', category_id=None, search='', investor_id=None):
    """Return sum from the same filtered ledger as expense_history."""
    clauses, args = _filters(conn, date_from, date_to, category_id, search, investor_id)
    row = conn.execute('''SELECT COUNT(*) count, COALESCE(SUM(e.amount_paisa),0) total_paisa
        FROM business_expenses e LEFT JOIN expense_categories c ON c.id=e.category_id
        WHERE ''' + ' AND '.join(clauses), args).fetchone()
    return dict(row)


def _filters(conn, date_from, date_to, category_id, search, investor_id=None):
    ensure_expense_ownership_schema(conn)
    owner = _owner_filter(conn, investor_id)
    clauses=['1=1'];args=[]
    if date_from:
        clauses.append('e.expense_date>=?');args.append(_iso_date(date_from,'From date'))
    if date_to:
        clauses.append('e.expense_date<=?');args.append(_iso_date(date_to,'To date'))
    if date_from and date_to and date_from>date_to:
        raise ValueError('From date cannot be after To date.')
    if category_id:
        clauses.append('e.category_id=?');args.append(_text(category_id,'Expense category',True))
    if owner == EXPENSE_SCOPE_COLLECTIVE:
        clauses.append('e.investor_id IS NULL')
    elif owner is not None:
        clauses.append('e.investor_id=?');args.append(owner)
    term=_text(search,'Search',size=120)
    if term:
        clauses.append("(e.description LIKE ? OR COALESCE(c.category_name,'') LIKE ? OR COALESCE(e.remarks,'') LIKE ?)")
        args.extend([f'%{term}%']*3)
    return clauses,args


def expense_history(conn, *, date_from='', date_to='', category_id=None, search='', investor_id=None, limit=500):
    ensure_expense_ownership_schema(conn)
    if investor_id not in (None, '', EXPENSE_SCOPE_ALL, EXPENSE_SCOPE_COLLECTIVE):
        _owner_filter(conn, investor_id)
    clauses,args = _filters(conn, date_from, date_to, category_id, search, investor_id)
    limit=max(1,min(int(limit),2000))
    return conn.execute('''SELECT e.id,e.expense_date,e.description,e.amount_paisa,
      COALESCE(e.payment_method,'') payment_method,COALESCE(e.remarks,'') remarks,
      COALESCE(c.category_name,'Uncategorized') category_name,
      COALESCE(i.investor_code||' - '||i.full_name,'Collective') owner_label,
      e.investor_id
      FROM business_expenses e LEFT JOIN expense_categories c ON c.id=e.category_id
      LEFT JOIN investors i ON i.id=e.investor_id
      WHERE ''' + ' AND '.join(clauses) +
      ' ORDER BY e.expense_date DESC,e.created_at DESC,e.id DESC LIMIT ?', (*args,limit)).fetchall()


def category_totals(conn, *, date_from='', date_to='', investor_id=None):
    ensure_expense_ownership_schema(conn)
    if investor_id not in (None, '', EXPENSE_SCOPE_ALL, EXPENSE_SCOPE_COLLECTIVE):
        _owner_filter(conn, investor_id)
    clauses,args=_filters(conn,date_from,date_to,None,'',investor_id)
    return conn.execute('''SELECT COALESCE(c.category_name,'Uncategorized') category_name,
      COUNT(*) count, SUM(e.amount_paisa) total_paisa
      FROM business_expenses e LEFT JOIN expense_categories c ON c.id=e.category_id
      WHERE '''+' AND '.join(clauses)+
      ' GROUP BY e.category_id ORDER BY total_paisa DESC, category_name COLLATE NOCASE',args).fetchall()
