# TriggerToDo tasks through FengDock MCP

The three Todo write tools require `fengdock:write` alongside `fengdock:read`. Use `list_todo_lists` to locate a list and `search_todos` with `include_details: true` to verify saved task information. Task search returns `listId` and `taskId`. Pass those values as `list_id` and `task_id` to the write tools.

List and task IDs are opaque identifiers. Pass them in full, including IDs longer than 128
characters; never truncate an ID or substitute the title. Same-title tasks are separate instances.

## Read instances and review completed work

`search_todos` reads the same persisted SQLite Todo records as the web app. The route retains
its historical `/cache/tasks` name; this deployment uses it as the local authoritative store,
with no external synchronization during reads. An old planned date or modification time does
not indicate a synchronization fault. Default search includes completed tasks and all lists;
the board separately hides completed tasks and tasks older than its visibility cutoff.

| Input | Behavior |
| --- | --- |
| `query`, `title_only` | Case-insensitive text search. Set `title_only: true` for title markers such as `[Daily]`, `[Weekly]`, or `[Monthly]`. |
| `list_id`, `task_id` | Find the exact instance. `task_id` requires `list_id`. |
| `start_date`, `end_date` | Inclusive local dates in `YYYY-MM-DD`; either bound is optional. |
| `date_field` | `planned` (default), `completed`, or `modified`. These timestamps are never substituted for one another. |
| `timezone` | IANA time zone, default `America/Toronto`. Local midnight and DST determine date membership. |
| `pending_on` | Unfinished instances planned on or before that local date, plus undated tasks. Includes overdue instances. Cannot be combined with the date range or `task_status: completed`. |
| `cursor`, `limit` | Follow `next_cursor` until null to read the complete result; `limit` is the page size (1–100). Keep the filters unchanged between pages. |

For today's pending Daily instances:

```json
{"query":"[Daily]","title_only":true,"pending_on":"2026-12-06","timezone":"America/Toronto","limit":100}
```

For a Monday–Sunday weekly completion count:

```json
{"query":"[Daily]","title_only":true,"task_status":"completed","date_field":"completed","start_date":"2026-11-30","end_date":"2026-12-06","timezone":"America/Toronto","limit":100}
```

Use the same query with `[Weekly]` or `[Monthly]` for those title markers. A marker does not
create or define recurrence; the task's saved repeat settings control the next occurrence.
An uncompleted recurring task keeps its old planned date. No ungenerated instances are added
to results or counted as missed days. Report completion counts when daily coverage is unknown;
do not calculate a completion rate from absent instances.

Each result keeps `dueDateTime`, `dueTimeZone`, and `lastModifiedDateTime`, and adds:

- `plannedDate`: the planned date in the requested timezone.
- `completedAt`: reliable actual completion time as UTC RFC3339, or null.
- `completedDate`: its date in the requested timezone, or null.
- `completionTimeKnown`: whether a reliable completion time is available.

New completions save `completedDateTime` in the shared task record. Imported completion times
are exposed when present. Legacy completed records without that field remain unknown, including
when completion is retried; they are never backfilled from last modification, the due date,
or the existence of a successor. Write results also return `completed_at`.

The response has `result_status: "ok"`, `count`, `returned`, `items`, and `next_cursor`.
`unknown_completion_times` counts completed matches with unknown completion times before the
date filter. `date_coverage.unknown_dates` counts records whose selected date is unknown and
cannot be assigned to the requested range; `date_coverage.complete` is false in that case.
Those records do not silently enter a weekly completion count. A zero count with incomplete
date coverage does not prove that no work was completed.

`source` reports the storage mode, read time, latest task change, and whether external sync is
enabled. Missing source metadata is explicitly marked `unknown`. Read failures produce the
`TODO_READ_FAILED` tool error instead of an empty list; an explicitly stale source produces
`TODO_DATA_STALE`. Pagination detects concurrent task changes (`TODO_PAGE_CHANGED`); restart
from the first page rather than combining different snapshots. Changed filters require a new
query (`TODO_CURSOR_MISMATCH`). Invalid cursors produce `TODO_INVALID_CURSOR`.

`list_routine_checks` reads manual Routine Tracker checks, a separate record type. Its empty
result cannot be used to infer that no Daily, Weekly, or Monthly Todo was completed.

## Create a task

`create_todo` requires `title`. Omit `list_id` to use Inbox. An explicit list ID must exist. The remaining inputs are optional.

| Input | Accepted values |
| --- | --- |
| `description` | Task notes |
| `priority` | `low`, `normal` (default), or `high` |
| `trigger_type` | `none` (default), `date`, `date:daily`, `date:weekly`, `date:monthly`, or `date:yearly` |
| `due_at` | RFC3339 timestamp with an explicit offset or `Z`. Required for a date trigger |
| `timezone` | IANA time zone for the schedule, defaulting to `UTC`. The offset in `due_at` identifies the instant |
| `recurrence_interval` | Positive integer for recurring date triggers, defaulting to 1 |
| `workflow_status` | `wait-for-trigger`, `todo`, or `doing`. Defaults to `wait-for-trigger` for date triggers and `todo` for other tasks |
| `epic_key`, `pool` | Optional TriggerToDo metadata |
| `idempotency_key` | A client-generated identifier, such as a UUID, reused for retries of the same creation in the same list |

For example, this creates a one-time task at 19:00 in Toronto on February 8, 2027. The response reports `due_at: "2027-02-09T00:00:00Z"`, `timezone: "America/Toronto"`, `trigger_ref: "date"`, and `recurrence: null`, alongside the persisted task and list IDs.

```json
{
  "title": "增肌实验 12 周复盘",
  "description": "检查左右上臂围度、训练照片、弹力带阻力、训练次数、组数、频率及 Level 变化，并评估肩背恢复情况。",
  "due_at": "2027-02-08T19:00:00-05:00",
  "timezone": "America/Toronto",
  "trigger_type": "date"
}
```

Creation leaves Sprint membership unset. Use `manage_scrum_items` to explicitly add a task to a Sprint.

MCP sends each write once. If the connection drops, use `search_todos` to check whether it committed. Resubmitting the same creation with its original key returns the existing task. Reusing the same key for different task data in the same list returns a conflict. Unkeyed creation calls are independent.

## Update and complete

`update_todo` takes `list_id`, `task_id`, and `changes`. Supply only the fields to edit. It accepts the editable creation fields and `task_status` (`notStarted`, `inProgress`, `completed`, `waitingOnOthers`, or `deferred`). It returns the complete saved task.

- Use `null` to clear optional fields. Clearing `timezone` resets it to UTC when the task has a deadline. Clearing `recurrence_interval` resets an existing repeat interval to 1.
- To remove the date trigger and recurrence, set `trigger_type` to `none` or `null`. Include `due_at: null` to remove the deadline as well.
- Rescheduling without changing the trigger or interval preserves the recurrence configuration. A timezone-only update preserves the current scheduled instant and uses the new timezone for later occurrences.

`complete_todo` takes the same IDs and returns `task`, `already_completed`, and `next_task`. A recurring task produces one successor. Retrying completion of the same occurrence returns the existing successor while it is available. A one-time task returns `next_task: null`.

Date repeats follow the scheduled local calendar time and skip past occurrences. Monthly and yearly repeats use the last day of short months when the anchored day is unavailable. During the spring DST gap, the affected occurrence moves forward by the gap and later occurrences resume the anchored local time.

## What happens when a date arrives

The current `/today` route opens the Trigger Set Board. The board shows future date triggers under **Pending Trigger** and reevaluates the time while open. A due task with workflow status `wait-for-trigger` moves to the **todo** column in the browser. Reload the board to fetch changes made through MCP or another browser. Completed and deleted tasks are excluded.

Time passing leaves persisted `workflow_status` unchanged. A deadline without a configured trigger stays a deadline. Date triggers control board visibility and send no notifications or push alerts.
