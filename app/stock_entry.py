"""Phase 2.2: motorcycle compatibility, suppliers and incoming investor-owned stock.

Records incoming inventory only, never factory procurement or purchase order creation.
Each stock receipt is a single atomic transaction. No existing invoice is editable.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import sqlite3
import uuid

from scripts.money import line_total_paisa
from .store import _event, _price, _text, stamp


def _quantity(value):
    try:
        result = Decimal(str(value).strip())
        if (not result.is_finite() or result <= 0 or result > Decimal('999999999')
                or result.as_tuple().exponent < -3):
            raise ValueError
        return result
    except (ValueError, InvalidOperation, TypeError) as exc:
        raise ValueError('Quantity must be positive with no more than 3 decimal places.') from exc


def _date(value):
    try:
        value = _text(value, 'Factory invoice date', True, 10)
        result = date.fromisoformat(value)
        if result.isoformat() != value:
            raise ValueError
        return value
    except ValueError as exc:
        raise ValueError('Factory invoice date must be a real date in YYYY-MM-DD format.') from exc


def list_motorcycle_models(conn):
    return conn.execute('''SELECT id,make_name,model_name,model_year
                           FROM motorcycle_models
                           ORDER BY COALESCE(make_name,'') COLLATE NOCASE,
                                    model_name COLLATE NOCASE, COALESCE(model_year,'')''').fetchall()


def model_label(row):
    make = (row['make_name'] or '').strip()
    name = (row['model_name'] or '').strip()
    year = (row['model_year'] or '').strip()
    return ' '.join(part for part in (make, name) if part) + (f' ({year})' if year else '')


def add_motorcycle_model(conn, *, make, model, year=''):
    make = _text(make, 'Motorcycle manufacturer', True, 90)
    model = _text(model, 'Motorcycle model', True, 90)
    year = _text(year, 'Model year', size=25)
    model_id = str(uuid.uuid4())
    now = stamp()
    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            # SQLite UNIQUE permits NULL; normalize optional year to the empty string.
            existing = conn.execute('''SELECT id FROM motorcycle_models
                WHERE LOWER(TRIM(COALESCE(make_name,'')))=LOWER(?)
                  AND LOWER(TRIM(model_name))=LOWER(?)
                  AND TRIM(COALESCE(model_year,''))=?''', (make, model, year)).fetchone()
            if existing:
                raise ValueError('This motorcycle make/model/year already exists.')
            conn.execute('''INSERT INTO motorcycle_models(id,make_name,model_name,model_year)
                            VALUES(?,?,?,?)''', (model_id, make, model, year))
            _event(conn, 'motorcycle_models', model_id, 'INSERT',
                   {'id': model_id, 'make_name': make, 'model_name': model, 'model_year': year}, now)
    except sqlite3.IntegrityError as exc:
        raise ValueError('This motorcycle model already exists or could not be saved.') from exc
    return model_id


def get_product_model_ids(conn, product_id):
    return [r[0] for r in conn.execute('''SELECT motorcycle_model_id
       FROM product_compatibility WHERE product_id=? ORDER BY motorcycle_model_id''', (product_id,))]


def list_suppliers(conn, *, only_active=True):
    clause = 'WHERE is_active=1' if only_active else ''
    return conn.execute(f'SELECT id,supplier_name,phone,is_active FROM suppliers {clause} ORDER BY supplier_name COLLATE NOCASE').fetchall()


def add_supplier(conn, *, name, phone=''):
    name = _text(name, 'Factory/supplier name', True, 180)
    phone = _text(phone, 'Supplier phone', size=60)
    new_id = str(uuid.uuid4())
    now = stamp()
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('''INSERT INTO suppliers(id,supplier_name,phone,is_primary,is_active,created_at,updated_at)
                        VALUES(?,?,?,0,1,?,?)''', (new_id, name, phone, now, now))
        _event(conn, 'suppliers', new_id, 'INSERT',
               dict(conn.execute('SELECT * FROM suppliers WHERE id=?', (new_id,)).fetchone()), now)
    return new_id


def active_products(conn):
    return conn.execute('''SELECT id,sku,product_name,unit_name FROM products
                           WHERE is_active=1 ORDER BY sku COLLATE NOCASE''').fetchall()


def active_investors(conn):
    return conn.execute('''SELECT id,investor_code,full_name FROM investors
                           WHERE is_active=1 ORDER BY investor_code COLLATE NOCASE''').fetchall()


def recent_receipts(conn, limit=50):
    return conn.execute('''SELECT pe.id,pe.supplier_invoice_number,pe.supplier_invoice_date,
          COALESCE(s.supplier_name,'Unspecified supplier') AS supplier_name,
          COUNT(pl.id) AS line_count,
          COALESCE(SUM(pl.line_total_paisa),0) AS total_paisa
          FROM purchase_entries pe
          LEFT JOIN suppliers s ON s.id=pe.supplier_id
          LEFT JOIN purchase_lines pl ON pl.purchase_entry_id=pe.id
          GROUP BY pe.id ORDER BY pe.entry_timestamp DESC, pe.id DESC LIMIT ?''', (limit,)).fetchall()


def receipt_lines(conn, receipt_id):
    return conn.execute('''SELECT pl.id,p.sku,p.product_name,i.investor_code,
                                 pl.quantity_received,pl.purchase_price_per_unit_paisa,pl.line_total_paisa
       FROM purchase_lines pl JOIN products p ON p.id=pl.product_id
       JOIN investors i ON i.id=pl.investor_id
       WHERE pl.purchase_entry_id=? ORDER BY pl.rowid''', (receipt_id,)).fetchall()


def receive_stock(conn, *, invoice_number, invoice_date, supplier_id=None,
                  lines, remarks='', received_timestamp=None):
    """Accept a single incoming factory invoice; assign each line to its real investor.

    Data is prevalidated before BEGIN IMMEDIATE and rechecked inside the transaction.
    A failure, including a duplicate invoice, leaves no partially posted stock.
    """
    invoice_number = _text(invoice_number, 'Factory invoice number', True, 120)
    invoice_date = _date(invoice_date)
    remarks = _text(remarks, 'Remarks', size=1000)
    if supplier_id in ('', None):
        supplier_id = None
    if not lines:
        raise ValueError('Add at least one stock line before saving the invoice.')
    if len(lines) > 300:
        raise ValueError('Too many stock lines for one incoming invoice.')
    checked = []
    for line in lines:
        product_id = _text(line.get('product_id'), 'Product', True)
        investor_id = _text(line.get('investor_id'), 'Investor', True)
        qty = _quantity(line.get('quantity'))
        cost = _price(line.get('unit_cost'))
        total = line_total_paisa(qty, cost)
        checked.append({'product_id':product_id, 'investor_id':investor_id,
                        'quantity': qty, 'unit_cost_paisa': cost, 'line_total_paisa': total})
    now = received_timestamp or datetime.now(timezone.utc).isoformat(timespec='microseconds')
    # Avoid user-editable timestamp: the stock enters FIFO in the order it is recorded.
    if received_timestamp is not None:
        datetime.fromisoformat(received_timestamp.replace('Z','+00:00'))
    header_id = str(uuid.uuid4())
    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            if supplier_id is not None:
                exists = conn.execute('SELECT 1 FROM suppliers WHERE id=? AND is_active=1', (supplier_id,)).fetchone()
                if not exists:
                    raise ValueError('The selected factory/supplier is no longer active.')
            for line in checked:
                product = conn.execute('SELECT is_active FROM products WHERE id=?', (line['product_id'],)).fetchone()
                investor = conn.execute('SELECT is_active FROM investors WHERE id=?', (line['investor_id'],)).fetchone()
                if product is None or product[0] != 1:
                    raise ValueError('An item uses an unknown or inactive product.')
                if investor is None or investor[0] != 1:
                    raise ValueError('An item uses an unknown or inactive investor.')
            conn.execute('''INSERT INTO purchase_entries
                (id,supplier_id,supplier_invoice_number,supplier_invoice_date,entry_timestamp,remarks,created_at)
                VALUES(?,?,?,?,?,?,?)''', (header_id, supplier_id, invoice_number, invoice_date, now, remarks, now))
            header = dict(conn.execute('SELECT * FROM purchase_entries WHERE id=?', (header_id,)).fetchone())
            _event(conn, 'purchase_entries', header_id, 'INSERT', header, now)
            total_paisa = 0
            base_receipt_time = datetime.fromisoformat(now.replace('Z','+00:00'))
            for line_index, line in enumerate(checked):
                # Maintain FIFO order between multiple price layers received
                # against one invoice; random batch IDs must not break the order.
                batch_received_at = (base_receipt_time + timedelta(microseconds=line_index)).isoformat(timespec='microseconds')
                line_id = str(uuid.uuid4())
                batch_id = str(uuid.uuid4())
                qty = str(line['quantity'])
                conn.execute('''INSERT INTO purchase_lines
                  (id,purchase_entry_id,product_id,investor_id,quantity_received,
                   purchase_price_per_unit_paisa,line_total_paisa,created_at)
                  VALUES(?,?,?,?,?,?,?,?)''',
                  (line_id,header_id,line['product_id'],line['investor_id'],qty,
                   line['unit_cost_paisa'],line['line_total_paisa'],now))
                _event(conn, 'purchase_lines', line_id, 'INSERT',
                       dict(conn.execute('SELECT * FROM purchase_lines WHERE id=?', (line_id,)).fetchone()), now)
                conn.execute('''INSERT INTO inventory_batches
                  (id,purchase_line_id,product_id,investor_id,batch_type,original_quantity,
                   remaining_quantity,unit_cost_paisa,received_at,source_reference)
                  VALUES(?,?,?,?,'PURCHASE',?,?,?,?,?)''',
                  (batch_id,line_id,line['product_id'],line['investor_id'],qty,qty,
                   line['unit_cost_paisa'],batch_received_at,invoice_number))
                _event(conn, 'inventory_batches', batch_id, 'INSERT',
                       dict(conn.execute('SELECT * FROM inventory_batches WHERE id=?', (batch_id,)).fetchone()), now)
                conn.execute('''INSERT INTO inventory_balances
                  (product_id,investor_id,available_qty,defective_qty,updated_at)
                  VALUES(?,?,?,0,?) ON CONFLICT(product_id,investor_id)
                  DO UPDATE SET available_qty=inventory_balances.available_qty+excluded.available_qty,
                                updated_at=excluded.updated_at''',
                  (line['product_id'],line['investor_id'],qty,now))
                balance = dict(conn.execute('''SELECT * FROM inventory_balances
                   WHERE product_id=? AND investor_id=?''', (line['product_id'],line['investor_id'])).fetchone())
                balance_key = line['product_id'] + '::' + line['investor_id']
                _event(conn, 'inventory_balances', balance_key, 'UPDATE', balance, now)
                total_paisa += line['line_total_paisa']
            return {'id':header_id, 'invoice_number':invoice_number,
                    'line_count':len(checked), 'total_paisa':total_paisa}
    except sqlite3.IntegrityError as exc:
        message = str(exc)
        if 'UNIQUE constraint failed: purchase_entries' in message:
            raise ValueError('This factory invoice number and date are already recorded for this supplier.') from exc
        raise ValueError('Incoming stock was not saved: ' + message) from exc
