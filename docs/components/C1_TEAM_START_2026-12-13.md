# GeoNex C1 — Development Start and Team Handover (13 December 2026)

**Workstream:** Rainfall-Regime & Neighbor-Aware Sensor Credibility  
**Repo area:** `components/c1_credibility/`  
**New branch:** `feature/c1-dataset-and-baselines`  
**ChatGPT Project:** **GeoNex Full AI/ML Project**  
**New chat title:** **DEVELOPMENT C1 | GeoNex**

## 1. Setup before coding — Windows and macOS

1. **Core merge gate:** Confirm `docs/development/CONCURRENT_DEVELOPMENT_HANDOVER_2026-12-13.md`, migrations and dashboard files are merged to GitHub `main`. Do not create a component branch from the old main snapshot.
2. Read `docs/development/SETUP_WINDOWS_MACOS.md` for both complete OS sequences (Git, Python 3.12, venv, dependencies, .env, TimescaleDB Docker, Alembic, tests and local dashboards).
3. From clean updated main: `git switch main`, `git pull --ff-only origin main`, `git switch -c feature/c1-dataset-and-baselines`. **Do not switch/pull over uncommitted work.**
4. Windows PowerShell activates `.\.venv\Scripts\Activate.ps1` and uses `py -3.12`; macOS activates `source .venv/bin/activate` and uses `python3.12` to create it.
5. Run `python -m pytest -q`; check that `http://127.0.0.1:8000/ui/admin/` loads with the local preview enabled. Missing component rows are expected until publishers exist.
6. In your ChatGPT Project upload/select shared Markdown files if not already attached. Start a **new chat named `DEVELOPMENT C1 | GeoNex`** and paste the exact prompt in `docs/prompts/START_C1_TEAM_2026-12-13.md`.

## 2. Scientific objective (frozen)

Classify each soil-moisture observation as CLEAN, ANOMALY or VALID_EVENT, preserving plausible genuine wetting and protecting C3 from measurement faults.

### X / context inputs

One observation at an as-of time, same-zone neighbor context (Type A/B independent probes), rolling moisture baseline/rate/stuck, calibrated rain context, health, C4 security eligibility and observed/available timestamps.

### Y / output labels

`CLEAN`, `ANOMALY`, `VALID_EVENT`; use reviewed labels, not inferred landslide-event truth.

### Research candidates / evaluation

Fixed/rule/value-only baseline, Random Forest, XGBoost multiclass, LightGBM challenger. Same labeled dataset and leakage-safe time/site/event splits.

## 3. First implementation milestone

Audit C1_Validation.csv or available real Hollin Hill data, record provenance, freeze labeling and feature spec, implement deterministic dataset builder, basic rule baseline, initial held-out tests and label distribution. Do not start by tuning final boosted model.

## 4. Required evidence and acceptance tests

Macro-F1, class precision/recall, VALID_EVENT falsely rejected as ANOMALY, rainfall- and neighbor-context ablations, confidence calibration and missing-context tests.

Keep an immutable dataset manifest (origin, station/site, calibration, label evidence, test/split version and code commit), avoid temporal/group/device leakage and give reproducible tests in `tests/` with your branch. Include physical versus synthetic/demo versus external provenance in reports.

## 5. Interfaces with dashboard and other components

`C1CredibilityAssessment` (`shared/contracts/c1_credibility.py`) for each original observation. Publish `from_c1(assessment, observation)` via `append_evidence()` and ensure `C1 CLEAN` never claims C4 trust.

`apps/observability/` is Core-owned and provides typed builders/append helpers. **Component members should call it, not directly edit its implementation or migration.** Dashboard's Data & Integrity and Security pages show only persisted, source-scoped events, no generated fake data. Reference `docs/development/OBSERVABILITY_DATA_CONTRACTS.md` and `docs/development/SHARED_DASHBOARD_COMPONENT_OWNERSHIP.md`.

## 6. Boundaries / research integrity

Do not modify C2 silence logic, C3 risk labels, C4 cryptographic gate, shared database migrations or web UI without reviewed Core PR. Only compare same-zone physically appropriate neighbors; different-depth signals may differ legitimately.

## 7. Exact PR handover requirements

Include: changed file map, original dataset provenance, training/validation/test split description, baseline and candidate outcomes, failures and limitations, frozen interfaces respected, reproducible tests with outcomes, safe migration/rollback notes, sample **redacted non-secret** evidence contract, and a note about interactions with each upstream/downstream team. Merge only after Core interface review if shared files are affected.

## 8. ChatGPT continuation instructions

In **GeoNex Full AI/ML Project**, create chat titled **DEVELOPMENT C1 | GeoNex** and paste the complete Markdown content of `docs/prompts/START_C1_TEAM_2026-12-13.md`. The chat must first inspect that user's actual latest code and reproduce tests; it must not assume branch changes have already merged.
