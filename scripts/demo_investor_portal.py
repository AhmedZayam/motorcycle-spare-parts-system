"""Run a completely isolated, synthetic Phase 4.3 investor-portal demonstration.

No live shop.db, cloud credentials, passwords, or internet connectivity used.
Only binds localhost and erases its temporary cloud.db on normal shutdown.
"""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import secrets
import sqlite3
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from app.cloud_receiver import LocalReceiver,accept_packet
from app.investor_auth_server import create_account


def demo_packet(shop):
    owners=[]
    for n in (1,2):
        factor=n
        owners.append({
            'investor_id':f'DEMO-OWNER-{n}', 'investor_code':f'OWN-{n:03d}',
            'investor_name':f'Demo Investor {n}', 'is_active':True,
            'metrics':{'stock_value_paisa':2520000*factor,'available_qty':str(60*factor),'defective_qty':'2',
             'purchase_value_paisa':3500000*factor,'purchase_returns_paisa':30000,
             'net_purchase_value_paisa':3470000*factor,'sales_revenue_after_credits_paisa':1840000*factor,
             'fifo_cogs_paisa':1200000*factor,'gross_profit_paisa':640000*factor,
             'customer_outstanding_paisa':305000*factor,'customer_collected_paisa':1535000*factor,
             'quantity_sold':str(122*factor)},
            'inventory':[{'sku':f'BRS-{n:03d}','product_name':'Brake Shoe Set',
                          'unit':'pair','available_qty':str(40*factor), 'defective_qty':'1',
                          'stock_value_paisa':1680000*factor},
                         {'sku':f'OIL-{n:03d}','product_name':'Engine Oil 1L',
                          'unit':'piece','available_qty':str(20*factor),'defective_qty':'1',
                          'stock_value_paisa':840000*factor}],
            'recent_sales':[{'invoice_number':f'DEMO-INV-{n:03d}','actual_sale_date':'2026-11-24',
                'customer':f'Example Repair Shop {n}','sku':f'BRS-{n:03d}','product':'Brake Shoe Set',
                'quantity':'10','net_sales_revenue_paisa':320000*factor}],
            'recent_invoice_receivables':[{'invoice_number':f'DEMO-INV-{n:03d}',
                'actual_sale_date':'2026-11-24','customer':f'Example Repair Shop {n}',
                'net_receivable_paisa':320000*factor,'amount_paid_paisa':150000*factor,
                'outstanding_amount_paisa':170000*factor}],
            'monthly_sales_before_credits':[{'month':'2026-11','invoice_count':4,
                'allocated_sales_before_credits_paisa':1840000*factor},
                {'month':'2026-10','invoice_count':6,
                 'allocated_sales_before_credits_paisa':1430000*factor}]
        })
    now=datetime.now(timezone.utc).isoformat(timespec='seconds')
    return {'protocol':1,'shop_id':shop,'batch_id':hashlib.sha256((shop+'demo').encode()).hexdigest(),
            'event_keys':[],'snapshot':{'schema_version':1,'generated_at':now,'investors':owners,
           'collective_factory':{'gross_purchase_value_paisa':12500000,'purchase_returns_paisa':500000,
                 'net_purchase_value_paisa':12000000,'total_factory_payments_paisa':7000000,
                 'remaining_to_pay_paisa':5000000,'factory_credit_paisa':0}}}


def run_demo(port=8766):
    shop=secrets.token_hex(32)
    pwd_a=secrets.token_urlsafe(15)
    pwd_b=secrets.token_urlsafe(15)
    with tempfile.TemporaryDirectory(prefix='msps_investor_demo_') as temporary:
        server=LocalReceiver(('127.0.0.1',port),database=Path(temporary)/'demo-cloud.db',token=secrets.token_urlsafe(36))
        try:
            with closing(sqlite3.connect(server.database)) as conn:
                accept_packet(conn,demo_packet(shop))
                create_account(conn,shop,'DEMO-OWNER-1','demo_a',pwd_a)
                create_account(conn,shop,'DEMO-OWNER-2','demo_b',pwd_b)
            print('\n=== PHASE 4.3 — LOCAL INVESTOR PORTAL DEMO ===',flush=True)
            print('Synthetic data ONLY; your real shop.db is never opened.',flush=True)
            print('Open this link on THIS PC (not a remote phone):',flush=True)
            print(f'http://127.0.0.1:{port}/investor/?shop={shop}',flush=True)
            print('\nInvestor A: username demo_a | password '+pwd_a,flush=True)
            print('Investor B: username demo_b | password '+pwd_b,flush=True)
            print('Compare both accounts: their detailed records must differ.',flush=True)
            print('\nStop the local demo with Ctrl+C; temporary demo database is deleted.',flush=True)
            server.serve_forever(poll_interval=.3)
        except KeyboardInterrupt:
            print('\nDemo stopped.',flush=True)
        finally:
            server.server_close()


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=8766)
    opts=parser.parse_args()
    if not 1024<=opts.port<=65535:parser.error('Port must be 1024 through 65535.')
    run_demo(opts.port)
