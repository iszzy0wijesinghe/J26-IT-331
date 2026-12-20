# C4 — Implementation Status

**Date:** 2026-12-19 · **Branch:** `C4_V2` · **Test baseline:** 344 passed
(225 C4), Ruff clean on all C4 scope.

## Completed and tested

| Area | Files | Evidence |
|---|---|---|
| Packet envelope `c4pkt/1` + GNXPKT1 canonical codec | `packet_envelope.py` | `test_c4_packet_envelope.py` |
| Device signing / simulation | `packet_signer.py` | `test_c4_packet_signer.py` |
| X.509 CA, device certs, lifecycle | `certificate_authority.py`, `certificate_validator.py`, `registry.py` | `test_c4_certificate_*.py`, `test_c4_registry.py` |
| Signature verification | `signature_verifier.py` | `test_c4_signature_verifier.py` (+2 committed interop vectors) |
| Freshness + C2 recovery context | `freshness.py` | `test_c4_freshness.py` |
| Replay protection | `replay_guard.py` | `test_c4_replay_guard.py` |
| Deterministic gate (5 checks, fail closed) | `cryptographic_gate.py` | `test_c4_cryptographic_gate.py` |
| Behavioral features `C4FS_BEHAVIORAL_V1` | `behavioral_features.py` | `test_c4_behavioral_features.py` |
| Preprocessing / models / training / registry | `preprocessing.py`, `behavior_model.py`, `dataset_loader.py`, `evaluate.py`, `model_registry.py`, `train.py` | `test_c4_behavior_model.py` |
| Decision service + evidence publication | `service.py`, `evidence.py` | `test_c4_service.py` |
| **Telemetry adapter** (new) | `telemetry_adapter.py` | `test_c4_telemetry_adapter.py` (13 tests) |
| **Persistence abstraction** (new) | `persistence.py` + `export_state`/`import_state` in `registry.py` | `test_c4_persistence.py` (15 tests) |
| Frontend (read-only, evidence-driven) | `web/shared/c4/*`, merged C4 section in `web/shared/api.js` | `test_c4_frontend.py` (9 tests) |
| Security experiments H1–H17 | `experiments/c4/run_security_experiments.py` | `SECURITY_EXPERIMENT_RESULTS.md` — 17/17 PASS |
| Performance measurement | `experiments/c4/run_performance.py` | `PERFORMANCE_VALIDATION_REPORT.md` |
| ML evaluation (synthetic) | train pipeline | `ML_EVALUATION_REPORT.md` |

## Implemented — integration pending (Core approval required)

| Item | Blocker |
|---|---|
| `POST /api/v1/telemetry/ingest` endpoint | Core-owned `apps/api/`; auth mechanism undecided → `CORE_API_INTEGRATION_HANDOVER.md` Q1–Q5 |
| Postgres `SecurityStateStore` | Requires approved migration (`DB_MIGRATION_PROPOSAL.md`, 4 tables) |
| Durable multi-process replay state | Same migration; in-memory + snapshot stores tested meanwhile |
| Quarantine record storage | Core decision Q4 |

## Awaiting external dependencies

| Item | Dependency |
|---|---|
| Real ML validation | Approved labeled dataset with provenance (`ML_VALIDATION_PLAN.md`) |
| ESP32/LoRa hardware validation | Physical devices + firmware implementation (IoT/Core track); spec + vectors ready (`FIRMWARE_INTEROP_SPEC.md`) |
| Production CA key management | Deployment ceremony undefined |
| cryptography version pinning | Core decision (`>=41,<53` spans two `CertificateBuilder.sign` APIs) |

## Missing files (intentionally absent)

- No Core-owned modifications: `apps/api/`, `apps/observability/`,
  `shared/contracts/`, `database/`, migrations, other components —
  untouched by design.
- No RF/XGBoost/IsolationForest model code — dependency approval needed.
- No firmware source — belongs to IoT/Core track.

## Test evidence

- `pytest -k c4`: **225 passed**
- Full suite: **344 passed**, 1 pre-existing Starlette warning
- `ruff check components/c4_trust tests/unit/test_c4_*.py`: clean
- `experiments/c4/run_security_experiments.py`: 17/17 PASS
- `experiments/c4/run_performance.py 500`: timings in PERFORMANCE report
- UI smoke: `http://localhost:5500/web/admin/` + `:8000/ui/admin/` serve;
  evidence endpoints return honest `NO_DATA`/`NOT_CONNECTED` states
