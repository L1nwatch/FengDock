"""Read persisted Todo instances without inferring occurrences or completion dates."""

import base64
import hashlib
import json
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mcp.server.fastmcp.exceptions import ToolError


def task_timestamp(value: Any, zone_hint: str | None = None) -> datetime | None:
    if isinstance(value, dict):
        zone_hint = value.get("timeZone") or zone_hint
        value = value.get("dateTime")
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            # Graph timestamps without offsets carry their own timeZone. Unknown zones stay unknown.
            parsed = parsed.replace(tzinfo=ZoneInfo(zone_hint or "UTC"))
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError, ZoneInfoNotFoundError):
        return None


def completion_iso(task: dict[str, Any]) -> str | None:
    if task.get("status") != "completed":
        return None
    completed = task_timestamp(task.get("completedDateTime"))
    return completed.isoformat().replace("+00:00", "Z") if completed else None


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _local_date(value: datetime | None, zone: ZoneInfo) -> str | None:
    return value.astimezone(zone).date().isoformat() if value else None


def search_todo_page(
    data: Any, *, query: str | None, pool: str | None, workflow_status: str | None,
    task_status: str | None, list_id: str | None, task_id: str | None,
    start_date: date | None, end_date: date | None, date_field: str, timezone_name: str,
    pending_on: date | None, cursor: str | None, include_details: bool, body_max_chars: int, limit: int,
    title_only: bool = False,
) -> dict[str, Any]:
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ToolError("TODO_READ_FAILED: The task service did not return a valid task collection")
    items = data["items"]
    if isinstance(data.get("count"), int) and data["count"] != len(items):
        raise ToolError("TODO_READ_FAILED: The task source returned an incomplete collection")
    if any(not isinstance(item, dict) or not item.get("listId") or not item.get("taskId") for item in items):
        raise ToolError("TODO_READ_FAILED: A task is missing its listId or taskId")
    if task_id is not None and list_id is None:
        raise ToolError("task_id requires list_id to identify one instance")
    if start_date and end_date and start_date > end_date:
        raise ToolError("start_date must not be after end_date")
    if pending_on and (start_date or end_date):
        raise ToolError("pending_on cannot be combined with start_date or end_date")
    if pending_on and task_status == "completed":
        raise ToolError("pending_on selects unfinished instances and cannot use task_status=completed")
    try:
        zone = ZoneInfo(timezone_name)
    except (ValueError, ZoneInfoNotFoundError):
        raise ToolError("timezone must be an IANA timezone") from None

    source = data.get("source") or {"kind": "unknown", "mode": "unknown"}
    if not isinstance(source, dict):
        raise ToolError("TODO_READ_FAILED: The task source metadata is invalid")
    if source.get("status") == "stale":
        raise ToolError("TODO_DATA_STALE: The source reports stale task data; retry after it is refreshed")
    fingerprint = _digest({
        "query": query, "title_only": title_only, "pool": pool, "workflow_status": workflow_status, "task_status": task_status,
        "list_id": list_id, "task_id": task_id, "start_date": str(start_date) if start_date else None,
        "end_date": str(end_date) if end_date else None, "date_field": date_field,
        "timezone": timezone_name, "pending_on": str(pending_on) if pending_on else None,
    })
    # A live update invalidates the continuation instead of silently moving records across pages.
    revision = _digest(sorted(items, key=lambda item: (item["listId"], item["taskId"])))
    offset = 0
    if cursor:
        try:
            token = json.loads(base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True))
            offset = token["offset"]
            if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
                raise ValueError()
            if token["query"] != fingerprint:
                raise ToolError("TODO_CURSOR_MISMATCH: Reuse the original query filters or start without a cursor")
            if token["revision"] != revision:
                raise ToolError("TODO_PAGE_CHANGED: Tasks changed between pages; restart without a cursor")
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            raise ToolError("TODO_INVALID_CURSOR: Start the query without a cursor") from None

    matched = []
    unknown_completed = 0
    unknown_dates = 0
    for item in items:
        if item.get("deleted"):
            continue
        text = str(item.get("title") or "")
        if not title_only:
            text += f"\n{item.get('bodyContent') or ''}"
        if query and query.casefold() not in text.casefold():
            continue
        if any(value is not None and item.get(field) != value for field, value in (
            ("pool", pool), ("wfStatus", workflow_status), ("status", task_status),
            ("listId", list_id), ("taskId", task_id),
        )):
            continue
        planned = task_timestamp(item.get("dueDateTime"), item.get("dueTimeZone"))
        completed_at = completion_iso(item)
        completed = task_timestamp(completed_at)
        if item.get("status") == "completed" and completed is None:
            unknown_completed += 1
        planned_day = _local_date(planned, zone)
        completed_day = _local_date(completed, zone)
        chosen_day = {
            "planned": planned_day, "completed": completed_day,
            "modified": _local_date(task_timestamp(item.get("lastModifiedDateTime")), zone),
        }[date_field]
        if start_date or end_date:
            if chosen_day is None:
                if date_field != "completed" or item.get("status") == "completed":
                    unknown_dates += 1
                continue
            if start_date and chosen_day < start_date.isoformat():
                continue
            if end_date and chosen_day > end_date.isoformat():
                continue
        if pending_on:
            if item.get("status") == "completed":
                continue
            if item.get("dueDateTime") and planned_day is None:
                unknown_dates += 1
                continue
            if planned_day and planned_day > pending_on.isoformat():
                continue
        matched.append({
            **item, "plannedDate": planned_day, "completedAt": completed_at,
            "completedDate": completed_day, "completionTimeKnown": completed_at is not None,
        })

    matched.sort(key=lambda item: (
        str(item.get("updatedAt") or item.get("lastModifiedDateTime") or ""), item["listId"], item["taskId"],
    ), reverse=True)
    returned = []
    for source_item in matched[offset:offset + limit]:
        item = dict(source_item)
        if include_details:
            body = str(item.get("bodyContent") or "")
            item["bodyContent"] = body[:body_max_chars]
            item["bodyTruncated"] = len(body) > body_max_chars
        else:
            item.pop("bodyContent", None)
            item.pop("recurrenceJson", None)
        returned.append(item)
    next_offset = offset + len(returned)
    has_more = next_offset < len(matched)
    next_cursor = base64.urlsafe_b64encode(json.dumps({
        "offset": next_offset, "query": fingerprint, "revision": revision,
    }, separators=(",", ":")).encode()).decode().rstrip("=") if has_more else None
    return {
        "result_status": "ok", "count": len(matched), "returned": len(returned), "truncated": has_more,
        "items": returned, "next_cursor": next_cursor, "source": source, "timezone": timezone_name,
        "date_field": date_field, "unknown_completion_times": unknown_completed,
        "date_coverage": {"unknown_dates": unknown_dates, "complete": unknown_dates == 0},
    }
