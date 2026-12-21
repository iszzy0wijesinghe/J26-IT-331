# C4 — Core Integration Readiness Report (Phase 11)

**Date:** 2026-12-19 · **Branch:** `C4_V2` · **Working tree:** 66 changed
paths, all C4-scope + previously authorized `web/shared` edits. Nothing
committed. Inspection-only phase — no files modified.

---

## 1. Actual repository architecture (verified, not assumed)

### API layer — thinner than the proposal assumed

- `apps/api/` contains **only `bootstrap.py`**: a loopback-gated,
  env-flag (`GEONEX_UI_PREVIEW_ENABLED=1`) read-only preview serving
  `web/` at `/ui` plus `/api/v1/health`, `/api/v1/bootstrap/{topology,
  modules, docs,evidence}`. It is explicitly "NOT the authenticated
  production API" (module docstring).
- **There is no production FastAPI application, no `APIRouter`, no auth,
  no dependency-injection layer anywhere in `apps/`.** Grep for
  `APIRouter|include_router` outside bootstrap returns nothing.
- `apps/decision_engine/__init__.py` and
  `apps/runtime_orchestrator/__init__.py` are **empty stubs**.
- `apps/ingestion/` contains `persistence.py`
  (`persist_telemetry_packet(session, packet)` — idempotent
  `TelemetryPacketRecord` + `SensorObservationRecord` writes, packet-id
  fingerprint conflict detection) and `simulation_loader.py`
  (`load_simulated_telemetry` — batch loader for the same path).

### Persistence layer

- `database/models.py`: exactly **two** tables —
  `telemetry_packets`, `sensor_observations`.
- `database/evidence_models.py`: `component_evidence_events`
  (append-only audit, JSONB payload).
- `database/migrations/versions/`: only **two** migrations —
  `70edc0f1d309` (telemetry tables), `79d2e4f0c136` (evidence events).
  **No device, zone, certificate or replay tables exist.**
- `database/session.py`: `create_database_engine` /
  `create_session_factory` / `session_scope` over
  `settings.database_url` (PostgreSQL via `.env`, port 5433).

### Evidence publication (the one mature integration seam)

- `apps/observability/write.py::append_evidence(session, event)` — stages
  `ComponentEvidenceRecord`, caller owns commit.
- `apps/observability/publish.py` — typed adapters `from_c1`, `from_c2_*`,
  **`from_c4`**, `from_golden`, `backup_event`. `from_c4` enforces
  assessment↔packet consistency and mandatory `routing_outcome`.
- `apps/observability/read.py` — read-only dashboard queries;
  `ALLOWED_PAGES` already includes `security`, `c4`,
  `security-alerts`, `rejections`.

### Components C1/C2/C3

- On `C4_V2` (cut from `main`), `components/c1_credibility`,
  `c2_diagnostics`, `c3_forecasting` contain **only README +
  `__init__.py`** — they are being developed on `origin/C1_V2`,
  `origin/C2_V2`, `origin/C3_V2`. No cross-component code exists on this
  branch to integrate with.

### Device/zone configuration

- `configs/demo/two_arm_topology.json` +
  `shared/config/topology_registry.py` — a **design-only fixture**
  ("DESIGN_ONLY_NOT_LIVE_DEVICE_REGISTRY") mapping zones → hubs/pipes.
  It is not an authoritative production device registry and has no
  authentication semantics.

## 2. C4 integration readiness (this branch)

Everything C4-side required by the proposed ingest flow exists and is
tested (225 C4 tests):

| Step | Component | Status |
|---|---|---|
| Strict envelope parse | `packet_envelope.parse_envelope` | ready |
| Gate (5 mandatory checks) | `cryptographic_gate.CryptographicGate` | ready |
| Signed packet → `TelemetryPacket` | `telemetry_adapter.signed_packet_to_telemetry` | ready (new, 13 tests) |
| Assess + publish evidence in caller txn | `service.C4TrustService.assess_and_publish` | ready |
| ACCEPT write path | `apps.ingestion.persistence.persist_telemetry_packet` | exists (Core-owned, already transactional + idempotent) |
| Durable security state | `persistence.SecurityStateStore` port + in-memory/file refs | port ready; Postgres impl blocked on schema approval |

## 3. The six approval decisions — current status

| # | Decision | Status | Impact if unresolved |
|---|---|---|---|
| Q1 | API auth mechanism (mTLS / gateway token / other) | **OPEN — no auth exists anywhere** | Cannot expose ingest endpoint safely; biggest blocker |
| Q2 | Authoritative `expected_device_id`/`expected_zone` source | **OPEN — only a design-only topology fixture exists** | Adapter enforces whatever is passed; wrong source = wrong trust root |
| Q3 | Transaction ownership | **OPEN — `session_scope` pattern exists; no orchestrator** | `assess_and_publish` already accepts caller session; Core must own commit |
| Q4 | Quarantine storage | **OPEN — evidence-only is implementable today** | Dedicated table = +1 migration |
| Q5 | HTTP convention for REJECT/QUARANTINE | **OPEN** | Cosmetic once contract fixed; recommend 200+assessment always |
| Q6 | Approve 4-table migration (`DB_MIGRATION_PROPOSAL.md`) | **OPEN — no C4 tables exist** | In-memory state lost on restart; multi-process replay unsafe |

## 4. Inconsistencies between proposals and actual code

1. **"New Core-owned router" undersells the gap.** The proposal assumed
   an API app to extend. Reality: no production app exists — Core must
   first create the API surface (app factory, router registration, auth
   dependency, session dependency). This is a larger Core task than
   "add one endpoint."
2. **Q2 has no real candidate yet.** The topology fixture is explicitly
   design-only; `telemetry_packets`/`sensor_observations` contain no
   device registry. Core needs a device→zone authority (new table or
   approved config source) before `expected_zone` can be trusted.
3. **Simulation path bypasses C4 entirely.** `load_simulated_telemetry`
   → `persist_telemetry_packet` writes trusted observations with no
   assessment. Coexistence rule needed: simulated/synthetic data must be
   marked (`source_origin=SIMULATED`) and kept out of trusted physical
   history — the contract already carries `source_origin`, but no policy
   enforces separation yet.
4. **Empty-zone 400:** backend still rejects `zone=` (Core files
   untouched); the C4 frontend now omits the param, so the UI is
   unblocked, but the backend normalization fix remains a valid Core
   cleanup.
5. **C1/C2/C3 absent on this branch** — Phase 15 (downstream
   orchestration, Golden Timeline routing) cannot be implemented or
   tested here; it belongs after those branches merge.
6. `cryptography>=41,<53` spans two `CertificateBuilder.sign()` APIs —
   pinning decision still open.

## 5. Files that would need modification (ownership classified)

**Core-owned (require approval):**

| File | Change |
|---|---|
| `apps/api/` (new module, e.g. `ingest.py` + app factory or `main.py`) | NEW production app + `POST /api/v1/telemetry/ingest` router |
| `apps/api/` auth dependency (new) | Q1 mechanism |
| `apps/api/` or `database/` device→zone source | Q2 |
| `database/models.py` or new `database/c4_models.py` + new migration | Q6 four tables |
| `apps/ingestion/` orchestration (optional) | Route ACCEPT → `persist_telemetry_packet`, QUARANTINE → quarantine store |
| `apps/api/bootstrap.py`, `apps/observability/read.py` | optional empty-zone normalization (cleanup only) |

**C4-owned (ready, no approval needed):**

- `components/c4_trust/telemetry_adapter.py` — done
- `components/c4_trust/service.py` — done
- `components/c4_trust/persistence.py` — port done; `PostgresSecurityStateStore` implementable once Q6 approved
- `components/c4_trust/evidence.py` — done
- C4 tests/fixtures — done

**Shared contracts:** none required — `C4TrustAssessment`,
`TelemetryPacket`, `EvidenceEvent` already suffice.

## 6. Safest first implementation step

**Core side:** approve Q1–Q6 (a single review of
`API_INTEGRATION_PROPOSAL.md` + `DB_MIGRATION_PROPOSAL.md` + this
report), then create the minimal production API skeleton — app factory,
router registration, session dependency, auth dependency — before any
endpoint logic. This is prerequisite for everything else.

**C4 side (can start now, no approval needed):** implement
`PostgresSecurityStateStore` in `components/c4_trust/persistence.py`
against the *proposed* schema using SQLAlchemy Core expressions — code
only, no migration — with unit tests against the store interface and
integration tests marked to run once the migration lands. This keeps C4
ready to flip `C4_REGISTRY_BACKEND=postgres` the day Q6 is approved.

**Not recommended:** writing the migration or endpoint code before Core
sign-off — both live in Core-owned files and would be unauthorized
changes.

## 7. Phase verdict

- Phase 11 deliverable: **complete** (this document).
- Phases 12–14: **blocked on Q1–Q6**; C4-side prerequisites done.
- Phase 15: **blocked on C1/C2/C3 branch merge** + Q2/Q4.
- Phase 16: component-level tests done (H1–H17); API/DB-level tests
  blocked on Phases 12–14.
- Phase 17: done pending live data.
- Phases 18–19: blocked on hardware / real dataset.
- Phase 20–21: partially doable now (deployment doc); final validation
  rerun required after any new changes.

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
