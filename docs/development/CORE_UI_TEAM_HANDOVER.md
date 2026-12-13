# GeoNex — Core Bootstrap + Shared Dashboards Team Handover

**Project:** J26-IT-331, GeoNex  
**Decision date:** 2026-12-07  
**Release:** Core UI bootstrap 0.2.0-dev  
**Authority:** User-finalized two-physical-arm design, existing shared research contracts, staged Core PR approval.  
**Status:** Development-ready starter (not a completed IoT/ML/product deployment).

## What is implemented and testable

1. Repository source preserved from uploaded `J26-IT-331-main.zip` + reviewed earlier starter overlay.
2. Two-arm design fixture and dynamic-zone structural validator; no physical validation of Arm 02.
3. A shared zero-dependency browser UI foundation under `web/shared/`.
4. Admin routes: overview, sites, devices, sensor monitoring, future timelines, ML candidates, incidents, users/roles, customers, communications, audit and Markdown documents.
5. Customer routes: overview, forecast timeline, warnings, properties, profile.
6. FastAPI local read-only bootstrap and docs catalog, with explicit loopback / opt-in safeguards.
7. Versioned Markdown files and C1–C4 development instructions in the **repository**.
8. Unit/contract tests of UI boundaries, topology fixture and docs allowlist.
9. A checksum-verified, no-delete overlay installer accepting only known baseline hashes.

**Important:** Navigation and cards are **scaffolds**. They are not functioning production login, RBAC, live data, trained models, weather warnings, customer registration, Android apps or SMS delivery. These are Core/component implementation tasks.

## Baseline code preservation

Do not overwrite or delete `shared/contracts`, `shared/enums`, database migrations, ingestion, tests, simulation or original `docs/`. The Core overlay only adds and makes bounded changes (`README.md`, `.gitignore` where applicable, `pyproject.toml` and previously reviewed starter files). Every replacement requires a known baseline SHA-256 match; any conflict must be reviewed manually.

## How to start (Windows PowerShell)

```powershell
# Start from the current real remote main, not by copying a full ZIP over an active clone.
git switch main
git pull --ff-only origin main
git switch -c feature/core-shared-ui-md-bootstrap-20261207

# Extract GeoNex_CORE_UI_Overlay_2026-12-07.zip to C:\Temp\GeoNexCoreOverlay
py -3.12 C:\Temp\GeoNexCoreOverlay\CORE_UI_APPLY_SAFELY.py --repo C:\path\to\J26-IT-331
# Inspect ADD/SKIP/REPLACE. If there is an unexpected difference, stop.
py -3.12 C:\Temp\GeoNexCoreOverlay\CORE_UI_APPLY_SAFELY.py --repo C:\path\to\J26-IT-331 --apply

py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev,ui]"
python -m pytest -q tests/contract tests/unit
python -m scripts.setup.validate_demo_topology
python -m ruff check apps/api/bootstrap.py tests/unit/test_ui_bootstrap.py

# Local preview (NO real auth or customer data):
$env:GEONEX_UI_PREVIEW_ENABLED="1"
python -m apps.api.bootstrap
```

**Browser:** http://127.0.0.1:8000/ui/admin/ and http://127.0.0.1:8000/ui/customer/. Admin → Project documents reads Markdown physically stored in `docs/`.

After manual UI review: commit/PR the Core branch; merge to `main` only after team review and tests.

## Next branch ownership

| Prompt user says | Component owner | Start files | First contribution |
| --- | --- | --- | --- |
| `I'm C1` | C1 | `docs/prompts/START_C1.md`, `docs/components/C1_DEV_START.md` | Audited credibility dataset, rainfall/neighbor baseline |
| `I'm C2` | C2 | `docs/prompts/START_C2.md`, `docs/components/C2_DEV_START.md` | Mode-aware expected-report monitoring + silence episodes |
| `I'm C3` | C3 | `docs/prompts/START_C3.md`, `docs/components/C3_DEV_START.md` | Environmental forecasting baseline and independently defined event-risk target |
| `I'm C4` | C4 | `docs/prompts/START_C4.md`, `docs/components/C4_DEV_START.md` | Mandatory trust-gate tests and behavioral dataset audit |
| `I'm Core` | Core | `docs/prompts/START_CORE_UI.md`, `docs/development/UI_SERVICE_OWNERSHIP.md` | Authenticated API/RBAC + registries + IoT service wiring |

All branches originate from the **same reviewed main commit**, not different snapshots. PRs modifying shared contracts require explicit review from affected owners. Component owners do not independently change shared frontend permissions.

## Finalized architecture boundaries

- **Physical demo:** two monitoring arms each Hub + Type A + Type B + independently powered Backup Pipe; one shared Main Black Box and AI host.
- **Primary wired links:** UART TX/RX; **radio:** independent bidirectional LoRa to central gateway.
- **C1:** CLEAN / ANOMALY / VALID_EVENT based on context; VALID_EVENT does not mean confirmed landslide.
- **C2:** expected-report monitor, silence diagnosis and independent Backup Pipe verification; possible zone damage not a confirmed landslide.
- **C3:** risk-first, all-sensor future forecasting, irregular time, Golden Timeline, future risk timeline, conditional modes. Independent landslide-event truth required for scientific validation.
- **C4:** mandatory cryptographic trust verification + behavioral ML; rejected packets never become eligible by ML score alone.
- **Decision Engine:** owns safety policy and real physical commands; no automatic LOW/ALL CLEAR on missing forecasts.
- **MLOps:** one offline candidate/champion workflow and separate online inference; compatible release bundle.
- **VPS:** admin/customer/survey APIs, owned customer/property registry and protected notifications; durable sync with local AI DB.
- **GIS:** device/property coordinates with accuracy and approval; provisional MVP polygons must not be presented as geotechnically validated exposure extents.

## Scientific and engineering blockers

- Independent event labels for C3, real rainfall calibration, physical Arm 02 build/validation, secure UART/LoRa command/ACK protocols, validated LoRa capacity/range, authenticated device behavior, production auth/RBAC, reliable VPS sync, customer/affected-area privacy and safety tests.
- No software-only dashboard view can resolve these by itself.

## New Chat starter prompt (short)

> I'm Core. Continue GeoNex from the newest reviewed `main`. Read `AGENTS.md`, `DEVELOPMENT_HANDOVER_2026-12-07.md`, `docs/development/CORE_UI_TEAM_HANDOVER.md`, `CORE_UI_BOOTSTRAP_RUNBOOK.md`, and `UI_SERVICE_OWNERSHIP.md`. Inspect the actual files and tests. The two physical arms and C1–C4 objectives are frozen. Core UI is a local-only preview, not production. Begin with an authenticated API and server-side RBAC integration plan, reporting exact file changes, source code, tests and PR evidence. Do not delete working code or claim simulated data as live.
