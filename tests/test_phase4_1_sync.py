"""Cloud foundation SRS 3.3/20: privacy, offline retry, idempotency, reconciliation."""
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from urllib.error import HTTPError
from urllib.request import Request,urlopen

from app.auth import create_initial_account
from app.cloud_receiver import LocalReceiver, accept_packet, init_cloud, CloudProtocolError
from app.cloud_sync import (build_packet, sync_once, status, validate_url,
                            SyncError, shop_identifier, sync_configuration)
from app.investor_sync_snapshot import collect_investor_snapshots
import tests.test_phase3_sales as sales_tests


class CloudSnapshotTests(unittest.TestCase):
    setUp=sales_tests.SalesTests.setUp
    tearDown=sales_tests.SalesTests.tearDown
    line=sales_tests.SalesTests.line
    post=sales_tests.SalesTests.post

    def _login(self):
        create_initial_account(self.conn,'shop','atleast10characters')

    def test_only_relevant_investor_records_and_correct_totals(self):
        self._login()
        self.post()
        data=collect_investor_snapshots(self.conn)
        self.assertEqual(len(data['investors']),2)
        a=next(r for r in data['investors'] if r['investor_id']==self.a)
        b=next(r for r in data['investors'] if r['investor_id']==self.b)
        self.assertEqual((a['metrics']['available_qty'],b['metrics']['available_qty']),('33','13'))
        self.assertEqual(a['metrics']['stock_value_paisa'],968000)
        self.assertEqual(b['metrics']['stock_value_paisa'],325000)
        self.assertEqual(a['metrics']['customer_outstanding_paisa']+b['metrics']['customer_outstanding_paisa'],447220)
        self.assertEqual(a['metrics']['sales_revenue_after_credits_paisa']+b['metrics']['sales_revenue_after_credits_paisa'],379000)
        self.assertEqual(a['metrics']['gross_profit_paisa']+b['metrics']['gross_profit_paisa'],84000)
        self.assertEqual(data['collective_factory']['gross_purchase_value_paisa'],1588000)
        self.assertNotIn('Investor B',json.dumps(a))
        self.assertNotIn('Investor A',json.dumps(b))

    def test_sensitive_fields_are_not_uploaded(self):
        self._login()
        self.post(customer_phone='03001234567',customer_address='Sensitive test address')
        packet,ids=build_packet(self.conn)
        text=json.dumps(packet)
        self.assertNotIn('03001234567',text)
        self.assertNotIn('Sensitive test address',text)
        self.assertNotIn('password_hash',text)
        self.assertNotIn('atleast10characters',text)
        self.assertNotIn('payload_json',text)
        self.assertEqual(len(ids),len(packet['event_keys']))

    def test_snapshot_read_does_not_change_business_records(self):
        self._login()
        before=self.conn.total_changes
        p,ids=build_packet(self.conn)
        self.assertEqual(self.conn.total_changes,before)
        self.assertEqual(status(self.conn)['pending'],len(ids))
        self.assertEqual(len(p['batch_id']),64)

    def test_missing_shop_identity_rejected(self):
        with self.assertRaisesRegex(SyncError,'shop login'):
            build_packet(self.conn)

    def test_unmatched_sale_profit_fix_kept_in_cloud(self):
        self._login()
        from app.sales_reporting import sales_snapshot
        # No unmatched-return transaction needed to assert snapshot reuses the
        # same corrected local profitability as the tested Sales & Profit view.
        stats=sales_snapshot(self.conn)
        investor=next(x for x in collect_investor_snapshots(self.conn)['investors'] if x['investor_id']==self.a)
        expected=next(x for x in stats['investors'] if x['id']==self.a)
        self.assertEqual(investor['metrics']['gross_profit_paisa'],expected['gross_profit_paisa'])


class TransportTests(unittest.TestCase):
    setUp=sales_tests.SalesTests.setUp
    tearDown=sales_tests.SalesTests.tearDown
    line=sales_tests.SalesTests.line
    post=sales_tests.SalesTests.post

    def test_non_https_external_urls_rejected(self):
        for bad in ('http://example.com/api/v1/sync','http://192.168.1.9/api/v1/sync',
                    'ftp://example.com/api/v1/sync','https://user:pass@example.com/api/v1/sync',
                    'https://example.com/api/v1/sync?token=hi',
                    'https://example.com:123/api/v1/sync/',''):
            with self.subTest(bad=bad),self.assertRaises(SyncError):validate_url(bad)
        self.assertEqual(validate_url('https://example.com/api/v1/sync'),'https://example.com/api/v1/sync')
        self.assertTrue(validate_url('http://127.0.0.1:8765/api/v1/sync'))
        self.assertIsNone(sync_configuration({}))
        with self.assertRaises(SyncError):sync_configuration({'MSPS_SYNC_URL':'http://example.com/api/v1/sync','MSPS_SYNC_TOKEN':'x'*40})

    def _ready(self):
        create_initial_account(self.conn,'shop','atleast10characters')
        self.post()

    def test_offline_failed_upload_retains_events_and_business_data(self):
        self._ready()
        pending=status(self.conn)['pending']
        original_stock=self.qty(self.a)
        def fail(_url,_token,_packet):raise ConnectionError('Network offline')
        with self.assertRaises(SyncError):sync_once(self.conn,url='http://127.0.0.1:9999/api/v1/sync',token='x'*40,send=fail)
        counts=status(self.conn)
        self.assertEqual((counts['failed'],counts['synced']),(pending,0))
        self.assertEqual(self.qty(self.a),original_stock)
        self.assertTrue(all(row[0]==1 for row in self.conn.execute('SELECT retry_count FROM sync_outbox')))

    def test_invalid_ack_does_not_mark_synced(self):
        self._ready()
        def bad(_u,_t,packet):
            return {'accepted':True,'batch_id':packet['batch_id'],'acked_event_keys':packet['event_keys'][:-1]}
        with self.assertRaisesRegex(SyncError,'Acknowledgment mismatch'):
            sync_once(self.conn,url='http://127.0.0.1:9999/api/v1/sync',token='x'*40,send=bad)
        self.assertEqual(status(self.conn)['synced'],0)

    def test_success_updates_only_sent_events_when_new_one_arrives_during_network(self):
        self._ready()
        count_before=status(self.conn)['pending']
        from app.store import save_investor
        def send(_u,_t,packet):
            save_investor(self.conn,code='LATE',name='Late investor')
            return {'accepted':True,'batch_id':packet['batch_id'],'acked_event_keys':packet['event_keys']}
        result=sync_once(self.conn,url='http://127.0.0.1:9999/api/v1/sync',token='x'*40,send=send)
        self.assertEqual(result['uploaded_events'],count_before)
        self.assertEqual(status(self.conn)['pending'],1)
        self.assertEqual(status(self.conn)['synced'],count_before)

    def test_server_idempotency_private_per_investor_and_shop(self):
        self._ready()
        packet,ids=build_packet(self.conn)
        with tempfile.TemporaryDirectory() as t:
            with closing(sqlite3.connect(Path(t)/'cloud.db')) as cloud:
                init_cloud(cloud)
                answer1=accept_packet(cloud,packet)
                answer2=accept_packet(cloud,packet)
                self.assertTrue(answer1['accepted'])
                self.assertTrue(answer2['duplicate'])
                self.assertEqual(cloud.execute('SELECT count(*) FROM sync_events').fetchone()[0],len(ids))
                self.assertEqual(cloud.execute('SELECT count(*) FROM investor_snapshots').fetchone()[0],2)
                rows=cloud.execute('SELECT investor_id,snapshot_json FROM investor_snapshots').fetchall()
                for investor_id,payload in rows:
                    entry=json.loads(payload)
                    self.assertEqual(entry['investor_id'],investor_id)
                    self.assertTrue(all(e['customer_outstanding_paisa']>=0 for e in [entry['metrics']]))
                changed=dict(packet);changed['event_keys']=[]
                with self.assertRaises(CloudProtocolError):accept_packet(cloud,changed)

    def test_receiver_rejects_unauthorized_and_accepts_real_http(self):
        self._ready()
        with tempfile.TemporaryDirectory() as t:
            server=LocalReceiver(('127.0.0.1',0),database=Path(t)/'cloud.db',token='a'*40)
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                url=f'http://127.0.0.1:{server.server_port}/api/v1/sync'
                packet,_=build_packet(self.conn)
                req=Request(url,data=json.dumps(packet).encode(),method='POST',headers={'Content-Type':'application/json'})
                with self.assertRaises(HTTPError) as err:urlopen(req,timeout=2)
                try:
                    self.assertEqual(err.exception.code,401)
                finally:
                    err.exception.close()
                result=sync_once(self.conn,url=url,token='a'*40)
                self.assertEqual(result['investor_count'],2)
                self.assertEqual(status(self.conn)['pending'],0)
                self.assertTrue(status(self.conn)['last_successful_sync_at'])
                # Repeat upload with empty outbox: periodic snapshot still works.
                self.assertEqual(sync_once(self.conn,url=url,token='a'*40)['uploaded_events'],0)
                with closing(sqlite3.connect(Path(t)/'cloud.db')) as cloud:
                    self.assertEqual(cloud.execute('SELECT count(*) FROM investor_snapshots').fetchone()[0],2)
            finally:
                server.shutdown();server.server_close();thread.join(timeout=3)

    def qty(self,investor):
        from decimal import Decimal
        return Decimal(str(self.conn.execute('SELECT available_qty FROM inventory_balances WHERE investor_id=? AND product_id=?',(investor,self.p)).fetchone()[0]))

if __name__=='__main__':unittest.main()
