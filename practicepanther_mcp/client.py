#!/usr/bin/env python3
"""PracticePanther API v2 client with OAuth refresh and retry handling."""

from __future__ import annotations

import logging
import math
import re
import sys
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote

import requests
from mcp.server.mcpserver.exceptions import ToolError

from practicepanther_mcp import credentials

BASE_URL = "https://app.practicepanther.com/api/v2"
TOKEN_URL = "https://app.practicepanther.com/oauth/token"

# Paging and retry limits. Served text and schemas read these constants.
DEFAULT_TOP = 50
MAX_TOP = 200
REQUEST_TIMEOUT_SECONDS = 30
MAX_RATE_RETRIES = 3
MAX_RATE_WAIT_SECONDS = 60

# Every expected failure is "CODE: what happened. What to do next."
MISSING_CREDENTIALS_MESSAGE = (
    "AUTH_FAILED: PracticePanther credentials are missing. Set PP_CLIENT_ID, "
    "PP_CLIENT_SECRET, PP_ACCESS_TOKEN and PP_REFRESH_TOKEN, or run "
    "practicepanther-mcp-setup."
)
AUTH_FAILED_MESSAGE = (
    "AUTH_FAILED: PracticePanther authorization failed. Run "
    "practicepanther-mcp-setup again before retrying."
)
AUTH_REJECTED_MESSAGE = (
    "AUTH_FAILED: PracticePanther authorization was rejected. Run "
    "practicepanther-mcp-setup again before retrying."
)
ACCESS_DENIED_MESSAGE = (
    "PERMISSION_DENIED: The connected PracticePanther account lacks permission "
    "for this action. Ask a firm administrator for access, or run "
    "practicepanther-mcp-setup again if the authorization expired."
)
UNKNOWN_WRITE_STEP = (
    "Retry later, and check whether a write completed before repeating it."
)
# First path segment of a get-by-ID route -> the list tool that finds valid IDs.
LOOKUP_TOOLS = {
    "users": "list_users",
    "accounts": "list_accounts",
    "contacts": "list_contacts",
    "matters": "list_matters",
    "tasks": "list_tasks",
    "events": "list_events",
}

TASK_PRIORITIES = {"Low", "Medium", "High"}
TASK_STATUSES = {"NotCompleted", "InProgress", "Completed", "Conditional"}
MATTER_STATUSES = {"Closed", "Pending", "Open", "Archived"}
CALL_DIRECTIONS = {"Inbound", "Outbound"}
CUSTOM_FIELD_TYPES = {"company", "matter", "contact"}
TAG_TYPES = {"account", "matter", "activity"}
logger = logging.getLogger(__name__)
# Tools run on worker threads; a rotating refresh token may be spent only once.
_TOKEN_REFRESH_LOCK = threading.Lock()


def _path_id(value, parameter: str) -> str:
    """Validate a plain identifier before URL quoting or any HTTP request."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (str, int))
        or str(value) in {".", ".."}
        or re.fullmatch(r"[A-Za-z0-9._~-]+", str(value)) is None
    ):
        raise ArgumentError(
            f"VALIDATION_ERROR: Invalid argument '{parameter}'. Use a plain "
            "identifier of ASCII letters, digits, hyphens, underscores, periods "
            "or tildes, other than a lone period or two periods."
        )
    return quote(str(value), safe="")


class MissingCredentialsError(ToolError, RuntimeError):
    pass


class ReauthorizationError(ToolError, RuntimeError):
    pass


class VendorRequestError(ToolError, RuntimeError):
    pass


class RateLimitError(ToolError, RuntimeError):
    pass


class ArgumentError(ToolError, ValueError):
    pass


class ResourceNotFoundError(ToolError, RuntimeError):
    pass


class TransportError(ToolError, RuntimeError):
    def __init__(self, method: str, *, timed_out: bool) -> None:
        super().__init__("PracticePanther request transport failed.")
        self.method = method.upper()
        self.timed_out = timed_out


_SAFE_VENDOR_REASONS = {
    "invalid_grant": "authorization expired",
    "unauthorized": "authorization rejected",
    "forbidden": "access denied",
    "not_found": "record not found",
    "resource_not_found": "record not found",
    "rate_limit_exceeded": "rate limit exceeded",
    "invalid_request": "invalid request",
    "validation_error": "invalid request",
    "service_unavailable": "service unavailable",
}


def _not_found_message(path: str) -> str:
    segment = path.strip("/").split("/", 1)[0].lower()
    tool = LOOKUP_TOOLS.get(segment)
    step = (
        f"Call {tool} to find a valid ID."
        if tool
        else "Check the ID against the matching list tool."
    )
    return f"NOT_FOUND: PracticePanther has no record for that ID (HTTP 404). {step}"


def _rate_limit_message(wait: float, retries: int) -> str:
    if retries == 0:
        retried = "and this request was not retried automatically"
    elif retries == 1:
        retried = "after 1 automatic retry"
    else:
        retried = f"after {retries} automatic retries"
    return (
        f"RATE_LIMITED: PracticePanther rate limit reached {retried}. "
        f"Wait {wait:g} seconds before retrying."
    )


def _status_error(status_code: int, reason: str) -> "VendorRequestError":
    if status_code in (400, 422):
        return VendorRequestError(
            f"VALIDATION_ERROR: PracticePanther rejected the request values "
            f"(HTTP {status_code}). Check IDs, dates and choices against the tool "
            "schema before retrying."
        )
    if status_code in (405, 501):
        return VendorRequestError(
            f"UNSUPPORTED: PracticePanther does not offer this operation for the "
            f"connected account (HTTP {status_code}). Do this step in PracticePanther, "
            "or ask PracticePanther support about API access."
        )
    return VendorRequestError(
        f"UPSTREAM_ERROR: PracticePanther request failed (HTTP {status_code}, "
        f"{reason}). {UNKNOWN_WRITE_STEP}"
    )


def _json_response(resp: requests.Response) -> Any:
    try:
        body = resp.json()
    except ValueError as exc:
        logger.warning(
            "Rejected PracticePanther API response: response body was not JSON",
            extra={
                "event": "practicepanther_api_response_rejected",
                "status_code": resp.status_code,
            },
        )
        raise VendorRequestError(
            "UPSTREAM_ERROR: PracticePanther returned a response that was not "
            f"valid JSON (HTTP {resp.status_code}). {UNKNOWN_WRITE_STEP}"
        ) from exc
    if not isinstance(body, (dict, list)):
        logger.warning(
            "Rejected PracticePanther API response: response had an invalid shape",
            extra={
                "event": "practicepanther_api_response_rejected",
                "status_code": resp.status_code,
            },
        )
        raise VendorRequestError(
            "UPSTREAM_ERROR: PracticePanther returned a response in an "
            f"unexpected format (HTTP {resp.status_code}). {UNKNOWN_WRITE_STEP}"
        )
    return body


def _retry_after_seconds(resp: requests.Response, attempt: int) -> float:
    retry_after = resp.headers.get("Retry-After")
    if retry_after:
        try:
            value = float(retry_after)
            if math.isfinite(value):
                return max(0.0, value)
        except (ValueError, TypeError, OverflowError):
            try:
                retry_at = parsedate_to_datetime(retry_after)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                pass
    return min(60.0, float(2**attempt))


def _safe_vendor_reason(resp: requests.Response) -> str:
    try:
        body = resp.json()
    except (ValueError, TypeError):
        return "request rejected"
    if isinstance(body, dict):
        error = body.get("error")
        candidates = [error, body.get("code")]
        if isinstance(error, dict):
            candidates.append(error.get("code"))
        for code in candidates:
            if isinstance(code, str) and code.lower() in _SAFE_VENDOR_REASONS:
                return _SAFE_VENDOR_REASONS[code.lower()]
    return "request rejected"


def _ref(resource_id: str) -> dict[str, str]:
    return {"id": resource_id}


def _user_ref(user: dict[str, Any]) -> dict[str, str]:
    ref = {"id": user.get("id", "")}
    display_name = user.get("display_name")
    email = user.get("email_address") or user.get("email")
    if display_name:
        ref["display_name"] = display_name
    if email:
        ref["email_address"] = email
    return {key: value for key, value in ref.items() if value}


def _validate(value: str, allowed: set[str], field_name: str) -> None:
    if value and value not in allowed:
        logger.warning(
            "Rejected PracticePanther request: unsupported enum value",
            extra={
                "event": "practicepanther_validation_rejected",
                "field": field_name,
            },
        )
        valid = ", ".join(sorted(allowed))
        raise ArgumentError(
            f"VALIDATION_ERROR: Invalid argument '{field_name}'. Expected one of "
            f"{valid}."
        )


def _check_record_fields(fields: dict[str, Any], parameter: str) -> None:
    """The record ID belongs to the route or is assigned on creation."""
    if any(key.casefold() == "id" for key in fields):
        raise ArgumentError(
            f"VALIDATION_ERROR: Invalid argument '{parameter}'. "
            "Omit the reserved id field from the object."
        )


def _compact(values: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in values.items()
        if value is not None
        and value != ""
        and value != []
        and not (isinstance(value, dict) and not value)
    }


class PracticePantherClient:
    """Small requests-based client for the PracticePanther KISS API v2."""

    def __init__(self) -> None:
        with _TOKEN_REFRESH_LOCK:
            self.creds = credentials.load_credentials()
        self._rate_waited = 0.0
        if (
            not self.creds.client_id
            or not self.creds.client_secret
            or not self.creds.access_token
            or not self.creds.refresh_token
        ):
            logger.warning(
                "Rejected PracticePanther client initialization: credentials incomplete",
                extra={"event": "practicepanther_credentials_rejected"},
            )
            raise MissingCredentialsError(MISSING_CREDENTIALS_MESSAGE)

        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {self.creds.access_token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
        )

    def _url(self, path: str) -> str:
        clean = path.lstrip("/")
        if clean.startswith("api/v2/"):
            clean = clean[len("api/v2/") :]
        return f"{BASE_URL}/{clean}"

    def _is_invalid_grant(self, resp: requests.Response) -> bool:
        if resp.status_code != 400:
            return False
        try:
            body = resp.json()
        except ValueError:
            return False
        return isinstance(body, dict) and body.get("error") == "invalid_grant"

    def _refresh_tokens(self) -> None:
        with _TOKEN_REFRESH_LOCK:
            current = credentials.load_credentials()
            if current.refresh_token != self.creds.refresh_token:
                # Another request already refreshed the process's credentials.
                self.creds = current
                self.session.headers["Authorization"] = f"Bearer {current.access_token}"
                return
            self._exchange_tokens()

    def _exchange_tokens(self) -> None:
        try:
            resp = requests.post(
                TOKEN_URL,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": self.creds.refresh_token,
                    "client_id": self.creds.client_id,
                    "client_secret": self.creds.client_secret,
                },
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.Timeout as exc:
            raise TransportError("POST", timed_out=True) from exc
        except requests.ConnectionError as exc:
            raise TransportError("POST", timed_out=False) from exc

        if not resp.ok:
            logger.warning(
                "Rejected PracticePanther OAuth refresh: provider response was unsuccessful",
                extra={
                    "event": "practicepanther_oauth_refresh_rejected",
                    "status_code": resp.status_code,
                },
            )
            if resp.status_code == 403:
                raise ReauthorizationError(ACCESS_DENIED_MESSAGE)
            if resp.status_code in (400, 401):
                raise ReauthorizationError(AUTH_FAILED_MESSAGE)
            if resp.status_code == 429:
                wait = _retry_after_seconds(resp, 0)
                raise RateLimitError(_rate_limit_message(wait, 0))
            raise _status_error(resp.status_code, _safe_vendor_reason(resp))

        token_data = _json_response(resp)
        if not isinstance(token_data, dict):
            raise ReauthorizationError(AUTH_FAILED_MESSAGE)
        access_token = token_data.get("access_token", "")
        refresh_token = token_data.get("refresh_token", "")
        if not access_token or not refresh_token:
            logger.warning(
                "Rejected PracticePanther OAuth refresh: token response was incomplete",
                extra={"event": "practicepanther_oauth_refresh_rejected"},
            )
            raise ReauthorizationError(AUTH_FAILED_MESSAGE)

        credentials.save_values(
            {
                "PP_CLIENT_ID": self.creds.client_id,
                "PP_CLIENT_SECRET": self.creds.client_secret,
                "PP_REDIRECT_URI": self.creds.redirect_uri,
                "PP_ACCESS_TOKEN": access_token,
                "PP_REFRESH_TOKEN": refresh_token,
            }
        )
        self.creds = credentials.load_credentials()
        self.session.headers["Authorization"] = f"Bearer {self.creds.access_token}"

    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        retry_auth: bool = True,
        rate_retries: int = 0,
        rate_waited: float | None = None,
    ) -> Any:
        if rate_waited is None:
            rate_waited = self._rate_waited
        try:
            resp = self.session.request(
                method,
                self._url(path),
                params=params,
                json=json_body,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.Timeout as exc:
            raise TransportError(method, timed_out=True) from exc
        except requests.ConnectionError as exc:
            raise TransportError(method, timed_out=False) from exc

        if self._is_invalid_grant(resp):
            if retry_auth:
                self._refresh_tokens()
                return self._request(
                    method,
                    path,
                    params=params,
                    json_body=json_body,
                    retry_auth=False,
                    rate_retries=rate_retries,
                    rate_waited=rate_waited,
                )
            raise ReauthorizationError(AUTH_REJECTED_MESSAGE)

        if resp.status_code == 429 and rate_retries < MAX_RATE_RETRIES:
            wait = _retry_after_seconds(resp, rate_retries)
            if rate_waited + wait > MAX_RATE_WAIT_SECONDS:
                raise RateLimitError(_rate_limit_message(wait, rate_retries))
            print(f"Rate limited. Waiting {wait:g}s...", file=sys.stderr)
            time.sleep(wait)
            self._rate_waited = rate_waited + wait
            return self._request(
                method,
                path,
                params=params,
                json_body=json_body,
                retry_auth=retry_auth,
                rate_retries=rate_retries + 1,
                rate_waited=rate_waited + wait,
            )

        if resp.status_code == 429:
            wait = _retry_after_seconds(resp, rate_retries)
            raise RateLimitError(_rate_limit_message(wait, rate_retries))

        if not resp.ok:
            logger.warning(
                "Rejected PracticePanther API request: provider returned an error",
                extra={
                    "event": "practicepanther_api_request_rejected",
                    "status_code": resp.status_code,
                },
            )
            reason = _safe_vendor_reason(resp)
            if resp.status_code == 401:
                raise ReauthorizationError(AUTH_REJECTED_MESSAGE)
            if resp.status_code == 403:
                raise ReauthorizationError(ACCESS_DENIED_MESSAGE)
            if resp.status_code == 404:
                raise ResourceNotFoundError(_not_found_message(path))
            raise _status_error(resp.status_code, reason)

        if resp.status_code == 204 or not resp.text:
            return {"success": True}
        return _json_response(resp)

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self._request("GET", path, params=params)

    def post(self, path: str, body: Any = None) -> Any:
        return self._request("POST", path, json_body=body)

    def put(
        self,
        path: str,
        body: Any = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        return self._request("PUT", path, params=params, json_body=body)

    def put_with_id(self, path: str, resource_id: str, body: dict[str, Any]) -> Any:
        return self.put(path, body=body, params={"id": resource_id})

    def _odata(
        self, top: int = DEFAULT_TOP, skip: int = 0, order_by: str = "id asc"
    ) -> dict[str, Any]:
        if not 1 <= top <= MAX_TOP:
            logger.warning(
                "Rejected PracticePanther list request: top is outside allowed range",
                extra={"event": "practicepanther_list_validation_rejected"},
            )
            raise ArgumentError(
                "VALIDATION_ERROR: Invalid argument 'top'. Expected an integer "
                f"from 1 to {MAX_TOP}."
            )
        if skip < 0:
            logger.warning(
                "Rejected PracticePanther list request: skip is negative",
                extra={"event": "practicepanther_list_validation_rejected"},
            )
            raise ArgumentError(
                "VALIDATION_ERROR: Invalid argument 'skip'. Expected an integer "
                "zero or greater."
            )
        params: dict[str, Any] = {"$top": top, "$skip": skip}
        if order_by:
            params["$orderby"] = order_by
        return params

    def _merge_put(self, path: str, resource_id: str, overlay: dict[str, Any]) -> Any:
        current = self.get(f"{path}/{_path_id(resource_id, 'resource_id')}")
        if not isinstance(current, dict):
            logger.warning(
                "Rejected PracticePanther update: current resource was not an object",
                extra={"event": "practicepanther_update_rejected"},
            )
            raise VendorRequestError(
                "UPSTREAM_ERROR: PracticePanther returned the current record in an "
                "unexpected format. Nothing was written, so read the record again "
                "before retrying."
            )
        body = {**current, **overlay}
        return self.put_with_id(path, resource_id, body)

    # Identity

    def get_current_user(self) -> Any:
        return self.get("/users/me")

    def list_users(
        self,
        email_address: str = "",
        top: int = DEFAULT_TOP,
        skip: int = 0,
        order_by: str = "id asc",
    ) -> Any:
        params = self._odata(top=top, skip=skip, order_by=order_by)
        params.update(_compact({"email_address": email_address}))
        return self.get("/users", params=params)

    def get_user(self, user_id: str) -> Any:
        return self.get(f"/users/{_path_id(user_id, 'user_id')}")

    # Accounts

    def list_accounts(
        self,
        search_text: str = "",
        assigned_to_user_id: str = "",
        account_tag: str = "",
        created_since: str = "",
        updated_since: str = "",
        top: int = DEFAULT_TOP,
        skip: int = 0,
        order_by: str = "id asc",
    ) -> Any:
        params = self._odata(top=top, skip=skip, order_by=order_by)
        params.update(
            _compact(
                {
                    "search_text": search_text,
                    "assigned_to_user_id": assigned_to_user_id,
                    "account_tag": account_tag,
                    "created_since": created_since,
                    "updated_since": updated_since,
                }
            )
        )
        return self.get("/accounts", params=params)

    def get_account(self, account_id: str) -> Any:
        return self.get(f"/accounts/{_path_id(account_id, 'account_id')}")

    def create_account(
        self,
        display_name: str,
        company_name: str = "",
        address_street_1: str = "",
        address_street_2: str = "",
        address_city: str = "",
        address_state: str = "",
        address_country: str = "",
        address_zip_code: str = "",
        notes: str = "",
        tags: list[str] | None = None,
        primary_contact: dict[str, Any] | None = None,
    ) -> Any:
        if primary_contact is not None:
            _check_record_fields(primary_contact, "primary_contact")
        body = _compact(
            {
                "display_name": display_name,
                "company_name": company_name,
                "address_street_1": address_street_1,
                "address_street_2": address_street_2,
                "address_city": address_city,
                "address_state": address_state,
                "address_country": address_country,
                "address_zip_code": address_zip_code,
                "notes": notes,
                "tags": tags or [],
                "primary_contact": primary_contact,
            }
        )
        return self.post("/accounts", body)

    def update_account(self, account_id: str, account_data: dict[str, Any]) -> Any:
        _check_record_fields(account_data, "account_data")
        return self._merge_put(
            "/accounts", _path_id(account_id, "account_id"), account_data
        )

    # Contacts

    def list_contacts(
        self,
        account_id: str = "",
        search_text: str = "",
        status: str = "",
        company_name: str = "",
        top: int = DEFAULT_TOP,
        skip: int = 0,
        order_by: str = "id asc",
    ) -> Any:
        params = self._odata(top=top, skip=skip, order_by=order_by)
        params.update(
            _compact(
                {
                    "account_id": account_id,
                    "search_text": search_text,
                    "status": status,
                    "company_name": company_name,
                }
            )
        )
        return self.get("/contacts", params=params)

    def get_contact(self, contact_id: str) -> Any:
        return self.get(f"/contacts/{_path_id(contact_id, 'contact_id')}")

    # Matters

    def list_matters(
        self,
        account_id: str = "",
        status: str = "",
        search_text: str = "",
        assigned_to_user_id: str = "",
        matter_tag: str = "",
        top: int = DEFAULT_TOP,
        skip: int = 0,
        order_by: str = "id asc",
    ) -> Any:
        if status:
            _validate(status, MATTER_STATUSES, "status")
        params = self._odata(top=top, skip=skip, order_by=order_by)
        params.update(
            _compact(
                {
                    "account_id": account_id,
                    "status": status,
                    "search_text": search_text,
                    "assigned_to_user_id": assigned_to_user_id,
                    "matter_tag": matter_tag,
                }
            )
        )
        return self.get("/matters", params=params)

    def get_matter(self, matter_id: str) -> Any:
        return self.get(f"/matters/{_path_id(matter_id, 'matter_id')}")

    def create_matter(
        self,
        account_id: str,
        name: str,
        status: str = "Open",
        notes: str = "",
        rate: str = "",
        open_date: str = "",
        close_date: str = "",
        statute_of_limitation_date: str = "",
        tags: list[str] | None = None,
        assigned_to_user_ids: list[str] | None = None,
    ) -> Any:
        _validate(status, MATTER_STATUSES, "status")
        body = _compact(
            {
                "account_ref": _ref(account_id),
                "name": name,
                "status": status,
                "notes": notes,
                "rate": rate,
                "open_date": open_date,
                "close_date": close_date,
                "statute_of_limitation_date": statute_of_limitation_date,
                "tags": tags or [],
                "assigned_to_users": [
                    _ref(user_id) for user_id in (assigned_to_user_ids or [])
                ],
            }
        )
        return self.post("/matters", body)

    def update_matter(self, matter_id: str, matter_data: dict[str, Any]) -> Any:
        _check_record_fields(matter_data, "matter_data")
        if "status" in matter_data:
            _validate(str(matter_data["status"]), MATTER_STATUSES, "status")
        return self._merge_put(
            "/matters", _path_id(matter_id, "matter_id"), matter_data
        )

    # Tasks

    def list_tasks(
        self,
        account_id: str = "",
        matter_id: str = "",
        status: str = "",
        assigned_to_user_id: str = "",
        due_date_from: str = "",
        due_date_to: str = "",
        top: int = DEFAULT_TOP,
        skip: int = 0,
        order_by: str = "id asc",
    ) -> Any:
        if status:
            _validate(status, TASK_STATUSES, "status")
        params = self._odata(top=top, skip=skip, order_by=order_by)
        params.update(
            _compact(
                {
                    "account_id": account_id,
                    "matter_id": matter_id,
                    "status": status,
                    "assigned_to_user_id": assigned_to_user_id,
                    "due_date_from": due_date_from,
                    "due_date_to": due_date_to,
                }
            )
        )
        return self.get("/tasks", params=params)

    def get_task(self, task_id: str) -> Any:
        return self.get(f"/tasks/{_path_id(task_id, 'task_id')}")

    def create_task(
        self,
        subject: str,
        matter_id: str = "",
        account_id: str = "",
        due_date: str = "",
        priority: str = "Medium",
        notes: str = "",
        assigned_to_user_ids: list[str] | None = None,
    ) -> Any:
        _validate(priority, TASK_PRIORITIES, "priority")
        body = _compact(
            {
                "subject": subject,
                "matter_ref": _ref(matter_id) if matter_id else None,
                "account_ref": _ref(account_id) if account_id else None,
                "due_date": due_date,
                "priority": priority,
                "status": "NotCompleted",
                "notes": notes,
                "assigned_to_users": [
                    _ref(user_id) for user_id in (assigned_to_user_ids or [])
                ],
            }
        )
        return self.post("/tasks", body)

    def update_task(self, task_id: str, task_data: dict[str, Any]) -> Any:
        _check_record_fields(task_data, "task_data")
        if "priority" in task_data:
            _validate(str(task_data["priority"]), TASK_PRIORITIES, "priority")
        if "status" in task_data:
            _validate(str(task_data["status"]), TASK_STATUSES, "status")
        return self._merge_put("/tasks", _path_id(task_id, "task_id"), task_data)

    def complete_task(self, task_id: str) -> Any:
        return self.update_task(task_id, {"status": "Completed"})

    # Events

    def list_events(
        self,
        account_id: str = "",
        matter_id: str = "",
        date_from: str = "",
        date_to: str = "",
        assigned_to_user_id: str = "",
        top: int = DEFAULT_TOP,
        skip: int = 0,
        order_by: str = "id asc",
    ) -> Any:
        params = self._odata(top=top, skip=skip, order_by=order_by)
        params.update(
            _compact(
                {
                    "account_id": account_id,
                    "matter_id": matter_id,
                    "date_from": date_from,
                    "date_to": date_to,
                    "assigned_to_user_id": assigned_to_user_id,
                }
            )
        )
        return self.get("/events", params=params)

    def get_event(self, event_id: str) -> Any:
        return self.get(f"/events/{_path_id(event_id, 'event_id')}")

    def create_event(
        self,
        subject: str,
        start_date_time: str,
        end_date_time: str,
        is_all_day: bool = False,
        matter_id: str = "",
        account_id: str = "",
        location: str = "",
        notes: str = "",
    ) -> Any:
        body = _compact(
            {
                "subject": subject,
                "start_date_time": start_date_time,
                "end_date_time": end_date_time,
                "is_all_day": is_all_day,
                "matter_ref": _ref(matter_id) if matter_id else None,
                "account_ref": _ref(account_id) if account_id else None,
                "location": location,
                "notes": notes,
            }
        )
        return self.post("/events", body)

    def update_event(self, event_id: str, event_data: dict[str, Any]) -> Any:
        _check_record_fields(event_data, "event_data")
        return self._merge_put("/events", _path_id(event_id, "event_id"), event_data)

    # Notes

    def list_notes(
        self,
        account_id: str = "",
        matter_id: str = "",
        date_from: str = "",
        date_to: str = "",
        top: int = DEFAULT_TOP,
        skip: int = 0,
        order_by: str = "id asc",
    ) -> Any:
        params = self._odata(top=top, skip=skip, order_by=order_by)
        params.update(
            _compact(
                {
                    "account_id": account_id,
                    "matter_id": matter_id,
                    "date_from": date_from,
                    "date_to": date_to,
                }
            )
        )
        return self.get("/notes", params=params)

    def create_note(
        self, subject: str, note: str, matter_id: str = "", account_id: str = ""
    ) -> Any:
        body = _compact(
            {
                "subject": subject,
                "note": note,
                "matter_ref": _ref(matter_id) if matter_id else None,
                "account_ref": _ref(account_id) if account_id else None,
            }
        )
        return self.post("/notes", body)

    # Time entries and billing

    def list_time_entries(
        self,
        account_id: str = "",
        matter_id: str = "",
        user_id: str = "",
        date_from: str = "",
        date_to: str = "",
        top: int = DEFAULT_TOP,
        skip: int = 0,
        order_by: str = "id asc",
    ) -> Any:
        params = self._odata(top=top, skip=skip, order_by=order_by)
        params.update(
            _compact(
                {
                    "account_id": account_id,
                    "matter_id": matter_id,
                    "user_id": user_id,
                    "date_from": date_from,
                    "date_to": date_to,
                }
            )
        )
        return self.get("/timeentries", params=params)

    def create_time_entry(
        self,
        matter_id: str,
        date: str,
        hours: float,
        description: str,
        rate: float | None = None,
        is_billable: bool = True,
    ) -> Any:
        current_user = self.get_current_user()
        body = _compact(
            {
                "matter_ref": _ref(matter_id),
                "date": date,
                "hours": hours,
                "description": description,
                "rate": rate,
                "is_billable": is_billable,
                "billed_by_user_ref": _user_ref(current_user),
            }
        )
        return self.post("/timeentries", body)

    def list_expenses(
        self,
        account_id: str = "",
        matter_id: str = "",
        date_from: str = "",
        date_to: str = "",
        top: int = DEFAULT_TOP,
        skip: int = 0,
        order_by: str = "id asc",
    ) -> Any:
        params = self._odata(top=top, skip=skip, order_by=order_by)
        params.update(
            _compact(
                {
                    "account_id": account_id,
                    "matter_id": matter_id,
                    "date_from": date_from,
                    "date_to": date_to,
                }
            )
        )
        return self.get("/Expenses", params=params)

    def create_expense(
        self,
        matter_id: str,
        date: str,
        description: str,
        qty: float = 1.0,
        price: float = 0.0,
        is_billable: bool = True,
        expense_category_id: str = "",
    ) -> Any:
        body = _compact(
            {
                "matter_ref": _ref(matter_id),
                "date": date,
                "description": description,
                "qty": qty,
                "price": price,
                "amount": qty * price,
                "is_billable": is_billable,
                "expense_category_ref": _ref(expense_category_id)
                if expense_category_id
                else None,
            }
        )
        return self.post("/Expenses", body)

    def list_expense_categories(self) -> Any:
        return self.get("/ExpenseCategories")

    def list_flat_fees(
        self,
        account_id: str = "",
        matter_id: str = "",
        date_from: str = "",
        date_to: str = "",
        top: int = DEFAULT_TOP,
        skip: int = 0,
        order_by: str = "id asc",
    ) -> Any:
        params = self._odata(top=top, skip=skip, order_by=order_by)
        params.update(
            _compact(
                {
                    "account_id": account_id,
                    "matter_id": matter_id,
                    "date_from": date_from,
                    "date_to": date_to,
                }
            )
        )
        return self.get("/flatfees", params=params)

    def list_invoices(
        self,
        account_id: str = "",
        matter_id: str = "",
        date_from: str = "",
        date_to: str = "",
        top: int = DEFAULT_TOP,
        skip: int = 0,
        order_by: str = "id asc",
    ) -> Any:
        params = self._odata(top=top, skip=skip, order_by=order_by)
        params.update(
            _compact(
                {
                    "account_id": account_id,
                    "matter_id": matter_id,
                    "date_from": date_from,
                    "date_to": date_to,
                }
            )
        )
        return self.get("/invoices", params=params)

    def list_payments(
        self,
        account_id: str = "",
        matter_id: str = "",
        date_from: str = "",
        date_to: str = "",
        top: int = DEFAULT_TOP,
        skip: int = 0,
        order_by: str = "id asc",
    ) -> Any:
        params = self._odata(top=top, skip=skip, order_by=order_by)
        params.update(
            _compact(
                {
                    "account_id": account_id,
                    "matter_id": matter_id,
                    "date_from": date_from,
                    "date_to": date_to,
                }
            )
        )
        return self.get("/payments", params=params)

    # Activity and metadata

    def list_call_logs(
        self,
        account_id: str = "",
        matter_id: str = "",
        date_from: str = "",
        date_to: str = "",
        top: int = DEFAULT_TOP,
        skip: int = 0,
        order_by: str = "id asc",
    ) -> Any:
        params = self._odata(top=top, skip=skip, order_by=order_by)
        params.update(
            _compact(
                {
                    "account_id": account_id,
                    "matter_id": matter_id,
                    "date_from": date_from,
                    "date_to": date_to,
                }
            )
        )
        return self.get("/calllogs", params=params)

    def create_call_log(
        self,
        subject: str,
        matter_id: str = "",
        account_id: str = "",
        date: str = "",
        duration: float = 0.0,
        call_direction: str = "Inbound",
        notes: str = "",
    ) -> Any:
        _validate(call_direction, CALL_DIRECTIONS, "call_direction")
        body = _compact(
            {
                "subject": subject,
                "matter_ref": _ref(matter_id) if matter_id else None,
                "account_ref": _ref(account_id) if account_id else None,
                "date": date,
                "duration": duration,
                "call_direction": call_direction,
                "notes": notes,
            }
        )
        return self.post("/calllogs", body)

    def list_custom_fields(self, field_type: str) -> Any:
        _validate(field_type, CUSTOM_FIELD_TYPES, "field_type")
        return self.get(f"/customfields/{_path_id(field_type, 'field_type')}")

    def list_tags(self, tag_type: str) -> Any:
        _validate(tag_type, TAG_TYPES, "tag_type")
        return self.get(f"/tags/{_path_id(tag_type, 'tag_type')}")
