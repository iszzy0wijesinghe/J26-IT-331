# GeoNex C2 — Development Start and Team Handover (13 December 2026)

**Workstream:** Mode-Aware Silent Telemetry & Backup Pipe Verification  
**Repo area:** `components/c2_diagnostics/`  
**New branch:** `feature/c2-monitor-and-diagnosis`  
**ChatGPT Project:** **GeoNex Full AI/ML Project**  
**New chat title:** **DEVELOPMENT C2 | GeoNex**

## 1. Setup before coding — Windows and macOS

1. **Core merge gate:** Confirm `docs/development/CONCURRENT_DEVELOPMENT_HANDOVER_2026-12-13.md`, migrations and dashboard files are merged to GitHub `main`. Do not create a component branch from the old main snapshot.
2. Read `docs/development/SETUP_WINDOWS_MACOS.md` for both complete OS sequences (Git, Python 3.12, venv, dependencies, .env, TimescaleDB Docker, Alembic, tests and local dashboards).
3. From clean updated main: `git switch main`, `git pull --ff-only origin main`, `git switch -c feature/c2-monitor-and-diagnosis`. **Do not switch/pull over uncommitted work.**
4. Windows PowerShell activates `.\.venv\Scripts\Activate.ps1` and uses `py -3.12`; macOS activates `source .venv/bin/activate` and uses `python3.12` to create it.
5. Run `python -m pytest -q`; check that `http://127.0.0.1:8000/ui/admin/` loads with the local preview enabled. Missing component rows are expected until publishers exist.
6. In your ChatGPT Project upload/select shared Markdown files if not already attached. Start a **new chat named `DEVELOPMENT C2 | GeoNex`** and paste the exact prompt in `docs/prompts/START_C2_TEAM_2026-12-13.md`.

## 2. Scientific objective (frozen)

Detect missed expected reports independently, diagnose NORMAL / COMMUNICATION_FAILURE / HARDWARE_FAILURE / POSSIBLE_ZONE_DAMAGE, and preserve tested recovery provenance.

### X / context inputs

ACKed applied operating mode and policy version, expected deadline, last accepted message, packet sequence, gateway RSSI/SNR/retry, hub and neighbor health, recent C1/C4, independent Backup LoRa verification response.

### Y / output labels

`NORMAL`, `COMMUNICATION_FAILURE`, `HARDWARE_FAILURE`, `POSSIBLE_ZONE_DAMAGE`; the last is an unconfirmed hypothesis, not a verified landslide.

### Research candidates / evaluation

Deterministic mode-aware ExpectedReportMonitor first; fixed timeout baseline; Random Forest diagnosis and XGBoost challenger; deterministic policy for recovery/escalation.

## 3. First implementation milestone

Implement expected-report schedule and silence-event builder using real applied mode + ACK. Inject hub power/UART/radio failure scenarios. Publish SILENCE_DETECTED events and a baseline diagnosis using original contract. Build physical Backup Pipe request/response test plan.

## 4. Required evidence and acceptance tests

Latency, correct silence detection per mode, diagnosis accuracy/confusion matrix, with-vs-without Backup Pipe ablation, 2-zone isolation, replay provenance and recovery success/failure.

Keep an immutable dataset manifest (origin, station/site, calibration, label evidence, test/split version and code commit), avoid temporal/group/device leakage and give reproducible tests in `tests/` with your branch. Include physical versus synthetic/demo versus external provenance in reports.

## 5. Interfaces with dashboard and other components

`ExpectedObservation`, `SilenceEvent`, `C2Diagnosis`, `RecoveryEvent`. Publish `from_c2_silence`, `from_c2_diagnosis`, and `backup_event` (REQUEST/RESPONSE/TIMEOUT). Link observations with real packet/observation ID, never invented values.

`apps/observability/` is Core-owned and provides typed builders/append helpers. **Component members should call it, not directly edit its implementation or migration.** Dashboard's Data & Integrity and Security pages show only persisted, source-scoped events, no generated fake data. Reference `docs/development/OBSERVABILITY_DATA_CONTRACTS.md` and `docs/development/SHARED_DASHBOARD_COMPONENT_OWNERSHIP.md`.

## 6. Boundaries / research integrity

Do not interpret silence alone as landslide; independent Backup Pipe must actually receive a command and respond over direct LoRa, not rely on Hub. Only C4-/C1-eligible recovered evidence may enter Golden.

## 7. Exact PR handover requirements

Include: changed file map, original dataset provenance, training/validation/test split description, baseline and candidate outcomes, failures and limitations, frozen interfaces respected, reproducible tests with outcomes, safe migration/rollback notes, sample **redacted non-secret** evidence contract, and a note about interactions with each upstream/downstream team. Merge only after Core interface review if shared files are affected.

## 8. ChatGPT continuation instructions

In **GeoNex Full AI/ML Project**, create chat titled **DEVELOPMENT C2 | GeoNex** and paste the complete Markdown content of `docs/prompts/START_C2_TEAM_2026-12-13.md`. The chat must first inspect that user's actual latest code and reproduce tests; it must not assume branch changes have already merged.
