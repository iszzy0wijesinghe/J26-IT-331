# C4 experiments — index and implementation progress

Component: **C4 — Fail-Closed Telemetry Trust and Behavioral Security**
Branch: `C4_V2`

## Documents

| Document | Contents |
| --- | --- |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Full architecture + Mermaid diagrams: CA issuance, registration, signing/verification, five mandatory checks, behavioral pipeline, final decision, C1/C2/C3/Golden interaction, DB/dashboard integration |
| [SECURITY_MODEL.md](SECURITY_MODEL.md) | Threat model, trust anchors, ECDSA/X.509 mechanism, certificate lifecycle, `c4pkt/1` + `GNXPKT1` canonical spec, freshness policy, replay methodology, decision table |
| [BEHAVIORAL_ML.md](BEHAVIORAL_ML.md) | Dataset audit, `C4FS_BEHAVIORAL_V1` feature spec, preprocessing, models, split/seed/threshold policy, metrics, artifact layout, limitations |
| [INTEGRATION.md](INTEGRATION.md) | C1/C2/C3/Golden contracts, evidence publication, persistent-storage proposals, dashboard + empty-zone 400 root cause/fix proposal, ESP32 plan, run instructions, remaining tasks |
| [VALIDATION_REPORT.md](VALIDATION_REPORT.md) | 2026-12-18 full-repo checkpoint: 304 tests, Ruff, pip check, docker status, limitations |
| [API_INTEGRATION_PROPOSAL.md](API_INTEGRATION_PROPOSAL.md) | Proposed Core-owned ingest endpoint, request/response contracts, field mapping, transaction boundaries, fail-closed errors |
| [DB_MIGRATION_PROPOSAL.md](DB_MIGRATION_PROPOSAL.md) | Proposed `c4_devices` / `c4_device_certificates` / `c4_replay_*` schema, indexes, atomic upserts, migration & rollback strategy |
| [CORE_INTEGRATION_HANDOVER.md](CORE_INTEGRATION_HANDOVER.md) | Single handover artifact: interfaces, proposed-vs-implemented, approvals needed, acceptance criteria |
| [FRONTEND_READINESS.md](FRONTEND_READINESS.md) | Evidence-field ↔ dashboard compatibility matrix, empty-zone 400 status, post-integration verification checklist |
| [ML_VALIDATION_PLAN.md](ML_VALIDATION_PLAN.md) | Blocked-on-dataset validation procedure, analyses, comparison configs, reporting rules |
| [HARDWARE_VALIDATION_PLAN.md](HARDWARE_VALIDATION_PLAN.md) | ESP32/LoRa test matrix H1–H17, interop vectors, measurements, pass criteria |
| [C4_FRONTEND_IMPLEMENTATION_REPORT.md](C4_FRONTEND_IMPLEMENTATION_REPORT.md) | C4-owned `web/shared/c4/` modules, 10 Security views, shared-file change log, contract tests |

## Milestone status

| Milestone | Status | Evidence |
| --- | --- | --- |
| Part 1 — Certificate Authority | TESTED | `certificate_authority.py`; 19 tests |
| Part 2 — Registry + certificate validation | TESTED | `registry.py`, `certificate_validator.py`; ~45 tests |
| Part 3 — Packet envelope / signer / verifier | TESTED | `packet_envelope.py`, `packet_signer.py`, `signature_verifier.py`; 41 tests + interop vectors |
| Part 4 — Freshness, replay guard, crypto gate | TESTED | `freshness.py`, `replay_guard.py`, `cryptographic_gate.py`; 38 tests |
| Part 5 — Behavioral features | TESTED | `behavioral_features.py`; tests in `test_c4_behavioral_features.py` |
| Part 6 — Dataset/ML pipeline | TESTED (synthetic only) | `dataset_loader.py`, `preprocessing.py`, `behavior_model.py`, `evaluate.py`, `model_registry.py`, `train.py`; `test_c4_behavior_model.py` |
| Part 7 — Decision engine service | TESTED | `service.py`; `test_c4_service.py` |
| Part 8 — Evidence integration | IMPLEMENTED | `evidence.py` + `assess_and_publish`; persistent registry/replay storage = REQUIRES_CORE_APPROVAL |
| Part 9 — Dashboard / empty-zone 400 | IMPLEMENTED (investigation) + REQUIRES_CORE_APPROVAL (fix) | root cause confirmed; proposal in INTEGRATION.md §3 |
| Part 10 — C1/C2/C3 integration | IMPLEMENTED (contract level) | RecoveryContext, trust provenance; downstream wiring owned by peers/Core |
| Part 11 — ESP32 plan | IMPLEMENTED (documentation) | INTEGRATION.md §4; REQUIRES_HARDWARE_VALIDATION |
| Part 12 — Security test coverage | TESTED | 185 C4 unit tests; full suite 304 passed |
| Part 13 — Research docs | IMPLEMENTED | this directory + `components/c4_trust/README.md` |

Statuses: NOT_STARTED / IN_PROGRESS / IMPLEMENTED / TESTED /
BLOCKED / REQUIRES_CORE_APPROVAL / REQUIRES_DATASET /
REQUIRES_HARDWARE_VALIDATION.

## Research-validation notes

- Deterministic gate vs behavioral-ML vs combined comparisons: the gate
  is authoritative; ML is evaluated only post-gate. An ML-only mode is
  NOT offered (would bypass mandatory controls).
- All ML metrics in tests come from the labeled synthetic fixture —
  they evidence pipeline mechanics only, not detection performance.
- No metrics are fabricated; champion selection runs on validation data
  with recorded justification in `training_result.json`.
