"""Phase 4.2: secure investor login and strict per-investor access."""
from contextlib import closing
from pathlib import Path
import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request,urlopen

from app.cloud_receiver import init_cloud,accept_packet,LocalReceiver
from app.investor_auth_server import (AccountError,hash_password,verify_password,create_account,
    list_accounts,login,require_session,investor_view,set_active,reset_password,
    change_own_password,logout)
from app.investor_account_client import endpoint,request_admin

SHOP_A='a'*64
SHOP_B='b'*64
PASSWORD='ExampleSecurePass_2026!'
NEW_PASSWORD='ChangedSafePass_2026!!'


def sample_packet(shop,investor_ids):
    investors=[]
    for i,investor in enumerate(investor_ids):
        investors.append({'investor_id':investor,'investor_code':f'OWN-00{i+1}',
          'investor_name':f'Private Investor {i+1}','is_active':True,
          'metrics':{'gross_profit_paisa':20000+i*100,'customer_outstanding_paisa':10000+i*200},
          'inventory':[{'product_name':f'Product-{i+1}','stock_value_paisa':5000+i*100}],
          'recent_invoice_receivables':[], 'monthly_sales_before_credits':[],
          'recent_sales':[]})
    return {'protocol':1,'shop_id':shop,'batch_id':hashlib.sha256((shop+'-batch').encode()).hexdigest(),
       'event_keys':[], 'snapshot':{'schema_version':1,'generated_at':'2026-11-22T00:00:00+00:00',
         'investors':investors,'collective_factory':{'remaining_to_pay_paisa':4500}}}


class InvestorAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'cloud.db'
        self.conn=sqlite3.connect(self.path,timeout=10)
        self.conn.row_factory=sqlite3.Row
        init_cloud(self.conn)
        accept_packet(self.conn,sample_packet(SHOP_A,['alpha','beta']))
        accept_packet(self.conn,sample_packet(SHOP_B,['alpha']))

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def user(self,investor='alpha',username='alphauser',shop=SHOP_A):
        return create_account(self.conn,shop,investor,username,PASSWORD)

    def login(self,username='alphauser',password=PASSWORD,shop=SHOP_A):
        return login(self.conn,shop,username,password)['access_token']

    def test_password_hash_is_salted_and_never_plaintext(self):
        a=hash_password(PASSWORD);b=hash_password(PASSWORD)
        self.assertNotEqual(a,b)
        self.assertTrue(verify_password(PASSWORD,a))
        self.assertFalse(verify_password('WRONG',a))
        self.assertNotIn(PASSWORD,a)
        for invalid in ('short','', '\n'*20):
            with self.subTest(invalid=invalid),self.assertRaises(AccountError):hash_password(invalid)

    def test_accounts_must_match_synced_investor(self):
        with self.assertRaisesRegex(AccountError,'Sync shop'):create_account(self.conn,SHOP_A,'unknown','nobody',PASSWORD)
        self.user()
        with self.assertRaises(AccountError):self.user()
        with self.assertRaises(AccountError):self.user('beta','alphauser')
        visible=list_accounts(self.conn,SHOP_A)
        self.assertEqual(len(visible),1)
        self.assertNotIn('password',json.dumps(visible))
        self.assertEqual(visible[0]['username'],'alphauser')

    def test_username_case_insensitive_and_scoped_by_shop(self):
        self.user(username='AlphaUser')
        create_account(self.conn,SHOP_B,'alpha','AlphaUser',PASSWORD)
        self.assertEqual(require_session(self.conn,self.login(username='ALPHAUSER')),(SHOP_A,'alpha'))
        self.assertEqual(require_session(self.conn,self.login(shop=SHOP_B)),(SHOP_B,'alpha'))

    def test_read_only_view_private_for_each_investor(self):
        self.user()
        self.user('beta','betauser')
        a=investor_view(self.conn,self.login())
        b=investor_view(self.conn,self.login('betauser'))
        self.assertEqual(a['investor']['investor_id'],'alpha')
        self.assertEqual(b['investor']['investor_id'],'beta')
        self.assertNotIn('Product-2',json.dumps(a))
        self.assertNotIn('Product-1',json.dumps(b))
        self.assertEqual(a['collective_factory'],b['collective_factory'])
        self.assertTrue(a['read_only'])

    def test_invalid_or_wrong_token_never_reads_records(self):
        self.user()
        for token in ('','admin-sync-token','junk'*15):
            with self.subTest(token=token),self.assertRaises(AccountError):investor_view(self.conn,token)

    def test_changed_password_revokes_every_session(self):
        self.user()
        t1=self.login();t2=self.login()
        self.assertEqual(change_own_password(self.conn,t1,PASSWORD,NEW_PASSWORD),{'password_changed':True,'sign_in_again':True})
        for token in (t1,t2):
            with self.assertRaises(AccountError):require_session(self.conn,token)
        with self.assertRaises(AccountError):self.login(password=PASSWORD)
        self.assertEqual(require_session(self.conn,self.login(password=NEW_PASSWORD)),(SHOP_A,'alpha'))

    def test_password_reset_revokes_sessions(self):
        self.user()
        session=self.login()
        reset_password(self.conn,SHOP_A,'alpha',NEW_PASSWORD)
        with self.assertRaises(AccountError):require_session(self.conn,session)
        self.assertEqual(require_session(self.conn,self.login(password=NEW_PASSWORD)),(SHOP_A,'alpha'))

    def test_deactivation_revokes_login_and_session(self):
        self.user();token=self.login()
        self.assertFalse(set_active(self.conn,SHOP_A,'alpha',False)['is_active'])
        with self.assertRaises(AccountError):investor_view(self.conn,token)
        with self.assertRaises(AccountError):self.login()
        set_active(self.conn,SHOP_A,'alpha',True)
        self.assertEqual(require_session(self.conn,self.login()),(SHOP_A,'alpha'))

    def test_shop_inactive_in_synced_snapshot_blocks_login(self):
        self.user();token=self.login()
        payload=json.loads(self.conn.execute('SELECT snapshot_json FROM investor_snapshots WHERE shop_id=? AND investor_id=?',(SHOP_A,'alpha')).fetchone()[0])
        payload['is_active']=False
        with self.conn:
            self.conn.execute('UPDATE investor_snapshots SET snapshot_json=? WHERE shop_id=? AND investor_id=?',(json.dumps(payload),SHOP_A,'alpha'))
        with self.assertRaises(AccountError):investor_view(self.conn,token)
        with self.assertRaises(AccountError):self.login()

    def test_bad_logins_lockout_without_leaking_identity(self):
        self.user()
        for i in range(4):
            with self.assertRaises(AccountError) as cm:self.login(password='invalid')
            self.assertEqual(cm.exception.status,401)
        with self.assertRaises(AccountError) as cm:self.login(password='invalid')
        self.assertEqual(cm.exception.status,429)
        with self.assertRaises(AccountError) as cm:self.login()
        self.assertEqual(cm.exception.status,429)

    def test_expired_session_is_invalid(self):
        self.user();token=self.login()
        with self.conn:self.conn.execute('UPDATE investor_sessions SET expires_at=?',('2001-01-01T00:00:00+00:00',))
        with self.assertRaises(AccountError):require_session(self.conn,token)

    def test_logout_idempotent(self):
        self.user();token=self.login()
        self.assertTrue(logout(self.conn,token)['signed_out'])
        self.assertTrue(logout(self.conn,token)['signed_out'])
        with self.assertRaises(AccountError):require_session(self.conn,token)

    def test_tenant_isolation_cannot_reuse_accounts(self):
        self.user()
        with self.assertRaises(AccountError):self.login(shop=SHOP_B)
        self.assertEqual(list_accounts(self.conn,SHOP_B),[])


class AccountHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'cloud.db'
        self.secret='u'*48
        self.server=LocalReceiver(('127.0.0.1',0),database=self.path,token=self.secret)
        with closing(sqlite3.connect(self.path)) as conn:
            accept_packet(conn,sample_packet(SHOP_A,['alpha','beta']))
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.base=f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join(timeout=5)
        self.temp.cleanup()

    def fetch(self,path,body=None,token=None,expected=200):
        data=json.dumps(body).encode() if body is not None else None
        req=Request(self.base+path,data=data,method='POST' if data is not None else 'GET',headers={
            'Authorization':'Bearer '+(token or ''),'Content-Type':'application/json'})
        try:
            with urlopen(req,timeout=10) as reply:
                code=reply.status;payload=json.loads(reply.read())
        except HTTPError as exc:
            try:code=exc.code;payload=json.loads(exc.read())
            finally:exc.close()
        self.assertEqual(code,expected,payload)
        return payload

    def test_admin_endpoints_require_secret_and_never_return_hash(self):
        create={'shop_id':SHOP_A,'investor_id':'alpha','username':'alphauser','initial_password':PASSWORD}
        self.fetch('/api/v1/admin/accounts',create,expected=401)
        self.fetch('/api/v1/admin/accounts',create,token=self.secret,expected=201)
        accounts=self.fetch('/api/v1/admin/accounts?shop_id='+SHOP_A,token=self.secret)['accounts']
        self.assertEqual(len(accounts),1)
        self.assertNotIn('password_hash',json.dumps(accounts))
        self.assertNotIn(PASSWORD,json.dumps(accounts))
        self.fetch('/api/v1/admin/accounts?shop_id='+SHOP_A,expected=401)

    def test_http_login_session_me_and_password_change(self):
        self.fetch('/api/v1/admin/accounts',{'shop_id':SHOP_A,'investor_id':'alpha','username':'alphauser',
            'initial_password':PASSWORD},token=self.secret,expected=201)
        creds=self.fetch('/api/v1/investor/login',{'shop_id':SHOP_A,'username':'alphauser','password':PASSWORD})
        investor_token=creds['access_token']
        self.assertEqual(self.fetch('/api/v1/investor/me',token=investor_token)['investor']['investor_id'],'alpha')
        self.fetch('/api/v1/investor/me?investor_id=beta',token=investor_token,expected=400)
        self.fetch('/api/v1/investor/change-password',{'current_password':PASSWORD,'new_password':NEW_PASSWORD},token=investor_token)
        self.fetch('/api/v1/investor/me',token=investor_token,expected=401)
        token2=self.fetch('/api/v1/investor/login',{'shop_id':SHOP_A,'username':'alphauser','password':NEW_PASSWORD})['access_token']
        self.fetch('/api/v1/investor/logout',{},token=token2)
        self.fetch('/api/v1/investor/me',token=token2,expected=401)

    def test_admin_client_api_and_disable(self):
        url=self.base+'/api/v1/sync'
        created=request_admin(url,self.secret,'/api/v1/admin/accounts',payload={
            'shop_id':SHOP_A,'investor_id':'beta','username':'betauser','initial_password':PASSWORD})
        self.assertTrue(created['created'])
        records=request_admin(url,self.secret,'/api/v1/admin/accounts',query={'shop_id':SHOP_A})
        self.assertEqual(len(records['accounts']),1)
        request_admin(url,self.secret,'/api/v1/admin/accounts/active',payload={'shop_id':SHOP_A,'investor_id':'beta','active':False})
        result=self.fetch('/api/v1/investor/login',{'shop_id':SHOP_A,'username':'betauser','password':PASSWORD},expected=401)
        self.assertIn('error',result)
        self.assertEqual(endpoint(url,'/api/v1/admin/accounts').startswith(self.base),True)


if __name__=='__main__':unittest.main()
