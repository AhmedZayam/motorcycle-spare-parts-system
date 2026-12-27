from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import os
import secrets
import unittest
import uuid
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from tests.test_phase4_4_3_postgres_integration import _sample_packet

TEST_DSN = os.environ.get("MSPS_TEST_DATABASE_URL", "").strip()
_DB_NAME = urlsplit(TEST_DSN).path.strip("/") if TEST_DSN else ""
import re
_SAFE_TEST_DB = bool(TEST_DSN and re.search(r"(^|[_-])test($|[_-])", _DB_NAME, re.I))


@unittest.skipUnless(_SAFE_TEST_DB, "Set MSPS_TEST_DATABASE_URL to the dedicated msps_cloud_test database.")
class PostgreSQLBackgroundQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from cloud_service.db.migrate import apply_migrations

        cls.psycopg = psycopg
        cls.api_role = "msps_test_api_runtime"
        cls.worker_role = "msps_test_worker"
        cls.api_password = secrets.token_urlsafe(32)
        cls.worker_password = secrets.token_urlsafe(32)

        with psycopg.connect(TEST_DSN, autocommit=True) as connection:
            connection.execute("DROP SCHEMA IF EXISTS msps CASCADE")
            connection.execute("DROP ROLE IF EXISTS msps_test_api_runtime")
            connection.execute("DROP ROLE IF EXISTS msps_test_worker")

        apply_migrations(TEST_DSN)

        with psycopg.connect(TEST_DSN, autocommit=True) as connection:
            for role, password in (
                (cls.api_role, cls.api_password),
                (cls.worker_role, cls.worker_password),
            ):
                connection.execute(
                    sql.SQL(
                        "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD {}"
                    ).format(sql.Identifier(role), sql.Literal(password))
                )

            api_grants = [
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
            worker_grants = [
                "GRANT USAGE ON SCHEMA msps TO msps_test_worker",
                "GRANT SELECT ON msps.service_jobs TO msps_test_worker",
                "GRANT UPDATE (status, attempts, available_at, lease_expires_at, locked_by, last_error_code, updated_at, completed_at) ON msps.service_jobs TO msps_test_worker",
                "GRANT SELECT ON msps.sync_batches TO msps_test_worker",
                "GRANT UPDATE (processed_at) ON msps.sync_batches TO msps_test_worker",
                "GRANT INSERT ON msps.tenant_audit_log TO msps_test_worker",
            ]
            for statement in api_grants + worker_grants:
                connection.execute(statement)

        api_params = conninfo_to_dict(TEST_DSN)
        api_params.update(user=cls.api_role, password=cls.api_password)
        cls.api_dsn = make_conninfo(**api_params)
        worker_params = conninfo_to_dict(TEST_DSN)
        worker_params.update(user=cls.worker_role, password=cls.worker_password)
        cls.worker_dsn = make_conninfo(**worker_params)

    @classmethod
    def tearDownClass(cls):
        if not hasattr(cls, "psycopg"):
            return
        with cls.psycopg.connect(TEST_DSN, autocommit=True) as connection:
            connection.execute("DROP SCHEMA IF EXISTS msps CASCADE")
            connection.execute("DROP ROLE IF EXISTS msps_test_api_runtime")
            connection.execute("DROP ROLE IF EXISTS msps_test_worker")

    def setUp(self):
        from cloud_service.app.config import Settings
        from cloud_service.app.main import create_app
        from cloud_service.provisioning import make_sync_token
        from cloud_service.app.worker import QueueWorker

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
            environment="test", port=8080,
            allowed_hosts=("localhost", "127.0.0.1", "testserver"),
            docs_enabled=False, release="4.4.4-test",
            database_url=self.api_dsn, db_pool_min_size=1,
            db_pool_max_size=3, db_connect_timeout=5,
        )
        from cloud_service.app.main import create_app
        self.client_context = TestClient(create_app(settings))
        self.client = self.client_context.__enter__()
        self.worker = QueueWorker(
            self.worker_dsn, worker_id="worker-test-" + uuid.uuid4().hex[:12],
            poll_seconds=0.25, lease_seconds=30,
        )
        self.worker.open()

    def tearDown(self):
        self.worker.close()
        self.client_context.__exit__(None, None, None)
        # Keep jobs from one test from being claimed by a later test. The test
        # schema is disposable and is dropped when this class finishes.
        with self.psycopg.connect(TEST_DSN) as connection:
            connection.execute(
                """
                UPDATE msps.service_jobs
                SET status='DEAD', locked_by=NULL, lease_expires_at=NULL,
                    last_error_code=COALESCE(last_error_code, 'test_cleanup'),
                    updated_at=now()
                WHERE shop_id=%s AND status IN ('PENDING', 'RETRY', 'PROCESSING')
                """,
                (self.shop_id,),
            )

    def _post(self, packet=None):
        import json
        payload = packet if packet is not None else _sample_packet(self.shop_id, ["event-001"])
        return self.client.post(
            "/api/v1/sync",
            headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
            },
            content=json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False),
        )

    def _admin(self, query, params=()):
        with self.psycopg.connect(TEST_DSN) as connection:
            return connection.execute(query, params).fetchall()

    def _create_second_shop(self):
        other = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
        with self.psycopg.connect(TEST_DSN) as connection:
            with connection.transaction():
                connection.execute(
                    "SELECT set_config('msps.current_shop_id', %s, true)", (other,)
                )
                connection.execute("INSERT INTO msps.shops(shop_id, status) VALUES (%s, 'ACTIVE')", (other,))
        return other

    def test_api_sync_enqueues_one_job_with_committed_batch(self):
        packet = _sample_packet(self.shop_id, ["queue-event-1"])
        response = self._post(packet)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self._admin(
            "SELECT status FROM msps.service_jobs WHERE shop_id=%s AND job_key=%s",
            (self.shop_id, packet["batch_id"]),
        )[0][0], "PENDING")
        self.assertIsNone(self._admin(
            "SELECT processed_at FROM msps.sync_batches WHERE shop_id=%s AND batch_id=%s",
            (self.shop_id, packet["batch_id"]),
        )[0][0])

    def test_same_batch_retry_does_not_enqueue_duplicate_job(self):
        packet = _sample_packet(self.shop_id, ["queue-event-2"])
        self.assertEqual(self._post(packet).status_code, 200)
        duplicate = self._post(packet)
        self.assertEqual(duplicate.status_code, 200)
        self.assertTrue(duplicate.json()["duplicate"])
        self.assertEqual(self._admin(
            "SELECT count(*) FROM msps.service_jobs WHERE shop_id=%s AND job_key=%s",
            (self.shop_id, packet["batch_id"]),
        )[0][0], 1)

    def test_worker_completes_post_commit_job_and_appends_audit(self):
        packet = _sample_packet(self.shop_id, ["queue-event-3"])
        self.assertEqual(self._post(packet).status_code, 200)
        self.assertEqual(self.worker.run_once(), "completed")
        job = self._admin(
            "SELECT status, attempts, completed_at FROM msps.service_jobs WHERE shop_id=%s AND job_key=%s",
            (self.shop_id, packet["batch_id"]),
        )[0]
        self.assertEqual(job[0], "COMPLETED")
        self.assertEqual(job[1], 1)
        self.assertIsNotNone(job[2])
        processed = self._admin(
            "SELECT processed_at FROM msps.sync_batches WHERE shop_id=%s AND batch_id=%s",
            (self.shop_id, packet["batch_id"]),
        )[0][0]
        self.assertIsNotNone(processed)
        self.assertEqual(self._admin(
            "SELECT count(*) FROM msps.tenant_audit_log WHERE shop_id=%s AND action='SYNC_BATCH_POST_PROCESSED'",
            (self.shop_id,),
        )[0][0], 1)

    def test_worker_replay_is_idempotent_for_processed_batch_and_audit(self):
        packet = _sample_packet(self.shop_id, ["queue-event-4"])
        self.assertEqual(self._post(packet).status_code, 200)
        self.assertEqual(self.worker.run_once(), "completed")
        row = self._admin(
            "SELECT job_id, shop_id, job_type, job_key, attempts, max_attempts FROM msps.service_jobs WHERE shop_id=%s AND job_key=%s",
            (self.shop_id, packet["batch_id"]),
        )[0]
        self.worker._process_job({
            "job_id": row[0], "shop_id": row[1], "job_type": row[2],
            "job_key": row[3], "attempts": row[4], "max_attempts": row[5],
        })
        self.assertEqual(self._admin(
            "SELECT count(*) FROM msps.tenant_audit_log WHERE event_id=%s", (row[0],)
        )[0][0], 1)

    def test_transient_failure_retries_with_backoff_then_completes(self):
        from cloud_service.app.worker import QueueWorker
        packet = _sample_packet(self.shop_id, ["queue-event-5"])
        self.assertEqual(self._post(packet).status_code, 200)

        class FailOnceWorker(QueueWorker):
            failed_once = False
            def _process_job(self, job):
                if not self.failed_once:
                    self.failed_once = True
                    raise RuntimeError("sensitive driver details must not be stored")
                return super()._process_job(job)

        flaky = FailOnceWorker(self.worker_dsn, worker_id="worker-flaky", lease_seconds=30)
        flaky.open()
        try:
            self.assertEqual(flaky.run_once(), "retry")
            row = self._admin(
                "SELECT status, attempts, last_error_code, available_at FROM msps.service_jobs WHERE shop_id=%s AND job_key=%s",
                (self.shop_id, packet["batch_id"]),
            )[0]
            self.assertEqual(row[0], "RETRY")
            self.assertEqual(row[1], 1)
            self.assertEqual(row[2], "runtimeerror")
            with self.psycopg.connect(TEST_DSN) as connection:
                connection.execute(
                    "UPDATE msps.service_jobs SET available_at=now() - interval '1 second' WHERE shop_id=%s AND job_key=%s",
                    (self.shop_id, packet["batch_id"]),
                )
            self.assertEqual(flaky.run_once(), "completed")
        finally:
            flaky.close()
        self.assertEqual(self._admin(
            "SELECT status, attempts FROM msps.service_jobs WHERE shop_id=%s AND job_key=%s",
            (self.shop_id, packet["batch_id"]),
        )[0], ("COMPLETED", 2))

    def test_permanent_job_error_moves_job_to_dead_letter(self):
        from cloud_service.app.worker import PermanentJobError, QueueWorker
        packet = _sample_packet(self.shop_id, ["queue-event-6"])
        self.assertEqual(self._post(packet).status_code, 200)

        class PermanentFailureWorker(QueueWorker):
            def _process_job(self, job):
                raise PermanentJobError("invalid_job_shape")

        broken = PermanentFailureWorker(self.worker_dsn, worker_id="worker-broken", lease_seconds=30)
        broken.open()
        try:
            self.assertEqual(broken.run_once(), "dead")
        finally:
            broken.close()
        self.assertEqual(self._admin(
            "SELECT status, last_error_code FROM msps.service_jobs WHERE shop_id=%s AND job_key=%s",
            (self.shop_id, packet["batch_id"]),
        )[0], ("DEAD", "invalid_job_shape"))

    def test_expired_worker_lease_is_reclaimed(self):
        packet = _sample_packet(self.shop_id, ["queue-event-7"])
        self.assertEqual(self._post(packet).status_code, 200)
        with self.psycopg.connect(TEST_DSN) as connection:
            connection.execute(
                """
                UPDATE msps.service_jobs
                SET status='PROCESSING', attempts=1, locked_by='crashed-worker',
                    lease_expires_at=now() - interval '1 second'
                WHERE shop_id=%s AND job_key=%s
                """,
                (self.shop_id, packet["batch_id"]),
            )
        self.assertEqual(self.worker.run_once(), "completed")
        self.assertEqual(self._admin(
            "SELECT status, attempts FROM msps.service_jobs WHERE shop_id=%s AND job_key=%s",
            (self.shop_id, packet["batch_id"]),
        )[0], ("COMPLETED", 2))

    def test_two_workers_claim_different_jobs(self):
        first = _sample_packet(self.shop_id, ["queue-event-8"])
        second = _sample_packet(self.shop_id, ["queue-event-9"])
        self.assertEqual(self._post(first).status_code, 200)
        self.assertEqual(self._post(second).status_code, 200)
        from cloud_service.app.worker import QueueWorker
        other = QueueWorker(self.worker_dsn, worker_id="worker-second", lease_seconds=30)
        other.open()
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                future_a = executor.submit(self.worker._claim_job)
                future_b = executor.submit(other._claim_job)
                claimed_a = future_a.result()
                claimed_b = future_b.result()
            self.assertIsNotNone(claimed_a)
            self.assertIsNotNone(claimed_b)
            self.assertNotEqual(claimed_a["job_id"], claimed_b["job_id"])
        finally:
            other.close()

    def test_worker_role_cannot_read_investor_snapshot_payloads(self):
        packet = _sample_packet(self.shop_id, ["queue-event-10"])
        self.assertEqual(self._post(packet).status_code, 200)
        from psycopg.errors import InsufficientPrivilege
        with self.assertRaises(InsufficientPrivilege):
            with self.psycopg.connect(self.worker_dsn) as connection:
                connection.execute(
                    "SELECT snapshot_json FROM msps.investor_snapshots WHERE shop_id=%s",
                    (self.shop_id,),
                ).fetchall()

    def test_api_runtime_cannot_read_global_queue(self):
        packet = _sample_packet(self.shop_id, ["queue-event-11"])
        self.assertEqual(self._post(packet).status_code, 200)
        from psycopg.errors import InsufficientPrivilege
        with self.assertRaises(InsufficientPrivilege):
            with self.psycopg.connect(self.api_dsn) as connection:
                connection.execute("SELECT count(*) FROM msps.service_jobs").fetchone()

    def test_queue_insert_trigger_rejects_cross_tenant_job(self):
        other_shop = self._create_second_shop()
        from psycopg.errors import RaiseException
        with self.assertRaises(RaiseException):
            with self.psycopg.connect(self.api_dsn) as connection:
                with connection.transaction():
                    connection.execute(
                        "SELECT set_config('msps.current_shop_id', %s, true)", (self.shop_id,)
                    )
                    connection.execute(
                        """
                        INSERT INTO msps.service_jobs(job_id, shop_id, job_type, job_key)
                        VALUES (%s, %s, 'SYNC_BATCH_POST_PROCESS', %s)
                        """,
                        (str(uuid.uuid4()), other_shop, "a" * 64),
                    )

    def test_queue_insert_failure_rolls_back_snapshot_and_prevents_ack(self):
        packet = _sample_packet(self.shop_id, ["queue-event-12"])
        with self.psycopg.connect(TEST_DSN, autocommit=True) as connection:
            connection.execute("REVOKE INSERT (job_id, shop_id, job_type, job_key) ON msps.service_jobs FROM msps_test_api_runtime")
        try:
            response = self._post(packet)
            self.assertEqual(response.status_code, 503, response.text)
            self.assertEqual(self._admin(
                "SELECT count(*) FROM msps.sync_batches WHERE shop_id=%s AND batch_id=%s",
                (self.shop_id, packet["batch_id"]),
            )[0][0], 0)
            self.assertEqual(self._admin(
                "SELECT count(*) FROM msps.investor_snapshots WHERE shop_id=%s",
                (self.shop_id,),
            )[0][0], 0)
        finally:
            with self.psycopg.connect(TEST_DSN, autocommit=True) as connection:
                connection.execute("GRANT INSERT (job_id, shop_id, job_type, job_key) ON msps.service_jobs TO msps_test_api_runtime")

    def test_worker_tenant_context_is_transaction_local(self):
        packet = _sample_packet(self.shop_id, ["queue-event-13"])
        self.assertEqual(self._post(packet).status_code, 200)
        with self.psycopg.connect(self.worker_dsn) as connection:
            with connection.transaction():
                self.assertEqual(connection.execute(
                    "SELECT count(*) FROM msps.sync_batches WHERE shop_id=%s", (self.shop_id,)
                ).fetchone()[0], 0)
                connection.execute(
                    "SELECT set_config('msps.current_shop_id', %s, true)", (self.shop_id,)
                )
                self.assertEqual(connection.execute(
                    "SELECT count(*) FROM msps.sync_batches WHERE shop_id=%s", (self.shop_id,)
                ).fetchone()[0], 1)
            with connection.transaction():
                self.assertEqual(connection.execute(
                    "SELECT count(*) FROM msps.sync_batches WHERE shop_id=%s", (self.shop_id,)
                ).fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
