from __future__ import annotations

import unittest
from pathlib import Path

from cloud_service.app.config import ConfigurationError, Settings
from fastapi.testclient import TestClient

from cloud_service.app.database import DatabaseRuntime
from cloud_service.app.main import create_app
from cloud_service.db import CURRENT_SCHEMA_VERSION
from cloud_service.db.migrate import MIGRATIONS_DIR, migration_files, _checksum
from cloud_service.db.tenant import TenantContextError, set_tenant_context, validate_shop_id


class SettingsPostgresTests(unittest.TestCase):
    def test_postgres_url_is_optional_in_local_foundation(self):
        settings = Settings.from_env({"MSPS_ENV": "development"})
        self.assertIsNone(settings.database_url)

    def test_non_postgres_database_url_is_rejected(self):
        with self.assertRaises(ConfigurationError):
            Settings.from_env({"MSPS_ENV": "development", "DATABASE_URL": "sqlite:///tmp/db.sqlite"})

    def test_postgres_url_requires_database_name(self):
        with self.assertRaises(ConfigurationError):
            Settings.from_env({"MSPS_ENV": "development", "DATABASE_URL": "postgresql://localhost"})

    def test_production_database_url_requires_tls(self):
        with self.assertRaises(ConfigurationError):
            Settings.from_env({
                "MSPS_ENV": "production",
                "MSPS_ALLOWED_HOSTS": "cloud.example.com",
                "DATABASE_URL": "postgresql://user:secret@db.example.com/msps",
            })

    def test_production_database_url_accepts_explicit_tls(self):
        settings = Settings.from_env({
            "MSPS_ENV": "production",
            "MSPS_ALLOWED_HOSTS": "cloud.example.com",
            "DATABASE_URL": "postgresql://user:secret@db.example.com/msps?sslmode=verify-full",
        })
        self.assertTrue(settings.database_url.startswith("postgresql://"))

    def test_pool_limits_are_validated(self):
        with self.assertRaises(ConfigurationError):
            Settings.from_env({
                "MSPS_ENV": "test",
                "MSPS_DB_POOL_MIN_SIZE": "5",
                "MSPS_DB_POOL_MAX_SIZE": "2",
            })


class TenantContextTests(unittest.TestCase):
    def test_shop_id_must_be_lowercase_sha256_hex(self):
        valid = "a" * 64
        self.assertEqual(validate_shop_id(valid), valid)
        for invalid in ("a" * 63, "A" * 64, "g" * 64, "x" * 64, None):
            with self.subTest(invalid=invalid):
                with self.assertRaises(TenantContextError):
                    validate_shop_id(invalid)

    def test_tenant_context_is_transaction_local(self):
        class FakeConnection:
            def __init__(self):
                self.calls = []

            def execute(self, sql, params):
                self.calls.append((sql, params))

        conn = FakeConnection()
        set_tenant_context(conn, "b" * 64)
        self.assertEqual(conn.calls, [
            ("SELECT set_config('msps.current_shop_id', %s, true)", ("b" * 64,))
        ])


class DatabaseRuntimeTests(unittest.TestCase):
    def test_no_database_url_fails_closed_without_breaking_liveness(self):
        runtime = DatabaseRuntime(None)
        runtime.open()
        self.assertEqual(runtime.health(), {
            "database": "not_integrated",
            "schema": "not_integrated",
            "version": None,
        })
        runtime.close()

    def test_schema_version_is_explicit(self):
        self.assertEqual(CURRENT_SCHEMA_VERSION, 2)

    def test_database_connected_does_not_mark_incomplete_service_ready(self):
        class FakeDatabase:
            def open(self):
                pass

            def close(self):
                pass

            def health(self):
                return {"database": "connected", "schema": "current", "version": 2}

        settings = Settings(
            environment="test",
            port=8080,
            allowed_hosts=("localhost", "127.0.0.1", "testserver"),
            docs_enabled=False,
            release="4.4.2-test",
        )
        with TestClient(create_app(settings, database_runtime=FakeDatabase())) as client:
            response = client.get("/health/ready")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["checks"]["database"], "connected")
        self.assertEqual(response.json()["checks"]["database_schema"], "current")
        self.assertEqual(response.json()["checks"]["shop_sync_api"], "enabled")


class MigrationArtifactTests(unittest.TestCase):
    def test_two_versioned_migrations_exist(self):
        paths = migration_files()
        self.assertEqual([path.name for path in paths], [
            "0001_initial_cloud_schema.sql",
            "0002_background_job_queue.sql",
        ])

    def test_schema_contains_all_tenant_tables(self):
        sql = migration_files()[0].read_text(encoding="utf-8")
        for table in (
            "shops", "shop_credentials", "investors", "investor_accounts",
            "investor_sessions", "sync_batches", "sync_events",
            "investor_snapshots", "collective_factory_snapshots", "tenant_audit_log",
        ):
            with self.subTest(table=table):
                self.assertIn(f"CREATE TABLE msps.{table}", sql)

    def test_every_tenant_table_is_force_rls_protected(self):
        sql = migration_files()[0].read_text(encoding="utf-8")
        self.assertIn("ENABLE ROW LEVEL SECURITY", sql)
        self.assertIn("FORCE ROW LEVEL SECURITY", sql)
        self.assertIn("msps.current_shop_id()", sql)

    def test_audit_log_is_append_only(self):
        sql = migration_files()[0].read_text(encoding="utf-8")
        self.assertIn("BEFORE UPDATE OR DELETE ON msps.tenant_audit_log", sql)
        self.assertIn("Tenant audit records are append-only", sql)

    def test_migrations_have_no_drop_or_truncate_statements(self):
        for path in migration_files():
            sql = path.read_text(encoding="utf-8").lower()
            with self.subTest(migration=path.name):
                self.assertNotIn("drop table", sql)
                self.assertNotIn("drop schema", sql)
                self.assertNotIn("truncate ", sql)


    def test_background_queue_is_control_plane_metadata_only(self):
        sql = (MIGRATIONS_DIR / "0002_background_job_queue.sql").read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE msps.service_jobs", sql)
        self.assertIn("job_type IN ('SYNC_BATCH_POST_PROCESS')", sql)
        self.assertIn("CREATE TRIGGER service_job_tenant_guard", sql)
        self.assertIn("GRANT INSERT (job_id, shop_id, job_type, job_key) ON msps.service_jobs TO msps_runtime", sql)
        self.assertNotIn("snapshot_json", sql)
        self.assertNotIn("password_hash", sql)

    def test_migration_directory_is_inside_cloud_service(self):
        for name in ("0001_initial_cloud_schema.sql", "0002_background_job_queue.sql"):
            self.assertTrue((MIGRATIONS_DIR / name).is_file())

    def test_migration_checksums_are_sha256(self):
        for path in migration_files():
            checksum = _checksum(path)
            with self.subTest(migration=path.name):
                self.assertEqual(len(checksum), 64)
                self.assertRegex(checksum, r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
