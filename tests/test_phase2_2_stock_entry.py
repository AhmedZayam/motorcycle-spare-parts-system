"""Phase 2.2 integration tests; every test uses an independent disposable DB."""
from decimal import Decimal
from pathlib import Path
import sqlite3
import tempfile
import unittest

from app.db import connect
from app.store import save_product,save_investor,inventory_collective,inventory_by_investor
from app.stock_entry import (add_motorcycle_model,model_label,list_motorcycle_models,
                             get_product_model_ids,add_supplier,receive_stock,
                             recent_receipts,receipt_lines)
from scripts.money import format_pkr

ROOT=Path(__file__).resolve().parents[1]


class StockEntryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=Path(self.tmp.name)/'disposable.db'
        conn=sqlite3.connect(self.db)
        conn.execute('PRAGMA foreign_keys=ON')
        conn.executescript((ROOT/'database'/'schema.sql').read_text(encoding='utf-8'))
        conn.close()
        self.c=connect(self.db)
        self.p=save_product(self.c,sku='BRK-001',name='Brake Shoe',unit='pair',selling_price='320.00',minimum_qty='100')
        self.a=save_investor(self.c,code='OWN-001',name='Investor A')
        self.b=save_investor(self.c,code='OWN-002',name='Investor B')
        self.ts='2026-11-21T10:00:00+00:00'

    def tearDown(self):
        self.c.close()
        self.tmp.cleanup()

    def receipt(self,invoice='FACT-001',lines=None,supplier_id=None):
        if lines is None:
            lines=[{'product_id':self.p,'investor_id':self.a,'quantity':'100','unit_cost':'240.00'},
                   {'product_id':self.p,'investor_id':self.b,'quantity':'80','unit_cost':'250.00'}]
        return receive_stock(self.c,invoice_number=invoice,invoice_date='2026-11-21',
                             supplier_id=supplier_id,lines=lines,received_timestamp=self.ts)

    def test_product_may_have_multiple_motorcycle_types(self):
        h=add_motorcycle_model(self.c,make='Honda',model='CD 70')
        cg=add_motorcycle_model(self.c,make='Honda',model='CG 125',year='2024')
        save_product(self.c,row_id=self.p,sku='BRK-001',name='Brake Shoe',unit='pair',
                     selling_price='320.00',minimum_qty='100',model_ids=[h,cg])
        self.assertEqual(set(get_product_model_ids(self.c,self.p)),{h,cg})
        self.assertEqual(len(list_motorcycle_models(self.c)),2)
        self.assertEqual(model_label(self.c.execute('SELECT * FROM motorcycle_models WHERE id=?',(cg,)).fetchone()),'Honda CG 125 (2024)')
        latest=self.c.execute("SELECT payload_json FROM sync_outbox WHERE entity_type='products' ORDER BY rowid DESC LIMIT 1").fetchone()[0]
        self.assertIn('compatible_motorcycle_model_ids',latest)

    def test_model_links_can_be_replaced_or_cleared(self):
        a=add_motorcycle_model(self.c,make='Honda',model='CD70')
        b=add_motorcycle_model(self.c,make='Yamaha',model='YBR125')
        for selected in ([a,b],[b],[]):
            save_product(self.c,row_id=self.p,sku='BRK-001',name='Brake Shoe',unit='pair',
                         selling_price='320',model_ids=selected)
            self.assertEqual(get_product_model_ids(self.c,self.p),sorted(selected))
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM products').fetchone()[0],1)

    def test_model_link_invalid_is_atomic_with_product_update(self):
        before=self.c.execute('SELECT product_name FROM products WHERE id=?',(self.p,)).fetchone()[0]
        outbox=self.c.execute('SELECT COUNT(*) FROM sync_outbox').fetchone()[0]
        with self.assertRaises(ValueError):
            save_product(self.c,row_id=self.p,sku='BRK-001',name='CHANGED',unit='pair',
                         selling_price='999',model_ids=['not-found'])
        self.assertEqual(self.c.execute('SELECT product_name FROM products WHERE id=?',(self.p,)).fetchone()[0],before)
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM sync_outbox').fetchone()[0],outbox)

    def test_duplicate_motorcycle_type_blocked(self):
        add_motorcycle_model(self.c,make='Honda',model='CD 70',year='')
        with self.assertRaises(ValueError):
            add_motorcycle_model(self.c,make='honda',model='cd 70',year='')

    def test_stock_posting_multiple_investors_costs_and_batches(self):
        receipt=self.receipt()
        self.assertEqual(receipt['total_paisa'],4400000)
        self.assertEqual(receipt['line_count'],2)
        self.assertEqual([(r['investor_code'],r['available_qty']) for r in inventory_by_investor(self.c)],
                         [('OWN-001',100),('OWN-002',80)])
        self.assertEqual(inventory_collective(self.c)[0]['available'],180)
        batch=self.c.execute('SELECT investor_id,remaining_quantity,unit_cost_paisa,source_reference FROM inventory_batches ORDER BY investor_id').fetchall()
        self.assertEqual({r[0]:(r[1],r[2],r[3]) for r in batch},
                         {self.a:(100,24000,'FACT-001'),self.b:(80,25000,'FACT-001')})
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM purchase_lines').fetchone()[0],2)
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM sync_outbox').fetchone()[0],10) # product+2 investors+header+2*(line,batch,balance)
        self.assertEqual(format_pkr(receipt['total_paisa']),'Rs. 44,000.00')
        self.assertEqual(self.c.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_new_receipt_adds_separate_fifo_batch_for_same_investor(self):
        self.receipt()
        self.receipt(invoice='FACT-002',lines=[{'product_id':self.p,'investor_id':self.a,
                                               'quantity':'12.5','unit_cost':'260.25'}])
        rows=self.c.execute('SELECT original_quantity,unit_cost_paisa FROM inventory_batches WHERE investor_id=? ORDER BY received_at,id',(self.a,)).fetchall()
        self.assertEqual(sorted((r[0],r[1]) for r in rows),[(12.5,26025),(100,24000)])
        self.assertEqual(self.c.execute('SELECT available_qty FROM inventory_balances WHERE product_id=? AND investor_id=?',(self.p,self.a)).fetchone()[0],112.5)
        self.assertEqual(len(recent_receipts(self.c)),2)
        new_id=self.c.execute("SELECT id FROM purchase_entries WHERE supplier_invoice_number='FACT-002'").fetchone()[0]
        self.assertEqual(len(receipt_lines(self.c,new_id)),1)

    def test_two_same_product_owner_batches_follow_invoice_line_order(self):
        self.receipt(lines=[
            {'product_id':self.p,'investor_id':self.a,'quantity':'10','unit_cost':'200'},
            {'product_id':self.p,'investor_id':self.a,'quantity':'20','unit_cost':'220'},
        ])
        rows=self.c.execute('SELECT original_quantity,unit_cost_paisa,received_at '
            'FROM inventory_batches WHERE investor_id=? ORDER BY received_at,id',
            (self.a,)).fetchall()
        self.assertEqual([(r[0],r[1]) for r in rows],[(10,20000),(20,22000)])
        self.assertLess(rows[0][2],rows[1][2])
        self.assertEqual(self.c.execute('SELECT available_qty FROM inventory_balances '
            'WHERE product_id=? AND investor_id=?',(self.p,self.a)).fetchone()[0],30)

    def test_supplier_optional_or_registered(self):
        supplier=add_supplier(self.c,name='Main Factory',phone='03000000000')
        self.receipt(supplier_id=supplier)
        self.receipt(invoice='NO-SUP',supplier_id=None)
        result=self.c.execute('SELECT supplier_id FROM purchase_entries ORDER BY supplier_invoice_number').fetchall()
        self.assertEqual(sorted([row[0] for row in result if row[0] is not None]),[supplier])
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM sync_outbox WHERE entity_type='suppliers'").fetchone()[0],1)

    def test_same_supplier_invoice_date_duplicate_is_rejected_without_stock_change(self):
        self.receipt()
        count=self.c.execute('SELECT COUNT(*) FROM sync_outbox').fetchone()[0]
        with self.assertRaisesRegex(ValueError,'already recorded'):
            self.receipt()
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM inventory_batches').fetchone()[0],2)
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM sync_outbox').fetchone()[0],count)
        self.assertEqual(inventory_collective(self.c)[0]['available'],180)

    def test_invalid_second_line_rolls_back_entire_receipt(self):
        with self.assertRaises(ValueError):
            self.receipt(lines=[{'product_id':self.p,'investor_id':self.a,'quantity':'10','unit_cost':'200'},
                                {'product_id':self.p,'investor_id':'investor-does-not-exist',
                                 'quantity':'20','unit_cost':'200'}])
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM purchase_entries').fetchone()[0],0)
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM inventory_batches').fetchone()[0],0)
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM inventory_balances').fetchone()[0],0)
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM sync_outbox').fetchone()[0],3)

    def test_invalid_dates_quantities_and_prices_rejected(self):
        for date in ('2026-02-30','21/11/2026','bad'):
            with self.subTest(date=date),self.assertRaises(ValueError):
                receive_stock(self.c,invoice_number='x',invoice_date=date,lines=[{'product_id':self.p,'investor_id':self.a,'quantity':'1','unit_cost':'20'}])
        for qty in ('0','-5','1.2345','nan','infinity','xyz'):
            with self.subTest(qty=qty),self.assertRaises(ValueError):
                self.receipt(lines=[{'product_id':self.p,'investor_id':self.a,'quantity':qty,'unit_cost':'20'}])
        for cost in ('1.001','-1','abc'):
            with self.subTest(cost=cost),self.assertRaises(ValueError):
                self.receipt(lines=[{'product_id':self.p,'investor_id':self.a,'quantity':'1','unit_cost':cost}])
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM purchase_entries').fetchone()[0],0)

    def test_product_not_linked_to_one_investor_only(self):
        m=add_motorcycle_model(self.c,make='Honda',model='CG 125')
        save_product(self.c,row_id=self.p,sku='BRK-001',name='Brake Shoe',unit='pair',selling_price='320',model_ids=[m])
        self.receipt()
        self.assertEqual(get_product_model_ids(self.c,self.p),[m])
        self.assertEqual(self.c.execute('SELECT COUNT(DISTINCT investor_id) FROM inventory_batches WHERE product_id=?',(self.p,)).fetchone()[0],2)

    def test_receipt_records_survive_reconnection(self):
        self.receipt()
        self.c.close()
        self.c=connect(self.db)
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM purchase_entries').fetchone()[0],1)
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM purchase_lines').fetchone()[0],2)
        self.assertEqual(inventory_collective(self.c)[0]['available'],180)
        self.assertEqual(self.c.execute('PRAGMA integrity_check').fetchone()[0],'ok')


if __name__=='__main__': unittest.main(verbosity=2)
