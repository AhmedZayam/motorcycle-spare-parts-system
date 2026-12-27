"""Phase 3.1 - finalized, investor-allocated, purchase-cost-tracked local shop sales.

All operations are atomic and use the activated SQLite v1.1 rules. No credit or
payment is recorded here; full invoice amounts become outstanding receivables.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import sqlite3
import uuid

from scripts.money import (to_paisa, line_total_paisa, calculate_tax_paisa,
                           allocate_proportionally_paisa)
from .store import _event, _text

MAX_LINES = 150


def quantity(value):
    try:
        q = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Quantity must be a positive number with up to 3 decimal places.") from exc
    if (not q.is_finite() or q <= 0 or q > Decimal('999999999')
            or q.as_tuple().exponent < -3):
        raise ValueError("Quantity must be positive with at most 3 decimal places.")
    return q


def price_paisa(value, label="Amount"):
    try:
        d = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a valid PKR amount.") from exc
    if not d.is_finite() or d < 0 or d > Decimal('999999999999.99') or d.as_tuple().exponent < -2:
        raise ValueError(f"{label} must be a nonnegative amount with up to 2 decimal places.")
    return to_paisa(d)


def sale_date(value):
    value = _text(value, "Actual sale date", True, 10)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("Actual sale date must be YYYY-MM-DD.") from exc
    if parsed.isoformat() != value:
        raise ValueError("Actual sale date must be YYYY-MM-DD.")
    return value


def tax_rate(value):
    try:
        d = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Tax rate must be a number between 0 and 100.") from exc
    if not d.is_finite() or d < 0 or d > 100 or d.as_tuple().exponent < -2:
        raise ValueError("Tax rate must be between 0 and 100 with at most 2 decimals.")
    return d


def sale_products(conn):
    return conn.execute("""SELECT p.id,p.sku,p.product_name,p.unit_name,p.default_selling_price_paisa,
                COALESCE(SUM(b.available_qty),0) available
        FROM products p LEFT JOIN inventory_balances b ON b.product_id=p.id
        WHERE p.is_active=1
        GROUP BY p.id ORDER BY p.product_name COLLATE NOCASE""").fetchall()


def sale_customers(conn):
    return conn.execute("""SELECT id,customer_name,shop_name,phone_number,address
        FROM customers WHERE is_active=1 ORDER BY shop_name COLLATE NOCASE,customer_name COLLATE NOCASE""").fetchall()


def sale_investors(conn, product_id):
    return conn.execute("""SELECT i.id,i.investor_code,i.full_name,b.available_qty
        FROM inventory_balances b JOIN investors i ON i.id=b.investor_id
        WHERE b.product_id=? AND b.available_qty>0 AND i.is_active=1
        ORDER BY i.investor_code COLLATE NOCASE""", (product_id,)).fetchall()


def models_for_sale(conn, product_id):
    return conn.execute("""SELECT m.id,m.make_name,m.model_name,m.model_year
       FROM product_compatibility pc JOIN motorcycle_models m ON m.id=pc.motorcycle_model_id
       WHERE pc.product_id=? ORDER BY m.make_name COLLATE NOCASE,m.model_name COLLATE NOCASE,m.model_year""", (product_id,)).fetchall()


def invoice_list(conn, limit=100):
    return conn.execute("""SELECT s.id,s.invoice_number,s.actual_sale_date,s.sale_type,
        COALESCE(s.customer_shop_snapshot,s.customer_name_snapshot,'') customer,
        s.grand_total_paisa,s.status,
        COALESCE((SELECT SUM(b.outstanding_amount_paisa) FROM invoice_investor_balances b
                  WHERE b.sale_id=s.id),0) outstanding_paisa
        FROM sales s WHERE s.status IN ('FINALIZED','CANCELLED')
        ORDER BY s.entry_timestamp DESC,s.invoice_number DESC LIMIT ?""", (limit,)).fetchall()


def invoice_detail(conn, sale_id):
    sale = conn.execute("SELECT * FROM sales WHERE id=? AND status IN ('FINALIZED','CANCELLED')", (sale_id,)).fetchone()
    if sale is None:
        raise ValueError("Invoice not found or not finalized.")
    lines = conn.execute("""SELECT si.* FROM sale_items si WHERE si.sale_id=? ORDER BY si.rowid""", (sale_id,)).fetchall()
    paid = conn.execute("""SELECT COALESCE(SUM(amount_paid_paisa),0) FROM invoice_investor_balances WHERE sale_id=?""",(sale_id,)).fetchone()[0]
    outstanding = conn.execute("""SELECT COALESCE(SUM(outstanding_amount_paisa),0) FROM invoice_investor_balances WHERE sale_id=?""",(sale_id,)).fetchone()[0]
    company = conn.execute("SELECT * FROM company_settings WHERE id=1").fetchone()
    return {"sale":dict(sale),"items":[dict(row) for row in lines],
            "paid_paisa":int(paid),"outstanding_paisa":int(outstanding),
            "company":dict(company) if company else {"business_name":"Motorcycle Spare Parts"}}


def next_invoice_number(conn):
    # Called only inside BEGIN IMMEDIATE. Sequence never reuses cancelled invoices.
    seen = {r[0] for r in conn.execute("SELECT invoice_number FROM sales")}
    largest = 0
    for number in seen:
        if number.startswith("INV-") and number[4:].isdigit():
            largest = max(largest,int(number[4:]))
    while True:
        largest += 1
        candidate = f"INV-{largest:06d}"
        if candidate not in seen:
            return candidate


def _check_items(lines):
    if not isinstance(lines,(tuple,list)) or not 1 <= len(lines) <= MAX_LINES:
        raise ValueError("Add 1 to 150 product lines to the invoice.")
    checked=[]
    for index, line in enumerate(lines):
        if not isinstance(line,dict):
            raise ValueError(f"Invalid product line #{index+1}.")
        product_id=_text(line.get("product_id"),"Product",True,80)
        model_id=line.get("model_id") or None
        qty=quantity(line.get("quantity"))
        price=price_paisa(line.get("unit_price"),"Selling price")
        discount=price_paisa(line.get("item_discount","0"),"Item discount")
        gross=line_total_paisa(qty,price)
        if discount>gross:
            raise ValueError(f"Item discount exceeds gross amount on line #{index+1}.")
        allocations=line.get("allocations")
        if not isinstance(allocations,(list,tuple)) or not allocations:
            raise ValueError(f"Allocate stock to investor(s) on line #{index+1}.")
        by_investor={}
        for owner in allocations:
            investor_id=_text(owner.get("investor_id"),"Investor",True,80)
            allocated=quantity(owner.get("quantity"))
            by_investor[investor_id]=by_investor.get(investor_id,Decimal(0))+allocated
        if sum(by_investor.values(),Decimal(0)) != qty:
            raise ValueError(f"Investor quantities must exactly equal the sold quantity on line #{index+1}.")
        checked.append({"product_id":product_id,"model_id":model_id,"quantity":qty,
                        "unit_price_paisa":price,"gross_paisa":gross,
                        "discount_paisa":discount,"net_paisa":gross-discount,
                        "allocations":by_investor})
    return checked


def preview_sale(lines, invoice_discount="0", tax_percentage="0"):
    checked=_check_items(lines)
    discount=price_paisa(invoice_discount,"Invoice discount")
    subtotal=sum(item["gross_paisa"] for item in checked)
    item_discounts=sum(item["discount_paisa"] for item in checked)
    if discount>subtotal-item_discounts:
        raise ValueError("Invoice discount cannot exceed the net subtotal.")
    taxable=subtotal-item_discounts-discount
    rate=tax_rate(tax_percentage)
    tax=calculate_tax_paisa(taxable,rate)
    return {"subtotal_paisa":subtotal,"item_discount_total_paisa":item_discounts,
            "invoice_discount_total_paisa":discount,"taxable_amount_paisa":taxable,
            "tax_percentage":str(rate),"tax_amount_paisa":tax,
            "grand_total_paisa":taxable+tax}


def post_sale(conn, *, sale_type, actual_sale_date, lines,
              customer_id=None, customer_name="", customer_shop="",
              customer_phone="", customer_address="", save_customer=False,
              invoice_discount="0", tax_percentage="0", remarks="",
              consent_confirmed=False):
    """Post one finalized invoice or leave the database byte-state unchanged.

    Sale is on credit initially, including possible zero outstanding. The payment
    milestone will record full/partial payments later. Investor receivables include
    allocated tax, but net sales revenue/profit exclude tax.
    """
    if sale_type not in ("PRE_ORDER","DISTRIBUTION_RUN"):
        raise ValueError("Choose Pre-Order or Distribution Run sale.")
    sale_day=sale_date(actual_sale_date)
    checked=_check_items(lines)
    totals=preview_sale(lines,invoice_discount,tax_percentage)
    remarks=_text(remarks,"Remarks",size=1000)
    customer_name=_text(customer_name,"Customer name",size=180)
    customer_shop=_text(customer_shop,"Customer shop",size=180)
    customer_phone=_text(customer_phone,"Customer phone",size=60)
    customer_address=_text(customer_address,"Customer address",size=500)
    if not customer_name and not customer_shop:
        raise ValueError("Provide a customer name or shop name.")
    if not consent_confirmed:
        raise ValueError("Confirm that investor allocation and verbal stock consent are authorized.")
    if customer_id is not None:
        customer_id=_text(customer_id,"Customer",True,80)
    if customer_id and save_customer:
        raise ValueError("An existing customer is already saved; uncheck Save new customer.")
    now=datetime.now(timezone.utc).isoformat(timespec="microseconds")
    sale_id=str(uuid.uuid4())
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if customer_id:
                exists=conn.execute("SELECT is_active FROM customers WHERE id=?",(customer_id,)).fetchone()
                if exists is None or exists[0]!=1:
                    raise ValueError("Selected customer is not active. Refresh and try again.")
            elif save_customer:
                customer_id=str(uuid.uuid4())
                conn.execute("""INSERT INTO customers(id,customer_name,shop_name,phone_number,address,is_active,created_at,updated_at)
                    VALUES(?,?,?,?,?,1,?,?)""",(customer_id,customer_name or customer_shop,customer_shop,customer_phone,customer_address,now,now))
                _event(conn,"customers",customer_id,"INSERT",dict(conn.execute("SELECT * FROM customers WHERE id=?",(customer_id,)).fetchone()),now)
            inv_no=next_invoice_number(conn)
            conn.execute("""INSERT INTO sales
                (id,invoice_number,sale_type,actual_sale_date,entry_timestamp,customer_id,
                 customer_name_snapshot,customer_shop_snapshot,customer_phone_snapshot,
                 customer_address_snapshot,subtotal_paisa,item_discount_total_paisa,
                 invoice_discount_total_paisa,taxable_amount_paisa,tax_percentage,
                 tax_amount_paisa,grand_total_paisa,status,remarks,created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'DRAFT',?,?)""",
                (sale_id,inv_no,sale_type,sale_day,now,customer_id,
                 customer_name or None,customer_shop or None,customer_phone or None,customer_address or None,
                 totals['subtotal_paisa'],totals['item_discount_total_paisa'],totals['invoice_discount_total_paisa'],
                 totals['taxable_amount_paisa'],totals['tax_percentage'],totals['tax_amount_paisa'],
                 totals['grand_total_paisa'],remarks,now))
            allocations_for_discount=[]
            pending=[]
            for line in checked:
                product=conn.execute("""SELECT id,sku,product_name,unit_name,is_active FROM products WHERE id=?""",(line['product_id'],)).fetchone()
                if product is None or product['is_active']!=1:
                    raise ValueError("One product is inactive or missing. Refresh product list.")
                model=None
                if line['model_id']:
                    model=conn.execute("""SELECT m.id,m.make_name,m.model_name,m.model_year
                        FROM motorcycle_models m JOIN product_compatibility pc ON pc.motorcycle_model_id=m.id
                        WHERE m.id=? AND pc.product_id=?""",(line['model_id'],line['product_id'])).fetchone()
                    if not model:
                        raise ValueError("Selected motorcycle is not compatible with the product.")
                item_id=str(uuid.uuid4())
                conn.execute("""INSERT INTO sale_items
                     (id,sale_id,product_id,motorcycle_model_id,product_name_snapshot,sku_snapshot,
                      snapshot_quality,motorcycle_make_snapshot,motorcycle_model_snapshot,motorcycle_year_snapshot,
                      quantity,unit_name_snapshot,selling_price_per_unit_paisa,gross_amount_paisa,
                      item_discount_amount_paisa,line_net_before_invoice_discount_paisa,created_at)
                     VALUES (?,?,?,?,?,?,'CAPTURED_AT_SALE',?,?,?,?,?,?,?,?,?,?)""",
                     (item_id,sale_id,line['product_id'],line['model_id'],product['product_name'],product['sku'],
                      model['make_name'] if model else None,model['model_name'] if model else None,
                      model['model_year'] if model else None,str(line['quantity']),product['unit_name'],
                      line['unit_price_paisa'],line['gross_paisa'],line['discount_paisa'],line['net_paisa'],now))
                split=dict(allocate_proportionally_paisa(line['net_paisa'],list(line['allocations'].items())))
                for investor_id, qty in line['allocations'].items():
                    owner=conn.execute("SELECT is_active FROM investors WHERE id=?",(investor_id,)).fetchone()
                    if not owner or owner['is_active']!=1:
                        raise ValueError("An allocated investor is inactive or missing.")
                    balance=conn.execute("SELECT available_qty FROM inventory_balances WHERE product_id=? AND investor_id=?",
                                         (line['product_id'],investor_id)).fetchone()
                    if not balance or Decimal(str(balance['available_qty']))<qty:
                        raise ValueError(f"Insufficient stock for the assigned investor on {product['sku']}.")
                    allocation_id=str(uuid.uuid4())
                    pending.append({"id":allocation_id,"item_id":item_id,"product_id":line['product_id'],
                                    "investor_id":investor_id,"quantity":qty,"pre_discount_paisa":split[investor_id]})
                    allocations_for_discount.append((allocation_id,split[investor_id]))
            discount_by_id=dict(allocate_proportionally_paisa(totals['invoice_discount_total_paisa'],allocations_for_discount))
            tax_weights=[]
            for alloc in pending:
                alloc['discount_paisa']=discount_by_id[alloc['id']]
                alloc['net_revenue_paisa']=alloc['pre_discount_paisa']-alloc['discount_paisa']
                if alloc['net_revenue_paisa'] < 0:
                    raise ValueError("Invoice discount allocation exceeded a line's revenue.")
                tax_weights.append((alloc['id'],alloc['net_revenue_paisa']))
            tax_by_id=dict(allocate_proportionally_paisa(totals['tax_amount_paisa'],tax_weights))
            receivables={}
            for alloc in pending:
                alloc_id=alloc['id']
                conn.execute("""INSERT INTO sale_allocations
                    (id,sale_item_id,investor_id,quantity,allocated_invoice_discount_paisa,
                     net_sales_revenue_paisa,fifo_cogs_paisa,investor_consent_confirmed,created_at)
                    VALUES(?,?,?,?,?,?,0,1,?)""",
                    (alloc_id,alloc['item_id'],alloc['investor_id'],str(alloc['quantity']),
                     alloc['discount_paisa'],alloc['net_revenue_paisa'],now))
                remaining=alloc['quantity']; cogs=0
                batches=conn.execute("""SELECT id,remaining_quantity,unit_cost_paisa
                    FROM inventory_batches
                    WHERE product_id=? AND investor_id=? AND remaining_quantity>0
                    ORDER BY received_at,id""",(alloc['product_id'],alloc['investor_id'])).fetchall()
                for batch in batches:
                    if remaining==0:break
                    take=min(remaining,Decimal(str(batch['remaining_quantity'])))
                    cost=line_total_paisa(take,int(batch['unit_cost_paisa']))
                    conn.execute("""INSERT INTO fifo_consumptions
                        (id,sale_allocation_id,inventory_batch_id,quantity_consumed,unit_cost_paisa,total_cost_paisa)
                        VALUES(?,?,?,?,?,?)""",
                        (str(uuid.uuid4()),alloc_id,batch['id'],str(take),int(batch['unit_cost_paisa']),cost))
                    cogs+=cost; remaining-=take
                if remaining:
                    raise ValueError("Insufficient available stock to fulfill the investor's quantity.")
                conn.execute("UPDATE sale_allocations SET fifo_cogs_paisa=? WHERE id=?",(cogs,alloc_id))
                receivables[alloc['investor_id']]=receivables.get(alloc['investor_id'],0)+alloc['net_revenue_paisa']+tax_by_id[alloc_id]
            conn.execute("UPDATE sales SET status='FINALIZED' WHERE id=?",(sale_id,))
            for investor_id,amount in receivables.items():
                conn.execute("""INSERT INTO invoice_investor_balances
                     (id,sale_id,investor_id,net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa)
                     VALUES(?,?,?,?,0,?)""",(str(uuid.uuid4()),sale_id,investor_id,amount,amount))
            if sum(receivables.values())!=totals['grand_total_paisa']:
                raise ValueError("Investor receivables do not match invoice total.")
            _event(conn,'sales',sale_id,'INSERT',{'id':sale_id,'invoice_number':inv_no,'actual_sale_date':sale_day,
                                                'sale_type':sale_type,'status':'FINALIZED',
                                                'grand_total_paisa':totals['grand_total_paisa']},now)
            conn.execute("""INSERT INTO activity_logs(id,event_type,transaction_type,transaction_id,event_timestamp,details)
                         VALUES(?,?,?,?,?,?)""",
                         (str(uuid.uuid4()),'SALE_FINALIZED','SALES',sale_id,now,f"Invoice {inv_no} finalized"))
    except sqlite3.IntegrityError as exc:
        raise ValueError(f"Invoice could not be finalized: {exc}") from exc
    return {'sale_id':sale_id,'invoice_number':inv_no,**totals,
            'line_count':len(checked),'investor_count':len(receivables)}
