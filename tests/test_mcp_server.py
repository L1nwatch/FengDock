from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib
import json
import sys
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from starlette.testclient import TestClient

from mcp.server.fastmcp.exceptions import ToolError


def _load_mcp_app(tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_AUTH_DATABASE", str(tmp_path / "mcp-auth.sqlite3"))
    monkeypatch.setenv("MCP_AUTH_USERNAME", "test-user")
    monkeypatch.setenv("MCP_AUTH_PASSWORD", "test-password")
    monkeypatch.setenv("MCP_PUBLIC_URL", "https://watch0.top")
    monkeypatch.setenv(
        "CONCLUSION_DATABASE_PATH",
        str(tmp_path / "conclusion.sqlite3"),
    )
    sys.modules.pop("app.mcp_server", None)
    sys.modules.pop("app.mcp_auth", None)
    return importlib.import_module("app.mcp_server")


def test_mcp_requires_oauth_and_advertises_tool_side_effects(tmp_path, monkeypatch):
    module = _load_mcp_app(tmp_path, monkeypatch)
    with TestClient(module.app, base_url="https://watch0.top") as client:
        metadata = client.get("/.well-known/oauth-protected-resource/mcp")
        assert metadata.status_code == 200
        assert metadata.json()["resource"] == "https://watch0.top/mcp"
        assert metadata.json()["scopes_supported"] == [
            "fengdock:read",
            "fengdock:write",
        ]

        unauthorized = client.post(
            "/mcp",
            headers={"Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
        assert unauthorized.status_code == 401
        assert "resource_metadata=" in unauthorized.headers["www-authenticate"]

    tools = module.mcp._tool_manager.list_tools()
    assert tools
    by_name = {tool.name: tool for tool in tools}
    write_names = {
        "record_portfolio_trade",
        "create_todo",
        "update_todo",
        "complete_todo",
        "create_milestone",
        "update_milestone",
        "delete_milestone",
        "create_conclusion",
        "update_conclusion",
        "create_decision_model",
        "update_decision_model",
        "create_decision",
        "update_decision",
        "update_decision_tree",
        "delete_decision",
        "create_scrum",
        "update_scrum",
        "manage_scrum_items",
    }
    assert "delete_decision_model" not in by_name
    assert {name for name, tool in by_name.items() if not tool.annotations.readOnlyHint} == write_names
    assert all(
        tool.annotations and tool.annotations.readOnlyHint is True
        for name, tool in by_name.items()
        if name not in write_names
    )
    assert by_name["record_portfolio_trade"].annotations.idempotentHint is True
    assert {tool.name for tool in tools if tool.annotations.destructiveHint} == {
        "record_portfolio_trade",
        "manage_scrum_items", "update_decision_tree", "delete_decision", "delete_milestone",
    }


def test_oauth_pkce_flow_issues_access_and_refresh_tokens(tmp_path, monkeypatch):
    module = _load_mcp_app(tmp_path, monkeypatch)
    verifier = "v" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    redirect_uri = "https://chatgpt.com/aip/oauth/callback"

    with TestClient(module.app, base_url="https://watch0.top", follow_redirects=False) as client:
        registration = client.post(
            "/register",
            json={
                "redirect_uris": [redirect_uri],
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "scope": "fengdock:read fengdock:write",
                "client_name": "ChatGPT test",
            },
        )
        assert registration.status_code == 201
        client_id = registration.json()["client_id"]

        authorization = client.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "scope": "fengdock:read fengdock:write",
                "state": "client-state",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": "https://watch0.top/mcp",
            },
        )
        assert authorization.status_code == 302
        nonce = parse_qs(urlparse(authorization.headers["location"]).query)["nonce"][0]

        login_page = client.get(f"/login?nonce={nonce}")
        assert login_page.status_code == 200
        assert 'name="password"' in login_page.text
        assert 'name="username"' not in login_page.text
        assert "Authorize read access and writes to TriggerToDo, Scrum, Fire Portfolio, and Conclusion" in login_page.text
        assert "form-action 'self' https://chatgpt.com" in login_page.headers["content-security-policy"]

        login = client.post(
            "/login/callback",
            data={"nonce": nonce, "password": "test-password"},
        )
        assert login.status_code == 302
        callback = urlparse(login.headers["location"])
        callback_query = parse_qs(callback.query)
        assert callback_query["state"] == ["client-state"]

        token = client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": callback_query["code"][0],
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
                "resource": "https://watch0.top/mcp",
            },
        )
        assert token.status_code == 200, token.text
        payload = token.json()
        assert payload["token_type"] == "Bearer"
        assert payload["access_token"]
        assert payload["refresh_token"]
        assert payload["scope"] == "fengdock:read fengdock:write"

        authorized = client.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {payload['access_token']}",
                "Accept": "application/json, text/event-stream",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            },
        )
        assert authorized.status_code == 200, authorized.text
        assert authorized.json()["result"]["serverInfo"]["name"] == "FengDock"

        listed = client.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {payload['access_token']}",
                "Accept": "application/json, text/event-stream",
            },
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert listed.status_code == 200, listed.text
        tools = listed.json()["result"]["tools"]
        assert len(tools) == 37
        assert {tool["name"] for tool in tools} >= {
            "list_exercise_completions",
            "search_todos",
            "create_todo",
            "update_todo",
            "complete_todo",
            "create_milestone",
            "update_milestone",
            "delete_milestone",
            "get_finance_overview",
            "get_portfolio",
            "record_portfolio_trade",
            "search_conclusions",
            "create_conclusion",
            "update_conclusion",
            "list_decision_models",
            "update_decision_model",
            "list_decisions",
            "get_decision",
            "create_decision",
            "update_decision",
            "update_decision_tree",
            "delete_decision",
            "create_scrum",
            "update_scrum",
            "manage_scrum_items",
        }
        schemas = {tool["name"]: tool["inputSchema"]["properties"] for tool in tools}
        assert schemas["create_todo"]["due_at"]["anyOf"][0]["format"] == "date-time"
        assert schemas["create_todo"]["recurrence_interval"]["anyOf"][0]["minimum"] == 1
        assert set(schemas["complete_todo"]) == {"list_id", "task_id"}
        for name in ("update_todo", "complete_todo"):
            assert "maxLength" not in schemas[name]["list_id"]
            assert "maxLength" not in schemas[name]["task_id"]
        assert schemas["update_todo"]["changes"]["$ref"] == "#/$defs/TodoChanges"
        assert schemas["update_milestone"]["changes"]["$ref"] == "#/$defs/MilestoneChanges"
        assert schemas["delete_milestone"]["milestone_id"]["minimum"] == 1
        assert schemas["create_scrum"]["start_date"]["format"] == "date"
        assert schemas["manage_scrum_items"]["operations"]["maxItems"] == 100
        assert set(schemas["manage_scrum_items"]["operations"]["items"]["discriminator"]["mapping"]) == {
            "add", "create", "update", "remove", "move",
        }
        assert schemas["list_scrums"]["status"]["default"] == "active"
        assert schemas["list_scrums"]["include_tasks"]["default"] is False
        assert schemas["list_scrums"]["limit"]["default"] == 5
        assert schemas["search_todos"]["include_details"]["default"] is False
        assert schemas["get_finance_overview"]["months_limit"]["default"] == 1
        assert schemas["record_portfolio_trade"]["dry_run"]["default"] is True
        trade = next(tool for tool in tools if tool["name"] == "record_portfolio_trade")
        assert {"holding_name", "cash_name"} <= set(trade["inputSchema"]["required"])
        assert "account_id" not in schemas["record_portfolio_trade"]
        assert "symbol" not in trade["inputSchema"]["required"]
        assert schemas["get_investments"]["snapshot_limit"]["default"] == 1
        assert schemas["list_conclusions"]["limit"]["default"] == 50
        assert "delete_decision_model" not in schemas


def test_scrum_mcp_writes_validate_arguments_forward_to_api_and_require_write_scope(tmp_path, monkeypatch):
    module = _load_mcp_app(tmp_path, monkeypatch)
    state = {
        "id": 1,
        "name": "Next Sprint",
        "goal": "Ship the backlog",
        "start_date": "2026-11-16",
        "end_date": "2026-11-20",
        "target_points": 0,
        "status": "draft",
        "completed_at": None,
        "updated_at": "2026-11-11T10:00:00Z",
        "summary": {
            "items": 0, "points": 0, "done_points": 0,
            "points_by_status": {}, "count_by_status": {}, "added_after_start": 0,
        },
        "items": [],
    }
    requests = []

    def trigger_api(request):
        body = json.loads(request.content)
        requests.append((request.method, request.url.path, body))
        if request.url.path.endswith("/items"):
            return httpx.Response(409, json={"detail": "operations[0]: Task is already in Scrum 1"})
        return httpx.Response(200, json=state)

    original_client = httpx.AsyncClient
    transport = httpx.MockTransport(trigger_api)
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: original_client(transport=transport, **kwargs))

    arguments = {
        "create_scrum": {
            "name": " Next Sprint ", "start_date": "2026-11-16", "end_date": "2026-11-20",
            "goal": "Ship the backlog",
        },
        "update_scrum": {"scrum_id": 1, "changes": {"goal": None, "end_date": "2026-11-21"}},
        "manage_scrum_items": {
            "scrum_id": 1, "operations": [{"action": "add", "list_id": "inbox", "task_id": "task-1"}],
        },
    }
    read_token = module.provider._issue_tokens("test", ["fengdock:read"], "owner", module.provider.resource_url)
    write_token = module.provider._issue_tokens("test", module.provider.scopes, "owner", module.provider.resource_url)
    with TestClient(module.app, base_url="https://watch0.top") as client:
        def call(name, args, token=write_token):
            response = client.post(
                "/mcp",
                headers={"Authorization": f"Bearer {token.access_token}", "Accept": "application/json, text/event-stream"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
            )
            assert response.status_code == 200, response.text
            return response.json()["result"]

        for name, args in arguments.items():
            error = call(name, args, read_token)
            assert error["isError"] and "fengdock:write" in error["content"][0]["text"]
        assert call("create_scrum", {**arguments["create_scrum"], "start_date": "20261116"})["isError"]
        assert call("update_scrum", {"scrum_id": 1, "changes": {"status": None}})["isError"]
        assert call("manage_scrum_items", {
            "scrum_id": 1, "operations": [{"action": "create", "title": "Story", "points": -1}],
        })["isError"]
        assert call("manage_scrum_items", {
            "scrum_id": 1, "operations": [{"action": "move", "item_id": 1}],
        })["isError"]
        assert requests == []

        assert call("create_scrum", arguments["create_scrum"])["structuredContent"]["id"] == 1
        assert call("update_scrum", arguments["update_scrum"])["structuredContent"]["id"] == 1
        error = call("manage_scrum_items", arguments["manage_scrum_items"])
        assert error["isError"] and "operations[0]: Task is already in Scrum 1" in error["content"][0]["text"]
        assert requests == [
            ("POST", "/api/scrums", {**arguments["create_scrum"], "name": "Next Sprint", "status": "draft"}),
            ("PATCH", "/api/scrums/1", {"goal": None, "end_date": "2026-11-21"}),
            (
                "POST", "/internal/scrums/1/items",
                {"operations": arguments["manage_scrum_items"]["operations"], "destination_scrum_id": None},
            ),
        ]


def test_conclusion_writes_require_write_scope(tmp_path, monkeypatch):
    module = _load_mcp_app(tmp_path, monkeypatch)
    monkeypatch.setattr(
        module,
        "get_access_token",
        lambda: SimpleNamespace(scopes=["fengdock:read"]),
    )

    def attempt_write():
        with pytest.raises(ToolError, match="fengdock:write"):
            asyncio.run(
                module.create_conclusion(
                    title="Blocked write",
                    question="Should this be written?",
                    conclusion="No.",
                    reason="The token is read-only.",
                    category="Test",
                    confidence="High",
                )
            )

    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(attempt_write).result()


def test_conclusion_mcp_tools_support_search_analysis_and_safe_writes(tmp_path, monkeypatch):
    module = _load_mcp_app(tmp_path, monkeypatch)

    async def scenario():
        created = await module.create_conclusion(
            title="Keep an emergency fund",
            question="Should emergency cash be invested?",
            conclusion="Keep six months of expenses liquid.",
            reason="Availability matters more than maximizing return.",
            category="Finance",
            confidence="High",
            tags=["Emergency Fund", "Safety"],
        )
        assert created["id"] == 1
        assert created["decisionAnalysis"] == {"version": 1, "models": []}

        listed = await module.list_conclusions(limit=10)
        assert listed["count"] == 1
        searched = await module.search_conclusions(
            query="liquid",
            category="finance",
            tag="emergency fund",
            limit=10,
        )
        assert searched["items"] == [created]
        assert await module.get_conclusion(conclusion_id=1) == created

        models = await module.list_decision_models()
        assert models["count"] == 7
        assert list(models["models"]) == [
            "precedent-review",
            "munger-checklist",
            "scenario-range",
            "time-horizons",
            "inversion",
            "inaction-value",
            "reversibility",
        ]
        assert set(models["models"]["time-horizons"]) == {"name", "explanation"}
        assert "versions" not in models
        assert models["updatedAt"]["time-horizons"]
        assert "every model" in models["usage"]
        reversibility = await module.get_decision_model(model_id="reversibility")
        assert reversibility == {
            "modelId": "reversibility",
            "updatedAt": models["updatedAt"]["reversibility"],
            "model": {
                "name": "可逆性判断",
                "explanation": models["models"]["reversibility"]["explanation"],
            },
        }

        updated = await module.update_conclusion(
            conclusion_id=1,
            expected_updated_at=created["updatedAt"],
            conclusion="Keep six months of expenses liquid and separate.",
        )
        assert updated["conclusion"].endswith("and separate.")

        custom = await module.create_decision_model(
            model_id="constraint-check",
            name="约束检查",
            explanation="检查必须满足的硬约束，并找出最先限制结果的瓶颈。",
        )
        assert custom == {
            "modelId": "constraint-check",
            "updatedAt": custom["updatedAt"],
            "model": {
                "name": "约束检查",
                "explanation": "检查必须满足的硬约束，并找出最先限制结果的瓶颈。",
            },
        }
        updated_model = await module.update_decision_model(
            model_id="constraint-check",
            expected_updated_at=custom["updatedAt"],
            name="关键约束检查",
            explanation="确认硬约束，并找出真正限制结果的瓶颈。",
        )
        assert updated_model == {
            "modelId": "constraint-check",
            "updatedAt": updated_model["updatedAt"],
            "model": {
                "name": "关键约束检查",
                "explanation": "确认硬约束，并找出真正限制结果的瓶颈。",
            },
        }
        assert updated_model["updatedAt"] != custom["updatedAt"]
        with pytest.raises(ToolError, match="currentUpdatedAt="):
            await module.update_decision_model(
                model_id="constraint-check",
                expected_updated_at=custom["updatedAt"],
                name="过期修改",
                explanation="这次更新应该失败。",
            )

        with pytest.raises(ToolError, match="currentUpdatedAt"):
            await module.update_conclusion(
                conclusion_id=1,
                expected_updated_at=created["updatedAt"],
                conclusion="Overwrite a newer decision.",
            )

    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(asyncio.run, scenario()).result()


def test_finance_results_default_to_latest_month_and_bounded_entries(tmp_path, monkeypatch):
    module = _load_mcp_app(tmp_path, monkeypatch)
    state = {
        "months": [{"label": "2026-07"}, {"label": "2026-06"}],
        "ledger": [
            {"date": "2026-07-03", "amount": -3},
            {"date": "2026-07-02", "amount": -2},
            {"date": "2026-06-01", "amount": -1},
        ],
        "forecast": [{"year": 2027}, {"year": 2028}],
    }
    result = module._limit_finance_state(
        state,
        month=None,
        months_limit=1,
        ledger_start_date=None,
        ledger_end_date=None,
        ledger_limit=1,
        include_forecast=False,
        forecast_limit=25,
    )
    assert result["months"] == [{"label": "2026-07"}]
    assert result["ledger"] == [{"date": "2026-07-03", "amount": -3}]
    assert result["forecast"] == []
    assert result["resultInfo"]["matchingLedgerEntries"] == 2


def test_snapshot_results_support_dates_and_limits(tmp_path, monkeypatch):
    module = _load_mcp_app(tmp_path, monkeypatch)
    state = {
        "snapshots": [
            {"date": "2026-07-03", "items": [{"id": "a"}, {"id": "b"}]},
            {"date": "2026-06-01", "items": [{"id": "c"}]},
        ]
    }
    result = module._limit_snapshot_state(
        state,
        snapshot_date=None,
        start_date="2026-07-01",
        end_date=None,
        snapshot_limit=1,
        items_per_snapshot=1,
    )
    assert result["resultInfo"] == {
        "availableSnapshots": 2,
        "matchingSnapshots": 1,
        "returnedSnapshots": 1,
    }
    assert result["snapshots"][0]["items"] == [{"id": "a"}]
    assert result["snapshots"][0]["resultInfo"] == {"availableItems": 2, "returnedItems": 1}


def test_trigger_tools_default_to_bounded_summaries(tmp_path, monkeypatch):
    module = _load_mcp_app(tmp_path, monkeypatch)
    monkeypatch.setattr(
        module,
        "_read_todo_lists",
        lambda: {
            "count": 2,
            "items": [
                {"id": "list-1", "displayName": "Work"},
                {"id": "list-2", "displayName": "Home"},
            ],
        },
    )
    responses = {
        "/api/todo/cache/tasks": {
            "items": [
                {
                    "listId": "list-1",
                    "taskId": "task-1",
                    "title": "Ship MCP",
                    "bodyContent": "private details",
                    "recurrenceJson": "{}",
                    "status": "notStarted",
                }
            ]
        },
        "/api/triggers": {"items": [{"id": 1, "enabled": True}, {"id": 2, "enabled": False}]},
        "/api/events": {"items": [{"id": 1, "is_active": True}, {"id": 2, "is_active": False}]},
        "/api/epics": {"items": [{"id": 1, "status": "active"}, {"id": 2, "status": "completed"}]},
        "/api/milestones": {
            "items": [
                {
                    "id": 1,
                    "milestone_at": "2026-07-20",
                    "summary": {"epics": 1, "tasks": 1, "scrums": 1},
                    "epic_keys": ["EPIC-1"],
                    "task_ids": ["task-1"],
                    "scrum_ids": ["1"],
                    "epics": [{"epic_key": "EPIC-1"}],
                    "tasks": [{"task_id": "task-1"}],
                    "scrums": [{"id": 1}],
                }
            ]
        },
        "/api/scrums/active": {
            "item": {
                "id": 1,
                "status": "active",
                "summary": {"items": 2},
                "items": [{"id": 1}, {"id": 2}],
            }
        },
        "/api/scrums": {
            "items": [
                {
                    "id": 1,
                    "status": "active",
                    "summary": {"items": 2},
                    "items": [{"id": 1}, {"id": 2}],
                }
            ]
        },
        "/api/routines/checks": {"items": [{"id": 1}, {"id": 2}]},
    }

    async def fake_get_json(_base_url, path, params=None):
        return responses[path]

    monkeypatch.setattr(module, "_get_json", fake_get_json)

    async def scenario():
        lists = await module.list_todo_lists(query="work", limit=10)
        assert lists["items"] == [{"id": "list-1", "displayName": "Work"}]

        tasks = await module.search_todos(
            query=None,
            pool=None,
            workflow_status=None,
            task_status=None,
            list_id=None,
            include_details=False,
            body_max_chars=1000,
            limit=50,
        )
        assert "bodyContent" not in tasks["items"][0]
        assert "recurrenceJson" not in tasks["items"][0]

        rules = await module.list_trigger_rules(enabled_only=True, limit=50)
        assert [item["id"] for item in rules["items"]] == [1]
        events = await module.list_trigger_events(active_only=True, limit=50)
        assert [item["id"] for item in events["items"]] == [1]
        epics = await module.list_epics(include_completed=False, limit=50)
        assert [item["id"] for item in epics["items"]] == [1]

        milestones = await module.list_milestones(
            start_date="2026-07-01",
            end_date="2026-07-31",
            include_links=False,
            links_per_milestone=50,
            limit=20,
        )
        assert milestones["items"][0]["summary"] == {"epics": 1, "tasks": 1, "scrums": 1}
        assert "tasks" not in milestones["items"][0]

        scrums = await module.list_scrums(
            status="active", scrum_id=None, include_tasks=False, limit=5, task_limit=100
        )
        assert scrums["returned"] == 1
        assert "items" not in scrums["items"][0]
        detail = await module.list_scrums(
            status="all", scrum_id=1, include_tasks=True, limit=5, task_limit=1
        )
        assert detail["items"][0]["items"] == [{"id": 1}]
        assert detail["items"][0]["taskResultInfo"]["truncated"] is True
        with pytest.raises(ToolError, match="requires scrum_id"):
            await module.list_scrums(
                status="all", scrum_id=None, include_tasks=True, limit=5, task_limit=100
            )

        routines = await module.list_routine_checks(
            start_date="2026-07-01", end_date="2026-07-31", limit=1
        )
        assert routines["returned"] == 1
        assert routines["truncated"] is True

    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(asyncio.run, scenario()).result()


def test_todo_mcp_validates_scope_arguments_and_rest_mapping(tmp_path, monkeypatch):
    module = _load_mcp_app(tmp_path, monkeypatch)
    requests = []
    task = {
        "id": "task-1", "listId": "local-list-inbox", "title": "增肌实验 12 周复盘",
        "body": {"contentType": "text", "content": "检查训练进展"},
        "dueDateTime": {"dateTime": "2027-02-09T00:00:00Z", "timeZone": "America/Toronto"},
        "importance": "normal", "status": "notStarted", "recurrence": None,
        "extensions": [{
            "extensionName": "com.triggertodo.meta", "source": "triggertodo",
            "triggerRef": "date", "wfStatus": "wait-for-trigger",
        }],
    }
    args = {
        "title": task["title"], "description": task["body"]["content"],
        "due_at": "2027-02-08T19:00:00-05:00", "timezone": "America/Toronto", "trigger_type": "date",
    }
    ids = {"list_id": "local-list-inbox", "task_id": "task-1"}

    def trigger_api(request):
        requests.append(request)
        if "/missing/" in request.url.path:
            return httpx.Response(404, json={"detail": "List missing not found"})
        if "/missing-task" in request.url.path:
            return httpx.Response(404, json={"detail": "Task not found in the specified list"})
        if request.headers.get("Idempotency-Key") == "timed-out-request":
            raise httpx.ReadTimeout("Network interrupted", request=request)
        if request.url.path.endswith("/complete"):
            return httpx.Response(200, json={**task, "status": "completed", "alreadyCompleted": False, "nextTask": None})
        if request.method == "PATCH":
            return httpx.Response(200, json={**task, "body": {"content": ""}})
        return httpx.Response(200, json=task)

    original_client = httpx.AsyncClient
    transport = httpx.MockTransport(trigger_api)
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: original_client(transport=transport, **kwargs))

    read_token = module.provider._issue_tokens("test", ["fengdock:read"], "owner", module.provider.resource_url)
    write_token = module.provider._issue_tokens("test", module.provider.scopes, "owner", module.provider.resource_url)
    with TestClient(module.app, base_url="https://watch0.top") as client:
        def call(name, arguments, token=write_token):
            response = client.post(
                "/mcp",
                headers={"Authorization": f"Bearer {token.access_token}", "Accept": "application/json, text/event-stream"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
            )
            assert response.status_code == 200, response.text
            return response.json()["result"]

        for name, arguments in {
            "create_todo": args,
            "update_todo": {**ids, "changes": {"title": "Updated"}},
            "complete_todo": ids,
        }.items():
            result = call(name, arguments, read_token)
            assert result["isError"] and "fengdock:write" in result["content"][0]["text"]

        for invalid_args in (
            {"title": "  "},
            {"title": 123},
            {"due_at": None},
            {"due_at": "2027-02-08T19:00:00"},
            {"due_at": "2027-02-30T19:00:00-05:00"},
            {"due_at": "2027-02-08T19:00:00-05:60"},
            {"timezone": "Mars/Olympus"},
            {"trigger_type": "date:fortnightly"},
            {"recurrence_interval": 0},
            {"recurrence_interval": "2", "trigger_type": "date:weekly"},
            {"recurrence_interval": True, "trigger_type": "date:weekly"},
            {"recurrence_interval": 2},
            {"priority": "urgent"},
            {"list_id": "../other"},
        ):
            assert call("create_todo", {**args, **invalid_args})["isError"], invalid_args

        for changes in ({}, {"title": None}, {"task_status": None}, {"trigger_ref": "date"}, {"recurrence_interval": -1}):
            assert call("update_todo", {**ids, "changes": changes})["isError"], changes
        assert requests == []

        created = call("create_todo", {**args, "idempotency_key": "test-create"})["structuredContent"]
        assert created["task_id"] == "task-1" and created["list_id"] == "local-list-inbox"
        assert created["workflow_status"] == "wait-for-trigger"
        assert created["due_at"] == "2027-02-09T00:00:00Z" and created["trigger_ref"] == "date"
        assert requests[-1].url.path == "/api/todo/lists/local-list-inbox/tasks"
        assert requests[-1].headers["Idempotency-Key"] == "test-create"
        assert json.loads(requests[-1].content) == {
            "title": task["title"], "body": task["body"], "importance": "normal", "recurrence": None,
            "dueDateTime": task["dueDateTime"],
            "extensions": {"triggerRef": "date", "wfStatus": "wait-for-trigger", "pool": None, "epicKey": None},
        }
        call("create_todo", {**args, "trigger_type": "date:weekly", "list_id": ids["list_id"], "recurrence_interval": 2})
        assert requests[-1].url.params["strict_list"] == "true"
        assert json.loads(requests[-1].content)["recurrence"] == {
            "pattern": {"type": "weekly", "interval": 2}, "range": {"type": "noEnd", "startDate": "2027-02-08"},
        }

        updated = call(
            "update_todo", {**ids, "changes": {"description": None, "recurrence_interval": 3, "pool": None}},
        )["structuredContent"]
        assert updated["description"] == "" and updated["trigger_ref"] == "date"
        assert json.loads(requests[-1].content) == {
            "body": None, "date_schedule": {"recurrence_interval": 3}, "extensions": {"pool": None},
        }
        completed = call("complete_todo", ids)["structuredContent"]
        assert completed["task"]["task_status"] == "completed"
        assert completed["next_task"] is None
        assert requests[-1].method == "POST" and requests[-1].url.path.endswith("/task-1/complete")

        result = call("create_todo", {**args, "list_id": "missing"})
        assert result["isError"] and "List missing not found" in result["content"][0]["text"]
        result = call("complete_todo", {**ids, "task_id": "missing-task"})
        assert result["isError"] and "Task not found" in result["content"][0]["text"]
        before = len(requests)
        result = call("create_todo", {**args, "idempotency_key": "timed-out-request"})
        assert result["isError"] and "Check search_todos before retrying" in result["content"][0]["text"]
        assert len(requests) == before + 1
