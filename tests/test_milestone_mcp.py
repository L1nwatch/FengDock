"""Exercise milestone writes through the authenticated MCP HTTP endpoint."""

import json

import httpx
import pytest
from httpx import AsyncClient
from starlette.testclient import TestClient

from test_mcp_server import _load_mcp_app


@pytest.fixture
def milestone_mcp(tmp_path, monkeypatch):
    module = _load_mcp_app(tmp_path, monkeypatch)
    requests = []
    saved = {
        "id": 42, "title": "Launch checkpoint", "milestone_at": "2026-12-20T09:00",
        "location": "Toronto", "notes": "Review readiness", "updated_at": "2026-12-06T15:00:00Z",
        "epic_keys": ["EPIC-1"], "task_ids": ["task-1"], "scrum_ids": ["7"],
        "summary": {"epics": 1, "tasks": 1, "scrums": 1},
        "epics": [{"epic_key": "EPIC-1", "name": "Launch", "status": "Open", "priority": "P1"}],
        "tasks": [{"task_id": "task-1", "list_id": "inbox", "title": "Prepare launch", "status": "notStarted", "due_datetime": None}],
        "scrums": [{"id": 7, "name": "Launch Sprint", "status": "active", "start_date": "2026-12-14", "end_date": "2026-12-20"}],
    }

    def trigger_api(request):
        requests.append(request)
        return httpx.Response(200, json={"ok": True} if request.method == "DELETE" else saved)

    transport = httpx.MockTransport(trigger_api)
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: AsyncClient(transport=transport, **kwargs))
    read = module.provider._issue_tokens("test", ["fengdock:read"], "owner", module.provider.resource_url)
    write = module.provider._issue_tokens("test", module.provider.scopes, "owner", module.provider.resource_url)

    with TestClient(module.app, base_url="https://watch0.top") as client:
        def call(name, arguments, *, read_only=False):
            token = read if read_only else write
            response = client.post(
                "/mcp",
                headers={"Authorization": f"Bearer {token.access_token}", "Accept": "application/json, text/event-stream"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
            )
            assert response.status_code == 200, response.text
            return response.json()["result"]

        yield module, call, requests, saved


def test_milestone_writes_require_write_scope(milestone_mcp):
    _, call, requests, _ = milestone_mcp
    for name, args in (
        ("create_milestone", {"title": "Launch"}),
        ("update_milestone", {"milestone_id": 42, "changes": {"notes": "Ready"}}),
        ("delete_milestone", {"milestone_id": 42}),
    ):
        result = call(name, args, read_only=True)
        assert result["isError"] and "fengdock:write" in result["content"][0]["text"]
    assert requests == []


@pytest.mark.parametrize("name,args", [
    ("create_milestone", {"title": "   "}),
    ("create_milestone", {"title": 123}),
    ("create_milestone", {"title": "Launch", "milestone_at": "20261220"}),
    ("create_milestone", {"title": "Launch", "milestone_at": "2026-02-30T09:00"}),
    ("create_milestone", {"title": "Launch", "milestone_at": "2026-12-20T25:00"}),
    ("create_milestone", {"title": "Launch", "milestone_at": "2026-12-20T09:00+05:60"}),
    ("create_milestone", {"title": "Launch", "epic_keys": [""]}),
    ("create_milestone", {"title": "Launch", "task_ids": [123]}),
    ("create_milestone", {"title": "Launch", "scrum_ids": ["abc"]}),
    ("create_milestone", {"title": "Launch", "scrum_ids": ["0"]}),
    ("create_milestone", {"title": "Launch", "scrum_ids": ["9223372036854775808"]}),
    ("update_milestone", {"milestone_id": 42, "changes": {}}),
    ("update_milestone", {"milestone_id": 42, "changes": {"title": None}}),
    ("update_milestone", {"milestone_id": 42, "changes": {"title": " "}}),
    ("update_milestone", {"milestone_id": 42, "changes": {"unknown": "field"}}),
    ("update_milestone", {"milestone_id": 42, "changes": {"milestone_at": "2026-13-20"}}),
    ("update_milestone", {"milestone_id": 42, "changes": {"notes": 123}}),
    ("update_milestone", {"milestone_id": 42, "changes": {"scrum_ids": ["-1"]}}),
    ("update_milestone", {"milestone_id": 0, "changes": {"notes": "Ready"}}),
    ("delete_milestone", {"milestone_id": -1}),
    ("delete_milestone", {"milestone_id": True}),
    ("delete_milestone", {"milestone_id": "42"}),
])
def test_invalid_milestone_input_never_reaches_backend(milestone_mcp, name, args):
    _, call, requests, _ = milestone_mcp
    assert call(name, args)["isError"]
    assert requests == []


def test_milestone_writes_preserve_patch_semantics_and_return_saved_records(milestone_mcp):
    _, call, requests, saved = milestone_mcp
    payload = {key: saved[key] for key in ("title", "milestone_at", "location", "notes", "epic_keys", "task_ids", "scrum_ids")}
    created = call("create_milestone", {**payload, "title": " Launch checkpoint "})
    assert not created.get("isError"), created
    assert created["structuredContent"] == saved
    assert (requests[-1].method, requests[-1].url.path) == ("POST", "/api/milestones")
    assert json.loads(requests[-1].content) == payload

    # A metadata-only edit must not erase the date or any existing links.
    changed = call("update_milestone", {"milestone_id": 42, "changes": {"notes": "Ready"}})
    assert not changed.get("isError"), changed
    assert changed["structuredContent"] == saved
    assert (requests[-1].method, requests[-1].url.path) == ("PATCH", "/api/milestones/42")
    assert json.loads(requests[-1].content) == {"notes": "Ready"}

    changes = {"milestone_at": None, "location": None, "notes": None, "task_ids": [], "epic_keys": None, "scrum_ids": ["8"]}
    result = call("update_milestone", {"milestone_id": 42, "changes": changes})
    assert not result.get("isError"), result
    assert json.loads(requests[-1].content) == changes

    deleted = call("delete_milestone", {"milestone_id": 42})
    assert not deleted.get("isError"), deleted
    assert deleted["structuredContent"] == {"ok": True}
    assert (requests[-1].method, requests[-1].url.path, requests[-1].content) == ("DELETE", "/api/milestones/42", b"")
    assert len(requests) == 4


@pytest.mark.parametrize("milestone_at", [
    "2026-12-20", "2026-12-20T09:00", "2026-12-20T09:00:30.123456",
    "2026-12-20T09:00:00-05:00", "2026-12-20T14:00:00Z",
])
def test_milestone_time_is_forwarded_without_timezone_conversion(milestone_mcp, milestone_at):
    _, call, requests, _ = milestone_mcp
    result = call("create_milestone", {"title": "Launch", "milestone_at": milestone_at})
    assert not result.get("isError"), result
    assert json.loads(requests[-1].content) == {
        "title": "Launch", "milestone_at": milestone_at, "location": None, "notes": None,
        "epic_keys": [], "task_ids": [], "scrum_ids": [],
    }


@pytest.mark.parametrize("status,detail", [
    (400, "Milestone title is required"),
    (404, "Milestone not found"),
    (409, "Conflicting milestone update"),
    (422, [{"loc": ["body", "title"], "msg": "Field required"}]),
])
def test_milestone_backend_rejection_is_reported_without_retry(milestone_mcp, monkeypatch, status, detail):
    module, call, requests, _ = milestone_mcp

    def reject(request):
        requests.append(request)
        return httpx.Response(status, json={"detail": detail})

    transport = httpx.MockTransport(reject)
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: AsyncClient(transport=transport, **kwargs))
    result = call("update_milestone", {"milestone_id": 42, "changes": {"notes": "Ready"}})
    assert result["isError"]
    text = result["content"][0]["text"]
    assert str(status) in text
    assert (detail if isinstance(detail, str) else "body.title: Field required") in text
    assert len(requests) == 1


@pytest.mark.parametrize("failure", ["timeout", "server_error", "invalid_json"])
def test_uncertain_milestone_write_points_to_verification_without_retry(milestone_mcp, monkeypatch, failure):
    module, call, requests, _ = milestone_mcp

    def fail(request):
        requests.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("Network interrupted", request=request)
        if failure == "server_error":
            return httpx.Response(500, text="Internal failure")
        return httpx.Response(200, text="Invalid response")

    transport = httpx.MockTransport(fail)
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: AsyncClient(transport=transport, **kwargs))
    result = call("create_milestone", {"title": "Launch"})
    assert result["isError"] and "Check list_milestones before retrying" in result["content"][0]["text"]
    assert len(requests) == 1
