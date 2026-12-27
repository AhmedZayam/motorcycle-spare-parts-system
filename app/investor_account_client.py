"""Shop-owned investor account provisioning via a separate ADMIN-scoped cloud token.

The synchronization token remains limited to snapshot upload. Remote account
management requires MSPS_ADMIN_TOKEN; localhost test receivers may temporarily
reuse MSPS_SYNC_TOKEN for the Phase 4.3 development workflow.
"""
from __future__ import annotations

import json
import os
import re
from urllib.parse import urlsplit, urlunsplit, urlencode
from urllib.request import Request, build_opener
from urllib.error import HTTPError, URLError

from .cloud_sync import validate_url, SyncError, _NoRedirect, shop_identifier

MAX_RESPONSE = 64_000
_ADMIN_PREFIX = "msps_adm_v1"
_TOKEN_SECRET = re.compile(r"^[A-Za-z0-9_-]{32,128}$")


class InvestorAccountClientError(RuntimeError):
    pass


def _valid_token(token: str, prefix: str) -> bool:
    if not isinstance(token, str) or len(token) > 512:
        return False
    parts = token.split(".")
    return (
        len(parts) == 3
        and parts[0] == prefix
        and len(parts[1]) == 64
        and all(char in "0123456789abcdef" for char in parts[1])
        and bool(_TOKEN_SECRET.fullmatch(parts[2]))
    )


def admin_config(environ=None):
    """Return cloud URL and ADMIN token; never reuse SYNC credentials remotely."""
    env = environ if environ is not None else os.environ
    url = (env.get("MSPS_SYNC_URL") or "").strip()
    if not url:
        raise InvestorAccountClientError(
            "Cloud hosting is not connected. Investor accounts cannot be managed yet."
        )
    try:
        validate_url(url)
    except SyncError as exc:
        raise InvestorAccountClientError(str(exc)) from exc

    host = (urlsplit(url).hostname or "").lower()
    local_test = host in {"localhost", "127.0.0.1", "::1"} and urlsplit(url).scheme == "http"
    admin_token = (env.get("MSPS_ADMIN_TOKEN") or "").strip()

    if admin_token:
        if not _valid_token(admin_token, _ADMIN_PREFIX):
            raise InvestorAccountClientError("MSPS_ADMIN_TOKEN is not a valid ADMIN-scoped credential.")
        return url, admin_token

    if local_test:
        # Compatibility only for the loopback Phase 4.3 development receiver.
        local_token = (env.get("MSPS_SYNC_TOKEN") or "").strip()
        if 32 <= len(local_token) <= 512:
            return url, local_token

    raise InvestorAccountClientError(
        "The separate shop ADMIN token is not configured. Set MSPS_ADMIN_TOKEN; "
        "the synchronization token is not accepted for remote account administration."
    )


def endpoint(url, route, query=None):
    base = urlsplit(url)
    if base.path != "/api/v1/sync":
        raise InvestorAccountClientError("Unexpected cloud endpoint.")
    return urlunsplit((base.scheme, base.netloc, route, urlencode(query or {}), ""))


def request_admin(url, token, route, *, payload=None, query=None, timeout=10):
    dest = endpoint(url, route, query)
    data = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8") if payload is not None else None
    request = Request(
        dest,
        data=data,
        method="POST" if payload is not None else "GET",
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "MSPS-InvestorAdmin/4.4.5",
        },
    )
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout) as result:
            if result.status not in (200, 201):
                raise InvestorAccountClientError("Server rejected account request.")
            body = result.read(MAX_RESPONSE + 1)
            if len(body) > MAX_RESPONSE:
                raise InvestorAccountClientError("Server response is too large.")
            reply = json.loads(body)
    except HTTPError as exc:
        try:
            body = exc.read(5120)
            reason = json.loads(body).get("error")
        except (ValueError, AttributeError):
            reason = None
        finally:
            exc.close()
        raise InvestorAccountClientError(
            (reason if isinstance(reason, str) else f"Server error {exc.code}")[:190]
        ) from None
    except (OSError, URLError, TimeoutError) as exc:
        raise InvestorAccountClientError(
            "Cannot reach investor account server. The shop data is safe."
        ) from exc
    except (ValueError, UnicodeError) as exc:
        raise InvestorAccountClientError("Invalid server response.") from exc
    if not isinstance(reply, dict):
        raise InvestorAccountClientError("Invalid server response.")
    return reply


def account_operation(conn, kind, *, investor_id=None, username=None, password=None):
    """Called in a worker thread with its own local SQLite database connection."""
    url, token = admin_config()
    shop = shop_identifier(conn)
    if kind == "list":
        return request_admin(url, token, "/api/v1/admin/accounts", query={"shop_id": shop})
    if not isinstance(investor_id, str) or not investor_id:
        raise InvestorAccountClientError("Please choose an investor first.")
    if kind == "create":
        return request_admin(url, token, "/api/v1/admin/accounts", payload={
            "shop_id": shop, "investor_id": investor_id, "username": username,
            "initial_password": password,
        })
    if kind == "reset":
        return request_admin(url, token, "/api/v1/admin/accounts/password", payload={
            "shop_id": shop, "investor_id": investor_id, "new_password": password,
        })
    if kind in ("activate", "deactivate"):
        return request_admin(url, token, "/api/v1/admin/accounts/active", payload={
            "shop_id": shop, "investor_id": investor_id, "active": kind == "activate",
        })
    raise InvestorAccountClientError("Unknown account action.")
