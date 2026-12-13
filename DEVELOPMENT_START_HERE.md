# GeoNex — Start Here (main-branch development kickoff)

**Status:** Design/implementation starter, 2026-12-07; no claim that proposed new features are implemented.  
**Input reviewed:** user-supplied `J26-IT-331-main.zip` containing the 2026-10-10 main snapshot. It is not a live Git fetch or an audit of former personal branches.

## What is already in the supplied main snapshot

- Python 3.12 project (`pyproject.toml`); packages `apps`, `components`, `shared`, `database`.
- Shared Pydantic contracts: telemetry, C1, C2, C3, C4, decision, commands, alerts and Golden Timeline; shared enums.
- Simulation/fixtures, ingestion persistence, SQLAlchemy models, an Alembic migration, Docker TimescaleDB compose, tests.
- Four component directories contain `__init__.py` but no trained component implementations in this main ZIP.
- Firmware directories are placeholders, not the field firmware from personal branches.
- Docs `00` through `14` already exist: **preserve them** and add dated decision addenda.

## NON-DESTRUCTIVE START RULE

**Delete nothing from main as part of kickoff.** The starter adds files and appends small guidance to README/.gitignore. Preserve contracts, migrations, simulations and tests. Prior personal-branch code is not included in this ZIP; export/audit it before deciding what to reuse. Any removal later requires file inspection, backups, test evidence, and explicit shared-team approval.

## Files you should read first

1. `docs/development/DECISION_BASELINE_2026-12-07.md`
2. `docs/development/REPO_AUDIT_AND_CHANGE_MAP.md`
3. `docs/development/BRANCHING_AND_TEAM_HANDOFF.md`
4. `docs/development/PHASED_IMPLEMENTATION_PLAN.md`
5. `docs/development/SHARED_CONTRACTS_AND_DATA_POLICY.md`
6. `docs/components/C1_DEV_START.md` ... `C4_DEV_START.md` (each component owner)
7. `docs/prompts/START_C1.md` ... `START_C4.md` (copy first-message prompt to new chat)

## Setup: Windows PowerShell (after cloning GitHub main and applying reviewed starter)

```powershell
cd <PATH_TO_YOUR_GIT_CLONE>
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
# EDIT .env locally, never commit it.
docker compose up -d timescaledb
python -m alembic upgrade head
python -m pytest -q
python -m scripts.setup.validate_demo_topology
```

Use Python **3.12**, as pinned by `pyproject.toml`. `.env` credentials are private. For integration tests ensure local PostgreSQL is running and `psycopg` is installed. The uploaded snapshot was checked in a limited Python 3.13 environment: 83 contract/unit tests passed with a DB-dependent unit deselected; a broad run had 84 passes, 1 failed and 10 errors due to missing `psycopg`, NOT evidence of production failure.

## Apply starter overlay safely to Git checkout

Unzip `GeoNex_Main_Branch_Starter_Overlay_2026-12-07.zip` into a SEPARATE temporary directory, not directly into your clone. On a clean fresh `feature/core-starter-20261207` branch:

```powershell
python C:\path\to\extracted_overlay\APPLY_STARTER_SAFELY.py --repo C:\path\to\J26-IT-331
# Review the dry-run ADD/APPEND/SKIP list, then:
python C:\path\to\extracted_overlay\APPLY_STARTER_SAFELY.py --repo C:\path\to\J26-IT-331 --apply
git status --short
git diff --check
```

The script verifies the included manifest/checksums, refuses conflicting files, never deletes anything and only appends to README/.gitignore. If using the standalone script, add `--overlay C:\path\to\extracted_overlay`. The FULL repo ZIP is for inspection, not to overwrite a live clone.

## Suggested first merge sequence

1. **Core**: open one PR with this reviewed starter and exact shared-data contract proposals. Merge to `main` after tests.
2. Each component owner creates a fresh `feature/c1-...`, `feature/c2-...`, `feature/c3-...`, `feature/c4-...` branch from **updated main**.
3. In parallel: C4 packet trust; C1 datasets/credibility; C2 deterministic expected-report monitor; C3 historical-data + forecasting baselines; Core device registry + two-arm firmware interfaces + VPS sync + apps.
4. Merge only tested, interface-compatible PRs. Run staging integration with physical Zone 01 and Zone 02 when Arm 02 is built.

## Explicit boundaries

- Exactly two **physical** demo arms are finalized: each hub + Type A + Type B + independent Backup Pipe; one shared Main Black Box/AI host. Arm 01 reported built, Arm 02 planned for construction.
- Primary pipes -> hub: bidirectional wired **UART TX/RX**. Hub and Backup -> Black Box: independent **bidirectional LoRa**, with authenticated commands and ACK/response tests.
- System remains dynamic (not hardcoded to two zones). No unverified maximum pipe count, 10 km LoRa guarantee or landslide coverage radius.
- Existing C1–C4 and finalized C3 scientific objectives **must not be redesigned**.
- C3 live risk outputs must never equate a missing forecast with LOW/SAFE; no automatic all-clear when a forecast window ends.

## Handover to a new ChatGPT chat

Tell it to read `DEVELOPMENT_HANDOVER_2026-12-07.md`, `AGENTS.md`, the owner-specific `docs/components/C?_DEV_START.md`, then inspect current branch files before coding. Say `I'm C1` (or C2/C3/C4) and provide the owner-specific prompt file. This document is a handoff, not a guarantee of automatic persistent memory.

## Next milestone — shared UI and Markdown browser

After applying the updated **Core UI bootstrap overlay**, read `docs/development/CORE_UI_BOOTSTRAP_RUNBOOK.md` and `docs/development/CONCURRENT_DEVELOPMENT_READY.md`.

Run local **preview only** with Python 3.12:

```powershell
python -m pip install -e ".[dev,ui]"
$env:GEONEX_UI_PREVIEW_ENABLED="1"
python -m apps.api.bootstrap
```

Browse `http://127.0.0.1:8000/ui/admin/` or `/ui/customer/`; Admin → **Project documents** reads the checked-in `.md` files. This does NOT implement authentication, live data, model training or operating-mode control. **Do not deploy externally.**
