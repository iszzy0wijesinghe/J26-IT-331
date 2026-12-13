# GeoNex C4 — Development Start and Team Handover (13 December 2026)

**Workstream:** Fail-Closed Telemetry Trust & Behavioral Security  
**Repo area:** `components/c4_trust/`  
**New branch:** `feature/c4-trust-and-telemetry`  
**ChatGPT Project:** **GeoNex Full AI/ML Project**  
**New chat title:** **DEVELOPMENT C4 | GeoNex**

## 1. Setup before coding — Windows and macOS

1. **Core merge gate:** Confirm `docs/development/CONCURRENT_DEVELOPMENT_HANDOVER_2026-12-13.md`, migrations and dashboard files are merged to GitHub `main`. Do not create a component branch from the old main snapshot.
2. Read `docs/development/SETUP_WINDOWS_MACOS.md` for both complete OS sequences (Git, Python 3.12, venv, dependencies, .env, TimescaleDB Docker, Alembic, tests and local dashboards).
3. From clean updated main: `git switch main`, `git pull --ff-only origin main`, `git switch -c feature/c4-trust-and-telemetry`. **Do not switch/pull over uncommitted work.**
4. Windows PowerShell activates `.\.venv\Scripts\Activate.ps1` and uses `py -3.12`; macOS activates `source .venv/bin/activate` and uses `python3.12` to create it.
5. Run `python -m pytest -q`; check that `http://127.0.0.1:8000/ui/admin/` loads with the local preview enabled. Missing component rows are expected until publishers exist.
6. In your ChatGPT Project upload/select shared Markdown files if not already attached. Start a **new chat named `DEVELOPMENT C4 | GeoNex`** and paste the exact prompt in `docs/prompts/START_C4_TEAM_2026-12-13.md`.

## 2. Scientific objective (frozen)

Enforce device identity/authentication/integrity/freshness/replay cryptographically BEFORE trusted environmental use, and evaluate behavioral trust as a secondary diagnostic.

### X / context inputs

Packet/device/hub/zone registration, credential mapping, integrity tag/signature, counters/timestamps, gateway RSSI/SNR, retries, battery/current/reboots, rolling statistics and actual applied modes.

### Y / output labels

Mandatory ACCEPT/QUARANTINE/REJECT routing with reason codes; behavioral model labels TRUSTED/SUSPICIOUS (or verified mapping to UNTRUSTED policy). Mandatory fail never overridden by ML score.

### Research candidates / evaluation

Deterministic security verification baseline, existing RF behavioral candidate after review, XGBoost challenger, optional anomaly baseline. Keep fixed 18-feature ML schema only where validated and versioned.

## 3. First implementation milestone

Inspect previous C4 work/code and inconsistent thresholds; produce validated identity/auth/integrity/freshness/replay tests and explicit routing policy. Build packet test harness with genuine, tampered, stale, duplicate and unauthorized packets.

## 4. Required evidence and acceptance tests

Cryptographic rejection correctness, replay catch rate, attack recall, false accept/reject, security-vs-behavioral-vs-hybrid ablation, device/hub spoof and cross-zone tests, edge latency.

Keep an immutable dataset manifest (origin, station/site, calibration, label evidence, test/split version and code commit), avoid temporal/group/device leakage and give reproducible tests in `tests/` with your branch. Include physical versus synthetic/demo versus external provenance in reports.

## 5. Interfaces with dashboard and other components

`C4TrustAssessment` with packet ID, mandatory pass, routing outcome, score/reasons via `from_c4(assessment, packet)` and `append_evidence`. Rejected raw packets may be retained for forensic logging but cannot enter trusted ML.

`apps/observability/` is Core-owned and provides typed builders/append helpers. **Component members should call it, not directly edit its implementation or migration.** Dashboard's Data & Integrity and Security pages show only persisted, source-scoped events, no generated fake data. Reference `docs/development/OBSERVABILITY_DATA_CONTRACTS.md` and `docs/development/SHARED_DASHBOARD_COMPONENT_OWNERSHIP.md`.

## 6. Boundaries / research integrity

Never send secret keys or token material into evidence payload/UI. Do not claim remote firmware attestation if firmware does not implement it. C1 cannot override a C4 failure. No exposed security actions through local Admin preview.

## 7. Exact PR handover requirements

Include: changed file map, original dataset provenance, training/validation/test split description, baseline and candidate outcomes, failures and limitations, frozen interfaces respected, reproducible tests with outcomes, safe migration/rollback notes, sample **redacted non-secret** evidence contract, and a note about interactions with each upstream/downstream team. Merge only after Core interface review if shared files are affected.

## 8. ChatGPT continuation instructions

In **GeoNex Full AI/ML Project**, create chat titled **DEVELOPMENT C4 | GeoNex** and paste the complete Markdown content of `docs/prompts/START_C4_TEAM_2026-12-13.md`. The chat must first inspect that user's actual latest code and reproduce tests; it must not assume branch changes have already merged.
