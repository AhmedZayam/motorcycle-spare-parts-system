"""Read-only payments/receivables drilldowns for the local shop dashboard.

Money uses integer paisa. Quick-sale customer identities are deliberately
kept separate per invoice; matching display names do not imply same customer.
"""
from __future__ import annotations


def _customer_info(row):
    key = ('S:' + row['customer_id']) if row['customer_id'] else ('Q:' + row['sale_id'])
    name = row['customer_shop_snapshot'] or row['customer_name_snapshot'] or row['invoice_number']
    return key, name, row['customer_name_snapshot'] or '', row['customer_phone_snapshot'] or ''


def outstanding_breakdown(conn):
    """Outstanding by customer, investor and invoice/investor share.

    No joins against product lines or payments: those would multiply receivables.
    Original finalized invoices with 0 due remain in the invoice drill-down.
    """
    rows=conn.execute('''SELECT s.id sale_id,s.customer_id,s.customer_shop_snapshot,
      s.customer_name_snapshot,s.customer_phone_snapshot,s.invoice_number,s.actual_sale_date,
      i.id investor_id,i.investor_code,i.full_name,
      b.net_receivable_paisa,b.amount_paid_paisa,b.outstanding_amount_paisa
      FROM invoice_investor_balances b
      JOIN sales s ON s.id=b.sale_id AND s.status='FINALIZED'
      JOIN investors i ON i.id=b.investor_id
      ORDER BY s.actual_sale_date,s.invoice_number,i.investor_code''').fetchall()
    customers={};investors={};details=[]
    for r in rows:
        key,name,contact,phone=_customer_info(r)
        cust=customers.setdefault(key,{'key':key,'customer':name,'contact':contact,'phone':phone,
                  'saved':key.startswith('S:'),'due_paisa':0,'paid_paisa':0,'invoice_ids':set()})
        owner=investors.setdefault(r['investor_id'],{'id':r['investor_id'],
                  'investor_code':r['investor_code'],'investor':r['full_name'],
                  'due_paisa':0,'paid_paisa':0,'invoice_ids':set(),'customer_keys':set()})
        due=int(r['outstanding_amount_paisa']);paid=int(r['amount_paid_paisa'])
        cust['due_paisa']+=due;cust['paid_paisa']+=paid;cust['invoice_ids'].add(r['sale_id'])
        owner['due_paisa']+=due;owner['paid_paisa']+=paid
        owner['invoice_ids'].add(r['sale_id']);owner['customer_keys'].add(key)
        details.append({'customer_key':key,'customer':name,'investor_id':r['investor_id'],
           'investor_code':r['investor_code'],'investor':r['full_name'],
           'invoice_number':r['invoice_number'],'sale_date':r['actual_sale_date'],
           'sale_id':r['sale_id'],'due_paisa':due,'paid_paisa':paid})
    out_c=[];out_i=[]
    for c in customers.values():
        c['invoice_count']=len(c.pop('invoice_ids'));out_c.append(c)
    for i in investors.values():
        i['invoice_count']=len(i.pop('invoice_ids'))
        i['customer_count']=len(i.pop('customer_keys'));out_i.append(i)
    out_c.sort(key=lambda x:(x['customer'].casefold(),x['key']))
    out_i.sort(key=lambda x:(x['investor_code'].casefold(),x['id']))
    total=int(conn.execute('''SELECT COALESCE(SUM(b.outstanding_amount_paisa),0)
        FROM invoice_investor_balances b JOIN sales s ON s.id=b.sale_id
        WHERE s.status='FINALIZED' ''').fetchone()[0])
    if sum(r['due_paisa'] for r in out_c)!=total or sum(r['due_paisa'] for r in out_i)!=total:
        raise ValueError('Investor/customer outstanding balances do not reconcile.')
    return {'total_paisa':total,'customers':out_c,'investors':out_i,'details':details}


def payment_breakdown(conn):
    """Each receipt counted ONCE, while invoice and investor splits remain inspectable."""
    receipts=[dict(r) for r in conn.execute('''SELECT id,payment_date,amount_paisa,
        payment_method,reference_number,created_at
        FROM customer_payments WHERE allocation_status='ALLOCATED'
        ORDER BY created_at DESC,id''')]
    inv_rows=conn.execute('''SELECT cp.id receipt_id,cp.payment_date,cp.payment_method,
      cp.reference_number,cp.created_at,pa.id allocation_id,pa.amount_allocated_paisa,
      s.id sale_id,s.invoice_number,s.customer_id,s.customer_shop_snapshot,
      s.customer_name_snapshot,s.customer_phone_snapshot
      FROM customer_payments cp
      JOIN payment_invoice_allocations pa ON pa.payment_id=cp.id
      JOIN sales s ON s.id=pa.sale_id
      WHERE cp.allocation_status='ALLOCATED'
      ORDER BY cp.created_at DESC,cp.id,s.invoice_number''').fetchall()
    customers={};by_receipt={};details=[];allocation_ids=set()
    for r in inv_rows:
        allocation_ids.add(r['allocation_id'])
        key,name,contact,phone=_customer_info(r)
        entry=customers.setdefault(key,{'key':key,'customer':name,'contact':contact,'phone':phone,
                     'collected_paisa':0,'receipt_ids':set()})
        amount=int(r['amount_allocated_paisa'])
        entry['collected_paisa']+=amount;entry['receipt_ids'].add(r['receipt_id'])
        by_receipt[r['receipt_id']]=by_receipt.get(r['receipt_id'],0)+amount
        details.append({'receipt_id':r['receipt_id'],'payment_date':r['payment_date'],
                  'customer_key':key,'customer':name,'invoice_number':r['invoice_number'],
                  'amount_paisa':amount,'payment_method':r['payment_method'],
                  'reference_number':r['reference_number'] or ''})
    for c in customers.values():c['receipt_count']=len(c.pop('receipt_ids'))
    investor_rows=conn.execute('''SELECT cp.id receipt_id,pa.id allocation_id,
       i.id investor_id,i.investor_code,i.full_name,
       ps.amount_allocated_paisa,s.id sale_id,s.invoice_number,s.customer_id,
       s.customer_shop_snapshot,s.customer_name_snapshot,s.customer_phone_snapshot,
       cp.payment_date
       FROM payment_investor_allocations ps
       JOIN payment_invoice_allocations pa ON pa.id=ps.payment_invoice_allocation_id
       JOIN customer_payments cp ON cp.id=pa.payment_id AND cp.allocation_status='ALLOCATED'
       JOIN sales s ON s.id=pa.sale_id JOIN investors i ON i.id=ps.investor_id
       ORDER BY cp.created_at DESC,i.investor_code''').fetchall()
    owners={};owner_shares=[];per_alloc={}
    for r in investor_rows:
        val=int(r['amount_allocated_paisa']);per_alloc[r['allocation_id']]=per_alloc.get(r['allocation_id'],0)+val
        own=owners.setdefault(r['investor_id'],{'id':r['investor_id'],'investor_code':r['investor_code'],
                 'investor':r['full_name'],'collected_paisa':0,'receipt_ids':set()})
        own['collected_paisa']+=val;own['receipt_ids'].add(r['receipt_id'])
        key,name,_,_=_customer_info(r)
        owner_shares.append({'investor_id':r['investor_id'],'investor_code':r['investor_code'],
                'investor':r['full_name'],'customer_key':key,'customer':name,
                'invoice_number':r['invoice_number'],'receipt_id':r['receipt_id'],
                'payment_date':r['payment_date'],'amount_paisa':val})
    for o in owners.values():o['receipt_count']=len(o.pop('receipt_ids'))
    total=sum(int(r['amount_paisa']) for r in receipts)
    if any(by_receipt.get(r['id'],0)!=int(r['amount_paisa']) for r in receipts):
        raise ValueError('Receipt totals do not match their invoice allocations.')
    if set(per_alloc)!=allocation_ids:
        raise ValueError('An invoice payment allocation has no investor allocation.')
    allocated_by_invoice={r['allocation_id']:int(r['amount_allocated_paisa']) for r in inv_rows}
    if any(per_alloc[k]!=v for k,v in allocated_by_invoice.items()):
        raise ValueError('Investor payment shares do not match their invoice allocations.')
    if (sum(r['collected_paisa'] for r in customers.values())!=total or
        sum(r['collected_paisa'] for r in owners.values())!=total):
        raise ValueError('Collected totals do not reconcile across customers and investors.')
    return {'total_paisa':total,'receipt_count':len(receipts),'customers':sorted(customers.values(),
      key=lambda c:(c['customer'].casefold(),c['key'])),
      'investors':sorted(owners.values(),key=lambda r:r['investor_code'].casefold()),
      'receipt_lines':details,'investor_shares':owner_shares,'receipts':receipts}
