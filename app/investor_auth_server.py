"""Phase 4.2: server-only, tenant+investor-scoped credentials and sessions.

Run behind HTTPS for a real deployment. No password material is copied into
shop.db or published to sync snapshots. The Phase 4.1 localhost receiver is a
TEST service, not production hosting.
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
import hashlib
import hmac
import json
import secrets
import sqlite3
import re

PBKDF2_ITERATIONS = 600_000
SESSION_HOURS = 12
LOCKOUT_SECONDS = 15 * 60
MAX_FAILURES = 5
NAME_RE = re.compile(r'^[A-Za-z0-9._-]{3,40}$')


class AccountError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status=status


def utc_now():
    return datetime.now(timezone.utc)


def instant(dt):
    return dt.isoformat(timespec='seconds')


def hash_password(password, salt=None):
    if not isinstance(password,str) or not 12 <= len(password) <= 128 or password.isspace():
        raise AccountError('Password must be between 12 and 128 characters.')
    if any(ord(c) < 32 or ord(c) == 127 for c in password):
        raise AccountError('Password contains invalid control characters.')
    salt=secrets.token_bytes(16) if salt is None else salt
    key=hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'),salt,PBKDF2_ITERATIONS)
    return f'pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${key.hex()}'


def verify_password(password, encoded):
    try:
        algorithm,rounds,salt,digest=encoded.split('$')
        if algorithm!='pbkdf2_sha256' or not 600_000 <= int(rounds) <= 3_000_000:
            return False
        b_salt=bytes.fromhex(salt);b_digest=bytes.fromhex(digest)
        if len(b_salt)!=16 or len(b_digest)!=32:return False
        candidate=hashlib.pbkdf2_hmac('sha256',password.encode('utf-8'),b_salt,int(rounds))
        return hmac.compare_digest(candidate,b_digest)
    except (ValueError,TypeError,AttributeError):
        return False


def _credentials(username,password):
    if not isinstance(username,str) or not NAME_RE.fullmatch(username):
        raise AccountError('Username must be 3-40 characters: letters, numbers, . _ or -.')
    return username.casefold(), hash_password(password)


def init_accounts(conn):
    conn.executescript('''
    CREATE TABLE IF NOT EXISTS investor_accounts (
        shop_id TEXT NOT NULL,
        investor_id TEXT NOT NULL,
        username TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
        created_at TEXT NOT NULL,
        changed_at TEXT NOT NULL,
        failed_attempts INTEGER NOT NULL DEFAULT 0,
        locked_until TEXT,
        PRIMARY KEY(shop_id,investor_id),
        UNIQUE(shop_id,username)
    );
    CREATE TABLE IF NOT EXISTS investor_sessions (
        token_hash TEXT NOT NULL PRIMARY KEY,
        shop_id TEXT NOT NULL,
        investor_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        FOREIGN KEY(shop_id,investor_id) REFERENCES investor_accounts(shop_id,investor_id)
    );
    CREATE INDEX IF NOT EXISTS idx_investor_session_owner ON investor_sessions(shop_id,investor_id);
    ''')


def _valid_shop_id(shop):
    return isinstance(shop,str) and len(shop)==64 and all(c in '0123456789abcdef' for c in shop)


def _require_shop(shop):
    if not _valid_shop_id(shop):raise AccountError('Invalid shop identity.')


def _current_investor(conn, shop, investor):
    row=conn.execute('''SELECT snapshot_json FROM investor_snapshots
        WHERE shop_id=? AND investor_id=?''',(shop,investor)).fetchone()
    if row is None:raise AccountError('Investor not synchronized yet. Sync shop records first.')
    try: payload=json.loads(row[0])
    except (ValueError,TypeError):raise AccountError('Invalid investor snapshot.')
    if payload.get('investor_id')!=investor or not payload.get('is_active'):
        raise AccountError('Investor is inactive in shop records.')
    return payload


def _safe_summary(row):
    return {'investor_id':row['investor_id'],'username':row['username'],
            'is_active':bool(row['is_active']),'created_at':row['created_at'],
            'changed_at':row['changed_at']}


def list_accounts(conn,shop):
    _require_shop(shop)
    conn.row_factory=sqlite3.Row
    return [_safe_summary(r) for r in conn.execute('''SELECT investor_id,username,is_active,created_at,changed_at
        FROM investor_accounts WHERE shop_id=? ORDER BY username''',(shop,))]


def create_account(conn,shop,investor_id,username,password):
    _require_shop(shop)
    if not isinstance(investor_id,str) or not 1<=len(investor_id)<=128:
        raise AccountError('Choose a valid investor.')
    clean,encoded=_credentials(username,password)
    _current_investor(conn,shop,investor_id)
    time=instant(utc_now())
    try:
        with conn:
            conn.execute('''INSERT INTO investor_accounts(shop_id,investor_id,username,password_hash,created_at,changed_at)
                            VALUES(?,?,?,?,?,?)''',(shop,investor_id,clean,encoded,time,time))
    except sqlite3.IntegrityError as exc:
        raise AccountError('This investor or username already has an account.') from exc
    return {'created':True,'investor_id':investor_id,'username':clean,'is_active':True}


def _existing(conn,shop,investor_id):
    row=conn.execute('SELECT 1 FROM investor_accounts WHERE shop_id=? AND investor_id=?',(shop,investor_id)).fetchone()
    if row is None:raise AccountError('No account exists for this investor.',404)


def set_active(conn,shop,investor_id,active):
    _require_shop(shop)
    _existing(conn,shop,investor_id)
    if not isinstance(active,bool):raise AccountError('Invalid account state.')
    if active:_current_investor(conn,shop,investor_id)
    with conn:
        conn.execute('''UPDATE investor_accounts SET is_active=?,changed_at=?,failed_attempts=0,locked_until=NULL
           WHERE shop_id=? AND investor_id=?''',(int(active),instant(utc_now()),shop,investor_id))
        if not active:conn.execute('DELETE FROM investor_sessions WHERE shop_id=? AND investor_id=?',(shop,investor_id))
    return {'investor_id':investor_id,'is_active':active}


def reset_password(conn,shop,investor_id,new_password):
    _require_shop(shop)
    _existing(conn,shop,investor_id)
    encoded=hash_password(new_password)
    with conn:
        conn.execute('''UPDATE investor_accounts SET password_hash=?,changed_at=?,failed_attempts=0,locked_until=NULL
            WHERE shop_id=? AND investor_id=?''',(encoded,instant(utc_now()),shop,investor_id))
        conn.execute('DELETE FROM investor_sessions WHERE shop_id=? AND investor_id=?',(shop,investor_id))
    return {'investor_id':investor_id,'password_changed':True,'sessions_revoked':True}


def login(conn,shop,username,password):
    _require_shop(shop)
    # Uniform failure message; do not disclose which investor account exists.
    denied=AccountError('Incorrect username or password, or account unavailable.',401)
    if not isinstance(username,str) or not NAME_RE.fullmatch(username) or not isinstance(password,str) or len(password)>128:
        raise denied
    conn.row_factory=sqlite3.Row
    row=conn.execute('''SELECT investor_id,password_hash,is_active,failed_attempts,locked_until
         FROM investor_accounts WHERE shop_id=? AND username=?''',(shop,username.casefold())).fetchone()
    if row is None:
        verify_password(password,'pbkdf2_sha256$600000$'+'00'*16+'$'+'00'*32)
        raise denied
    now=utc_now()
    if row['locked_until']:
        try:locked=datetime.fromisoformat(row['locked_until'])
        except ValueError:raise denied
        if locked>now:raise AccountError('Too many attempts. Try again later.',429)
    good=verify_password(password,row['password_hash'])
    if not good:
        failed=int(row['failed_attempts'] or 0)+1
        until=instant(now+timedelta(seconds=LOCKOUT_SECONDS)) if failed>=MAX_FAILURES else None
        with conn:
            conn.execute('''UPDATE investor_accounts SET failed_attempts=?,locked_until=?
                WHERE shop_id=? AND investor_id=?''',(failed,until,shop,row['investor_id']))
        raise denied if not until else AccountError('Too many attempts. Try again later.',429)
    if not row['is_active']:
        raise denied
    try:_current_investor(conn,shop,row['investor_id'])
    except AccountError:raise denied
    token=secrets.token_urlsafe(40)
    t_hash=hashlib.sha256(token.encode('ascii')).hexdigest()
    with conn:
        conn.execute('''UPDATE investor_accounts SET failed_attempts=0,locked_until=NULL
              WHERE shop_id=? AND investor_id=?''',(shop,row['investor_id']))
        conn.execute('''INSERT INTO investor_sessions(token_hash,shop_id,investor_id,created_at,expires_at)
             VALUES(?,?,?,?,?)''',(t_hash,shop,row['investor_id'],instant(now),instant(now+timedelta(hours=SESSION_HOURS))))
    return {'access_token':token,'expires_at':instant(now+timedelta(hours=SESSION_HOURS)), 'token_type':'Bearer'}


def require_session(conn,token):
    if not isinstance(token,str) or len(token)<30 or len(token)>256:
        raise AccountError('Please sign in.',401)
    token_hash=hashlib.sha256(token.encode('utf-8')).hexdigest()
    conn.row_factory=sqlite3.Row
    row=conn.execute('''SELECT s.shop_id,s.investor_id,s.expires_at,a.is_active
      FROM investor_sessions s JOIN investor_accounts a ON a.shop_id=s.shop_id AND a.investor_id=s.investor_id
      WHERE s.token_hash=?''',(token_hash,)).fetchone()
    if row is None or not row['is_active'] or row['expires_at']<=instant(utc_now()):
        raise AccountError('Session expired or revoked. Please sign in again.',401)
    try:_current_investor(conn,row['shop_id'],row['investor_id'])
    except AccountError:raise AccountError('Investor no longer active.',401)
    return row['shop_id'],row['investor_id']


def investor_view(conn,token):
    # ONLY session-derived IDs are used. No query/path investor ID is accepted.
    shop,investor=require_session(conn,token)
    row=conn.execute('''SELECT snapshot_json,generated_at FROM investor_snapshots
          WHERE shop_id=? AND investor_id=?''',(shop,investor)).fetchone()
    shared=conn.execute('''SELECT snapshot_json FROM collective_factory WHERE shop_id=?''',(shop,)).fetchone()
    if row is None:raise AccountError('Investor records are not yet synchronized.',404)
    return {'investor':json.loads(row[0]),'collective_factory':json.loads(shared[0]) if shared else {},
            'last_synced_at':row[1], 'read_only':True}


def change_own_password(conn,token,current,new):
    shop,investor=require_session(conn,token)
    row=conn.execute('SELECT password_hash FROM investor_accounts WHERE shop_id=? AND investor_id=?',(shop,investor)).fetchone()
    if not isinstance(current,str) or not verify_password(current,row[0]):
        raise AccountError('Current password is incorrect.',403)
    reset_password(conn,shop,investor,new) # Revoke all existing sessions, including this one.
    return {'password_changed':True,'sign_in_again':True}


def logout(conn,token):
    # Idempotent: a missing session does not disclose whether a token was valid.
    if isinstance(token,str):
        with conn:
            conn.execute('DELETE FROM investor_sessions WHERE token_hash=?',
                         (hashlib.sha256(token.encode('utf-8')).hexdigest(),))
    return {'signed_out':True}
