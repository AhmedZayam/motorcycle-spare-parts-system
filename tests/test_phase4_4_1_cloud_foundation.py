from __future__ import annotations

import unittest

from fastapi.testclient import TestClient

from cloud_service.app.config import ConfigurationError, Settings
from cloud_service.app.main import create_app


class CloudSettingsTests(unittest.TestCase):
    def test_development_defaults_are_local_only(self):
        settings = Settings.from_env({"MSPS_ENV": "development"})
        self.assertEqual(settings.allowed_hosts, ("localhost", "127.0.0.1", "testserver"))
        self.assertFalse(settings.docs_enabled)
        self.assertFalse(settings.investor_portal_enabled)
        self.assertEqual(settings.port, 8080)

    def test_production_requires_explicit_host_allowlist(self):
        with self.assertRaises(ConfigurationError):
            Settings.from_env({"MSPS_ENV": "production"})

    def test_wildcard_host_is_rejected(self):
        with self.assertRaises(ConfigurationError):
            Settings.from_env({
                "MSPS_ENV": "production",
                "MSPS_ALLOWED_HOSTS": "*",
            })

    def test_invalid_port_is_rejected(self):
        with self.assertRaises(ConfigurationError):
            Settings.from_env({
                "MSPS_ENV": "test",
                "PORT": "70000",
            })

    def test_invalid_investor_portal_flag_is_rejected(self):
        with self.assertRaises(ConfigurationError):
            Settings.from_env({
                "MSPS_ENV": "test",
                "MSPS_INVESTOR_PORTAL_ENABLED": "yes",
            })

    def test_investor_portal_flag_is_explicit(self):
        disabled = Settings.from_env({"MSPS_ENV": "test"})
        enabled = Settings.from_env({
            "MSPS_ENV": "test",
            "MSPS_INVESTOR_PORTAL_ENABLED": "true",
        })
        self.assertFalse(disabled.investor_portal_enabled)
        self.assertTrue(enabled.investor_portal_enabled)

    def test_api_docs_are_disabled_in_all_environments(self):
        for environment in ("development", "test", "staging", "production"):
            values = {"MSPS_ENV": environment}
            if environment in {"staging", "production"}:
                values["MSPS_ALLOWED_HOSTS"] = "cloud.example.com"
            settings = Settings.from_env(values)
            self.assertFalse(settings.docs_enabled, environment)


class CloudHealthEndpointTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(
            environment="test",
            port=8080,
            allowed_hosts=("localhost", "127.0.0.1", "testserver"),
            docs_enabled=False,
            release="4.4.1-test",
        )
        self.client = TestClient(create_app(self.settings))

    def test_liveness_is_healthy(self):
        response = self.client.get("/health/live")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")
        self.assertEqual(response.json()["release"], "4.4.1-test")

    def test_readiness_fails_closed_until_data_plane_exists(self):
        response = self.client.get("/health/ready")
        self.assertEqual(response.status_code, 503)
        body = response.json()
        self.assertEqual(body["status"], "not_ready")
        self.assertEqual(body["checks"]["database"], "not_integrated")
        self.assertEqual(body["checks"]["shop_sync_api"], "disabled")

    def test_root_explicitly_reports_no_business_data(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["business_data_enabled"])
        self.assertEqual(response.json()["status"], "sync_api_available")
        self.assertTrue(response.json()["shop_sync_api_enabled"])
        self.assertFalse(response.json()["investor_portal_enabled"])
        self.assertEqual(response.json()["investor_portal_api"], "implemented")

    def test_security_headers_are_present(self):
        response = self.client.get("/health/live")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])

    def test_unapproved_host_is_rejected(self):
        response = self.client.get("/health/live", headers={"host": "attacker.invalid"})
        self.assertEqual(response.status_code, 400)

    def test_production_adds_hsts(self):
        settings = Settings(
            environment="production",
            port=8080,
            allowed_hosts=("cloud.example.com",),
            docs_enabled=False,
            release="4.4.1",
        )
        response = TestClient(create_app(settings)).get(
            "/health/live", headers={"host": "cloud.example.com"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Strict-Transport-Security"], "max-age=31536000")

    def test_api_docs_are_not_exposed(self):
        response = self.client.get("/docs")
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
