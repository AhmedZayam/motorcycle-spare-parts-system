from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import unittest

from fastapi.testclient import TestClient

from cloud_service.app.config import Settings
from cloud_service.app.main import create_app
from cloud_service.app.sync_api import (
    MAX_UPLOAD_BYTES,
    SyncApiError,
    parse_sync_token,
    validate_packet,
)
from cloud_service.provisioning import make_sync_token, _check_expiry, ProvisioningError


def sample_snapshot(generated_at: str | None = None) -> dict:
    return {
        "schema_version": 1,
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(timespec="microseconds"),
        "investors": [{
            "investor_id": "investor-001",
            "investor_code": "INV-001",
            "investor_name": "Test Investor",
            "is_active": True,
            "metrics": {
                "stock_value_paisa": 100000,
                "available_qty": "10",
                "defective_qty": "0",
                "purchase_value_paisa": 120000,
                "purchase_returns_paisa": 0,
                "net_purchase_value_paisa": 120000,
                "sales_revenue_after_credits_paisa": 50000,
                "fifo_cogs_paisa": 30000,
                "gross_profit_paisa": 20000,
                "customer_outstanding_paisa": 10000,
                "customer_collected_paisa": 40000,
                "quantity_sold": "5",
            },
            "inventory": [{
                "sku": "SKU-001",
                "product_name": "Test Part",
                "unit": "piece",
                "available_qty": "10",
                "defective_qty": "0",
                "stock_value_paisa": 100000,
            }],
            "recent_invoice_receivables": [{
                "invoice_number": "INV-100",
                "actual_sale_date": "2026-11-28",
                "customer": "Test Repair Shop",
                "net_receivable_paisa": 50000,
                "amount_paid_paisa": 40000,
                "outstanding_amount_paisa": 10000,
            }],
            "monthly_sales_before_credits": [{
                "month": "2026-11",
                "invoice_count": 1,
                "allocated_sales_before_credits_paisa": 50000,
            }],
            "recent_sales": [{
                "invoice_number": "INV-100",
                "actual_sale_date": "2026-11-28",
                "customer": "Test Repair Shop",
                "sku": "SKU-001",
                "product": "Test Part",
                "quantity": "5",
                "net_sales_revenue_paisa": 50000,
            }],
        }],
        "collective_factory": {
            "gross_purchase_value_paisa": 120000,
            "purchase_returns_paisa": 0,
            "net_purchase_value_paisa": 120000,
            "total_factory_payments_paisa": 100000,
            "remaining_to_pay_paisa": 20000,
            "factory_credit_paisa": 0,
        },
    }


def make_packet(shop_id: str, event_keys: list[str] | None = None,
                generated_at: str | None = None) -> dict:
    packet = {
        "protocol": 1,
        "shop_id": shop_id,
        "event_keys": event_keys or [],
        "snapshot": sample_snapshot(generated_at),
    }
    digest = hashlib.sha256(
        json.dumps(packet, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()
    packet["batch_id"] = digest
    return packet


def settings() -> Settings:
    return Settings(
        environment="test",
        port=8080,
        allowed_hosts=("localhost", "127.0.0.1", "testserver"),
        docs_enabled=False,
        release="4.4.3-test",
    )


class SyncTokenTests(unittest.TestCase):
    def test_operator_token_contains_shop_id_but_hash_is_for_full_token(self):
        shop_id = "a" * 64
        token = make_sync_token(shop_id)
        parsed_shop, token_hash = parse_sync_token(token)
        self.assertEqual(parsed_shop, shop_id)
        self.assertEqual(token_hash, hashlib.sha256(token.encode()).digest())
        self.assertNotEqual(token_hash, shop_id.encode()[:32])

    def test_malformed_tokens_are_rejected(self):
        for token in ("", "random-token-" * 5, "msps_sync_v1.bad." + "a" * 48,
                      "msps_sync_v1." + "a" * 64 + ".short"):
            with self.subTest(token=token[:24]):
                with self.assertRaises(SyncApiError) as caught:
                    parse_sync_token(token)
                self.assertEqual(caught.exception.status_code, 401)

    def test_token_expiry_bounds(self):
        self.assertEqual(_check_expiry(365), 365)
        for value in (0, -1, 3651, True, "30"):
            with self.subTest(value=value):
                with self.assertRaises(ProvisioningError):
                    _check_expiry(value)


class PacketValidationTests(unittest.TestCase):
    def setUp(self):
        self.shop_id = "a" * 64
        self.packet = make_packet(self.shop_id, ["event-1"])

    def test_valid_protocol_packet_is_accepted(self):
        result = validate_packet(self.packet, self.shop_id)
        self.assertEqual(result["shop_id"], self.shop_id)
        self.assertEqual(result["event_keys"], ["event-1"])
        self.assertEqual(len(result["payload_hash"]), 64)

    def test_packet_shop_must_match_credential_tenant(self):
        other_shop = "b" * 64
        packet = make_packet(other_shop)
        with self.assertRaises(SyncApiError) as caught:
            validate_packet(packet, self.shop_id)
        self.assertEqual(caught.exception.status_code, 403)

    def test_batch_id_must_be_hash_of_canonical_packet(self):
        packet = make_packet(self.shop_id)
        packet["snapshot"]["investors"][0]["investor_name"] = "Tampered"
        with self.assertRaises(SyncApiError) as caught:
            validate_packet(packet, self.shop_id)
        self.assertEqual(caught.exception.code, "batch_hash_mismatch")

    def test_sensitive_or_unknown_investor_fields_are_rejected(self):
        packet = make_packet(self.shop_id)
        packet["snapshot"]["investors"][0]["phone"] = "03000000000"
        packet["batch_id"] = hashlib.sha256(
            json.dumps({k: v for k, v in packet.items() if k != "batch_id"},
                       sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        ).hexdigest()
        with self.assertRaises(SyncApiError):
            validate_packet(packet, self.shop_id)

    def test_duplicate_event_keys_are_rejected(self):
        packet = make_packet(self.shop_id, ["event-1", "event-1"])
        with self.assertRaises(SyncApiError):
            validate_packet(packet, self.shop_id)

    def test_non_utc_snapshot_timestamp_is_rejected(self):
        packet = make_packet(self.shop_id, generated_at="2026-11-28T12:00:00+05:00")
        with self.assertRaises(SyncApiError):
            validate_packet(packet, self.shop_id)

    def test_non_integer_money_values_are_rejected(self):
        packet = make_packet(self.shop_id)
        packet["snapshot"]["investors"][0]["metrics"]["gross_profit_paisa"] = 10.5
        packet["batch_id"] = hashlib.sha256(
            json.dumps({k: v for k, v in packet.items() if k != "batch_id"},
                       sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        ).hexdigest()
        with self.assertRaises(SyncApiError):
            validate_packet(packet, self.shop_id)


class SyncEndpointBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(create_app(settings()))

    def test_missing_bearer_token_is_rejected(self):
        response = self.client.post("/api/v1/sync", json={})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")

    def test_invalid_bearer_token_is_rejected(self):
        response = self.client.post(
            "/api/v1/sync",
            headers={"Authorization": "Bearer not-a-valid-token"},
            json={},
        )
        self.assertEqual(response.status_code, 401)

    def test_non_json_content_type_is_rejected(self):
        response = self.client.post(
            "/api/v1/sync",
            headers={"Authorization": "Bearer x", "Content-Type": "text/plain"},
            content=b"{}",
        )
        self.assertEqual(response.status_code, 415)

    def test_oversized_body_is_rejected_before_database_access(self):
        body = b" " * (MAX_UPLOAD_BYTES + 1)
        response = self.client.post(
            "/api/v1/sync",
            headers={
                "Authorization": "Bearer x",
                "Content-Type": "application/json",
            },
            content=body,
        )
        self.assertEqual(response.status_code, 413)

    def test_duplicate_json_properties_are_rejected(self):
        response = self.client.post(
            "/api/v1/sync",
            headers={
                "Authorization": "Bearer x",
                "Content-Type": "application/json",
            },
            content=b'{"protocol":1,"protocol":1}',
        )
        self.assertEqual(response.status_code, 400)

    def test_valid_request_fails_closed_without_database(self):
        shop_id = "a" * 64
        token = make_sync_token(shop_id)
        response = self.client.post(
            "/api/v1/sync",
            headers={"Authorization": "Bearer " + token},
            json=make_packet(shop_id),
        )
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(token, response.text)

    def test_health_stays_not_ready_until_portal_and_backups_exist(self):
        response = self.client.get("/health/ready")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["checks"]["shop_sync_api"], "disabled")
        self.assertEqual(response.json()["checks"]["investor_portal"], "disabled")
        self.assertEqual(response.json()["checks"]["backup_storage"], "not_integrated")


if __name__ == "__main__":
    unittest.main()
