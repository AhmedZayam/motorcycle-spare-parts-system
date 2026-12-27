"""Phase 3.9 SRS 4.2 and 18 local compliance; isolated real v1.1 schemas."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase
import sqlite3
import unittest

import tests.test_phase3_sales as sale_tests
from app.dashboard_insights import daily_pulse, recent_invoices, recent_transactions, low_stock_details
from app.activity_retention import prune_expired_activity_logs, record_shop_session_event
from app.store import save_product


class DailyAndLowStockTests(TestCase):
    setUp=sale_tests.SalesTests.setUp
    tearDown=sale_tests.SalesTests.tearDown
    line=sale_tests.SalesTests.line
    post=sale_tests.SalesTests.post

    def test_daily_empty_and_actual_sale_date(self):
        self.assertEqual(daily_pulse(self.conn,'2026-11-22')['sales_invoices'],0)
        self.post(actual_sale_date='2026-11-22')
        day=daily_pulse(self.conn,'2026-11-22')
        self.assertEqual(day['sales_invoices'],1)
        self.assertEqual(day['sales_invoiced_paisa'],447220)
        self.assertEqual(day['sales_net_paisa'],379000)
        self.assertEqual(daily_pulse(self.conn,'2026-11-19')['sales_invoices'],0)
        self.assertEqual(len(recent_invoices(self.conn)),1)

    def test_purchases_are_factory_invoice_date_not_entry_timestamp(self):
        values=daily_pulse(self.conn,'2026-11-21')
        self.assertEqual(values['purchase_invoices'],2)
        self.assertEqual(values['purchase_value_paisa'],(20*240+20*250+10*400+8*260)*100)
        self.assertEqual(daily_pulse(self.conn,'2026-11-22')['purchase_invoices'],0)

    def test_date_validation_and_default_today(self):
        self.assertEqual(daily_pulse(self.conn)['day'],datetime.now().astimezone().date().isoformat())
        for value in ('2026-02-30','2026-11-22 OR 1=1','2026-11-22T00:00','',123):
            with self.subTest(value=value),self.assertRaises((ValueError,TypeError)):
                daily_pulse(self.conn,value)

    def test_recent_invoices_include_status_and_remain_traceable(self):
        first=self.post(actual_sale_date='2026-11-01')
        rows=recent_invoices(self.conn)
        self.assertEqual(rows[0]['invoice_number'],first['invoice_number'])
        self.assertEqual(rows[0]['actual_sale_date'],'2026-11-01')
        self.assertEqual(rows[0]['customer'],'Ali Repair Shop')
        self.assertEqual(rows[0]['status'],'FINALIZED')

    def test_recent_transactions_are_real_business_records(self):
        self.post()
        rows=recent_transactions(self.conn)
        self.assertTrue(any(x['action']=='Invoice' for x in rows))
        self.assertTrue(any(x['action']=='Incoming stock' for x in rows))
        self.assertEqual(len(recent_transactions(self.conn,1)),1)
        # Recent business history must not depend on disposable audit-log retention.
        with self.conn:self.conn.execute('DELETE FROM activity_logs')
        self.assertTrue(any(x['action']=='Invoice' for x in recent_transactions(self.conn)))

    def test_preview_limits_guarded(self):
        for bad in (0,-1,101,True,'5'):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):recent_invoices(self.conn,bad)
                with self.assertRaises(ValueError):recent_transactions(self.conn,bad)

    def test_collective_zero_stock_product_and_separate_investor_warnings(self):
        with self.conn:
            self.conn.execute('UPDATE products SET minimum_stock_qty=25 WHERE id=?',(self.p,))
        alerts=low_stock_details(self.conn)
        self.assertFalse(any(x['sku']=='BR-001' for x in alerts['collective'])) # 48 combined
        self.assertEqual({x['investor_code'] for x in alerts['investors'] if x['sku']=='BR-001'}, {'B'}) # 20 <25
        new=save_product(self.conn,sku='NEW-003',name='New Product',unit='piece',selling_price='20',minimum_qty='10')
        alerts=low_stock_details(self.conn)
        self.assertTrue(any(x['sku']=='NEW-003' and x['available']==0 for x in alerts['collective']))
        self.assertFalse(any(x['sku']=='NEW-003' for x in alerts['investors'])) # never owned

    def test_zero_balance_investor_still_gets_low_alert(self):
        with self.conn:
            self.conn.execute('UPDATE products SET minimum_stock_qty=15 WHERE id=?',(self.q,))
            self.conn.execute('UPDATE inventory_batches SET remaining_quantity=0 WHERE product_id=?',(self.q,))
            self.conn.execute('UPDATE inventory_balances SET available_qty=0 WHERE product_id=?',(self.q,))
        alerts=low_stock_details(self.conn)
        self.assertEqual(next(x for x in alerts['collective'] if x['sku']=='EO-002')['shortage'],15)
        self.assertEqual(next(x for x in alerts['investors'] if x['sku']=='EO-002')['available'],0)

    def test_inactive_investor_stock_counts_collectively_but_not_private_alert(self):
        with self.conn:
            self.conn.execute('UPDATE investors SET is_active=0 WHERE id=?',(self.b,))
            self.conn.execute('UPDATE products SET minimum_stock_qty=50 WHERE id=?',(self.p,))
        alerts=low_stock_details(self.conn)
        self.assertEqual(next(x for x in alerts['collective'] if x['sku']=='BR-001')['available'],48)
        self.assertTrue(all(x['investor_code']!='B' for x in alerts['investors']))

    def test_all_insight_reads_do_not_modify_database(self):
        before=self.conn.total_changes
        daily_pulse(self.conn,'2026-11-21')
        recent_invoices(self.conn)
        recent_transactions(self.conn)
        low_stock_details(self.conn)
        self.assertEqual(self.conn.total_changes,before)


class ActivityRetentionTests(TestCase):
    setUp=sale_tests.SalesTests.setUp
    tearDown=sale_tests.SalesTests.tearDown

    def test_auto_prunes_only_older_than_60_days_with_timezone(self):
        now=datetime(2026,11,22,13,0,tzinfo=timezone.utc)
        older=(now-timedelta(days=61)).strftime('%Y-%m-%dT%H:%M:%SZ')
        exact=(now-timedelta(days=60)).strftime('%Y-%m-%dT%H:%M:%SZ')
        newer=(now-timedelta(days=59)).strftime('%Y-%m-%dT%H:%M:%SZ')
        with self.conn:
            self.conn.executemany('''INSERT INTO activity_logs(id,event_type,event_timestamp)
                         VALUES(?,?,?)''',[(x,'TEST',stamp) for x,stamp in (('old',older),('exact',exact),('new',newer),('broken','invalid'))])
        outbox_before=self.conn.execute('SELECT count(*) FROM sync_outbox').fetchone()[0]
        self.assertEqual(prune_expired_activity_logs(self.conn,now=now),1)
        ids={r[0] for r in self.conn.execute('SELECT id FROM activity_logs')}
        self.assertNotIn('old',ids)
        self.assertTrue({'exact','new','broken'} <= ids)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM sync_outbox').fetchone()[0],outbox_before)
        self.assertEqual(prune_expired_activity_logs(self.conn,now=now),0)

    def test_no_permanent_business_data_is_removed(self):
        self.post() if hasattr(self,'post') else None
        with self.conn:
            self.conn.execute('INSERT INTO activity_logs(id,event_type,event_timestamp) VALUES(?,?,?)',
                              ('expired','LOGIN','2024-01-01T10:00:00Z'))
        n=self.conn.execute('SELECT count(*) FROM sales').fetchone()[0]
        purchases=self.conn.execute('SELECT count(*) FROM purchase_entries').fetchone()[0]
        self.assertEqual(prune_expired_activity_logs(self.conn,now=datetime(2026,11,22,tzinfo=timezone.utc)),1)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM sales').fetchone()[0],n)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM purchase_entries').fetchone()[0],purchases)

    def test_naive_time_rejected_without_deleting(self):
        with self.assertRaisesRegex(ValueError,'timezone'):
            prune_expired_activity_logs(self.conn,now=datetime(2026,11,22))

    def test_shared_login_logout_are_recorded_without_operator_identity(self):
        now=datetime(2026,11,22,13,0,tzinfo=timezone.utc)
        record_shop_session_event(self.conn,'LOGIN',now=now)
        record_shop_session_event(self.conn,'LOGOUT',now=now)
        records=list(self.conn.execute("SELECT event_type,transaction_type,transaction_id,event_timestamp,details FROM activity_logs WHERE transaction_type='SHOP_SESSION' ORDER BY rowid"))
        self.assertEqual([r['event_type'] for r in records],['LOGIN','LOGOUT'])
        self.assertTrue(all(r['transaction_id'] is None and r['details']=='Shared shop account' for r in records))
        self.assertEqual(records[0]['event_timestamp'],'2026-11-22T13:00:00Z')
        with self.assertRaises(ValueError):record_shop_session_event(self.conn,'RESET',now=now)

    def test_iso_offset_logs_pruned_consistently(self):
        with self.conn:
            self.conn.execute('INSERT INTO activity_logs(id,event_type,event_timestamp) VALUES(?,?,?)',
                              ('offset','LOGIN','2026-01-01T17:00:00+05:00'))
        self.assertEqual(prune_expired_activity_logs(self.conn,now=datetime(2026,11,22,tzinfo=timezone.utc)),1)


if __name__=='__main__':unittest.main()
