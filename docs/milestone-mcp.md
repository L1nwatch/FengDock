# TriggerToDo milestones through FengDock MCP

`list_milestones` reads milestone summaries and requires `fengdock:read`. The three write tools
also require `fengdock:write` and use the same records as the TriggerToDo web app.

| Tool | Arguments | Result |
| --- | --- | --- |
| `list_milestones` | Optional `start_date`, `end_date`, `include_links`, `links_per_milestone`, and `limit`. | Bounded summaries; set `include_links: true` for linked records and IDs. |
| `create_milestone` | Required `title`. Optional `milestone_at`, `location`, `notes`, `epic_keys`, `task_ids`, and `scrum_ids`. | Saved milestone with its ID, metadata, link IDs, summary, and linked records. |
| `update_milestone` | `milestone_id` from the list result, and `changes` containing at least one editable field. | Updated milestone in the same format as creation. |
| `delete_milestone` | `milestone_id`. | `{"ok": true}`. Removes the milestone and its links; preserves the linked Epics, tasks, and Sprints. |

Titles must be nonempty. `milestone_at` accepts an ISO date (`2026-12-20`) or date-time
(`2026-12-20T09:00`, optionally with seconds and an offset or `Z`). The supplied local time or
offset is stored as given; the tool does not infer or convert timezones.

For updates, omitted fields keep their values. Set `milestone_at`, `location`, or `notes` to
null to clear it. Each supplied link array replaces that link type's complete set; `[]` or null
clears it. Read current links before replacing them. To add one link, include the existing IDs
alongside the new one. There is no optimistic concurrency check for milestone edits.

Use `list_epics` for `epic_keys`, `search_todos` for `task_ids`, and `list_scrums` for Sprint IDs.
Pass Sprint IDs as strings in `scrum_ids`, matching `list_milestones`. The backend normalizes
Epic keys to uppercase, removes duplicate links, and omits links to completed Epics.

For example, create a milestone:

```json
{
  "title": "Launch checkpoint",
  "milestone_at": "2026-12-20T09:00",
  "location": "Toronto",
  "notes": "Review launch readiness",
  "epic_keys": ["EPIC-1"],
  "task_ids": ["task-1"],
  "scrum_ids": ["7"]
}
```

Then update only its notes and remove its task links (using the ID returned by creation):

```json
{"milestone_id":42,"changes":{"notes":"Launch approved","task_ids":[]}}
```

Writes call `POST /api/milestones`, `PATCH /api/milestones/{milestone_id}`, or
`DELETE /api/milestones/{milestone_id}` once. If a connection fails during a write, query
`list_milestones` before retrying to check whether it committed. Creation has no idempotency
key, so a blind retry can create a duplicate. Read responses and write responses share the
same backend serialization; existing query defaults and limits are unchanged.

Deploy the updated MCP server and refresh the client's tool catalog to expose the new tools.
Existing connections with `fengdock:write` need no additional scope.
