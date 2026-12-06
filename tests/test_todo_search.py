from datetime import date

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from app.mcp_todo_search import search_todo_page, task_timestamp


def page(items, **kwargs):
    args = dict(
        query=None, pool=None, workflow_status=None, task_status=None, list_id=None, task_id=None,
        start_date=None, end_date=None, date_field="planned", timezone_name="America/Toronto",
        pending_on=None, cursor=None, include_details=False, body_max_chars=1000, limit=100,
    )
    args.update(kwargs)
    return search_todo_page({"items": items, "count": len(items)}, **args)


def instance(task_id, **kwargs):
    return {
        "listId": "routine-list", "taskId": task_id, "title": "[Daily] Same title",
        "status": "notStarted", "dueDateTime": "2026-11-09T18:00:00Z", "dueTimeZone": "UTC",
        "lastModifiedDateTime": "2026-12-06T23:00:00Z", **kwargs,
    }


def test_same_title_instances_page_completely_and_never_collapse():
    items = [instance(f"task-{i:03d}") for i in range(241)]
    found = []
    cursor = None
    for _ in range(4):
        result = page(items, query="[Daily]", cursor=cursor)
        found.extend((t["listId"], t["taskId"]) for t in result["items"])
        cursor = result["next_cursor"]
        if cursor is None:
            break
    assert result["count"] == 241 and len(found) == len(set(found)) == 241
    assert cursor is None and not result["truncated"]


def test_changed_query_or_dataset_is_detected_between_pages():
    items = [instance("a"), instance("b")]
    cursor = page(items, limit=1)["next_cursor"]
    with pytest.raises(ToolError, match="TODO_CURSOR_MISMATCH"):
        page(items, query="different", cursor=cursor)
    with pytest.raises(ToolError, match="TODO_PAGE_CHANGED"):
        page([*items, instance("c")], cursor=cursor)
    with pytest.raises(ToolError, match="TODO_PAGE_CHANGED"):
        page([instance("a", status="completed"), items[1]], cursor=cursor)
    for invalid in ("bad!", "W10", "e30"):
        with pytest.raises(ToolError, match="TODO_INVALID_CURSOR"):
            page(items, cursor=invalid)


def test_weekly_review_uses_actual_completion_not_due_or_modified_time():
    items = [
        instance("completed-old-plan", status="completed", completedDateTime={"dateTime": "2026-12-06T23:00:00Z", "timeZone": "UTC"}),
        instance("modified-today", status="completed", completedDateTime={"dateTime": "2026-11-29T23:00:00Z", "timeZone": "UTC"}),
        instance("unknown-completion", status="completed"),
        instance("unfinished"),
    ]
    result = page(items, date_field="completed", start_date=date(2026, 11, 30), end_date=date(2026, 12, 6))
    assert [t["taskId"] for t in result["items"]] == ["completed-old-plan"]
    task = result["items"][0]
    assert task["plannedDate"] == "2026-11-09" and task["completedDate"] == "2026-12-06"
    assert result["unknown_completion_times"] == 1
    assert result["date_coverage"] == {"complete": False, "unknown_dates": 1}
    unknown = page(items, task_id="unknown-completion", list_id="routine-list")["items"][0]
    assert unknown["completedAt"] is None and not unknown["completionTimeKnown"]


@pytest.mark.parametrize("stamp,local_day", [
    ("2026-12-07T04:59:59Z", "2026-12-06"),
    ("2026-12-07T05:00:00Z", "2026-12-07"),
    ("2026-11-02T04:59:59Z", "2026-11-01"),
    ("2026-11-02T05:00:00Z", "2026-11-02"),
    ("2026-03-09T03:59:59Z", "2026-03-08"),
    ("2026-03-09T04:00:00Z", "2026-03-09"),
])
def test_local_midnight_and_dst_boundaries(stamp, local_day):
    task = instance("done", status="completed", completedDateTime={"dateTime": stamp, "timeZone": "UTC"})
    result = page([task], date_field="completed", start_date=date.fromisoformat(local_day), end_date=date.fromisoformat(local_day))
    assert result["count"] == 1 and result["items"][0]["completedDate"] == local_day


@pytest.mark.parametrize("label", ["Daily", "Weekly", "Monthly"])
def test_pending_tasks_include_old_instances_without_generating_new_ones(label):
    items = [
        instance("old", title=f"[{label}] Example"),
        instance("future", title=f"[{label}] Example", dueDateTime="2026-12-07T18:00:00Z"),
        instance("done", title=f"[{label}] Example", status="completed"),
        instance("undated", title=f"[{label}] Another", dueDateTime=None),
    ]
    result = page(items, query=f"[{label}]", pending_on=date(2026, 12, 6))
    assert {t["taskId"] for t in result["items"]} == {"old", "undated"}
    assert len(items) == 4


def test_empty_unknown_and_failed_reads_are_distinguishable():
    empty = page([], date_field="completed", start_date=date(2026, 11, 30), end_date=date(2026, 12, 6))
    assert empty["result_status"] == "ok" and empty["count"] == 0 and empty["date_coverage"]["complete"]
    unknown = page([instance("old", status="completed")], date_field="completed", start_date=date(2026, 11, 30))
    assert unknown["count"] == 0 and not unknown["date_coverage"]["complete"]
    for broken in ({}, {"items": [] , "count": 5}, {"items": [None]}):
        with pytest.raises(ToolError, match="TODO_READ_FAILED"):
            search_todo_page(broken, query=None, pool=None, workflow_status=None, task_status=None, list_id=None,
                task_id=None, start_date=None, end_date=None, date_field="planned", timezone_name="America/Toronto",
                pending_on=None, cursor=None, include_details=False, body_max_chars=1000, limit=100)


def test_body_limits_exact_list_identity_and_unknown_timezones():
    task = instance("a", bodyContent="x" * 2000, recurrenceJson="{}")
    assert "bodyContent" not in page([task])["items"][0]
    detail = page([task], include_details=True, body_max_chars=100)["items"][0]
    assert detail["bodyTruncated"] and len(detail["bodyContent"]) == 100
    assert page([task, {**task, "listId": "other"}], list_id="routine-list", task_id="a")["count"] == 1
    assert task_timestamp({"dateTime": "2026-12-06T19:00:00", "timeZone": "Missing/Zone"}) is None


def test_title_markers_are_matched_in_the_title_when_requested():
    items = [instance("daily"), instance("body-only", title="Another task", bodyContent="Discuss [Daily]")]
    assert page(items, query="[Daily]")["count"] == 2
    assert [t["taskId"] for t in page(items, query="[Daily]", title_only=True)["items"]] == ["daily"]


@pytest.mark.parametrize("kwargs,error", [
    ({"task_id": "one"}, "requires list_id"),
    ({"start_date": date(2026,12,7), "end_date": date(2026,12,6)}, "start_date"),
    ({"pending_on": date(2026,12,6), "start_date": date(2026,12,1)}, "cannot be combined"),
    ({"pending_on": date(2026,12,6), "task_status": "completed"}, "unfinished"),
    ({"timezone_name": "Missing/Zone"}, "IANA timezone"),
])
def test_invalid_date_filters_fail_explicitly(kwargs, error):
    with pytest.raises(ToolError, match=error):
        page([], **kwargs)
