"""Phase 4.1: local-first, retryable, privacy-minimized cloud snapshot synchronization.

The local database always remains authoritative. Synchronization only updates
sync_outbox and sync_state after an authenticated acknowledgement; sales,
inventory and customer tables are never modified by this module.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
import sqlite3
from urllib.parse import urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import URLError, HTTPError

from .investor_sync_snapshot import collect_investor_snapshots

BATCH_LIMIT=250
MAX_RESPONSE_BYTES=65536


class SyncError(RuntimeError):
    pass


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def shop_identifier(conn):
    row=conn.execute('SELECT id FROM shop_user ORDER BY created_at,id LIMIT 1').fetchone()
    if row is None:
        raise SyncError('Create the shop login before enabling synchronization.')
    return hashlib.sha256(('MSPS-V1-'+row[0]).encode('utf-8')).hexdigest()


def validate_url(url):
    if not isinstance(url,str) or not url or len(url)>1000:
        raise SyncError('Enter a valid synchronization endpoint.')
    parsed=urlparse(url)
    if (parsed.path!='/api/v1/sync' or parsed.username or parsed.password or
        parsed.params or parsed.query or parsed.fragment or not parsed.hostname):
        raise SyncError('Endpoint must end in /api/v1/sync without credentials or extra parameters.')
    if parsed.scheme=='https':
        return url
    if parsed.scheme=='http' and parsed.hostname in ('localhost','127.0.0.1','::1'):
        return url  # Development receiver ONLY; never clear-text across a network.
    raise SyncError('An internet sync endpoint must use HTTPS. HTTP is allowed only on this computer.')


def sync_configuration(environ=None):
    env=environ if environ is not None else os.environ
    url=(env.get('MSPS_SYNC_URL') or '').strip()
    token=(env.get('MSPS_SYNC_TOKEN') or '').strip()
    if not url and not token:
        return None
    if not url or len(token)<32 or len(token)>512:
        raise SyncError('Sync configuration incomplete. The endpoint and a secure 32+ character token are required.')
    return validate_url(url),token


def status(conn):
    outbox=dict(conn.execute('''SELECT
          SUM(CASE WHEN sync_status='PENDING' THEN 1 ELSE 0 END) pending,
          SUM(CASE WHEN sync_status='FAILED' THEN 1 ELSE 0 END) failed,
          SUM(CASE WHEN sync_status='SYNCED' THEN 1 ELSE 0 END) synced
          FROM sync_outbox''').fetchone())
    row=conn.execute('SELECT last_successful_sync_at,last_attempt_at,sync_status,last_error FROM sync_state WHERE id=1').fetchone()
    return {'pending':int(outbox['pending'] or 0), 'failed':int(outbox['failed'] or 0),
            'synced':int(outbox['synced'] or 0),
            'last_successful_sync_at':row['last_successful_sync_at'] if row else None,
            'last_attempt_at':row['last_attempt_at'] if row else None,
            'sync_status':row['sync_status'] if row else 'IDLE',
            'last_error':row['last_error'] if row else None}


def _set_state(conn, state, now, error=None, success=False):
    if success:
        conn.execute('''INSERT INTO sync_state(id,last_successful_sync_at,last_attempt_at,sync_status,last_error)
            VALUES(1,?,?,'IDLE',NULL) ON CONFLICT(id) DO UPDATE SET
            last_successful_sync_at=excluded.last_successful_sync_at,
            last_attempt_at=excluded.last_attempt_at,sync_status='IDLE',last_error=NULL''', (now,now))
    else:
        conn.execute('''INSERT INTO sync_state(id,last_attempt_at,sync_status,last_error)
            VALUES(1,?,?,?) ON CONFLICT(id) DO UPDATE SET
            last_attempt_at=excluded.last_attempt_at,
            sync_status=excluded.sync_status,last_error=excluded.last_error''',(now,state,error))


def build_packet(conn):
    """Use one coherent SQLite read snapshot without blocking new shop writes while uploading."""
    if conn.in_transaction:
        raise SyncError('Synchronization requires a separate, idle database connection.')
    try:
        conn.execute('BEGIN')
        shop_id=shop_identifier(conn)
        events=list(conn.execute('''SELECT id,idempotency_key
             FROM sync_outbox WHERE sync_status IN ('PENDING','FAILED')
             ORDER BY created_at,id LIMIT ?''',(BATCH_LIMIT,)))
        clean_snapshot=collect_investor_snapshots(conn)
        clean_snapshot['generated_at']=datetime.now(timezone.utc).isoformat(timespec='microseconds')
        event_keys=[r['idempotency_key'] for r in events]
        event_ids=[r['id'] for r in events]
        packet={'protocol':1,'shop_id':shop_id,'event_keys':event_keys,
                'snapshot':clean_snapshot}
        # Batch identifier derived from canonical body, no ephemeral bearer token.
        digest=hashlib.sha256(json.dumps(packet,sort_keys=True,allow_nan=False,
                 separators=(',',':')).encode('utf-8')).hexdigest()
        packet['batch_id']=digest
        if len(json.dumps(packet,allow_nan=False).encode('utf-8'))>2_900_000:
            raise SyncError('Investor snapshot is too large for this sync version. Contact support.')
        return packet,event_ids
    finally:
        conn.rollback() # Ends read transaction; never alters shop records.


class _NoRedirect(HTTPRedirectHandler):
    """Never forward the shop's upload credential to a redirected endpoint."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SyncError('Sync endpoint redirected; use a direct, trusted HTTPS URL.')


def _post(url, token, packet, *, timeout=10):
    data=json.dumps(packet,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8')
    request=Request(url,data=data,method='POST',headers={
        'Authorization':'Bearer '+token,
        'Content-Type':'application/json',
        'Accept':'application/json',
        'User-Agent':'MSPS-Sync/4.1',
    })
    try:
        with build_opener(_NoRedirect()).open(request,timeout=timeout) as reply:
            if reply.status!=200:
                raise SyncError('Server returned an unexpected status.')
            content=reply.read(MAX_RESPONSE_BYTES+1)
            if len(content)>MAX_RESPONSE_BYTES:
                raise SyncError('Server response is too large.')
        response=json.loads(content)
    except HTTPError as exc:
        raise SyncError(f'Server rejected synchronization (HTTP {exc.code}).') from exc
    except (URLError,TimeoutError,OSError) as exc:
        raise SyncError('Cannot connect to sync server; the local shop data is safe.') from exc
    except (ValueError,UnicodeError) as exc:
        raise SyncError('Server returned an invalid response.') from exc
    if not isinstance(response,dict) or response.get('accepted') is not True or response.get('batch_id')!=packet['batch_id']:
        raise SyncError('Server did not confirm synchronization.')
    ack=response.get('acked_event_keys')
    if (not isinstance(ack,list) or
        any(not isinstance(k,str) for k in ack) or
        len(ack)!=len(set(ack)) or set(ack)!=set(packet['event_keys'])):
        raise SyncError('Server acknowledgment does not match the sent events; nothing was marked synced.')
    return response


def sync_once(conn, *, url, token, send=None):
    """Send snapshot and mark captured events only after verified server acknowledgment.

    `send` is a test seam. Do not use a GUI-owned connection from a worker.
    """
    validate_url(url)
    if not isinstance(token,str) or len(token)<32:
        raise SyncError('A secure sync token (32+ characters) is required.')
    packet,ids=build_packet(conn)
    stamp=_now()
    with conn:
        _set_state(conn,'RUNNING',stamp)
    try:
        reply=(send or _post)(url,token,packet)
        if not isinstance(reply,dict) or reply.get('accepted') is not True or reply.get('batch_id')!=packet['batch_id']:
            raise SyncError('Server did not accept the snapshot.')
        ack=reply.get('acked_event_keys')
        if (not isinstance(ack,list) or len(ack)!=len(set(ack)) or
            any(not isinstance(k,str) for k in ack) or set(ack)!=set(packet['event_keys'])):
            raise SyncError('Acknowledgment mismatch. No events were marked synchronized.')
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            for entry_id in ids:
                conn.execute('''UPDATE sync_outbox SET sync_status='SYNCED',synced_at=?,last_error=NULL
                      WHERE id=? AND sync_status IN ('PENDING','FAILED')''',(_now(),entry_id))
            _set_state(conn,'IDLE',_now(),success=True)
        return {'uploaded_events':len(ids),'investor_count':len(packet['snapshot']['investors']),
                'last_successful_sync_at':_now(), 'duplicate':bool(reply.get('duplicate'))}
    except Exception as exc:
        message=str(exc)[:300]
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            for entry_id in ids:
                conn.execute('''UPDATE sync_outbox SET sync_status='FAILED',retry_count=retry_count+1,
                    last_error=? WHERE id=? AND sync_status IN ('PENDING','FAILED')''',(message,entry_id))
            _set_state(conn,'FAILED',_now(),error=message)
        if isinstance(exc,SyncError):
            raise
        raise SyncError(message) from exc
