# FengDock

FengDock is a personal portal that pairs a FastAPI backend with bundled apps and a static, tool-focused frontend, packaged for local development and VPS deployment via Docker. Bundled public submodules include TriggerToDo, Fire, CELPIP, Mind Map, and the Conclusion decision knowledge base.

Personal portal composed of:

- **FastAPI backend** (`app/`) serving the homepage links API and background link-health jobs.
- **Static frontend** (`index.html`, `static/`, `tools/`, `exercises/`) with the periodic-table home, JSON viewer, and mobile rehab executor.
- **Caddy reverse proxy** (see `deploy/Caddyfile`) shipping alongside the backend via Docker compose.

Everything is tested and deployed through GitHub Actions → GHCR → SSH redeploy on the VPS.

## Stack

- Python 3.12 managed with [uv](https://github.com/astral-sh/uv)
- FastAPI, SQLAlchemy, and SQLite
  - FengDock DB: `/app/data/db.sqlite3`
  - TriggerToDo DB: `/app/data/triggertodo.db`
  - Conclusion DB: `/app/vendor/conclusion/data/conclusion.sqlite3`
- APScheduler background job verifying link health
- Docker + docker compose with Caddy reverse proxy
- GitHub Actions building/pushing to GHCR and redeploying over SSH
- Cloudflare fronting the VPS with **Full (strict)** TLS

## Development

1. Install dependencies once: `uv sync`
2. Run the API: `uv run uvicorn app.main:app --reload`
3. Visit the API docs at `http://localhost:8000/docs`

### Tests

- Install dependencies first with `uv sync` so `.venv/` is created.
- Run the full FastAPI + Playwright suite from the repo root: `PYTHONPATH=. .venv/bin/pytest` (or equivalently `uv run pytest`).
- Make sure nothing else is bound to `127.0.0.1:8123` before launching the tests—the Playwright fixtures start the app server on that port.

### Development Workflow Notes

- **Use the repo virtualenv**: run tooling as `PYTHONPATH=. .venv/bin/pytest`, `.venv/bin/playwright install`, etc. `uv sync` keeps it up to date and the CI job mirrors the same environment.
- **Frontend cache busting**: whenever `static/**` JS/CSS changes, bump the `?v=` query string in the relevant template under `tools/` so browsers fetch the new asset.
- **Proxy awareness**: new routes or static pages usually need a matching stanza in `deploy/Caddyfile`, plus the runtime Dockerfile must copy any new templates/assets.
- **Tests before push**: `PYTHONPATH=. .venv/bin/pytest` (this runs unit + Playwright UI tests). CI blocks deployments if the suite fails.
- **Shared footer**: standalone tools inject the footer from `static/common/footer.html` via `static/common/footer.js`; reuse that snippet for any new tool pages to keep styling consistent.

To run the stack with Caddy locally:

```bash
cp .env.example .env  # adjust values as needed
GHCR_IMAGE=fengdock-backend:dev docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build
```

SQLite files are stored in `data/` (ignored by git). Background jobs run automatically after the app starts; adjust `LINK_CHECK_INTERVAL_MINUTES` in your `.env` file if needed.

Database ownership in runtime container:

- `db.sqlite3` is owned by FengDock APIs (`app/`).
- `triggertodo.db` is owned by TriggerToDo APIs (`vendor/TriggerToDo/app`).
- Do not import TriggerToDo data into `db.sqlite3`; keep TriggerToDo data in `triggertodo.db`.

## Production Deployment

1. Create `.env` on the server based on `.env.example`, setting at minimum:
   - `GHCR_IMAGE=ghcr.io/<your-gh-username>/fengdock:latest`
   - `DOMAIN=your.domain`
   - `OPENAI_API_KEY=` (populated from the matching GitHub Actions secret during deployment)
   - Optional: `CADDY_GLOBAL_OPTIONS="email you@example.com"`
   - Optional TriggerToDo overrides:
     - `TRIGGERTODO_DATABASE_URL=sqlite:////app/data/triggertodo.db`
     - `TRIGGERTODO_SESSION_SECRET_KEY=<long-random-secret>`
     - `TRIGGERTODO_SESSION_COOKIE_NAME=triggertodo_session`
     - `TRIGGERTODO_TRIGGER_ENGINE_INTERVAL_SECONDS=30`
2. Ensure `docker`, `docker compose`, and `git` are installed on the VPS and the repo is cloned in `${DEPLOY_PATH}`.
3. GitHub Actions workflow `.github/workflows/deploy.yml` builds and pushes the image, then SSHs to the VPS, syncs the git repo, and runs:
   ```bash
   git fetch --all --prune
   git reset --hard origin/main
   docker compose pull
   docker compose up -d --remove-orphans
   docker image prune -f
   ```

### GitHub Actions Secrets

Add these secrets at repository level:

- `DEPLOY_HOST` – VPS IP or hostname
- `DEPLOY_PORT` – SSH port (default 22)
- `DEPLOY_USER` – SSH user
- `DEPLOY_PATH` – absolute path of the repo on the server
- `DEPLOY_SSH_KEY` – private key with access to the VPS
- `OPENAI_API_KEY` – required for CELPIP Writing/Speaking AI grading and written to the production `.env`
- `MCP_AUTH_PASSWORD` – required password for authorizing ChatGPT MCP access

Optional repository variables:

- `MCP_PUBLIC_URL` – defaults to `https://watch0.top`
- `MCP_AUTH_USERNAME` – defaults to `watch`

No extra registry credentials are required; the workflow logs into GHCR with `GITHUB_TOKEN`.

## Cloudflare Configuration

1. Create an **A** record for `DOMAIN` pointing to the VPS public IP.
2. Under *SSL/TLS* settings, select **Full (strict)** so Cloudflare validates Caddy's Let’s Encrypt certificate end-to-end.
3. Optionally enable *Always Use HTTPS* and *Automatic HTTPS Rewrites* for redirects.
4. If you use Cloudflare Zero Trust or firewall rules, allow inbound HTTPS to reach the VPS.

## Caddy & Static Assets

- `deploy/Caddyfile` proxies `/api/*` requests to the FastAPI container (`backend:8000`) and serves `index.html` plus `/static/**` directly.
- Update `DOMAIN` and `CADDY_GLOBAL_OPTIONS` (for contact email) via environment variables.

## Exercise sync

The Exercise page queues a completion when a session ends with some back work,
including an early finish or a single recorded back exercise. Skipping every movement
does not count. The browser sends only the Toronto day, `back_rehab` and `completed: true`.
Feedback, doses and movement history remain local. Old sessions are never scanned for upload.
The queue retries on reconnect, page load and while the page is visible.

Protect `/exercises/*` with Cloudflare Access. Set the following values in the optional
private file `.env.exercise` next to the production Compose file before deploying.

- `EXERCISE_ACCESS_ISSUER` holds the Access team URL, including `https://`.
- `EXERCISE_ACCESS_AUDIENCE` holds the Access application's audience tag.
- `EXERCISE_DAILY_LIST_ID` and `EXERCISE_DAILY_TITLE` select one specific daily series.

The read-only MCP tool `list_exercise_completions` takes `start_date` and `end_date`
as inclusive Toronto dates up to 366 days apart including both endpoints.
Its entries include the Daily result at sync time. `completed` and `already_completed`
mean the Daily was checked. `unmatched`, `ambiguous`, `not_due` and `past_date`
leave tasks untouched. A delayed upload is recorded on its original date.
An empty result means there was no synced receipt for those dates.

## ChatGPT MCP

The deployment exposes a Streamable HTTP MCP server at `https://watch0.top/mcp`. It uses OAuth 2.1
with PKCE and dynamic client registration. Use `create_todo`, `update_todo`, and `complete_todo` for
ordinary TriggerToDo tasks, including one-time and recurring date triggers. See the [Todo MCP contract](docs/todo-mcp.md).
Use `list_milestones`, `create_milestone`, `update_milestone`, and `delete_milestone` to manage milestones
and their Epic, task, and Sprint links. See the [Milestone MCP contract](docs/milestone-mcp.md).
Use `create_scrum`, `update_scrum`, and `manage_scrum_items` to manage TriggerToDo Sprints. See the
[Scrum MCP contract](docs/scrum-mcp.md) for payloads and examples.
Fire exposes `get_finance_overview`, `get_investments` and `get_portfolio` for reading.
Use `record_portfolio_trade` to preview or book an already completed Stock or ETF fill
against the CURRENT portfolio. Keep existing asset names such as `WS-TFSA-VFV`
and `WS-TFSA-CASH`. Copy the full names into `holding_name` and `cash_name`.
Fire ignores letter case only. No account setup or name change is required.
See the [Fire MCP contract and deployment guide](docs/portfolio-mcp.md)
for examples, revisions, idempotency, migration and ChatGPT refresh instructions.

Conclusion exposes these tools.

- `list_conclusions`, `search_conclusions`, `get_conclusion`
- `create_conclusion`, `update_conclusion`
- `list_decision_models`, `get_decision_model`, `create_decision_model`, `update_decision_model`
- `list_decisions`, `get_decision`, `create_decision`, `update_decision`, `update_decision_tree`, `delete_decision`

Decision models are concise guides (`name` + `explanation`). When asked to use them, the MCP workflow applies every registered model briefly before forming the final Conclusion.

Conclusion record and thinking-model deletion are available from the website. Conclusion updates require the last observed
`updatedAt`; decision-model updates also require their last observed `updatedAt` and edit the
current definition in place. Concurrent UI or MCP changes return a conflict instead of being
silently overwritten. Decision Tree edits and deletion require the last observed `version`.
`update_decision_tree` accepts an atomic batch of node additions, edits, moves, reorders, and subtree deletions.

The deploy workflow injects these values into Docker Compose. Configure `MCP_AUTH_PASSWORD` as a
GitHub Actions secret; `MCP_PUBLIC_URL` and `MCP_AUTH_USERNAME` can be repository variables:

- `MCP_PUBLIC_URL` – public origin, normally `https://watch0.top`
- `MCP_AUTH_USERNAME` – internal OAuth subject name (default: `watch`); users only enter the password
- `MCP_AUTH_PASSWORD` – required secret; when empty, authorization is disabled

In ChatGPT, enable Developer mode, create an app using `https://watch0.top/mcp`, and select OAuth.
Reauthorize read-only connections to grant `fengdock:write` before calling Todo, Milestone, Scrum, Fire Portfolio, or Conclusion write tools.

## Useful Commands

- `uv run python -m compileall app` – quick syntax check
- `docker compose config` – verify compose file rendering
- `docker compose -f docker-compose.yml -f docker-compose.dev.yml up` – local full stack

Feel free to extend the API by adding routers under `app/routers/` and registering them in `app/main.py`.
