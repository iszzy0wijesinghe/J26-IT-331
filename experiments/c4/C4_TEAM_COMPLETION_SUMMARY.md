# C4 — Team Completion Summary & Run Guide

**Component:** C4 — Fail-Closed Telemetry Trust & Behavioral Security
**Branch:** `C4_V2` · **Project:** J26-IT-331 GeoNex V2
**Date:** 2026-12-19 · **Tests:** 344 passed / 0 failed (225 C4) · Ruff clean

> Honest-status document: everything below is labeled
> **COMPLETED & TESTED**, **IMPLEMENTED — INTEGRATION PENDING**,
> **AWAITING CORE APPROVAL**, **AWAITING HARDWARE**, or
> **AWAITING REAL DATA**. Nothing is claimed beyond what was executed.

---

## Part 1 — Run it yourself (5 minutes)

All commands from repo root `C:\Users\HP\Desktop\J26-IT-331`, venv active
(`.\.venv\Scripts\Activate.ps1`) or use `.\.venv\Scripts\python.exe`.

### Step 0 — Database (once)

```powershell
docker compose up -d          # PostgreSQL/TimescaleDB on 127.0.0.1:5433
.\.venv\Scripts\python.exe -m alembic upgrade head   # if not already applied
```

### Step 1 — Start the API backend (terminal 1)

```powershell
$env:GEONEX_UI_PREVIEW_ENABLED="1"
$env:GEONEX_OBSERVABILITY_DB_ENABLED="1"
.\.venv\Scripts\python.exe -m uvicorn apps.api.bootstrap:app --host 127.0.0.1 --port 8000
```

### Step 2 — Start the dev UI proxy (terminal 2)

```powershell
.\.venv\Scripts\python.exe scripts/dev_ui_proxy.py
```

### Step 3 — Open the dashboard

**`http://localhost:5500/web/admin/`** → nav group **"C4 Security"**.

(Equivalent without proxy: `http://127.0.0.1:8000/ui/admin/`.)

### Step 4 — Generate demo C4 evidence (optional, populates dashboard)

```powershell
# Real service pipeline, SIMULATED origin, evidence-only:
.\.venv\Scripts\python.exe experiments/c4/demo_publish_assessments.py --devices 4 --packets 6 --include-rejects

# Variants:
#   --model fixed --fixed-prob 0.9   -> all QUARANTINE (suspicious behavior)
#   --model none                    -> all QUARANTINE + MODEL_UNAVAILABLE
#   --include-rejects               -> adds tampered packets -> REJECT
```

Then on any C4 page set **Data origin = "Simulated"** or **"All origins"**
and click **Refresh stored evidence**. Verified result: 27 assessments
(20 ACCEPT / 4 QUARANTINE / 3 REJECT) render in overview, packet activity,
alerts, rejections, anomalies, quarantine, assessments, evidence and
event log.

> These rows are REAL backend-generated assessments (real signatures,
> real gate decisions, real evidence events) — but `source_origin=
> SIMULATED` because they come from `DeviceSimulator`, not hardware.
> They are demo data, clearly labeled, never physical-device claims.

---

## Part 2 — What is complete (all tested)

| # | Part | Status | Where |
|---|---|---|---|
| 1 | Signed packet format `c4pkt/1` + GNXPKT1 canonical binary codec | ✅ TESTED | `components/c4_trust/packet_envelope.py` |
| 2 | Device signing + Python device simulator | ✅ TESTED | `packet_signer.py` |
| 3 | Certificate Authority + device cert lifecycle (ACTIVE/REVOKED/SUPERSEDED, SAN binding) | ✅ TESTED | `certificate_authority.py`, `certificate_validator.py`, `registry.py` |
| 4 | ECDSA P-256/SHA-256 signature verification | ✅ TESTED | `signature_verifier.py` + 2 committed interop vectors |
| 5 | Freshness validation + authorized C2 recovery context | ✅ TESTED | `freshness.py` |
| 6 | Replay protection (packet-id idempotency, sequence, boot reset) | ✅ TESTED in-memory; durable = pending DB approval | `replay_guard.py`, `persistence.py` |
| 7 | Deterministic cryptographic gate — 5 ordered mandatory checks, fail closed | ✅ TESTED | `cryptographic_gate.py` |
| 8 | Behavioral feature extraction `C4FS_BEHAVIORAL_V1` (19 numeric + 1 categorical, causal) | ✅ TESTED | `behavioral_features.py` |
| 9 | Preprocessing + pure-Python models (logistic regression, anomaly baseline) + training/eval pipeline | ✅ TESTED on synthetic data | `preprocessing.py`, `behavior_model.py`, `train.py`, `evaluate.py`, `model_registry.py`, `dataset_loader.py` |
| 10 | Decision service — TRUSTED/ACCEPT, SUSPICIOUS/QUARANTINE, UNTRUSTED/REJECT; ML never overrides gate | ✅ TESTED | `service.py` |
| 11 | Evidence generation + publication via Core adapter in caller transaction | ✅ TESTED | `evidence.py` + `apps/observability/publish.py::from_c4` |
| 12 | Telemetry adapter: signed packet → `TelemetryPacket` contract | ✅ TESTED | `telemetry_adapter.py` (new, 13 tests) |
| 13 | Security-state persistence abstraction (snapshot port + reference stores, restart-safe semantics) | ✅ TESTED; Postgres impl pending schema approval | `persistence.py`, `test_c4_persistence.py` (new, 15 tests) |
| 14 | C4 Security frontend — 10 routes, read-only, evidence-driven, `c4-`/`c4_` naming | ✅ TESTED | `web/shared/c4/c4_security.{js,css}`, C4 section in `api.js` |
| 15 | Security experiments H1–H17 (unknown device, bad sig, revoked/expired cert, tamper, stale, replay, quarantine, model-down, publication failure…) | ✅ 17/17 PASS | `experiments/c4/run_security_experiments.py` |
| 16 | Performance benchmark — 1.34 ms mean / 3.43 ms p99 per assessment | ✅ TESTED | `experiments/c4/run_performance.py` |
| 17 | Python↔firmware interop vectors (byte-exact canonical + signature) | ✅ TESTED | `tests/fixtures/c4/packet_vectors*.json` |
| 18 | ESP32 firmware interop specification | ✅ DOCUMENTED | `experiments/c4/FIRMWARE_INTEROP_SPEC.md` |
| 19 | API integration proposal + Core handover | ✅ DOCUMENTED | `API_INTEGRATION_PROPOSAL.md`, `CORE_API_INTEGRATION_HANDOVER.md`, `C4_CORE_INTEGRATION_READINESS_REPORT.md` |
| 20 | DB migration proposal (4 tables, DDL, atomic replay SQL, rollback) | ✅ DOCUMENTED — awaiting approval | `DB_MIGRATION_PROPOSAL.md` |
| 21 | Demo evidence publisher (this guide's Step 4) | ✅ TESTED | `experiments/c4/demo_publish_assessments.py` |

## Part 3 — Verification commands (run these to prove it)

```powershell
.\.venv\Scripts\python.exe -m pytest -q                 # 344 passed
.\.venv\Scripts\python.exe -m pytest -q tests/unit -k c4  # 225 passed
.\.venv\Scripts\python.exe -m ruff check components/c4_trust tests/unit/test_c4_*.py
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe experiments/c4/run_security_experiments.py   # 17/17 PASS
.\.venv\Scripts\python.exe experiments/c4/run_performance.py 500
```

## Part 4 — Honestly pending (NOT C4-internal work)

| Item | Blocker | Document |
|---|---|---|
| `POST /api/v1/telemetry/ingest` endpoint | Core-owned `apps/api/`; 6 decisions (auth, device→zone source, txn ownership, quarantine storage, status codes, migration) | `CORE_API_INTEGRATION_HANDOVER.md` |
| Postgres persistence (4 tables) | Core migration approval | `DB_MIGRATION_PROPOSAL.md` |
| C1/C2/C3/Golden orchestration | Those components are stubs on this branch; code lives on `origin/C*_V2` | `C4_CORE_INTEGRATION_READINESS_REPORT.md` §5 |
| Real ML accuracy | No approved labeled dataset; synthetic ROC-AUC 0.33–0.77 = mechanics only | `ML_EVALUATION_REPORT.md` |
| ESP32/LoRa hardware validation | No physical hardware; spec + vectors ready | `HARDWARE_VALIDATION_REPORT.md` |
| Production CA key management | Deployment ceremony undefined | `FINAL_C4_VALIDATION_REPORT.md` §11 |

## Part 5 — Key documents map

`experiments/c4/`: `ARCHITECTURE.md`, `SECURITY_MODEL.md`, `BEHAVIORAL_ML.md`,
`INTEGRATION.md`, `VALIDATION_REPORT.md`, `IMPLEMENTATION_STATUS.md`,
`ML_EVALUATION_REPORT.md`, `SECURITY_EXPERIMENT_RESULTS.md`,
`PERFORMANCE_VALIDATION_REPORT.md`, `HARDWARE_VALIDATION_REPORT.md`,
`FIRMWARE_INTEROP_SPEC.md`, `FRONTEND_READINESS.md`,
`C4_FRONTEND_IMPLEMENTATION_REPORT.md`, `CORE_INTEGRATION_HANDOVER.md`,
`API_INTEGRATION_PROPOSAL.md`, `DB_MIGRATION_PROPOSAL.md`,
`C4_CORE_INTEGRATION_READINESS_REPORT.md`, `FINAL_C4_VALIDATION_REPORT.md`,
plus runnable `run_security_experiments.py`, `run_performance.py`,
`demo_publish_assessments.py`.

Component code + tests: `components/c4_trust/` (21 modules),
`tests/unit/test_c4_*.py` (15 files), `tests/fixtures/c4/`.
