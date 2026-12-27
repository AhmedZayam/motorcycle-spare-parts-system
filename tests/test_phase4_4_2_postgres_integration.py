"""Optional destructive integration tests for a dedicated disposable *_test database.

Set MSPS_TEST_DATABASE_URL only to the dedicated local test database from
cloud_service/docker-compose.postgres-test.yml. The suite drops/recreates only
the msps schema in that database. Never point it at production or business data.
"""
from __future__ import annotations

import os
import re
import unittest
from urllib.parse import urlsplit

TEST_DSN = os.environ.get("MSPS_TEST_DATABASE_URL", "").strip()
_DB_NAME = urlsplit(TEST_DSN).path.strip("/") if TEST_DSN else ""
_SAFE_TEST_DB = bool(TEST_DSN and re.search(r"(^|[_-])test($|[_-])", _DB_NAME, re.I))


@unittest.skipUnless(_SAFE_TEST_DB, "Set MSPS_TEST_DATABASE_URL to the dedicated msps_cloud_test database.")
class PostgreSQLTenantIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from cloud_service.db.migrate import apply_migrations

        cls.psycopg = psycopg
        with psycopg.connect(TEST_DSN, autocommit=True) as conn:
            conn.execute("DROP SCHEMA IF EXISTS msps CASCADE")
            conn.execute("DROP ROLE IF EXISTS msps_test_runtime")
        apply_migrations(TEST_DSN)
        with psycopg.connect(TEST_DSN, autocommit=True) as conn:
            conn.execute("CREATE ROLE msps_test_runtime NOLOGIN NOSUPERUSER NOBYPASSRLS")
            conn.execute("GRANT USAGE ON SCHEMA msps TO msps_test_runtime")
            conn.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA msps TO msps_test_runtime")

    @classmethod
    def tearDownClass(cls):
        with cls.psycopg.connect(TEST_DSN, autocommit=True) as conn:
            conn.execute("DROP SCHEMA IF EXISTS msps CASCADE")
            conn.execute("DROP ROLE IF EXISTS msps_test_runtime")

    def _runtime_tx(self, shop_id):
        conn = self.psycopg.connect(TEST_DSN)
        tx = conn.transaction()
        tx.__enter__()
        conn.execute("SET LOCAL ROLE msps_test_runtime")
        conn.execute("SELECT set_config('msps.current_shop_id', %s, true)", (shop_id,))
        return conn, tx

    def test_rls_isolates_two_shops_and_fails_closed_without_context(self):
        shop_a = "a" * 64
        shop_b = "b" * 64

        conn, tx = self._runtime_tx(shop_a)
        try:
            conn.execute("INSERT INTO msps.shops(shop_id, status) VALUES (%s, 'ACTIVE')", (shop_a,))
            conn.execute(
                "INSERT INTO msps.investors(shop_id, investor_id, investor_code, full_name) VALUES (%s, %s, %s, %s)",
                (shop_a, "inv-a", "A-001", "Investor A"),
            )
            conn.execute(
                "INSERT INTO msps.investor_snapshots(shop_id, investor_id, schema_version, snapshot_json, generated_at) "
                "VALUES (%s, %s, 1, %s::jsonb, now())",
                (shop_a, "inv-a", '{"investor_id":"inv-a","is_active":true}'),
            )
            visible = conn.execute("SELECT count(*) FROM msps.investor_snapshots").fetchone()[0]
            self.assertEqual(visible, 1)
        finally:
            tx.__exit__(None, None, None)
            conn.close()

        conn, tx = self._runtime_tx(shop_b)
        try:
            conn.execute("INSERT INTO msps.shops(shop_id, status) VALUES (%s, 'ACTIVE')", (shop_b,))
            hidden = conn.execute("SELECT count(*) FROM msps.investor_snapshots").fetchone()[0]
            self.assertEqual(hidden, 0)
        finally:
            tx.__exit__(None, None, None)
            conn.close()

        with self.psycopg.connect(TEST_DSN) as conn:
            with conn.transaction():
                conn.execute("SET LOCAL ROLE msps_test_runtime")
                no_context = conn.execute("SELECT count(*) FROM msps.shops").fetchone()[0]
                self.assertEqual(no_context, 0)

    def test_audit_records_cannot_be_updated_or_deleted(self):
        shop = "c" * 64
        conn, tx = self._runtime_tx(shop)
        try:
            conn.execute("INSERT INTO msps.shops(shop_id, status) VALUES (%s, 'ACTIVE')", (shop,))
            conn.execute(
                "INSERT INTO msps.tenant_audit_log(event_id, shop_id, actor_type, action) "
                "VALUES (gen_random_uuid(), %s, 'SYSTEM', 'test.created')",
                (shop,),
            )
            with self.assertRaises(self.psycopg.errors.RaiseException):
                with conn.transaction():
                    conn.execute("UPDATE msps.tenant_audit_log SET action='changed' WHERE shop_id=%s", (shop,))
            with self.assertRaises(self.psycopg.errors.RaiseException):
                with conn.transaction():
                    conn.execute("DELETE FROM msps.tenant_audit_log WHERE shop_id=%s", (shop,))
        finally:
            tx.__exit__(None, None, None)
            conn.close()

    def test_event_key_is_unique_per_shop(self):
        shop = "d" * 64
        conn, tx = self._runtime_tx(shop)
        try:
            conn.execute("INSERT INTO msps.shops(shop_id, status) VALUES (%s, 'ACTIVE')", (shop,))
            batch = "e" * 64
            conn.execute(
                "INSERT INTO msps.sync_batches(shop_id, batch_id, payload_hash, protocol_version, "
                "snapshot_schema_version, snapshot_generated_at, event_count) "
                "VALUES (%s, %s, %s, 1, 1, now(), 1)",
                (shop, batch, "f" * 64),
            )
            conn.execute(
                "INSERT INTO msps.sync_events(shop_id, event_key, batch_id) VALUES (%s, %s, %s)",
                (shop, "event-001", batch),
            )
            with self.assertRaises(self.psycopg.errors.UniqueViolation):
                with conn.transaction():
                    conn.execute(
                        "INSERT INTO msps.sync_events(shop_id, event_key, batch_id) VALUES (%s, %s, %s)",
                        (shop, "event-001", batch),
                    )
        finally:
            tx.__exit__(None, None, None)
            conn.close()


if __name__ == "__main__":
    unittest.main()
