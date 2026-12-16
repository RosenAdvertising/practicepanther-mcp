"""Exercise the documented reads against synthetic PracticePanther pages."""

import asyncio
import json
from collections import Counter
from unittest.mock import Mock

import pytest
from mcp_types import CallToolResult, TextContent

from conftest import READ_SAMPLES
from practicepanther_mcp import server
from served_text import bind_citations, tool_schemas


def _call(name: str, args: dict[str, object]) -> CallToolResult:
    result = asyncio.run(server.mcp.call_tool(name, args))
    assert isinstance(result, CallToolResult), name
    return result


def _first_text(result: CallToolResult) -> str:
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


def test_annotation_effects_match_each_operation():
    counts = Counter()
    for tool in asyncio.run(server.mcp.list_tools()):
        read = tool.name.startswith(("get_", "list_"))
        create = tool.name.startswith("create_")
        overwrite = tool.name.startswith("update_") or tool.name == "complete_task"
        assert read or create or overwrite, tool.name
        assert "confirm" not in tool.input_schema["properties"]
        assert tool.annotations is not None, tool.name
        assert tool.annotations.model_dump(by_alias=True, exclude_unset=True) == {
            "readOnlyHint": read,
            "destructiveHint": overwrite,
            "idempotentHint": not create,
            "openWorldHint": True,
        }, tool.name
        assert (tool.name in READ_SAMPLES) == read
        counts["read" if read else "write"] += 1
    assert counts == {"read": 23, "write": 13}


def test_docket_pages_both_overdue_statuses_and_separates_due_today(offline_vendor):
    start = "2026-12-16T00:00:00+07:00"
    prompt = server.daily_docket_review("user-1", "2026-12-16")
    calls = bind_citations(prompt, tool_schemas(), "daily_docket_review")
    tasks = [args for name, args in calls if name == "list_tasks"]
    statuses = {"NotCompleted", "InProgress"}
    overdue = [args for args in tasks if "due_date_from" not in args]
    today = [args for args in tasks if "due_date_from" in args]
    for group in (overdue, today):
        assert len(group) == 2
        assert {args["status"] for args in group} == statuses
        for args in group:
            assert args["assigned_to_user_id"] is ...
            assert args["due_date_to"] is ...
            assert (args["top"], args["skip"]) == (200, 0)
    assert "strictly before" in prompt and "midnight" in prompt
    coverage = prompt.split("## Coverage")[1].split("## Output")[0]
    assert "skip" in coverage and "partial" in coverage and "short page" in coverage

    earlier = "2026-12-15T17:00:00+07:00"
    offline_vendor.collections["/tasks"] = [
        {"id": str(i), "status": "InProgress", "due_date": earlier} for i in range(201)
    ] + [
        {"id": "pending", "status": "NotCompleted", "due_date": earlier},
        {"id": "done", "status": "Completed", "due_date": earlier},
        {"id": "midnight", "status": "NotCompleted", "due_date": start},
        {
            "id": "later",
            "status": "InProgress",
            "due_date": "2026-12-16T11:00:00+07:00",
        },
    ]
    found = []
    for args in overdue:
        args.update(assigned_to_user_id="user-1", due_date_to=start)
        while True:
            result = _call("list_tasks", args)
            assert not result.is_error
            data = result.structured_content
            found.extend(row["id"] for row in data["result"] if row["due_date"] < start)
            meta = data["meta"]
            assert meta["returned"] == len(data["result"])
            assert meta["requested_limit"] == 200
            if meta["has_more"] is False:
                assert "next_skip" not in meta
                break
            assert args["skip"] == 0
            assert meta["has_more"] is None and meta["next_skip"] == 200
            args["skip"] = meta["next_skip"]

    assert len(found) == 202 and set(found) == {"pending"} | {
        str(i) for i in range(201)
    }
    assert not offline_vendor.mutations
    assert len(offline_vendor.requests) == 3
    for method, path, params in offline_vendor.requests:
        assert (method, path) == ("GET", "/tasks")
        assert params["assigned_to_user_id"] == "user-1"
        assert params["due_date_to"] == start and "due_date_from" not in params
        assert params["$orderby"] == "id asc" and params["$top"] == 200

    due_today = []
    for args in today:
        args.update(
            assigned_to_user_id="user-1",
            due_date_from=start,
            due_date_to="2026-12-16T23:59:59+07:00",
        )
        result = _call("list_tasks", args)
        assert not result.is_error
        due_today.extend(row["id"] for row in result.structured_content["result"])
    assert sorted(due_today) == ["later", "midnight"]
    assert not offline_vendor.mutations


def test_guide_overdue_calls_and_user_limit(offline_vendor):
    guide = server.workflow_guide_resource()
    calls = bind_citations(
        guide.split("### Overdue work")[1].split("###")[0], tool_schemas(), "overdue"
    )
    assert {args["status"] for name, args in calls if name == "list_tasks"} == {
        "NotCompleted",
        "InProgress",
    }
    for text in (guide, server.mcp.instructions):
        assert text
        assert "up to 100 users" in text and "list_users" in text
        assert "default 50" in text and "maximum 200" in text
    users = [{"id": str(i)} for i in range(101)]
    offline_vendor.collections["/users"] = users
    assert json.loads(server.users_resource()) == users[:100]
    rest = _call("list_users", {"skip": 100})
    assert rest.structured_content == {
        "result": users[100:],
        "meta": {"returned": 1, "requested_limit": 50, "has_more": False},
    }
    assert not offline_vendor.mutations


@pytest.mark.parametrize(
    "name", [name for name in READ_SAMPLES if name.startswith("list_")]
)
def test_list_metadata_and_original_content(name, offline_vendor):
    args = READ_SAMPLES[name]
    result = _call(name, args)
    assert not result.is_error
    assert result.structured_content["result"] == [json.loads(_first_text(result))]
    assert result.structured_content["meta"] == {
        "returned": 1,
        "requested_limit": args.get("top"),
        "has_more": False if "top" in args else None,
    }
    assert not offline_vendor.mutations


@pytest.mark.parametrize("total", [1, 2])
def test_list_preserves_vendor_envelope(monkeypatch, total):
    payload = {"items": [{"id": "task-1"}], "totalCount": total, "totalPages": total}
    mock = Mock()
    mock.list_tasks.return_value = payload
    monkeypatch.setattr(server, "_client", lambda: mock)
    result = _call("list_tasks", {"top": 1})
    assert result.structured_content["meta"]["has_more"] is (total > 1)
    assert ("next_skip" in result.structured_content["meta"]) == (total > 1)
    assert result.structured_content["result"] == payload
    assert result.structured_content["meta"]["returned"] == 1
    assert json.loads(_first_text(result)) == payload


@pytest.mark.parametrize(
    "kind", ["account", "matter", "task", "event", "primary_contact"]
)
def test_reserved_id_rejected_before_request(kind, offline_vendor):
    args: dict[str, object]
    if kind == "primary_contact":
        name = "create_account"
        field = kind
        args = {"display_name": "Example"}
    else:
        name = f"update_{kind}"
        field = f"{kind}_data"
        args = {f"{kind}_id": "example-1"}
    args[field] = {"id": "other-2"}
    result = _call(name, args)
    assert result.is_error
    assert f"VALIDATION_ERROR: Invalid argument '{field}'" in _first_text(result)
    assert not offline_vendor.requests
