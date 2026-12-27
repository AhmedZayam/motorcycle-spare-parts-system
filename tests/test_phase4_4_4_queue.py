from __future__ import annotations

import unittest

from cloud_service.app.worker import (
    PermanentJobError,
    QueueWorker,
    WorkerConfigurationError,
    WorkerSettings,
    retry_delay_seconds,
)


class WorkerSettingsTests(unittest.TestCase):
    def test_worker_database_url_is_required(self):
        with self.assertRaises(WorkerConfigurationError):
            WorkerSettings.from_env({"MSPS_ENV": "development"})

    def test_worker_database_must_be_postgresql(self):
        with self.assertRaises(WorkerConfigurationError):
            WorkerSettings.from_env({
                "MSPS_ENV": "development",
                "WORKER_DATABASE_URL": "sqlite:///tmp/test.db",
            })

    def test_worker_database_requires_database_name(self):
        with self.assertRaises(WorkerConfigurationError):
            WorkerSettings.from_env({
                "MSPS_ENV": "development",
                "WORKER_DATABASE_URL": "postgresql://localhost",
            })

    def test_production_worker_requires_tls_and_dedicated_role(self):
        base = {
            "MSPS_ENV": "production",
            "WORKER_DATABASE_URL": "postgresql://other:secret@db.example.com/msps?sslmode=require",
        }
        with self.assertRaises(WorkerConfigurationError):
            WorkerSettings.from_env(base)
        base["WORKER_DATABASE_URL"] = "postgresql://msps_worker:secret@db.example.com/msps"
        with self.assertRaises(WorkerConfigurationError):
            WorkerSettings.from_env(base)

    def test_staging_worker_also_requires_tls_and_dedicated_role(self):
        with self.assertRaises(WorkerConfigurationError):
            WorkerSettings.from_env({
                "MSPS_ENV": "staging",
                "WORKER_DATABASE_URL": "postgresql://admin:secret@db.example.com/msps?sslmode=require",
            })
        with self.assertRaises(WorkerConfigurationError):
            WorkerSettings.from_env({
                "MSPS_ENV": "staging",
                "WORKER_DATABASE_URL": "postgresql://msps_worker:secret@db.example.com/msps",
            })

    def test_production_worker_accepts_tls_and_worker_role(self):
        settings = WorkerSettings.from_env({
            "MSPS_ENV": "production",
            "WORKER_DATABASE_URL": "postgresql://msps_worker:secret@db.example.com/msps?sslmode=verify-full",
            "MSPS_WORKER_POLL_SECONDS": "3.5",
            "MSPS_WORKER_LEASE_SECONDS": "90",
            "MSPS_WORKER_ID": "worker-prod-01",
        })
        self.assertEqual(settings.poll_seconds, 3.5)
        self.assertEqual(settings.lease_seconds, 90)
        self.assertEqual(settings.worker_id, "worker-prod-01")

    def test_poll_interval_and_lease_are_bounded(self):
        valid = {"MSPS_ENV": "test", "WORKER_DATABASE_URL": "postgresql://u:p@localhost/msps_test"}
        for value in ("0.1", "61", "bad"):
            with self.subTest(poll=value), self.assertRaises(WorkerConfigurationError):
                WorkerSettings.from_env({**valid, "MSPS_WORKER_POLL_SECONDS": value})
        for value in ("9", "901", "bad"):
            with self.subTest(lease=value), self.assertRaises(WorkerConfigurationError):
                WorkerSettings.from_env({**valid, "MSPS_WORKER_LEASE_SECONDS": value})

    def test_worker_id_rejects_unsafe_characters(self):
        with self.assertRaises(WorkerConfigurationError):
            WorkerSettings.from_env({
                "MSPS_ENV": "test",
                "WORKER_DATABASE_URL": "postgresql://u:p@localhost/msps_test",
                "MSPS_WORKER_ID": "worker name with spaces",
            })


class RetryPolicyTests(unittest.TestCase):
    def test_exponential_backoff_and_cap(self):
        self.assertEqual([retry_delay_seconds(i) for i in range(1, 5)], [5, 10, 20, 40])
        self.assertEqual(retry_delay_seconds(20), 900)

    def test_retry_attempt_must_be_positive_integer(self):
        for value in (0, -1, 1.5, True, "1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                retry_delay_seconds(value)

    def test_permanent_job_error_code_is_sanitized(self):
        error = PermanentJobError("SYNC Batch Missing!!")
        self.assertEqual(error.code, "sync_batch_missing")


class QueueWorkerBoundaryTests(unittest.TestCase):
    def test_worker_identity_is_required(self):
        with self.assertRaises(WorkerConfigurationError):
            QueueWorker("postgresql://u:p@localhost/msps", worker_id="bad worker")

    def test_worker_requires_open_pool_before_claiming(self):
        worker = QueueWorker(
            "postgresql://u:p@localhost/msps",
            worker_id="worker-test",
        )
        with self.assertRaises(RuntimeError):
            worker.run_once()

    def test_unknown_job_type_is_permanent(self):
        worker = QueueWorker(
            "postgresql://u:p@localhost/msps",
            worker_id="worker-test",
        )
        with self.assertRaises(PermanentJobError) as caught:
            worker._process_job({
                "job_type": "UNKNOWN",
                "shop_id": "a" * 64,
                "job_key": "b" * 64,
            })
        self.assertEqual(caught.exception.code, "unsupported_job_type")


if __name__ == "__main__":
    unittest.main()
