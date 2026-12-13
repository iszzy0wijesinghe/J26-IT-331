# GeoNex — Core UI Bootstrap Runbook (2026-12-07)

**Status: Implemented local developer-preview foundation; NOT a production dashboard.**

## Purpose

Prepare one shared, reviewable web UI and repository document browser **before** C1/C2/C3/C4 start concurrent development. The unchanged scientific architecture and the two-physical-arm decision remain authoritative. This starter makes **no** claim that an authentication system, live sensor charts, AI models, SMS, emergency sirens, mobile survey app or spatial targeting has been implemented.

## What was inspected

- Uploaded `J26-IT-331-main.zip` main snapshot: `shared/contracts`, `shared/enums`, database/migration, ingestion, tests, documentation.
- Prior non-destructive starter overlay: topology fixture/validator, component guides, README and `.gitignore` additions.
- No legacy personal-branch working code is included; do not delete, overwrite or rewrite it by assumption.

## New or changed files

| Change | Paths | Rationale |
| --- | --- | --- |
| Add | `apps/api/bootstrap.py` | FastAPI developer-only read API + static UI; local/disabled default |
| Add | `web/shared/config.js`, `api.js`, `app.js`, `styles.css`, `README.md` | Shared responsive UI foundation without external JS dependencies |
| Add | `web/admin/index.html`, `web/customer/index.html` | Independent entry points using shared modules |
| Update | `web/admin/README.md`, `web/customer/README.md` | Replace placeholders with accurate implementation status |
| Add | `tests/unit/test_ui_bootstrap.py`, `tests/contract/test_ui_shared_navigation.py` | Guard permissions, docs and contract structure |
| Update | `pyproject.toml` | Optional `ui` dependencies and `httpx` development test client |
| Append | `README.md`, `DEVELOPMENT_START_HERE.md`, `AGENTS.md`, `.gitignore` if needed | New entry points and contribution rules |
| Add | `docs/development/CORE_UI_BOOTSTRAP_RUNBOOK.md`, `UI_SERVICE_OWNERSHIP.md`, `MARKDOWN_ACCESS_AND_SECURITY.md`, `CORE_BOOTSTRAP_RELEASE_CHECKLIST.md`, `CONCURRENT_DEVELOPMENT_READY.md` | Developer guidance |
| Add | `docs/prompts/START_CORE_UI.md` | Reproducible follow-up chat handoff |

No existing database migration, Pydantic contract, research component, IoT firmware or model artifact is deleted or silently changed.

## Setup on Windows (Python 3.12)

```powershell
cd C:\path\to\J26-IT-331
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev,ui]"

# Only for local development, never on a public server:
$env:GEONEX_UI_PREVIEW_ENABLED="1"
python -m apps.api.bootstrap
```

In a second PowerShell window open:

- `http://127.0.0.1:8000/ui/admin/` — Admin preview
- `http://127.0.0.1:8000/ui/customer/` — Customer preview
- Admin `Project documents` — catalog and exact Markdown source for the repository `docs/**/*.md` plus selected root `.md` files.

To disable: stop the server and remove `GEONEX_UI_PREVIEW_ENABLED` (default disabled).

The UI server binds to `127.0.0.1` by default, and requests from remote network clients receive 404 even if preview mode is on. **Do not place this developer service behind a production reverse proxy.**

## Tests

```powershell
python -m pytest -q tests/unit/test_ui_bootstrap.py tests/contract/test_ui_shared_navigation.py tests/unit/test_demo_topology.py
python -m pytest -q tests/contract tests/unit -k "not database_foundation"
python -m scripts.setup.validate_demo_topology
python -m ruff check apps/api/bootstrap.py tests/unit/test_ui_bootstrap.py tests/contract/test_ui_shared_navigation.py
node --check web/shared/app.js
node --check web/shared/api.js
node --check web/shared/config.js
```

For full DB integration tests, start Docker/TimescaleDB, set `.env`, then run `python -m alembic upgrade head` and `python -m pytest -q` using Python **3.12** and installed `psycopg`.

## Deployment boundary

Do **not** copy these pages directly to a public VPS. They have **no account authentication** and their routes are a read-only scaffold. Before production work, Core must implement real authentication, role/resource-scoped authorization, MFA, customer data protection, audited control actions, verified dashboard data APIs, staleness indicators and an operational incident lifecycle. C1–C4 do not become client-rendered models; all inference remains on approved backend services.

## Release sequence

1. Create fresh Core feature branch from updated remote `main`.
2. Preview the safe installer; review all paths and stop on conflicts.
3. Apply the staged overlay to a clean Git worktree.
4. Run tests; review screenshots locally in a regular browser.
5. Commit and open a Core PR. Do not bypass code review.
6. Merge Core PR into `main`.
7. Each component owner creates a NEW branch from the new `main` and follows the relevant `docs/prompts/START_Cx.md`.
8. Future changes to shared contracts, UI foundation or API shapes require cross-team review.
