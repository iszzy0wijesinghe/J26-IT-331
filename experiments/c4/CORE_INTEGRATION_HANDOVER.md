# C4 → Core Integration Handover

Component: **C4 — Fail-Closed Telemetry Trust and Behavioral Security**
Branch: `C4_V2` · Date: 2026-12-18 · Status: **CORE INTEGRATION READINESS**
Audience: Core developer + project lead.

This document is the single handover artifact. Detailed background lives
in `ARCHITECTURE.md`, `SECURITY_MODEL.md`, `BEHAVIORAL_ML.md`,
`INTEGRATION.md`, `VALIDATION_REPORT.md`, `API_INTEGRATION_PROPOSAL.md`,
`DB_MIGRATION_PROPOSAL.md` (same directory).

---

## 1. What C4 is (implemented, tested)

A two-layer telemetry trust pipeline:

1. **Deterministic gate** — X.509 path validation against a configured
   GeoNex root + ECDSA-P256-SHA256 signature verification over a
   deterministic `GNXPKT1` canonical encoding + freshness vs gateway UTC +
   authenticated replay protection. Five mandatory checks; any failure →
   `UNTRUSTED` + `REJECT`.
2. **Behavioral ML** — versioned causal feature extraction
   (`C4FS_BEHAVIORAL_V1`) → preprocessing → champion model → suspicious
   probability → `SUSPICIOUS`/`QUARANTINE` or `TRUSTED`/`ACCEPT`.
   Model absence/error → `QUARANTINE` (`MODEL_UNAVAILABLE`), never
   silent trust. ML can never override a mandatory failure.

Output contract: frozen `shared.contracts.c4_trust.C4TrustAssessment`.
Evidence: `EvidenceEvent` via Core's `from_c4` + C4-owned enrichment.

## 2. Service interfaces (implemented — do not change without C4)

```python
# components/c4_trust/service.py
service = C4TrustService(
    gate,                      # CryptographicGate (built once per deployment)
    feature_extractor,         # BehavioralFeatureExtractor (optional)
    model=...,                 # BehaviorModelLike or None
    model_preprocessor=...,    # fitted FeaturePreprocessor or None
    config=ServiceConfig(suspicious_threshold=0.5, ...),
)

assessment = service.assess_packet(raw, expected_device_id=..., expected_zone=...,
                                   at_time=..., recovery_context=..., ...)
assessment = service.assess_and_publish(raw, packet=telemetry_packet,
                                        session=db_session, ...,
                                        publisher=None)   # default: append_evidence
```

Supporting constructors (all component-owned):
`CertificateAuthority.generate()` → `authorize_device` → device key/CSR →
`issue_device_certificate`; `DeviceRegistry` + `CertificateValidator` +
`SignatureVerifier` → `CryptographicGate(verifier, freshness_checker=...)`;
`load_champion(dir)` → fitted model + preprocessor.

## 3. What is PROPOSED vs IMPLEMENTED

| Item | State |
| --- | --- |
| All crypto/gate/ML/service code + 185 tests | **IMPLEMENTED + TESTED** |
| Evidence publication path (`assess_and_publish`) | **IMPLEMENTED** (in-memory deps) |
| `POST /api/v1/telemetry/ingest` endpoint | **PROPOSED** — `API_INTEGRATION_PROPOSAL.md` |
| `telemetry_adapter.py` (SignedPacket→TelemetryPacket) | **PROPOSED** — C4-owned, can implement on approval |
| `c4_devices` / `c4_device_certificates` / `c4_replay_*` tables | **PROPOSED** — `DB_MIGRATION_PROPOSAL.md` |
| Persistent registry/replay backend (`C4_REGISTRY_BACKEND`) | **PROPOSED** |
| Frontend empty-zone 400 fix | **PROPOSED** (one-line, Core-owned) |
| RF/XGBoost/Isolation Forest candidates | **PROPOSED** — needs dep approval |
| ESP32 firmware | **PLAN ONLY** — `INTEGRATION.md` §4 |

## 4. API integration requirements (for Core)

- New Core-owned router; `POST /api/v1/telemetry/ingest`.
- Body: raw `c4pkt/1` envelope (unmodified) + server-side
  `expected_device_id`/`expected_zone` (never device-supplied).
- Response: serialized `C4TrustAssessment` (frozen contract — no new
  response schema).
- One transaction: evidence + trusted-history write commit together;
  publication failure → rollback → fail closed.
- Routing: ACCEPT → trusted pipeline (C1/C2/C3/Golden); QUARANTINE →
  audit-only store; REJECT → evidence only.
- Full detail: `API_INTEGRATION_PROPOSAL.md` §2–§8 (incl. 4 open questions).

## 5. Database integration requirements (for Core)

- One Alembic revision (`down_revision = 79d2e4f0c136`) creating four
  tables: `c4_devices`, `c4_device_certificates`, `c4_replay_packets`,
  `c4_replay_sessions` — full DDL/indexes/constraints in
  `DB_MIGRATION_PROPOSAL.md` §2.
- Certificate identity = `sha256:` fingerprint PK; partial unique index
  = one ACTIVE cert per device.
- Replay: packet-id idempotency + monotonic session upsert, atomic,
  preserving the in-memory guard's ordering invariant.
- Reversible downgrade; feature-flag rollout
  `C4_REGISTRY_BACKEND=memory|postgres`.
- 5 open questions in proposal §7 (PEM storage, FKs, retention,
  zone-reassignment audit, naming).

## 6. Transaction & failure semantics (contract C4 already honors)

- `assess_and_publish` stages evidence via `append_evidence` in the
  **caller's** session — never commits, never swallows errors.
- Any publisher/DB error propagates → caller must roll back → no
  acceptance without evidence.
- C4 internal errors → `INTERNAL_VALIDATION_ERROR` → REJECT.
- Behavioral failure → `MODEL_UNAVAILABLE` → QUARANTINE.

## 7. Required Core approvals (blocking list)

1. Ingest endpoint shape/auth/transaction ownership (proposal §8 questions).
2. DB migration revision + open questions (proposal §7).
3. `cryptography>=41,<53` range — spans the v51 `sign()` API change;
   recommend pinning (env: 51.0.1).
4. ML dependency decision (keep pure-Python baselines vs add
   scikit-learn/xgboost/joblib).
5. Empty-zone 400 fix (`zone or None` normalization in `bootstrap.py`;
   optional mirror in `read.py`).
6. `telemetry_adapter.py` — C4-owned; only needs a "yes, build it" to
   proceed without further review.

## 8. Ownership boundaries (unchanged)

- **C4 owns**: `components/c4_trust/*`, `tests/unit/test_c4_*`,
  `tests/fixtures/c4/*`, `experiments/c4/*`, C4 docs.
- **Core owns**: `apps/api/`, `apps/observability/`, `shared/`,
  `database/` (models+migrations), `web/shared/`, other components.
- C4 will not modify Core files; proposals are the review mechanism.

## 9. Testing requirements for integration

Core-side acceptance tests should cover (C4 side already tested):

- End-to-end ingest → assessment → evidence row → routing.
- REJECT/QUARANTINE packets produce evidence but no trusted observations.
- Evidence-write failure rolls back acceptance (fail closed).
- Restart persistence: replay state + registry survive process restart
  (post-migration).
- Concurrent duplicate/replay submissions → exactly one acceptance.
- Dashboard pages render real C4 rows incl. `MODEL_UNAVAILABLE`.

C4-side regression gate for any future change:
`pytest tests/unit -k c4` (185), full suite (304), `ruff check
components/c4_trust tests/unit/test_c4_*.py`, `pip check`.

## 10. Acceptance criteria for "C4 integrated"

1. Real signed packets flow through the approved ingest endpoint.
2. `component_evidence_events` contains C4 ASSESSMENT rows with the
   enriched payload (per-check results, cert fingerprint, scores).
3. ACCEPTed telemetry reaches C1/C2/C3/Golden with trust provenance.
4. REJECT/QUARANTINE telemetry never enters trusted observation history.
5. Registry + replay state survive restarts (post-DB approval).
6. Dashboard Security pages show real (non-fabricated) C4 data.
7. All 304 existing tests still pass.

## 11. External dependencies (not Core)

- **Approved real dataset** → ML validation (`ML_VALIDATION_PLAN.md`).
- **ESP32 + LoRa hardware** → device validation (`HARDWARE_VALIDATION_PLAN.md`).
- Production CA key management (HSM/KMS, rotation, revocation
  propagation) — future hardening.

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
