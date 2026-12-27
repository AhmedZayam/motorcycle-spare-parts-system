"""Automatically enforce the SRS 60-day audit-log retention policy.

Audit logs are transient. Do not touch permanent transaction records,
financial ledgers or cloud sync outbox. Called once after shop login.
"""
from datetime import datetime, timedelta, timezone


def prune_expired_activity_logs(conn, *, now=None):
    timestamp = now if now is not None else datetime.now(timezone.utc)
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError('The cleanup reference time must include a timezone.')
    cutoff = (timestamp.astimezone(timezone.utc) - timedelta(days=60)).strftime('%Y-%m-%d %H:%M:%S')
    with conn:
        cur = conn.execute('''
            DELETE FROM activity_logs
            WHERE datetime(event_timestamp) IS NOT NULL
              AND datetime(event_timestamp) < datetime(?)
        ''', (cutoff,))
        return cur.rowcount


def record_shop_session_event(conn, event_type, *, now=None):
    """SRS single shared shop login: no operator-specific identity logged."""
    import uuid
    if event_type not in ('LOGIN','LOGOUT'):
        raise ValueError('Unsupported shop session event.')
    timestamp = now or datetime.now(timezone.utc)
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError('Session event time must include a timezone.')
    timestamp = timestamp.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    with conn:
        conn.execute('''
            INSERT INTO activity_logs (id,event_type,transaction_type,transaction_id,event_timestamp,details)
            VALUES (?,?,'SHOP_SESSION',NULL,?,'Shared shop account')
        ''', (str(uuid.uuid4()),event_type,timestamp))
