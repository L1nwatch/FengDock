"""Run the real MCP facade and Todo REST routes against a disposable SQLite database."""

import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import time

import httpx
import pytest
from starlette.testclient import TestClient

from test_mcp_server import _load_mcp_app


LEGACY_LIST = "AQMk" + "y" * 96 + "AA=="
LEGACY_TASK = "AQMk" + "x" * 132 + "AA=="
BACKEND_CODE = r'''
import json, sys
from datetime import datetime, timezone
from fastapi import FastAPI
import uvicorn
from app.db import Base, engine, SessionLocal
from app.models import TodoListCache, TodoTaskCache
from app import routes_exercises, routes_todo
from app.config import get_settings
class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026,12,6,19,45,tzinfo=timezone.utc).astimezone(tz)
routes_todo.datetime = Clock
routes_exercises.datetime = Clock
Base.metadata.create_all(engine)
with SessionLocal() as db:
    list_id = "AQMk" + "y" * 96 + "AA=="
    task_id = "AQMk" + "x" * 132 + "AA=="
    db.add(TodoListCache(graph_list_id=list_id,display_name="Disposable legacy list"))
    db.add(TodoTaskCache(
        graph_list_id=list_id,graph_task_id=task_id,title="[Daily] Legacy test",status="notStarted",
        importance="high",body_content="Preserve this note",due_datetime="2026-11-09T18:00:00Z",
        due_timezone="America/Toronto",trigger_ref="date:daily",wf_status="doing",
        recurrence_json=json.dumps({"pattern":{"type":"daily","interval":1},"range":{"type":"noEnd"}}),
        raw_json=json.dumps({"createdDateTime":"2026-11-08T18:00:00Z","lastModifiedDateTime":"2026-11-08T18:00:00Z"}),
    ))
    db.commit()
app=FastAPI()
app.include_router(routes_todo.router)
app.include_router(routes_exercises.router)
get_settings().exercise_daily_list_id = list_id
get_settings().exercise_daily_title = "Daily rehab"
app.dependency_overrides[routes_exercises.require_exercise_access] = lambda: None
@app.get("/health")
def health(): return {"ok":True}
uvicorn.run(app,host="127.0.0.1",port=int(sys.argv[1]),log_level="warning")
'''


@pytest.fixture(scope="module")
def todo_backend(tmp_path_factory):
    root = Path(__file__).resolve().parents[1]
    directory = tmp_path_factory.mktemp("todo-round-trip")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{directory / 'tasks.sqlite3'}"}
    log = (directory / "backend.log").open("w+")
    process = subprocess.Popen(
        ["uv", "run", "--frozen", "--extra", "dev", "python", "-c", BACKEND_CODE, str(port)],
        cwd=root / "vendor/TriggerToDo", env=env, stdout=log, stderr=log, start_new_session=True,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 60
        while True:
            if process.poll() is not None:
                log.seek(0)
                pytest.fail(f"Isolated Todo backend exited: {log.read()}")
            try:
                if httpx.get(url + "/health", timeout=0.5).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if time.monotonic() > deadline:
                log.seek(0)
                pytest.fail(f"Isolated Todo backend did not start: {log.read()}")
            time.sleep(0.05)
        with httpx.Client(base_url=url) as web:
            yield url, web
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=10)
        log.close()


@pytest.fixture
def todo_workflow(todo_backend, tmp_path, monkeypatch):
    url, web = todo_backend
    module = _load_mcp_app(tmp_path, monkeypatch)
    monkeypatch.setattr(module, "TRIGGER_URL", url)
    token = module.provider._issue_tokens("test", module.provider.scopes, "owner", module.provider.resource_url)
    with TestClient(module.app, base_url="https://watch0.top") as client:
        def call(name, arguments):
            response = client.post("/mcp", headers={
                "Authorization": f"Bearer {token.access_token}", "Accept": "application/json, text/event-stream",
            }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
            assert response.status_code == 200, response.text
            result = response.json()["result"]
            assert not result.get("isError"), result
            return result["structuredContent"]
        yield web, call


def test_140_character_legacy_id_renames_and_completes_same_persisted_instance(todo_workflow):
    web, call = todo_workflow
    assert len(LEGACY_TASK) == 140
    args = {"list_id": LEGACY_LIST, "task_id": LEGACY_TASK}
    original = web.get(f"/api/todo/lists/{LEGACY_LIST}/tasks").raise_for_status().json()["value"][0]
    search = call("search_todos", args)
    assert search["count"] == 1 and search["items"][0]["taskId"] == LEGACY_TASK
    renamed = call("update_todo", {**args, "changes": {"title": "[Daily] Legacy renamed"}})
    assert renamed["task_id"] == LEGACY_TASK and renamed["title"] == "[Daily] Legacy renamed"
    after = web.get(f"/api/todo/lists/{LEGACY_LIST}/tasks").raise_for_status().json()["value"][0]
    assert {key: value for key, value in original.items() if key not in {"title", "lastModifiedDateTime"}} == {
        key: value for key, value in after.items() if key not in {"title", "lastModifiedDateTime"}
    }
    assert call("search_todos", {**args, "query": "Legacy renamed"})["items"][0]["title"] == after["title"]
    today = call("search_todos", {**args, "pending_on": "2026-12-06"})
    assert today["count"] == 1 and today["items"][0]["plannedDate"] == "2026-11-09"
    completed = call("complete_todo", args)
    assert completed["task"]["completed_at"] == "2026-12-06T19:45:00Z"
    assert completed["task"]["due_at"] == original["dueDateTime"]["dateTime"]
    assert completed["next_task"]["due_at"] == "2026-12-07T18:00:00Z"
    replay = call("complete_todo", args)
    assert replay["already_completed"] and replay["next_task"] == completed["next_task"]
    readback = call("search_todos", args)["items"][0]
    web_old = next(t for t in web.get(f"/api/todo/lists/{LEGACY_LIST}/tasks").json()["value"] if t["id"] == LEGACY_TASK)
    assert web_old["status"] == readback["status"] == "completed"
    assert web_old["completedDateTime"]["dateTime"] == readback["completedAt"] == completed["task"]["completed_at"]
    week = call("search_todos", {**args, "date_field": "completed", "start_date": "2026-11-30", "end_date": "2026-12-06"})
    assert week["count"] == 1 and week["items"][0]["completedDate"] == "2026-12-06"
    assert len(web.get(f"/api/todo/lists/{LEGACY_LIST}/tasks").json()["value"]) == 2


@pytest.mark.parametrize("period,due,next_due", [
    ("weekly", "2026-11-15T18:00:00Z", "2026-12-13T18:00:00Z"),
    ("monthly", "2026-11-09T18:00:00Z", "2026-12-09T18:00:00Z"),
])
def test_web_created_and_updated_recurring_instances_appear_in_mcp(todo_workflow, period, due, next_due):
    web, call = todo_workflow
    original = web.post(f"/api/todo/lists/{LEGACY_LIST}/tasks", json={
        "title": f"[{period.title()}] Test via website API", "importance": "high",
        "dueDateTime": {"dateTime": due, "timeZone": "America/Toronto"},
        "recurrence": {"pattern": {"type": period, "interval": 1}, "range": {"type": "noEnd"}},
        "extensions": {"triggerRef": f"date:{period}"},
    }).raise_for_status().json()
    args = {"list_id": LEGACY_LIST, "task_id": original["id"]}
    assert call("search_todos", args)["items"][0]["title"] == original["title"]
    updated = web.patch(f"/api/todo/lists/{LEGACY_LIST}/tasks/{original['id']}", json={"title": original["title"] + " updated"}).raise_for_status().json()
    assert call("search_todos", args)["items"][0]["title"] == updated["title"]
    done = call("complete_todo", args)
    assert done["task"]["completed_at"] == "2026-12-06T19:45:00Z" and done["next_task"]["due_at"] == next_due
    assert call("complete_todo", args)["next_task"] == done["next_task"]
    readback = call("search_todos", args)["items"][0]
    assert readback["status"] == "completed" and readback["completedDate"] == "2026-12-06"


def test_exercise_sync_completes_daily_once_and_mcp_reads_the_same_receipt(todo_workflow):
    from concurrent.futures import ThreadPoolExecutor

    web, call = todo_workflow
    web.post(f"/api/todo/lists/{LEGACY_LIST}/tasks", json={
        "title": "Daily rehab", "dueDateTime": {"dateTime": "2026-12-04T18:00:00Z", "timeZone": "UTC"},
        "recurrence": {"pattern": {"type": "daily", "interval": 1}, "range": {"type": "noEnd"}},
        "extensions": {"triggerRef": "date:daily"},
    }).raise_for_status()
    query = {"start_date": "2026-12-06", "end_date": "2026-12-06"}
    assert call("list_exercise_completions", query)["count"] == 0
    payload = {"day": "2026-12-06", "routine": "back_rehab", "completed": True}
    expected = {**payload, "daily_status": "completed"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(lambda _: web.post("/exercises/api/completions", json=payload), range(4)))
    assert all(r.raise_for_status().json() == expected for r in replies)
    assert call("list_exercise_completions", query) == {
        "timezone": "America/Toronto", "count": 1, "items": [expected],
    }
    assert call("list_exercise_completions", {**query, "end_date": "2026-12-07"})["count"] == 1
    assert call("list_exercise_completions", {"start_date": "2026-12-07", "end_date": "2026-12-07"})["count"] == 0
    tasks = call("search_todos", {"query": "Daily rehab", "title_only": True})["items"]
    assert sorted((t["status"], t["plannedDate"]) for t in tasks) == [
        ("completed", "2026-12-04"), ("notStarted", "2026-12-07"),
    ]
