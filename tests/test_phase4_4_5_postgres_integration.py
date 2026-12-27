from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
import hashlib
import json
import os
import re
import secrets
import unittest
import uuid
from unittest.mock import patch
from urllib.parse import quote, urlsplit, urlunsplit
from zipfile import ZipFile

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from cloud_service.provisioning import make_sync_token, issue_admin_token, revoke_admin_token


TEST_DSN = os.environ.get("MSPS_TEST_DATABASE_URL", "").strip()
_DB_NAME = urlsplit(TEST_DSN).path.strip("/") if TEST_DSN else ""
_SAFE_TEST_DB = bool(TEST_DSN and re.search(r"(^|[_-])test($|[_-])", _DB_NAME, re.I))


def _snapshot(investor_id: str, code: str, name: str, private_product: str) -> dict:
    return {
        "investor_id": investor_id,
        "investor_code": code,
        "investor_name": name,
        "is_active": True,
        "metrics": {
            "stock_value_paisa": 125000,
            "available_qty": "20",
            "defective_qty": "1",
            "purchase_value_paisa": 150000,
            "purchase_returns_paisa": 0,
            "net_purchase_value_paisa": 150000,
            "sales_revenue_after_credits_paisa": 75000,
            "fifo_cogs_paisa": 50000,
            "gross_profit_paisa": 25000,
            "customer_outstanding_paisa": 15000,
            "customer_collected_paisa": 60000,
            "quantity_sold": "8",
        },
        "inventory": [{
            "sku": "SKU-" + investor_id,
            "product_name": private_product,
            "unit": "piece",
            "available_qty": "20",
            "defective_qty": "1",
            "stock_value_paisa": 125000,
        }],
        "recent_invoice_receivables": [{
            "invoice_number": "INV-" + investor_id,
            "actual_sale_date": "2026-11-28",
            "customer": "Private customer " + investor_id,
            "net_receivable_paisa": 25000,
            "amount_paid_paisa": 10000,
            "outstanding_amount_paisa": 15000,
        }],
        "monthly_sales_before_credits": [{
            "month": "2026-11",
            "invoice_count": 1,
            "allocated_sales_before_credits_paisa": 25000,
        }],
        "recent_sales": [{
            "invoice_number": "INV-" + investor_id,
            "actual_sale_date": "2026-11-28",
            "customer": "Private customer " + investor_id,
            "sku": "SKU-" + investor_id,
            "product": private_product,
            "quantity": "2",
            "net_sales_revenue_paisa": 25000,
        }],
    }


@unittest.skipUnless(
    _SAFE_TEST_DB,
    "Set MSPS_TEST_DATABASE_URL to the disposable msps_cloud_test database.",
)
class PostgreSQLInvestorPortalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from cloud_service.db.migrate import apply_migrations

        cls.psycopg = psycopg
        cls.runtime_role = "msps_test_portal_runtime"
        cls.runtime_password = secrets.token_urlsafe(32)
        cls.provisioner_role = "msps_provisioner"
        cls.provisioner_password = secrets.token_urlsafe(32)

        with psycopg.connect(TEST_DSN, autocommit=True) as connection:
            connection.execute("DROP SCHEMA IF EXISTS msps CASCADE")
            connection.execute(f"DROP ROLE IF EXISTS {cls.runtime_role}")
            connection.execute(f"DROP ROLE IF EXISTS {cls.provisioner_role}")

        apply_migrations(TEST_DSN)

        with psycopg.connect(TEST_DSN, autocommit=True) as connection:
            connection.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOINHERIT NOBYPASSRLS PASSWORD {}"
                ).format(sql.Identifier(cls.runtime_role), sql.Literal(cls.runtime_password))
            )
            grants = [
                f"GRANT USAGE ON SCHEMA msps TO {cls.runtime_role}",
                f"GRANT SELECT ON msps.schema_migrations TO {cls.runtime_role}",
                f"GRANT SELECT, INSERT, UPDATE ON msps.shops TO {cls.runtime_role}",
                f"GRANT SELECT, INSERT, UPDATE ON msps.shop_credentials TO {cls.runtime_role}",
                f"GRANT SELECT, INSERT, UPDATE ON msps.investors TO {cls.runtime_role}",
                f"GRANT SELECT, INSERT, UPDATE ON msps.investor_accounts TO {cls.runtime_role}",
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON msps.investor_sessions TO {cls.runtime_role}",
                f"GRANT SELECT, INSERT ON msps.sync_batches TO {cls.runtime_role}",
                f"GRANT SELECT, INSERT ON msps.sync_events TO {cls.runtime_role}",
                f"GRANT SELECT, INSERT, UPDATE ON msps.investor_snapshots TO {cls.runtime_role}",
                f"GRANT SELECT, INSERT, UPDATE ON msps.collective_factory_snapshots TO {cls.runtime_role}",
                f"GRANT INSERT ON msps.tenant_audit_log TO {cls.runtime_role}",
                f"GRANT INSERT (job_id, shop_id, job_type, job_key) ON msps.service_jobs TO {cls.runtime_role}",
            ]
            for statement in grants:
                connection.execute(statement)

            connection.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOINHERIT NOBYPASSRLS PASSWORD {}"
                ).format(sql.Identifier(cls.provisioner_role), sql.Literal(cls.provisioner_password))
            )
            provisioner_grants = [
                "GRANT USAGE ON SCHEMA msps TO msps_provisioner",
                "GRANT SELECT, INSERT, UPDATE ON msps.shops TO msps_provisioner",
                "GRANT SELECT, INSERT, UPDATE ON msps.shop_credentials TO msps_provisioner",
                "GRANT INSERT ON msps.tenant_audit_log TO msps_provisioner",
            ]
            for statement in provisioner_grants:
                connection.execute(statement)

        params = conninfo_to_dict(TEST_DSN)
        params.update(user=cls.runtime_role, password=cls.runtime_password)
        cls.runtime_dsn = make_conninfo(**params)

        provisioner_params = conninfo_to_dict(TEST_DSN)
        provisioner_params.update(user=cls.provisioner_role, password=cls.provisioner_password)

        # _connect_provisioner() deliberately accepts a PostgreSQL URL, while
        # psycopg.make_conninfo() returns libpq key=value syntax. Build a URL
        # for the provisioning test credential and preserve the base URL's
        # host, port, database path, and query options.
        base_url = urlsplit(TEST_DSN)
        provisioner_host = base_url.hostname or ""
        if not provisioner_host:
            raise RuntimeError("MSPS_TEST_DATABASE_URL must contain a hostname.")
        if ":" in provisioner_host and not provisioner_host.startswith("["):
            provisioner_host = f"[{provisioner_host}]"

        provisioner_user = quote(str(provisioner_params["user"]), safe="")
        provisioner_password = quote(str(provisioner_params["password"]), safe="")
        provisioner_netloc = f"{provisioner_user}:{provisioner_password}@{provisioner_host}"
        if base_url.port is not None:
            provisioner_netloc += f":{base_url.port}"

        cls.provisioner_dsn = urlunsplit((
            base_url.scheme,
            provisioner_netloc,
            base_url.path,
            base_url.query,
            "",
        ))

    @classmethod
    def tearDownClass(cls):
        if not hasattr(cls, "psycopg"):
            return
        with cls.psycopg.connect(TEST_DSN, autocommit=True) as connection:
            connection.execute("DROP SCHEMA IF EXISTS msps CASCADE")
            connection.execute(f"DROP ROLE IF EXISTS {cls.runtime_role}")
            connection.execute(f"DROP ROLE IF EXISTS {cls.provisioner_role}")

    def setUp(self):
        from cloud_service.app.config import Settings
        from cloud_service.app.main import create_app

        self.shop_id = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
        self.sync_token = make_sync_token(self.shop_id)
        self.admin_token = None
        self.admin_credential_id = None
        self.client_context = None

        now = datetime.now(timezone.utc)
        investors = [
            _snapshot("investor-a", "OWN-001", "Investor Alpha", "PRIVATE_ALPHA_PART"),
            _snapshot("investor-b", "OWN-002", "Investor Beta", "PRIVATE_BETA_PART"),
        ]
        with self.psycopg.connect(TEST_DSN) as connection:
            with connection.transaction():
                connection.execute(
                    "SELECT set_config('msps.current_shop_id', %s, true)",
                    (self.shop_id,),
                )
                connection.execute(
                    """
                    INSERT INTO msps.shops(shop_id, status, last_sync_at, latest_snapshot_schema_version)
                    VALUES (%s, 'ACTIVE', now(), 1)
                    """,
                    (self.shop_id,),
                )
                connection.execute(
                    """
                    INSERT INTO msps.shop_credentials
                        (credential_id, shop_id, scope, token_hash, token_prefix, expires_at)
                    VALUES (%s, %s, 'SYNC', %s, 'msps_sync_v1', now() + interval '365 days')
                    """,
                    (
                        str(uuid.uuid4()), self.shop_id,
                        hashlib.sha256(self.sync_token.encode()).digest(),
                    ),
                )
                for item in investors:
                    connection.execute(
                        """
                        INSERT INTO msps.investors
                            (shop_id, investor_id, investor_code, full_name, is_active)
                        VALUES (%s, %s, %s, %s, true)
                        """,
                        (self.shop_id, item["investor_id"], item["investor_code"], item["investor_name"]),
                    )
                    connection.execute(
                        """
                        INSERT INTO msps.investor_snapshots
                            (shop_id, investor_id, schema_version, snapshot_json, generated_at)
                        VALUES (%s, %s, 1, %s::jsonb, %s)
                        """,
                        (
                            self.shop_id, item["investor_id"],
                            json.dumps(item, sort_keys=True), now,
                        ),
                    )
                collective = {
                    "gross_purchase_value_paisa": 300000,
                    "purchase_returns_paisa": 0,
                    "net_purchase_value_paisa": 300000,
                    "total_factory_payments_paisa": 200000,
                    "remaining_to_pay_paisa": 100000,
                    "factory_credit_paisa": 0,
                }
                connection.execute(
                    """
                    INSERT INTO msps.collective_factory_snapshots
                        (shop_id, schema_version, snapshot_json, generated_at)
                    VALUES (%s, 1, %s::jsonb, %s)
                    """,
                    (self.shop_id, json.dumps(collective), now),
                )

        with patch.dict(os.environ, {
            "DATABASE_PROVISIONING_URL": self.provisioner_dsn,
            "MSPS_ENV": "test",
        }):
            admin_credential = issue_admin_token(self.shop_id)
        self.admin_token = admin_credential["token"]
        self.admin_credential_id = admin_credential["credential_id"]

        settings = Settings(
            environment="test",
            port=8080,
            allowed_hosts=("testserver",),
            docs_enabled=False,
            release="4.4.5-test",
            database_url=self.runtime_dsn,
            investor_portal_enabled=True,
        )
        self.client_context = TestClient(create_app(settings))
        self.client = self.client_context.__enter__()
        self.admin_headers = {"Authorization": "Bearer " + self.admin_token}

    def tearDown(self):
        if self.client_context is not None:
            self.client_context.__exit__(None, None, None)

    def _create_account(self, investor_id: str, username: str, password: str):
        response = self.client.post(
            "/api/v1/admin/accounts",
            headers=self.admin_headers,
            json={
                "shop_id": self.shop_id,
                "investor_id": investor_id,
                "username": username,
                "initial_password": password,
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def _login(self, username: str, password: str):
        response = self.client.post(
            "/api/v1/investor/login",
            json={"shop_id": self.shop_id, "username": username, "password": password},
        )
        return response

    def test_investor_isolation_dashboard_and_exports(self):
        password = "ExampleStrongPassword_2026!"
        self._create_account("investor-a", "alphauser", password)
        self._create_account("investor-b", "betauser", password)

        alpha_login = self._login("alphauser", password)
        beta_login = self._login("betauser", password)
        self.assertEqual(alpha_login.status_code, 200, alpha_login.text)
        self.assertEqual(beta_login.status_code, 200, beta_login.text)
        alpha_token = alpha_login.json()["access_token"]
        beta_token = beta_login.json()["access_token"]

        alpha_view = self.client.get(
            "/api/v1/investor/me",
            headers={"Authorization": "Bearer " + alpha_token},
        )
        beta_view = self.client.get(
            "/api/v1/investor/me",
            headers={"Authorization": "Bearer " + beta_token},
        )
        self.assertEqual(alpha_view.status_code, 200, alpha_view.text)
        self.assertEqual(beta_view.status_code, 200, beta_view.text)
        self.assertEqual(alpha_view.json()["investor"]["investor_id"], "investor-a")
        self.assertEqual(beta_view.json()["investor"]["investor_id"], "investor-b")
        self.assertNotIn("PRIVATE_BETA_PART", alpha_view.text)
        self.assertNotIn("PRIVATE_ALPHA_PART", beta_view.text)
        # Collective factory totals are shared, but each investor snapshot is private.
        self.assertEqual(
            alpha_view.json()["collective_factory"]["total_factory_payments_paisa"],
            beta_view.json()["collective_factory"]["total_factory_payments_paisa"],
        )

        alpha_export = self.client.get(
            "/api/v1/investor/export?report=sales&format=xlsx",
            headers={"Authorization": "Bearer " + alpha_token},
        )
        beta_export = self.client.get(
            "/api/v1/investor/export?report=sales&format=xlsx",
            headers={"Authorization": "Bearer " + beta_token},
        )
        self.assertEqual(alpha_export.status_code, 200, alpha_export.text[:300])
        self.assertEqual(beta_export.status_code, 200, beta_export.text[:300])
        self.assertIn("OWN_001", alpha_export.headers["Content-Disposition"])
        self.assertIn("OWN_002", beta_export.headers["Content-Disposition"])
        with ZipFile(BytesIO(alpha_export.content)) as archive:
            self.assertIsNone(archive.testzip())
            workbook = load_workbook(BytesIO(alpha_export.content), data_only=True)
            sheet = workbook["Investor Report"]
            values = [cell.value for row in sheet.iter_rows() for cell in row if cell.value is not None]
            self.assertIn("PRIVATE_ALPHA_PART", values)
            self.assertNotIn("PRIVATE_BETA_PART", values)

        pdf = self.client.get(
            "/api/v1/investor/export?report=sales&format=pdf",
            headers={"Authorization": "Bearer " + alpha_token},
        )
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.content.startswith(b"%PDF-"))

    def test_sync_token_cannot_administer_accounts_and_query_cannot_change_identity(self):
        self._create_account("investor-a", "alphauser", "ExampleStrongPassword_2026!")
        wrong_scope = self.client.get(
            "/api/v1/admin/accounts?shop_id=" + self.shop_id,
            headers={"Authorization": "Bearer " + self.sync_token},
        )
        self.assertEqual(wrong_scope.status_code, 401)

        login = self._login("alphauser", "ExampleStrongPassword_2026!")
        token = login.json()["access_token"]
        injected = self.client.get(
            "/api/v1/investor/me?investor_id=investor-b",
            headers={"Authorization": "Bearer " + token},
        )
        self.assertEqual(injected.status_code, 400)

        parts = token.split(".")
        parts[1] = "b" * 64
        forged = self.client.get(
            "/api/v1/investor/me",
            headers={"Authorization": "Bearer " + ".".join(parts)},
        )
        self.assertEqual(forged.status_code, 401)

    def test_admin_list_never_returns_password_hashes(self):
        self._create_account("investor-a", "alphauser", "ExampleStrongPassword_2026!")
        response = self.client.get(
            "/api/v1/admin/accounts?shop_id=" + self.shop_id,
            headers=self.admin_headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["accounts"]), 1)
        account = response.json()["accounts"][0]
        self.assertEqual(account["investor_id"], "investor-a")
        self.assertNotIn("password_hash", account)
        self.assertNotIn("token_hash", account)

    def test_admin_shop_scope_must_match_token(self):
        response = self.client.post(
            "/api/v1/admin/accounts",
            headers=self.admin_headers,
            json={
                "shop_id": "b" * 64,
                "investor_id": "investor-a",
                "username": "alphauser",
                "initial_password": "ExampleStrongPassword_2026!",
            },
        )
        self.assertEqual(response.status_code, 403)

    def test_deactivation_and_password_reset_revoke_sessions(self):
        password = "ExampleStrongPassword_2026!"
        self._create_account("investor-a", "alphauser", password)
        first = self._login("alphauser", password)
        token = first.json()["access_token"]
        deactivate = self.client.post(
            "/api/v1/admin/accounts/active",
            headers=self.admin_headers,
            json={"shop_id": self.shop_id, "investor_id": "investor-a", "active": False},
        )
        self.assertEqual(deactivate.status_code, 200)
        denied = self.client.get("/api/v1/investor/me", headers={"Authorization": "Bearer " + token})
        self.assertEqual(denied.status_code, 401)

        activate = self.client.post(
            "/api/v1/admin/accounts/active",
            headers=self.admin_headers,
            json={"shop_id": self.shop_id, "investor_id": "investor-a", "active": True},
        )
        self.assertEqual(activate.status_code, 200)
        second = self._login("alphauser", password)
        self.assertEqual(second.status_code, 200)
        old_token = second.json()["access_token"]

        reset = self.client.post(
            "/api/v1/admin/accounts/password",
            headers=self.admin_headers,
            json={
                "shop_id": self.shop_id,
                "investor_id": "investor-a",
                "new_password": "AnotherStrongPassword_2026!",
            },
        )
        self.assertEqual(reset.status_code, 200)
        old_session = self.client.get(
            "/api/v1/investor/me", headers={"Authorization": "Bearer " + old_token}
        )
        self.assertEqual(old_session.status_code, 401)
        new_login = self._login("alphauser", "AnotherStrongPassword_2026!")
        self.assertEqual(new_login.status_code, 200)

    def test_suspended_shop_invalidates_existing_investor_sessions(self):
        self._create_account("investor-a", "alphauser", "ExampleStrongPassword_2026!")
        login = self._login("alphauser", "ExampleStrongPassword_2026!")
        token = login.json()["access_token"]
        with self.psycopg.connect(TEST_DSN) as connection:
            with connection.transaction():
                connection.execute(
                    "SELECT set_config('msps.current_shop_id', %s, true)",
                    (self.shop_id,),
                )
                connection.execute(
                    "UPDATE msps.shops SET status = 'SUSPENDED' WHERE shop_id = %s",
                    (self.shop_id,),
                )
        response = self.client.get(
            "/api/v1/investor/me",
            headers={"Authorization": "Bearer " + token},
        )
        self.assertEqual(response.status_code, 401)

    def test_failed_password_attempts_are_committed_and_lock_account(self):
        password = "ExampleStrongPassword_2026!"
        self._create_account("investor-a", "alphauser", password)
        for attempt in range(5):
            response = self._login("alphauser", "WrongPassword_2026!")
            expected = 429 if attempt == 4 else 401
            self.assertEqual(response.status_code, expected, response.text)
        locked = self._login("alphauser", password)
        self.assertEqual(locked.status_code, 429)

        reset = self.client.post(
            "/api/v1/admin/accounts/password",
            headers=self.admin_headers,
            json={
                "shop_id": self.shop_id,
                "investor_id": "investor-a",
                "new_password": "UnlockedPassword_2026!",
            },
        )
        self.assertEqual(reset.status_code, 200)
        unlocked = self._login("alphauser", "UnlockedPassword_2026!")
        self.assertEqual(unlocked.status_code, 200)

    def test_investor_password_change_revokes_current_session(self):
        password = "ExampleStrongPassword_2026!"
        self._create_account("investor-a", "alphauser", password)
        login = self._login("alphauser", password)
        token = login.json()["access_token"]
        changed = self.client.post(
            "/api/v1/investor/change-password",
            headers={"Authorization": "Bearer " + token},
            json={
                "current_password": password,
                "new_password": "ChangedStrongPassword_2026!",
            },
        )
        self.assertEqual(changed.status_code, 200, changed.text)
        old_session = self.client.get(
            "/api/v1/investor/me", headers={"Authorization": "Bearer " + token}
        )
        self.assertEqual(old_session.status_code, 401)
        self.assertEqual(self._login("alphauser", "ChangedStrongPassword_2026!").status_code, 200)

    def test_provisioner_can_revoke_admin_token(self):
        with patch.dict(os.environ, {
            "DATABASE_PROVISIONING_URL": self.provisioner_dsn,
            "MSPS_ENV": "test",
        }):
            revoke_admin_token(self.shop_id, self.admin_credential_id)
        response = self.client.get(
            "/api/v1/admin/accounts?shop_id=" + self.shop_id,
            headers=self.admin_headers,
        )
        self.assertEqual(response.status_code, 401)

    def test_logout_revokes_session(self):
        self._create_account("investor-a", "alphauser", "ExampleStrongPassword_2026!")
        login = self._login("alphauser", "ExampleStrongPassword_2026!")
        token = login.json()["access_token"]
        logout = self.client.post(
            "/api/v1/investor/logout",
            headers={"Authorization": "Bearer " + token},
            json={},
        )
        self.assertEqual(logout.status_code, 200)
        self.assertEqual(
            self.client.get("/api/v1/investor/me", headers={"Authorization": "Bearer " + token}).status_code,
            401,
        )


if __name__ == "__main__":
    unittest.main()
