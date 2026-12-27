from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import os
import secrets
import unittest
import uuid

from fastapi.testclient import TestClient


TEST_DSN = os.environ.get("MSPS_TEST_DATABASE_URL", "").strip()
from urllib.parse import urlsplit
_DB_NAME = urlsplit(TEST_DSN).path.strip("/") if TEST_DSN else ""
import re
_SAFE_TEST_DB = bool(TEST_DSN and re.search(r"(^|[_-])test($|[_-])", _DB_NAME, re.I))


def _sample_packet(shop_id: str, event_keys: list[str], generated_at: datetime | None = None) -> dict:
    import json

    timestamp = (generated_at or datetime.now(timezone.utc)).isoformat(timespec="microseconds")
    packet = {
        "protocol": 1,
        "shop_id": shop_id,
        "event_keys": event_keys,
        "snapshot": {
            "schema_version": 1,
            "generated_at": timestamp,
            "investors": [{
                "investor_id": "investor-001",
                "investor_code": "INV-001",
                "investor_name": "Integration Test Investor",
                "is_active": True,
                "metrics": {
                    "stock_value_paisa": 100000, "available_qty": "10",
                    "defective_qty": "0", "purchase_value_paisa": 120000,
                    "purchase_returns_paisa": 0, "net_purchase_value_paisa": 120000,
                    "sales_revenue_after_credits_paisa": 50000, "fifo_cogs_paisa": 30000,
                    "gross_profit_paisa": 20000, "customer_outstanding_paisa": 10000,
                    "customer_collected_paisa": 40000, "quantity_sold": "5",
                },
                "inventory": [{
                    "sku": "SKU-001", "product_name": "Test Part", "unit": "piece",
                    "available_qty": "10", "defective_qty": "0", "stock_value_paisa": 100000,
                }],
                "recent_invoice_receivables": [{
                    "invoice_number": "INV-100", "actual_sale_date": "2026-11-28",
                    "customer": "Test Repair Shop", "net_receivable_paisa": 50000,
                    "amount_paid_paisa": 40000, "outstanding_amount_paisa": 10000,
                }],
                "monthly_sales_before_credits": [{
                    "month": "2026-11", "invoice_count": 1,
                    "allocated_sales_before_credits_paisa": 50000,
                }],
                "recent_sales": [{
                    "invoice_number": "INV-100", "actual_sale_date": "2026-11-28",
                    "customer": "Test Repair Shop", "sku": "SKU-001",
                    "product": "Test Part", "quantity": "5", "net_sales_revenue_paisa": 50000,
                }],
            }],
            "collective_factory": {
                "gross_purchase_value_paisa": 120000, "purchase_returns_paisa": 0,
                "net_purchase_value_paisa": 120000, "total_factory_payments_paisa": 100000,
                "remaining_to_pay_paisa": 20000, "factory_credit_paisa": 0,
            },
        },
    }
    packet["batch_id"] = hashlib.sha256(
        json.dumps(packet, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()
    return packet


def _rehash_packet(packet: dict) -> dict:
    import json
    unsigned = {key: value for key, value in packet.items() if key != "batch_id"}
    packet["batch_id"] = hashlib.sha256(
        json.dumps(unsigned, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()
    return packet


@unittest.skipUnless(_SAFE_TEST_DB, "Set MSPS_TEST_DATABASE_URL to the dedicated msps_cloud_test database.")
class PostgreSQLSyncApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from cloud_service.db.migrate import apply_migrations

        cls.psycopg = psycopg
        cls.runtime_role = "msps_test_api_runtime"
        cls.runtime_password = secrets.token_urlsafe(32)

        with psycopg.connect(TEST_DSN, autocommit=True) as connection:
            connection.execute("DROP SCHEMA IF EXISTS msps CASCADE")
            connection.execute("DROP ROLE IF EXISTS msps_test_api_runtime")

        apply_migrations(TEST_DSN)

        with psycopg.connect(TEST_DSN, autocommit=True) as connection:
            connection.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD {}"
                ).format(sql.Identifier(cls.runtime_role), sql.Literal(cls.runtime_password))
            )
            grants = [
                "GRANT USAGE ON SCHEMA msps TO msps_test_api_runtime",
                "GRANT SELECT ON msps.schema_migrations TO msps_test_api_runtime",
                "GRANT SELECT, INSERT, UPDATE ON msps.shops TO msps_test_api_runtime",
                "GRANT SELECT, INSERT, UPDATE ON msps.shop_credentials TO msps_test_api_runtime",
                "GRANT SELECT, INSERT, UPDATE ON msps.investors TO msps_test_api_runtime",
                "GRANT SELECT, INSERT, UPDATE ON msps.investor_accounts TO msps_test_api_runtime",
                "GRANT SELECT, INSERT, UPDATE, DELETE ON msps.investor_sessions TO msps_test_api_runtime",
                "GRANT SELECT, INSERT ON msps.sync_batches TO msps_test_api_runtime",
                "GRANT SELECT, INSERT ON msps.sync_events TO msps_test_api_runtime",
                "GRANT SELECT, INSERT, UPDATE ON msps.investor_snapshots TO msps_test_api_runtime",
                "GRANT SELECT, INSERT, UPDATE ON msps.collective_factory_snapshots TO msps_test_api_runtime",
                "GRANT INSERT ON msps.tenant_audit_log TO msps_test_api_runtime",
                "GRANT INSERT (job_id, shop_id, job_type, job_key) ON msps.service_jobs TO msps_test_api_runtime",
            ]
            for statement in grants:
                connection.execute(statement)

        parameters = conninfo_to_dict(TEST_DSN)
        parameters.update(user=cls.runtime_role, password=cls.runtime_password)
        cls.runtime_dsn = make_conninfo(**parameters)

    @classmethod
    def tearDownClass(cls):
        if not hasattr(cls, "psycopg"):
            return
        with cls.psycopg.connect(TEST_DSN, autocommit=True) as connection:
            connection.execute("DROP SCHEMA IF EXISTS msps CASCADE")
            connection.execute("DROP ROLE IF EXISTS msps_test_api_runtime")

    def setUp(self):
        from cloud_service.app.config import Settings
        from cloud_service.app.main import create_app
        from cloud_service.provisioning import make_sync_token

        self.shop_id = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
        self.token = make_sync_token(self.shop_id)
        self.credential_id = str(uuid.uuid4())
        token_hash = hashlib.sha256(self.token.encode()).digest()

        with self.psycopg.connect(TEST_DSN) as connection:
            with connection.transaction():
                connection.execute(
                    "SELECT set_config('msps.current_shop_id', %s, true)",
                    (self.shop_id,),
                )
                connection.execute(
                    "INSERT INTO msps.shops(shop_id, status) VALUES (%s, 'ACTIVE')",
                    (self.shop_id,),
                )
                connection.execute(
                    """
                    INSERT INTO msps.shop_credentials
                        (credential_id, shop_id, scope, token_hash, token_prefix)
                    VALUES (%s, %s, 'SYNC', %s, 'msps_sync_v1')
                    """,
                    (self.credential_id, self.shop_id, token_hash),
                )

        settings = Settings(
            environment="test",
            port=8080,
            allowed_hosts=("localhost", "127.0.0.1", "testserver"),
            docs_enabled=False,
            release="4.4.3-test",
            database_url=self.runtime_dsn,
            db_pool_min_size=1,
            db_pool_max_size=3,
            db_connect_timeout=5,
        )
        self.client_context = TestClient(create_app(settings))
        self.client = self.client_context.__enter__()

    def tearDown(self):
        self.client_context.__exit__(None, None, None)

    def _post(self, packet=None, token=None):
        import json
        payload = packet if packet is not None else _sample_packet(self.shop_id, ["event-001"])
        return self.client.post(
            "/api/v1/sync",
            headers={
                "Authorization": "Bearer " + (token or self.token),
                "Content-Type": "application/json",
            },
            content=json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False),
        )

    def _admin_query(self, query, params=()):
        with self.psycopg.connect(TEST_DSN) as connection:
            return connection.execute(query, params).fetchall()

    def test_authenticated_sync_commits_all_snapshot_data_before_ack(self):
        packet = _sample_packet(self.shop_id, ["event-001", "event-002"])
        response = self._post(packet)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["accepted"])
        self.assertFalse(body["duplicate"])
        self.assertEqual(body["batch_id"], packet["batch_id"])
        self.assertEqual(set(body["acked_event_keys"]), {"event-001", "event-002"})

        self.assertEqual(self._admin_query(
            "SELECT batch_id FROM msps.sync_batches WHERE shop_id=%s", (self.shop_id,)
        )[0][0], packet["batch_id"])
        self.assertEqual(self._admin_query(
            "SELECT count(*) FROM msps.sync_events WHERE shop_id=%s", (self.shop_id,)
        )[0][0], 2)
        snapshot = self._admin_query(
            "SELECT snapshot_json FROM msps.investor_snapshots WHERE shop_id=%s AND investor_id='investor-001'",
            (self.shop_id,),
        )[0][0]
        self.assertEqual(snapshot["investor_code"], "INV-001")
        self.assertEqual(self._admin_query(
            "SELECT count(*) FROM msps.collective_factory_snapshots WHERE shop_id=%s",
            (self.shop_id,),
        )[0][0], 1)
        self.assertEqual(self._admin_query(
            "SELECT count(*) FROM msps.tenant_audit_log WHERE shop_id=%s AND action='SYNC_BATCH_ACCEPTED'",
            (self.shop_id,),
        )[0][0], 1)
        self.assertEqual(self._admin_query(
            "SELECT count(*) FROM msps.service_jobs WHERE shop_id=%s AND job_type='SYNC_BATCH_POST_PROCESS' AND job_key=%s",
            (self.shop_id, packet["batch_id"]),
        )[0][0], 1)

    def test_same_batch_retry_is_idempotent_and_acknowledged(self):
        packet = _sample_packet(self.shop_id, ["event-001"])
        first = self._post(packet)
        second = self._post(packet)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertFalse(first.json()["duplicate"])
        self.assertTrue(second.json()["duplicate"])
        self.assertEqual(self._admin_query(
            "SELECT count(*) FROM msps.sync_batches WHERE shop_id=%s", (self.shop_id,)
        )[0][0], 1)
        self.assertEqual(self._admin_query(
            "SELECT count(*) FROM msps.service_jobs WHERE shop_id=%s AND job_key=%s",
            (self.shop_id, packet["batch_id"]),
        )[0][0], 1)
        self.assertEqual(self._admin_query(
            "SELECT count(*) FROM msps.sync_events WHERE shop_id=%s", (self.shop_id,)
        )[0][0], 1)

    def test_already_acknowledged_event_key_is_not_inserted_twice(self):
        now = datetime.now(timezone.utc)
        first_packet = _sample_packet(self.shop_id, ["event-001"], now)
        second_packet = _sample_packet(self.shop_id, ["event-001"], now + timedelta(seconds=1))
        first = self._post(first_packet)
        second = self._post(second_packet)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(self._admin_query(
            "SELECT count(*) FROM msps.sync_batches WHERE shop_id=%s", (self.shop_id,)
        )[0][0], 2)
        self.assertEqual(self._admin_query(
            "SELECT count(*) FROM msps.sync_events WHERE shop_id=%s", (self.shop_id,)
        )[0][0], 1)
        self.assertEqual(second.json()["acked_event_keys"], ["event-001"])

    def test_stale_snapshot_does_not_overwrite_newer_snapshot(self):
        now = datetime.now(timezone.utc)
        newer = _sample_packet(self.shop_id, ["event-new"], now + timedelta(seconds=10))
        older = _sample_packet(self.shop_id, ["event-old"], now)
        older["snapshot"]["investors"][0]["investor_name"] = "Stale Investor Name"
        older["snapshot"]["investors"][0]["investor_code"] = "INV-STALE"
        older["snapshot"]["collective_factory"]["gross_purchase_value_paisa"] = 1
        _rehash_packet(older)
        self.assertEqual(self._post(newer).status_code, 200)
        self.assertEqual(self._post(older).status_code, 200)
        stored = self._admin_query(
            "SELECT generated_at FROM msps.investor_snapshots WHERE shop_id=%s AND investor_id='investor-001'",
            (self.shop_id,),
        )[0][0]
        self.assertEqual(stored, datetime.fromisoformat(newer["snapshot"]["generated_at"]))
        identity = self._admin_query(
            "SELECT full_name, investor_code FROM msps.investors WHERE shop_id=%s AND investor_id='investor-001'",
            (self.shop_id,),
        )[0]
        self.assertEqual(identity, ("Integration Test Investor", "INV-001"))
        factory = self._admin_query(
            "SELECT snapshot_json FROM msps.collective_factory_snapshots WHERE shop_id=%s",
            (self.shop_id,),
        )[0][0]
        self.assertEqual(factory["gross_purchase_value_paisa"], 120000)

    def test_wrong_secret_is_rejected(self):
        wrong = "msps_sync_v1." + self.shop_id + "." + secrets.token_urlsafe(48)
        response = self._post(token=wrong)
        self.assertEqual(response.status_code, 401)

    def test_packet_cannot_select_another_shop(self):
        other_shop = hashlib.sha256(b"other-shop").hexdigest()
        packet = _sample_packet(other_shop, [])
        response = self._post(packet)
        self.assertEqual(response.status_code, 403)

    def test_suspended_shop_credential_is_rejected(self):
        with self.psycopg.connect(TEST_DSN) as connection:
            connection.execute(
                "UPDATE msps.shops SET status='SUSPENDED' WHERE shop_id=%s",
                (self.shop_id,),
            )
        response = self._post()
        self.assertEqual(response.status_code, 401)

    def test_revoked_credential_is_rejected(self):
        with self.psycopg.connect(TEST_DSN) as connection:
            connection.execute(
                "UPDATE msps.shop_credentials SET revoked_at=now() WHERE credential_id=%s",
                (self.credential_id,),
            )
        response = self._post()
        self.assertEqual(response.status_code, 401)

    def test_expired_credential_is_rejected(self):
        with self.psycopg.connect(TEST_DSN) as connection:
            connection.execute(
                """
                UPDATE msps.shop_credentials
                SET created_at=now() - interval '2 days',
                    expires_at=now() - interval '1 day'
                WHERE credential_id=%s
                """,
                (self.credential_id,),
            )
        response = self._post()
        self.assertEqual(response.status_code, 401)

    def test_batch_conflict_returns_409_without_writes(self):
        packet = _sample_packet(self.shop_id, ["event-001"])
        with self.psycopg.connect(TEST_DSN) as connection:
            connection.execute(
                """
                INSERT INTO msps.sync_batches
                    (shop_id, batch_id, payload_hash, protocol_version,
                     snapshot_schema_version, snapshot_generated_at, event_count)
                VALUES (%s, %s, %s, 1, 1, %s, 0)
                """,
                (
                    self.shop_id, packet["batch_id"], "0" * 64,
                    datetime.fromisoformat(packet["snapshot"]["generated_at"]),
                ),
            )
        response = self._post(packet)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self._admin_query(
            "SELECT count(*) FROM msps.sync_events WHERE shop_id=%s", (self.shop_id,)
        )[0][0], 0)

    def test_investor_code_conflict_rolls_back_entire_batch(self):
        with self.psycopg.connect(TEST_DSN) as connection:
            connection.execute(
                """
                INSERT INTO msps.investors(shop_id, investor_id, investor_code, full_name)
                VALUES (%s, 'another-investor', 'INV-001', 'Existing Investor')
                """,
                (self.shop_id,),
            )
        response = self._post()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self._admin_query(
            "SELECT count(*) FROM msps.sync_batches WHERE shop_id=%s", (self.shop_id,)
        )[0][0], 0)
        self.assertEqual(self._admin_query(
            "SELECT count(*) FROM msps.sync_events WHERE shop_id=%s", (self.shop_id,)
        )[0][0], 0)

    def test_sync_token_hash_is_stored_not_raw_token(self):
        rows = self._admin_query(
            "SELECT token_hash FROM msps.shop_credentials WHERE credential_id=%s",
            (self.credential_id,),
        )
        self.assertEqual(rows[0][0], hashlib.sha256(self.token.encode()).digest())
        self.assertNotEqual(rows[0][0], self.token.encode())

    def test_readiness_reports_sync_api_enabled_but_service_not_fully_ready(self):
        response = self.client.get("/health/ready")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["checks"]["database"], "connected")
        self.assertEqual(response.json()["checks"]["shop_sync_api"], "enabled")
        self.assertEqual(response.json()["checks"]["investor_portal"], "disabled")
        self.assertEqual(response.json()["checks"]["backup_storage"], "not_integrated")


if __name__ == "__main__":
    unittest.main()
