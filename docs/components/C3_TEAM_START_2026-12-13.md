# GeoNex C3 — Development Start and Team Handover (13 December 2026)

**Workstream:** Risk-First Variable-Horizon Forecasting and Golden Timeline  
**Repo area:** `components/c3_forecasting/`  
**New branch:** `feature/c3-forecasting-and-risk`  
**ChatGPT Project:** **GeoNex Full AI/ML Project**  
**New chat title:** **DEVELOPMENT C3 | GeoNex**

## 1. Setup before coding — Windows and macOS

1. **Core merge gate:** Confirm `docs/development/CONCURRENT_DEVELOPMENT_HANDOVER_2026-12-13.md`, migrations and dashboard files are merged to GitHub `main`. Do not create a component branch from the old main snapshot.
2. Read `docs/development/SETUP_WINDOWS_MACOS.md` for both complete OS sequences (Git, Python 3.12, venv, dependencies, .env, TimescaleDB Docker, Alembic, tests and local dashboards).
3. From clean updated main: `git switch main`, `git pull --ff-only origin main`, `git switch -c feature/c3-forecasting-and-risk`. **Do not switch/pull over uncommitted work.**
4. Windows PowerShell activates `.\.venv\Scripts\Activate.ps1` and uses `py -3.12`; macOS activates `source .venv/bin/activate` and uses `python3.12` to create it.
5. Run `python -m pytest -q`; check that `http://127.0.0.1:8000/ui/admin/` loads with the local preview enabled. Missing component rows are expected until publishers exist.
6. In your ChatGPT Project upload/select shared Markdown files if not already attached. Start a **new chat named `DEVELOPMENT C3 | GeoNex`** and paste the exact prompt in `docs/prompts/START_C3_TEAM_2026-12-13.md`.

## 2. Scientific objective (frozen)

Produce future landslide-event risk timeline as primary outcome, plus future trajectories for all supported sensor families; propose conditional mode schedules for Core Decision Engine.

### X / context inputs

Versioned trusted as-of Golden Timeline, temporal gaps Δt, missingness, C1/C2/C4 decisions and provenance, actual applied mode history, environmental family readings, event label history with independently verified no-event coverage.

### Y / output labels

(1) Actual future environmental values at requested supported horizons; (2) independently verified landslide events within forecast horizon, with censoring and proper negative follow-up.

### Research candidates / evaluation

Persistence/boosted-tree baselines; standard GRU, Time-Aware GRU and GRU-D forecaster; calibrated boosted discrete-time hazard candidate if independent labels exist. Distinct compatible champions per genuinely distinct task.

## 3. First implementation milestone

Audit Golden-as-of availability, build time-aware environmental forecasting dataset with a real/provenance split, implement persistence baseline and horizon validation. Draft independent-event label audit before claiming a landslide-risk trained model.

## 4. Required evidence and acceptance tests

Sensor MAE/RMSE and interval coverage by horizon, missingness/mode ablations; event recall, precision, Brier/calibration, false alerts per time and lead time ONLY with independent landslide event truth.

Keep an immutable dataset manifest (origin, station/site, calibration, label evidence, test/split version and code commit), avoid temporal/group/device leakage and give reproducible tests in `tests/` with your branch. Include physical versus synthetic/demo versus external provenance in reports.

## 5. Interfaces with dashboard and other components

Versioned environmental trajectories and future risk timeline via `shared/contracts/c3_forecasting.py`; use recorded eligible Golden snapshots. Mode proposals never execute directly; route through Core Decision Engine.

`apps/observability/` is Core-owned and provides typed builders/append helpers. **Component members should call it, not directly edit its implementation or migration.** Dashboard's Data & Integrity and Security pages show only persisted, source-scoped events, no generated fake data. Reference `docs/development/OBSERVABILITY_DATA_CONTRACTS.md` and `docs/development/SHARED_DASHBOARD_COMPONENT_OWNERSHIP.md`.

## 6. Boundaries / research integrity

Do not use C1 VALID_EVENT or C2 possible zone damage as event labels. Do not relabel missing as low risk. Reforecast with new evidence, not online weight retraining. No fabricated accuracy based on synthetic-only events.

## 7. Exact PR handover requirements

Include: changed file map, original dataset provenance, training/validation/test split description, baseline and candidate outcomes, failures and limitations, frozen interfaces respected, reproducible tests with outcomes, safe migration/rollback notes, sample **redacted non-secret** evidence contract, and a note about interactions with each upstream/downstream team. Merge only after Core interface review if shared files are affected.

## 8. ChatGPT continuation instructions

In **GeoNex Full AI/ML Project**, create chat titled **DEVELOPMENT C3 | GeoNex** and paste the complete Markdown content of `docs/prompts/START_C3_TEAM_2026-12-13.md`. The chat must first inspect that user's actual latest code and reproduce tests; it must not assume branch changes have already merged.
