from __future__ import annotations

from io import BytesIO
import unittest
from zipfile import ZipFile

from fastapi.testclient import TestClient

from app.investor_account_client import admin_config, InvestorAccountClientError
from cloud_service.app.config import ConfigurationError, Settings
from cloud_service.app.investor_api import (
    InvestorApiError,
    _password_hash,
    _verify_password,
    parse_admin_token,
    parse_investor_token,
)
from cloud_service.app.main import create_app
from cloud_service.app.portal_reports import (
    make_pdf,
    make_xlsx,
    portal_report_filename,
    report_data,
)
from cloud_service.provisioning import make_admin_token, make_sync_token


SHOP_A = "a" * 64


def sample_view():
    return {
        "investor": {
            "investor_id": "investor-a",
            "investor_code": "OWN-001",
            "investor_name": "Investor Alpha",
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
                "sku": "SKU-A",
                "product_name": "Private Alpha Part",
                "unit": "piece",
                "available_qty": "20",
                "defective_qty": "1",
                "stock_value_paisa": 125000,
            }],
            "recent_sales": [{
                "invoice_number": "INV-A",
                "actual_sale_date": "2026-11-28",
                "customer": "Alpha Repair Shop",
                "sku": "SKU-A",
                "product": "Private Alpha Part",
                "quantity": "2",
                "net_sales_revenue_paisa": 25000,
            }],
            "recent_invoice_receivables": [{
                "invoice_number": "INV-A",
                "actual_sale_date": "2026-11-28",
                "customer": "Alpha Repair Shop",
                "net_receivable_paisa": 25000,
                "amount_paid_paisa": 10000,
                "outstanding_amount_paisa": 15000,
            }],
            "monthly_sales_before_credits": [{
                "month": "2026-11",
                "invoice_count": 1,
                "allocated_sales_before_credits_paisa": 25000,
            }],
        },
        "collective_factory": {
            "gross_purchase_value_paisa": 150000,
            "purchase_returns_paisa": 0,
            "net_purchase_value_paisa": 150000,
            "total_factory_payments_paisa": 100000,
            "remaining_to_pay_paisa": 50000,
            "factory_credit_paisa": 0,
        },
        "last_synced_at": "2026-11-28T12:00:00+00:00",
        "read_only": True,
    }


class PortalTokenTests(unittest.TestCase):
    def test_admin_token_has_distinct_scope_prefix_and_full_token_hash(self):
        token = make_admin_token(SHOP_A)
        parsed_shop, digest = parse_admin_token(token)
        self.assertEqual(parsed_shop, SHOP_A)
        self.assertEqual(len(digest), 32)
        self.assertTrue(token.startswith("msps_adm_v1."))

    def test_investor_session_token_is_shop_scoped(self):
        token = "msps_inv_v1." + SHOP_A + "." + ("x" * 48)
        parsed_shop, digest = parse_investor_token(token)
        self.assertEqual(parsed_shop, SHOP_A)
        self.assertEqual(len(digest), 32)

    def test_sync_token_cannot_be_parsed_as_admin_or_investor_session(self):
        sync_token = make_sync_token(SHOP_A)
        with self.assertRaises(InvestorApiError):
            parse_admin_token(sync_token)
        with self.assertRaises(InvestorApiError):
            parse_investor_token(sync_token)

    def test_malformed_scoped_tokens_are_rejected(self):
        for token in (
            "",
            "msps_adm_v1.bad." + ("x" * 48),
            "msps_adm_v1." + SHOP_A + ".short",
            "msps_inv_v1." + SHOP_A + "." + ("!" * 48),
        ):
            with self.subTest(token=token[:28]), self.assertRaises(InvestorApiError):
                parse_admin_token(token) if token.startswith("msps_adm") else parse_investor_token(token)


class PortalPasswordTests(unittest.TestCase):
    def test_password_hash_is_pbkdf2_and_verifies(self):
        encoded = _password_hash("ExampleStrongPassword_2026!")
        self.assertTrue(encoded.startswith("pbkdf2_sha256$600000$"))
        self.assertTrue(_verify_password("ExampleStrongPassword_2026!", encoded))
        self.assertFalse(_verify_password("WrongPassword_2026!", encoded))

    def test_password_policy_is_enforced(self):
        for password in ("short", "            ", "contains\ncontrol"):
            with self.subTest(password=repr(password)), self.assertRaises(InvestorApiError):
                _password_hash(password)


class PortalReportTests(unittest.TestCase):
    def test_all_five_report_models_are_available(self):
        view = sample_view()
        for report in ("inventory", "sales", "receivables", "monthly", "factory"):
            with self.subTest(report=report):
                model = report_data(view, report)
                self.assertTrue(model["columns"])
                self.assertTrue(model["rows"])
                self.assertEqual(model["investor_code"], "OWN-001")

    def test_date_filters_and_invalid_dates(self):
        view = sample_view()
        self.assertEqual(
            len(report_data(view, "sales", "2026-11-01", "2026-11-30")["rows"]), 1
        )
        self.assertEqual(
            len(report_data(view, "sales", "2026-12-01", "2026-12-31")["rows"]), 0
        )
        for args in (
            ("sales", "2026-02-31", ""),
            ("sales", "2026-12-01", "2026-01-01"),
            ("unknown", "", ""),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                report_data(view, *args)

    def test_xlsx_is_valid_and_user_text_is_not_a_formula(self):
        view = sample_view()
        view["investor"]["recent_sales"][0]["customer"] = "=HYPERLINK(\"https://bad.invalid\",\"click\")"
        model = report_data(view, "sales")
        blob = make_xlsx(model)
        with ZipFile(BytesIO(blob)) as archive:
            self.assertIsNone(archive.testzip())
        from openpyxl import load_workbook
        workbook = load_workbook(BytesIO(blob), data_only=False)
        cell = workbook["Investor Report"]["C9"]
        self.assertEqual(cell.data_type, "s")
        self.assertTrue(str(cell.value).startswith("=HYPERLINK"))

    def test_pdf_is_valid_and_filename_is_investor_scoped(self):
        model = report_data(sample_view(), "sales")
        pdf = make_pdf(model)
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertIn("OWN_001_Investor_Alpha", portal_report_filename(model, "pdf"))
        factory = report_data(sample_view(), "factory")
        self.assertIn("_COLLECTIVE_", portal_report_filename(factory, "xlsx"))


class AdminClientCredentialTests(unittest.TestCase):
    def test_remote_account_admin_requires_separate_admin_token(self):
        sync = make_sync_token(SHOP_A)
        with self.assertRaises(InvestorAccountClientError):
            admin_config({
                "MSPS_SYNC_URL": "https://cloud.example.com/api/v1/sync",
                "MSPS_SYNC_TOKEN": sync,
            })

    def test_remote_admin_config_accepts_only_admin_scoped_token(self):
        token = make_admin_token(SHOP_A)
        self.assertEqual(
            admin_config({
                "MSPS_SYNC_URL": "https://cloud.example.com/api/v1/sync",
                "MSPS_ADMIN_TOKEN": token,
                "MSPS_SYNC_TOKEN": make_sync_token(SHOP_A),
            }),
            ("https://cloud.example.com/api/v1/sync", token),
        )

    def test_localhost_development_receiver_can_reuse_sync_token(self):
        token = make_sync_token(SHOP_A)
        self.assertEqual(
            admin_config({
                "MSPS_SYNC_URL": "http://127.0.0.1:8765/api/v1/sync",
                "MSPS_SYNC_TOKEN": token,
            }),
            ("http://127.0.0.1:8765/api/v1/sync", token),
        )

    def test_loopback_compatibility_accepts_existing_development_token(self):
        token = "local-development-token-" + ("x" * 48)
        self.assertEqual(
            admin_config({
                "MSPS_SYNC_URL": "http://localhost:8765/api/v1/sync",
                "MSPS_SYNC_TOKEN": token,
            }),
            ("http://localhost:8765/api/v1/sync", token),
        )

    def test_invalid_admin_token_is_rejected(self):
        with self.assertRaises(InvestorAccountClientError):
            admin_config({
                "MSPS_SYNC_URL": "https://cloud.example.com/api/v1/sync",
                "MSPS_ADMIN_TOKEN": make_sync_token(SHOP_A),
            })


class PortalSettingsAndStaticAssetTests(unittest.TestCase):
    def test_portal_is_disabled_by_default_and_flag_is_strict(self):
        self.assertFalse(Settings.from_env({"MSPS_ENV": "test"}).investor_portal_enabled)
        self.assertTrue(Settings.from_env({
            "MSPS_ENV": "test", "MSPS_INVESTOR_PORTAL_ENABLED": "true"
        }).investor_portal_enabled)
        with self.assertRaises(ConfigurationError):
            Settings.from_env({
                "MSPS_ENV": "test", "MSPS_INVESTOR_PORTAL_ENABLED": "yes"
            })

    def test_static_portal_assets_are_served_with_security_headers(self):
        settings = Settings(
            environment="test",
            port=8080,
            allowed_hosts=("testserver",),
            docs_enabled=False,
            release="4.4.5-test",
        )
        client = TestClient(create_app(settings))
        response = client.get("/investor/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Investor Dashboard", response.content)
        self.assertIn("no-store", response.headers.get("Cache-Control", ""))
        self.assertIn("script-src 'self'", response.headers.get("Content-Security-Policy", ""))
        js = client.get("/investor/assets/app.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn(b"300000", js.content)
        self.assertNotIn(b"localStorage", js.content)
        self.assertIn(b"Content-Disposition", js.content)

    def test_portal_api_fails_closed_until_explicitly_enabled(self):
        settings = Settings(
            environment="test",
            port=8080,
            allowed_hosts=("testserver",),
            docs_enabled=False,
            release="4.4.5-test",
        )
        client = TestClient(create_app(settings))
        response = client.post(
            "/api/v1/investor/login",
            json={"shop_id": SHOP_A, "username": "investor1", "password": "ExampleStrongPassword_2026!"},
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "portal_disabled")


if __name__ == "__main__":
    unittest.main()
