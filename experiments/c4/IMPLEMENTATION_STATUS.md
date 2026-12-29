# C4 — Implementation Status

> Current status: see the "Security & hardware-integration checkpoint (Steps 21–30)" at the end of this file for the latest state. Earlier sections are retained as historical implementation evidence.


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

## Latest development checkpoint: 2026-12-21

### Current development status

Branch: C4_V2

Latest selected C4 regression tests:
- Unit: 489 passed.
- Integration: 175 passed.
- Total: 664 passed.
- Failed: 0.
- Ruff and JavaScript syntax checks: Passed.

The previous 575-test committed checkpoint has been expanded
by 89 passing tests.

### Implemented and research-validated

- ECDSA-based signed telemetry and certificate verification.
- Mandatory identity, authentication, integrity, freshness
  and replay protection.
- Fail-closed security routing and evidence publication.
- Local PostgreSQL ingestion inbox and replay persistence.
- Accepted telemetry storage and C1 receipt tracking.
- Frozen research behavioral ML model integration.
- Firmware interoperability reference verification.
- Offline signed telemetry capture and dataset export.
- Research recovery authorization and transactional historical
  recovery prototype.
- Acknowledged operating-mode context and dynamic ML tests.
- Process-local ingestion rate limiting.
- Transactional PostgreSQL inbox capacity protection.
- Read-only simulated retention planning.
- Authorized ingestion and security monitoring.
- Enhanced C4 overview and Security alerts dashboard.

### Remaining development work

1. Physical IoT firmware interoperability testing.
2. Genuine ESP32 and LoRa signed telemetry collection.
3. Controlled physical security experiment execution.
4. Physical dataset labeling and independent ML evaluation.
5. Real C4-to-C1 end-to-end handover verification.
6. Coordinated C2 recovery and C3 operating-mode integration.
7. Core-owned production API and database migration approval.
8. Production device enrollment, TLS and credential management.
9. Distributed admission controls and capacity validation.
10. Approved retention and archival policy execution.
11. Final physical and system-wide validation.

Local research implementation is not equivalent to completed
production Core integration.

C1 receipt tracking is implemented, but actual downstream
C1 processing acknowledgements have not been demonstrated
in the observed research dashboard.

Physical hardware verified: False.
Production approved: False.

## Frontend consistency checkpoint: 2026-12-21

### C4 frontend consistency enhancement

Status: IMPLEMENTED AND REGRESSION TESTED.

The security overview, packet activity, alerts, rejection reasons, device
trust, certificates, integrity, replay, behavioral anomalies, quarantine,
assessment history, evidence viewer and event log use consistent visual
components while preserving their page-specific semantics.

The component continues to consume stored backend evidence without
performing cryptographic or ML security decisions in the browser.

Validation:
- C4 unit tests: 495 passed.
- C4 integration tests: 175 passed.
- Frontend contract/regression tests: 23 passed, included in unit total.
- Ruff, JavaScript syntax and Git diff checks: passed.

Remaining work:
- Physical signed telemetry collection and hardware validation.
- End-to-end C4 accepted telemetry delivery to C1.
- Final integrated research evaluation.
- Production approval and operational readiness assessment.

## C4-to-C1 integration checkpoint: 2026-12-21

The current C4-side accepted telemetry and transactional C1 handoff
implementation has been developed and regression tested.

Current capabilities supersede earlier proposed-only descriptions
of C4-side persistence and handoff implementation.

- Persistent accepted telemetry storage.
- Transaction-bound C1 handoff worker.
- Explicit source-origin filtering.
- Acknowledgement receipts and retry protection.
- Multi-measurement packet preservation.
- Refusal of inconsistent and model-unavailable assessments.

Validation:
- C4 unit tests: 495 passed.
- C4 integration tests: 185 passed.
- C1-C4 contract tests: 7 passed.
- Combined selected tests: 687 passed.
- Accepted telemetry integration tests: 24 passed (included above).
- Ruff and Git diff validation: passed.

The C1 developer integration guide is available in
C1_HANDOFF_DEVELOPER_GUIDE.md.

Actual C1 model execution, production deployment approval,
physical ESP32/LoRa validation and complete system integration
remain unverified or dependent on team coordination.

Earlier dated inspection results in this document are historical
snapshots and must not be interpreted as the current C4 inventory.

## Security & hardware-integration checkpoint (Steps 21–30)

**Scope:** authenticated gateway receipts, receipt-key lifecycle,
durable outbox recovery, ESP32 node application, GNXLR01 LoRa link
adapter, gateway-to-backend forwarder, operational model promotion
path, inter-component seam tests, threat-model addendum, performance
addendum, operations runbook.

### Completed and tested

| Area | Evidence |
|---|---|
| GNXRCPT1 signed gateway receipts (backend issue + firmware verify + interop) | `gateway_receipt.py`, `postgres_receipt.py`, `c4_receipt.*`, `test_c4_receipt_interop.py`, `RECEIPT.md` |
| Receipt issuer key lifecycle (rotation overlap, validity windows, revocation) | `ReceiptTrustStore`, `KEY_LIFECYCLE.md`, `C4_RECEIPT_MAX_TRUSTED_KEYS` |
| Durable outbox persistence (GNXOBX01 snapshot, fail-closed restore) | `c4_outbox_persist.*`, `OUTBOX.md`, `test_c4_firmware_outbox_persist.py` |
| ESP32 node application (`c4_node` orchestration + `idf_node` example) | `c4_node.*`, `NODE.md`, ESP-IDF build `geonex_c4_node.bin` 361,952 B |
| GNXLR01 LoRa framing/fragmentation/reassembly (software adapter) | `c4_lora.*`, `LORA.md`, `test_c4_firmware_lora.py` (9 cases) |
| Gateway-to-backend forwarder (opaque relay, dedup, pending bounds) | `gateway_forwarder.py`, `GATEWAY.md`, `test_c4_gateway_forwarder.py` |
| Operational model promotion (triple-gated loader + origin allowlist worker) | `runtime_model.load_operational_runtime_model`, `operational_worker.py`, `test_c4_operational_model.py` |
| Inter-component seam: device signature -> worker -> receipt -> forwarder -> verify | `test_c4_receipt_pipeline.py` (5 tests) |
| Threat model addendum T18–T24 + adversarial cases | `experiments/c4/C4_THREAT_MODEL.md` addendum, lora `shape`/`busy` cases |
| Performance/resource addendum (model inference, link budget, firmware sizes) | `PERFORMANCE_VALIDATION_REPORT.md` addendum, `run_link_budget.py` |
| Operations runbook (startup order, promotion, keys, provisioning, recovery) | `components/c4_trust/OPERATIONS.md` |

### Honestly pending (not claimed)

- Physical LoRa radio driver, gateway appliance firmware, over-the-air
  evidence — `firmware/main_gateway` remains a placeholder.
- Production-approved champion model: all datasets are SIMULATED/
  SYNTHETIC; the promotion path exists but no real-data model is
  enrolled.
- Live Postgres end-to-end run of the full chain (unit seams tested;
  integration suite covers the worker path).
- C1 consumer implementation (contract `c1_handoff.py` ready; C1
  package is empty).
- ESP32 on-target crypto timing/energy; duty-cycle/regulatory policy.
- Production deployment itself (Core-owned).
