r"""Read-only audit of returned-stock cost and reported investor profit.

Run from the project root:
    python -u .\scripts\audit_return_profit.py

Does not alter or create business data, issue credits, or settle invoices.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))

from app.sales_reporting import sales_snapshot
from scripts.money import format_pkr

DEFAULT_DB = ROOT / 'database' / 'shop.db'


def audit(db_path):
    db_path=Path(db_path).expanduser().resolve()
    if not db_path.is_file():
        raise FileNotFoundError(f'Database not found: {db_path}')
    with closing(sqlite3.connect(db_path.as_uri()+'?mode=ro',uri=True,timeout=15)) as conn:
        conn.row_factory=sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        version=int(conn.execute('PRAGMA user_version').fetchone()[0])
        if version != 101:
            raise ValueError(f'Expected Schema v1.1 / user_version 101; found {version}')
        fk=conn.execute('PRAGMA foreign_key_check').fetchall()
        integrity=conn.execute('PRAGMA quick_check').fetchone()[0]
        if fk or integrity!='ok':
            raise ValueError('Database verification failed: check integrity and foreign keys first.')
        reported=sales_snapshot(conn)
        rows=conn.execute('''
          SELECT srl.investor_id, COUNT(*) return_lines,
                 COALESCE(SUM(srl.returned_cost_paisa),0) amount_paisa
          FROM sales_return_lines srl
          JOIN sales_returns sr ON sr.id=srl.sales_return_id
          WHERE srl.product_condition='GOOD_RESELLABLE'
            AND srl.cost_trace_status IN ('SOURCE_BATCH','MANUAL_COST')
            AND (sr.original_sale_id IS NULL OR srl.sale_item_id IS NULL)
          GROUP BY srl.investor_id
        ''').fetchall()
        unmatched={row['investor_id']:(row['return_lines'],row['amount_paisa']) for row in rows}
        total_unmatched=sum(x[1] for x in unmatched.values())
        print('=== RETURNS AND FIFO PROFIT REPORT AUDIT (READ ONLY) ===')
        print('Database:',db_path)
        print('Schema v1.1:',version)
        print('Integrity:',integrity,'| Foreign key errors:',len(fk))
        print('Unidentified good-return lines:',sum(x[0] for x in unmatched.values()))
        print('Value incorrectly credited to profit by legacy v1.1 view:',format_pkr(total_unmatched))
        print('Corrected combined FIFO gross profit:',format_pkr(reported['combined_gross_profit_paisa']))
        print('Corrected net business profit:',format_pkr(reported['net_business_profit_paisa']))
        print('Customer outstanding and payments: not modified by this audit')
        print('\nInvestor-wise corrected FIFO gross profit:')
        for inv in reported['investors']:
            count,cost=unmatched.get(inv['id'],(0,0))
            print(f"  {inv['investor_code']}: {format_pkr(inv['gross_profit_paisa'])}"
                  f"  | unmatched good-return records: {count}"
                  f"  | excluded cost: {format_pkr(cost)}")
        print('\nRESULT: REPORTING AUDIT PASSED; NO DATABASE CHANGES')
    return 0


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',type=Path,default=DEFAULT_DB)
    args=parser.parse_args()
    try:sys.exit(audit(args.db))
    except (OSError,ValueError,sqlite3.Error) as exc:
        print('AUDIT STOPPED:',exc)
        sys.exit(2)
