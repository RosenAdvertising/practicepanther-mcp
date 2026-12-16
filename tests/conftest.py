from __future__ import annotations

import os
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest
import requests

from practicepanther_mcp import credentials


class DummyResponse:
    def __init__(
        self,
        status_code: int = 200,
        json_data: Any | None = None,
        text: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self.text = text if text else ("" if json_data is None else str(json_data))
        self.headers = headers or {}

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 400

    def json(self) -> Any:
        if isinstance(self._json_data, BaseException):
            raise self._json_data
        return self._json_data


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("Unexpected network call in test")

    monkeypatch.setattr(requests.sessions.Session, "request", blocked)
    monkeypatch.setattr(requests, "post", blocked)


@pytest.fixture
def token_env(tmp_path, monkeypatch: pytest.MonkeyPatch):
    keys = [*credentials.KNOWN_KEYS, credentials.CONFIG_DIR_ENV]
    for key in keys:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(credentials.CONFIG_DIR_ENV, str(tmp_path))
    # Keep fake test credentials in the process environment. Writing them to
    # the fixture's .env makes tests that delete environment keys reload them
    # through the intentionally enabled dotenv path.
    for key, value in {
        "PP_CLIENT_ID": "client-id",
        "PP_CLIENT_SECRET": "client-secret",
        "PP_REDIRECT_URI": credentials.DEFAULT_REDIRECT_URI,
        "PP_ACCESS_TOKEN": "old-access",
        "PP_REFRESH_TOKEN": "old-refresh",
    }.items():
        monkeypatch.setenv(key, value)
    yield tmp_path
    for key in keys:
        os.environ.pop(key, None)


@pytest.fixture
def client(token_env):
    from practicepanther_mcp.client import PracticePantherClient

    return PracticePantherClient()


# Offline vendor double and adapter for tests/test_gold_standard_contract.py.
# Every value below is synthetic.

PROMPT_SAMPLES: dict[str, dict[str, str]] = {
    "daily_docket_review": {
        "assigned_to_user_id": "user-1001",
        "as_of_date": "2026-12-16",
    },
    "new_client_intake": {
        "client_name": "Example Client LLC",
        "matter_description": "Contract dispute over a supply agreement",
    },
    "billing_hygiene_check": {
        "date_from": "2026-11-01",
        "date_to": "2026-11-30",
        "matter_id": "matter-1001",
    },
}

READ_SAMPLES: dict[str, dict[str, Any]] = {
    "get_current_user": {},
    "list_users": {"top": 5},
    "get_user": {"user_id": "user-1001"},
    "list_accounts": {"search_text": "Example", "top": 5},
    "get_account": {"account_id": "account-1001"},
    "list_contacts": {"account_id": "account-1001", "top": 5},
    "get_contact": {"contact_id": "contact-1001"},
    "list_matters": {"status": "Open", "top": 5},
    "get_matter": {"matter_id": "matter-1001"},
    "list_tasks": {"status": "InProgress", "top": 5},
    "get_task": {"task_id": "task-1001"},
    "list_events": {"matter_id": "matter-1001", "top": 5},
    "get_event": {"event_id": "event-1001"},
    "list_notes": {"matter_id": "matter-1001", "top": 5},
    "list_time_entries": {"matter_id": "matter-1001", "top": 5},
    "list_expenses": {"matter_id": "matter-1001", "top": 5},
    "list_expense_categories": {},
    "list_flat_fees": {"matter_id": "matter-1001", "top": 5},
    "list_invoices": {"matter_id": "matter-1001", "top": 5},
    "list_payments": {"matter_id": "matter-1001", "top": 5},
    "list_call_logs": {"matter_id": "matter-1001", "top": 5},
    "list_custom_fields": {"field_type": "matter"},
    "list_tags": {"tag_type": "matter"},
}

# Error code -> (tool, arguments, simulated vendor failure).
ERROR_PROBES: dict[str, tuple[str, dict[str, Any], Any]] = {
    "AUTH_FAILED": ("get_current_user", {}, 401),
    "PERMISSION_DENIED": ("get_current_user", {}, 403),
    "NOT_FOUND": ("get_matter", {"matter_id": "matter-missing"}, 404),
    "VALIDATION_ERROR": ("list_accounts", {"top": "{marker}"}, None),
    "RATE_LIMITED": ("get_current_user", {}, 429),
    "UPSTREAM_ERROR": ("get_current_user", {}, 503),
    "TIMEOUT": ("get_current_user", {}, "timeout"),
    "UNSUPPORTED": ("list_flat_fees", {}, 501),
}


class OfflineVendor:
    """Answers PracticePanther requests in-process and records every mutation."""

    def __init__(self) -> None:
        self.mutations: list[tuple[str, str]] = []
        self.requests: list[tuple[str, str, dict[str, Any]]] = []
        self.collections: dict[str, list[dict[str, Any]]] = {}
        self.failure: Any = None
        self.marker = ""

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        path = urlsplit(url).path.removeprefix("/api/v2")
        params = dict(kwargs.get("params") or {})
        self.requests.append((method, path, params))
        if method.upper() not in {"GET", "HEAD"}:
            self.mutations.append((method.upper(), path))
        if self.failure == "timeout":
            raise requests.Timeout(self.marker)
        if self.failure is not None:
            return DummyResponse(
                self.failure,
                {"error": self.marker, "detail": f"Bearer {self.marker}"},
                headers={"Retry-After": "7", "X-Probe": self.marker},
            )
        if path in self.collections:
            rows = self.collections[path]
            if "status" in params:
                rows = [row for row in rows if row["status"] == params["status"]]
            # These fixtures use ISO timestamps with a fixed offset per collection.
            if "due_date_from" in params:
                rows = [
                    row for row in rows if row["due_date"] >= params["due_date_from"]
                ]
            if "due_date_to" in params:
                rows = [row for row in rows if row["due_date"] <= params["due_date_to"]]
            start = params["$skip"]
            return DummyResponse(200, rows[start : start + params["$top"]])
        parts = [part for part in path.split("/") if part]
        if len(parts) == 1 or parts[0] in {"customfields", "tags"}:
            return DummyResponse(200, [{"id": f"{parts[-1].lower()}-1001"}])
        return DummyResponse(200, {"id": parts[-1], "kind": parts[0].lower()})

    def token_post(self, *args: Any, **kwargs: Any) -> Any:
        self.mutations.append(("POST", "/oauth/token"))
        raise AssertionError("Unexpected token exchange in contract test")


@pytest.fixture
def offline_vendor(token_env, monkeypatch: pytest.MonkeyPatch) -> OfflineVendor:
    import practicepanther_mcp.client as client_module

    vendor = OfflineVendor()
    monkeypatch.setattr(requests.sessions.Session, "request", vendor.request)
    monkeypatch.setattr(requests, "post", vendor.token_post)
    monkeypatch.setattr(client_module.time, "sleep", lambda _: None)
    return vendor


@pytest.fixture
def gold_adapter(offline_vendor: OfflineVendor):
    """Async context manager factory required by the shared contract test."""
    from mcp import Client
    from mcp_types import TextContent

    from practicepanther_mcp import server

    @asynccontextmanager
    async def factory(contract: dict[str, Any]):
        async with Client(server.mcp, cache=None) as client:

            async def error_probe(code: str, marker: str) -> str:
                tool, arguments, failure = ERROR_PROBES[code]
                arguments = {
                    key: marker if value == "{marker}" else value
                    for key, value in arguments.items()
                }
                offline_vendor.failure, offline_vendor.marker = failure, marker
                try:
                    result = await client.call_tool(tool, arguments)
                finally:
                    offline_vendor.failure, offline_vendor.marker = None, ""
                assert result.is_error
                assert isinstance(result.content[0], TextContent)
                return result.content[0].text

            yield SimpleNamespace(
                server=server.mcp,
                client=client,
                prompt_samples=PROMPT_SAMPLES,
                tool_samples=READ_SAMPLES,
                mutations=offline_vendor.mutations,
                metadata=server.TOOL_METADATA,
                error_probe=error_probe,
                # The console-script entry point, started in a clean interpreter.
                stdio="practicepanther_mcp.server:main",
            )

    return factory
