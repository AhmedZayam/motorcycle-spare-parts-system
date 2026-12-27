"""Phase 4.1 DEVELOPMENT-ONLY ingest receiver, *not* a public investor portal.

Only bind 127.0.0.1; no customer-facing GET endpoints exist. The future
production service needs HTTPS, managed secrets, deployment and investor auth.
"""
from __future__ import annotations

import hashlib
import hmac
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit, parse_qs

from .investor_portal_reports import report_data, make_pdf, make_xlsx, export_filename

from .investor_auth_server import (init_accounts, list_accounts, create_account,
    set_active, reset_password, login, investor_view, require_session,
    change_own_password, logout, AccountError)

MAX_UPLOAD_BYTES = 3_000_000


class CloudProtocolError(ValueError):
    pass


def _validate_packet(packet):
    if not isinstance(packet, dict) or packet.get('protocol') != 1:
        raise CloudProtocolError('Unsupported sync protocol.')
    shop_id=packet.get('shop_id')
    batch_id=packet.get('batch_id')
    if not isinstance(shop_id,str) or len(shop_id)!=64 or any(c not in '0123456789abcdef' for c in shop_id):
        raise CloudProtocolError('Invalid shop identifier.')
    if not isinstance(batch_id,str) or len(batch_id)!=64 or any(c not in '0123456789abcdef' for c in batch_id):
        raise CloudProtocolError('Invalid batch identifier.')
    keys=packet.get('event_keys')
    if not isinstance(keys,list) or len(keys)>250 or len(keys)!=len(set(map(str,keys))):
        raise CloudProtocolError('Invalid event list.')
    if any(not isinstance(k,str) or not 1<=len(k)<=128 for k in keys):
        raise CloudProtocolError('Invalid event key.')
    snapshot=packet.get('snapshot')
    if not isinstance(snapshot,dict) or snapshot.get('schema_version')!=1:
        raise CloudProtocolError('Unsupported snapshot version.')
    generated=snapshot.get('generated_at')
    if not isinstance(generated,str) or len(generated)>40 or not generated.endswith('+00:00'):
        raise CloudProtocolError('Invalid snapshot timestamp.')
    owners=snapshot.get('investors')
    factory=snapshot.get('collective_factory')
    if not isinstance(owners,list) or len(owners)>1000 or not isinstance(factory,dict):
        raise CloudProtocolError('Invalid snapshot data.')
    ids=set()
    for record in owners:
        if not isinstance(record,dict) or not isinstance(record.get('investor_id'),str):
            raise CloudProtocolError('Invalid investor record.')
        ident=record['investor_id']
        if not 1<=len(ident)<=128 or ident in ids:
            raise CloudProtocolError('Repeated or invalid investor identifier.')
        ids.add(ident)
        required={'metrics','inventory','recent_invoice_receivables','monthly_sales_before_credits','recent_sales'}
        if not required <= record.keys():
            raise CloudProtocolError('Investor snapshot incomplete.')
        if any(key in record for key in ('password_hash','phone','email','address')):
            raise CloudProtocolError('Sensitive fields are not accepted.')
    if len(json.dumps(packet,allow_nan=False).encode('utf-8'))>MAX_UPLOAD_BYTES:
        raise CloudProtocolError('Sync payload is too large.')
    return shop_id,batch_id,keys,snapshot


def init_cloud(conn):
    conn.executescript('''
      PRAGMA journal_mode=WAL;
      CREATE TABLE IF NOT EXISTS sync_batches (
         shop_id TEXT NOT NULL, batch_id TEXT NOT NULL, packet_hash TEXT NOT NULL,
         received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
         PRIMARY KEY(shop_id,batch_id));
      CREATE TABLE IF NOT EXISTS sync_events (
         shop_id TEXT NOT NULL,event_key TEXT NOT NULL,
         received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
         PRIMARY KEY(shop_id,event_key));
      CREATE TABLE IF NOT EXISTS investor_snapshots (
         shop_id TEXT NOT NULL,investor_id TEXT NOT NULL,
         snapshot_json TEXT NOT NULL,generated_at TEXT NOT NULL,
         PRIMARY KEY(shop_id,investor_id));
      CREATE TABLE IF NOT EXISTS collective_factory (
         shop_id TEXT PRIMARY KEY,snapshot_json TEXT NOT NULL,generated_at TEXT NOT NULL);
    ''')
    init_accounts(conn)


def accept_packet(conn, packet):
    """Validate, store and acknowledge an idempotent, atomic snapshot batch.

    No raw transaction outbox JSON is accepted or stored. Investor snapshots are
    segregated by (shop_id, investor_id); investor authentication is NOT provided
    by this development-only service.
    """
    shop,batch,keys,snapshot=_validate_packet(packet)
    body=json.dumps(packet,sort_keys=True,separators=(',',':'),allow_nan=False)
    digest=hashlib.sha256(body.encode('utf-8')).hexdigest()
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        existing=conn.execute('SELECT packet_hash FROM sync_batches WHERE shop_id=? AND batch_id=?',(shop,batch)).fetchone()
        if existing:
            if existing[0]!=digest:
                raise CloudProtocolError('A batch ID was reused with different data.')
            return {'accepted':True,'duplicate':True,'batch_id':batch,'acked_event_keys':keys}
        conn.execute('INSERT INTO sync_batches(shop_id,batch_id,packet_hash) VALUES(?,?,?)',(shop,batch,digest))
        for key in keys:
            conn.execute('INSERT OR IGNORE INTO sync_events(shop_id,event_key) VALUES(?,?)',(shop,key))
        for owner in snapshot['investors']:
            conn.execute('''INSERT INTO investor_snapshots(shop_id,investor_id,snapshot_json,generated_at)
                 VALUES(?,?,?,?) ON CONFLICT(shop_id,investor_id) DO UPDATE SET
                 snapshot_json=excluded.snapshot_json,generated_at=excluded.generated_at
                 WHERE excluded.generated_at>=investor_snapshots.generated_at''',
                 (shop,owner['investor_id'],json.dumps(owner,sort_keys=True,allow_nan=False),snapshot['generated_at']))
        conn.execute('''INSERT INTO collective_factory(shop_id,snapshot_json,generated_at) VALUES(?,?,?)
          ON CONFLICT(shop_id) DO UPDATE SET
            snapshot_json=excluded.snapshot_json,generated_at=excluded.generated_at
          WHERE excluded.generated_at>=collective_factory.generated_at''',
          (shop,json.dumps(snapshot['collective_factory'],sort_keys=True),snapshot['generated_at']))
    return {'accepted':True,'duplicate':False,'batch_id':batch,'acked_event_keys':keys}


class LocalReceiver(ThreadingHTTPServer):
    daemon_threads=True

    def __init__(self, address, *, database: Path, token: str):
        if address[0] not in ('127.0.0.1','localhost','::1'):
            raise ValueError('Development receiver must bind to loopback only.')
        if not isinstance(token,str) or len(token)<32:
            raise ValueError('The sync token must contain at least 32 characters.')
        super().__init__(address, ReceiverHandler)
        self.database=Path(database)
        self.token=token
        self.database.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(self.database)) as conn:
            init_cloud(conn)


class ReceiverHandler(BaseHTTPRequestHandler):
    """Development-only HTTP API. Production deployment REQUIRES TLS and hardening."""
    def _json(self,code,data):
        body=json.dumps(data,allow_nan=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _token(self):
        value=self.headers.get('Authorization','')
        return value[7:] if value.startswith('Bearer ') else ''

    def _require_admin(self):
        if not hmac.compare_digest(self.headers.get('Authorization',''), 'Bearer '+self.server.token):
            raise AccountError('Unauthorized.',401)

    def _body(self,limit=4096):
        try:length=int(self.headers.get('Content-Length','-1'))
        except (ValueError,TypeError):raise AccountError('Invalid content length.')
        if not 1<=length<=limit:
            raise AccountError('Invalid request size.',413)
        try:
            data=json.loads(self.rfile.read(length).decode('utf-8'))
        except (ValueError,UnicodeError):raise AccountError('Invalid JSON.')
        if not isinstance(data,dict):raise AccountError('Expected a JSON object.')
        return data

    def _dispatch(self,method):
        route=urlsplit(self.path)
        path=route.path
        if route.fragment or route.query and path not in ('/api/v1/admin/accounts',):
            raise AccountError('Invalid endpoint.')
        if method=='GET':
            if path=='/health':
                return 200,{'status':'ok','type':'local-sync-test-receiver'}
            if path=='/api/v1/admin/accounts':
                self._require_admin()
                q=parse_qs(route.query,strict_parsing=True)
                if set(q)!={'shop_id'} or len(q['shop_id'])!=1:
                    raise AccountError('Shop ID required.')
                with closing(sqlite3.connect(self.server.database,timeout=10)) as conn:
                    return 200,{'accounts':list_accounts(conn,q['shop_id'][0])}
            if path=='/api/v1/investor/me':
                with closing(sqlite3.connect(self.server.database,timeout=10)) as conn:
                    return 200,investor_view(conn,self._token())
            raise AccountError('Not found.',404)
        if path=='/api/v1/sync':
            self._require_admin()
            body=self._body(MAX_UPLOAD_BYTES)
            with closing(sqlite3.connect(self.server.database,timeout=10)) as conn:
                return 200,accept_packet(conn,body)
        if path=='/api/v1/investor/login':
            body=self._body()
            with closing(sqlite3.connect(self.server.database,timeout=10)) as conn:
                return 200,login(conn,body.get('shop_id'),body.get('username'),body.get('password'))
        if path=='/api/v1/investor/change-password':
            body=self._body()
            with closing(sqlite3.connect(self.server.database,timeout=10)) as conn:
                return 200,change_own_password(conn,self._token(),body.get('current_password'),body.get('new_password'))
        if path=='/api/v1/investor/logout':
            with closing(sqlite3.connect(self.server.database,timeout=10)) as conn:
                return 200,logout(conn,self._token())
        self._require_admin()
        body=self._body()
        with closing(sqlite3.connect(self.server.database,timeout=10)) as conn:
            if path=='/api/v1/admin/accounts':
                return 201,create_account(conn,body.get('shop_id'),body.get('investor_id'),
                                          body.get('username'),body.get('initial_password'))
            if path=='/api/v1/admin/accounts/password':
                return 200,reset_password(conn,body.get('shop_id'),body.get('investor_id'),body.get('new_password'))
            if path=='/api/v1/admin/accounts/active':
                return 200,set_active(conn,body.get('shop_id'),body.get('investor_id'),body.get('active'))
        raise AccountError('Not found.',404)


    def _binary(self, content, mime, filename=None, csp=False):
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Cache-Control', 'no-store, max-age=0')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        if csp:
            self.send_header('Content-Security-Policy',
                "default-src 'none'; script-src 'self'; style-src 'self'; "
                "connect-src 'self'; img-src 'self' data:; "
                "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
        if filename:
            self.send_header('Content-Disposition', 'attachment; filename="'+filename+'"')
        self.end_headers()
        self.wfile.write(content)

    def _investor_portal_get(self):
        """Exact paths, localhost-only. Authentication lives in Phase 4.2.

        Public assets contain no data or credentials; report bodies require
        a live investor session and never accept investor/shop IDs as inputs.
        """
        path = urlsplit(self.path)
        static = {'/investor/': ('index.html','text/html; charset=utf-8'),
                  '/investor': ('index.html','text/html; charset=utf-8'),
                  '/investor/assets/app.js': ('app.js','text/javascript; charset=utf-8'),
                  '/investor/assets/style.css': ('style.css','text/css; charset=utf-8')}
        if path.path in static:
            if path.query:
                if path.path not in ('/investor','/investor/'):
                    raise AccountError('Invalid endpoint.',400)
                query=parse_qs(path.query,strict_parsing=True)
                if set(query)!={'shop'} or len(query['shop'])!=1 or \
                   len(query['shop'][0])!=64 or any(ch not in '0123456789abcdef' for ch in query['shop'][0]):
                    raise AccountError('Invalid shop invitation code.',400)
            name,mime=static[path.path]
            source=Path(__file__).parent/'investor_portal_assets'/name
            self._binary(source.read_bytes(), mime, csp=True)
            return True
        if path.path == '/api/v1/investor/export':
            query=parse_qs(path.query,strict_parsing=True,keep_blank_values=False)
            if set(query)-{'report','format','from','to'} or any(len(v)!=1 for v in query.values()):
                raise AccountError('Invalid report filters.')
            report=query.get('report',[''])[0]
            fmt=query.get('format',[''])[0]
            if fmt not in ('pdf','xlsx'):
                raise AccountError('Choose PDF or Excel format.')
            with closing(sqlite3.connect(self.server.database,timeout=10)) as conn:
                view=investor_view(conn,self._token())
            data=report_data(view,report,query.get('from',[''])[0],query.get('to',[''])[0])
            body=make_pdf(data) if fmt=='pdf' else make_xlsx(data)
            mime=('application/pdf' if fmt=='pdf' else
                  'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
            self._binary(body,mime,filename=export_filename(data,fmt))
            return True
        return False

    def do_GET(self):
        try:
            if self._investor_portal_get():
                return
            status,data=self._dispatch('GET')
            self._json(status,data)
        except AccountError as exc:
            self._json(exc.status,{'error':str(exc)})
        except (sqlite3.Error,OverflowError):
            self._json(503,{'error':'Temporary storage error'})
        except Exception:
            self._json(500,{'error':'Request failed'})

    def do_POST(self):
        try:
            status,data=self._dispatch('POST')
            self._json(status,data)
        except (AccountError,CloudProtocolError) as exc:
            self._json(getattr(exc,'status',400),{'error':str(exc)[:160]})
        except (sqlite3.Error,OverflowError):
            self._json(503,{'error':'Temporary storage error'})
        except Exception:
            self._json(500,{'error':'Request failed'})

    def log_message(self,format,*args):
        # Never log credentials, sessions, request bodies or customer data.
        pass


def run_local_receiver(database,token,port=8765):
    server=LocalReceiver(('127.0.0.1',port),database=Path(database),token=token)
    print('TEST RECEIVER ONLY: http://127.0.0.1:%s/api/v1/sync'%port,flush=True)
    print('Not a production cloud deployment or investor portal.',flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
