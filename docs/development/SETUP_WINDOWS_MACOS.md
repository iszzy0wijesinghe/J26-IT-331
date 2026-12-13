# GeoNex — Windows and macOS Development Setup

**Audience:** Core and developers C1–C4. **Python requirement:** Python 3.12.x; **database:** PostgreSQL 16 / TimescaleDB service from the repository `compose.yaml` (with Docker Desktop). Commands run from the `J26-IT-331` repository root. Replace all example paths/branch names as needed.

## Shared prerequisites

- Git, Python 3.12, VS Code or equivalent, Docker Desktop (running), and the current reviewed `main` branch after the Core bootstrap PR has merged.
- Node.js is **optional for syntax checking**; the current UI uses plain JS and CSS, not a Vite/React build.
- Never commit `.env`, credentials, raw private data or model weights to Git.
- Before doing anything: `git status --short` should be empty on the baseline clone. If you already have uncommitted work, **do not** reset, switch or pull over it.

## Windows 10/11 — PowerShell

```powershell
# FIRST: clone the reviewed latest main, or enter your existing clean clone.
git clone https://github.com/iszzy0wijesinghe/J26-IT-331.git
cd J26-IT-331
git switch main
git pull --ff-only origin main

# Create your own branch only after the core PR is merged:
git switch -c feature/c3-forecasting-and-risk

py -3.12 --version
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev,ui]"

if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env    # configure matching private DB passwords; do not commit

docker compose up -d timescaledb
docker compose ps
python -m alembic upgrade head
python -m pytest -q
python -m scripts.setup.validate_demo_topology

# Optional JS checks
node --check web/shared/app.js
node --check web/shared/observability.js
```

## macOS (Intel or Apple silicon) — Terminal / zsh

Install Python 3.12 (official installer or Homebrew), Git and Docker Desktop. Verify Python `python3.12 --version` and that `docker compose` works. On Apple silicon choose an appropriate Docker image and let Docker Desktop report image-platform compatibility.

```bash
git clone https://github.com/iszzy0wijesinghe/J26-IT-331.git
cd J26-IT-331
git switch main
git pull --ff-only origin main

# Only after the Core PR has merged:
git switch -c feature/c3-forecasting-and-risk

python3.12 --version
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev,ui]'

cp -n .env.example .env
${EDITOR:-nano} .env   # set local DB passwords; never commit

docker compose up -d timescaledb
docker compose ps
python -m alembic upgrade head
python -m pytest -q
python -m scripts.setup.validate_demo_topology

# Optional (if Node.js is installed):
node --check web/shared/observability.js
```

## Development Admin dashboard with stored evidence

**Warning:** development-only, no login, loopback interface. Use only on your own machine, never public interface.

Windows PowerShell:
```powershell
$env:GEONEX_UI_PREVIEW_ENABLED = "1"
$env:GEONEX_OBSERVABILITY_DB_ENABLED = "1"
python -m apps.api.bootstrap
```

macOS Terminal:
```bash
export GEONEX_UI_PREVIEW_ENABLED=1
export GEONEX_OBSERVABILITY_DB_ENABLED=1
python -m apps.api.bootstrap
```

- Admin: `http://127.0.0.1:8000/ui/admin/`
- Customer: `http://127.0.0.1:8000/ui/customer/`
- C1/C2 & Golden pages under **Data & Integrity**; C4 pages under **Security Management**; repository Markdown under **Project documents**.
- Raw graph lines appear if **actual** physical IoT observations were persisted in `sensor_observations` in the chosen time window. C1/C2/C4/Golden remain empty until component publishers create real evidence events. Do not insert fake samples merely to decorate a dashboard.
- If the UI returns 503, check database, `.env` and migration. If no rows show, choose time window/origin/zone and inspect ingestion. `NO_DATA` is not LOW risk.

To stop the server use **Ctrl+C**. Stop Docker when appropriate with `docker compose stop timescaledb` (preserves its volume).

## Git PR rules

After a focused change, run `python -m pytest -q`, review `git diff --check`, then `git add <specific files>`, `git commit -m 'feat(c3): ...'`, `git push -u origin <your branch>`. Open a PR into `main`, describe the contracts touched, tests, data provenance, migration implications and a rollback plan. Each member must pull reviewed main regularly *without overwriting uncommitted local work*.

## ChatGPT Project handover

Upload the Markdown files in `docs/development/`, `docs/components/`, `docs/prompts/` and the current repo ZIP to **GeoNex Full AI/ML Project** as Project files/knowledge (manual Project UI action). The local Admin Markdown browser and your ChatGPT Project knowledge are **different file locations**: saving to Library or Git alone does not automatically attach those files to the Project. For each component, use its `docs/components/C*_TEAM_START_2026-12-13.md` and `docs/prompts/START_C*_TEAM_2026-12-13.md`; open a named chat and paste its full startup prompt.
