# C4 Staged Ingest — Production Design Proposal

Status: **C4 side IMPLEMENTED + TESTED** (inbox store, worker, routing,
event logging). Still awaiting Core approval for: Postgres migration
(Q6), ingest HTTP endpoint + auth (Q1–Q3), quarantine storage (Q4),
HTTP status conventions (Q5), and the real C1 handler (C1 is an empty
stub on this branch).

Implemented (C4-owned, all tests green):
- `components/c4_trust/accepted_telemetry.py` — `c4_accepted_telemetry`
  port + record + `AcceptedTelemetrySink` (DownstreamSink adapter that
  re-verifies ACCEPT/non-duplicate before insert, UNIQUE(packet_id)
  idempotency) + InMemory/Sqlite stores + `list_records` C1 read
  interface. `DownstreamSink.accept` now receives the caller's DB
  `session` so production inserts join the evidence transaction.
- `components/c4_trust/inbox.py` — `InboxRecord`, `InboxStatus`
  (PENDING/PROCESSING/ACCEPTED/QUARANTINED/REJECTED/FAILED),
  `InboxStore` port, `InMemoryInboxStore`, `SqliteInboxStore`
  (real durable table, atomic `BEGIN IMMEDIATE` claims, lease-based
  crash recovery).
- `components/c4_trust/inbox_worker.py` — `InboxWorker`: claim ->
  `ingest_signed_packet` -> route -> status update, one transaction
  per packet, retry with `max_attempts`, replay-state rollback on
  transient failure, pre-assessment rejection evidence for adapter
  errors.
- `components/c4_trust/service.py` — added `replay_guard` property
  (read-only accessor for worker rollback).
- `experiments/c4/demo_staged_ingest.py --inbox-db PATH` — runs the
  full flow through the real SQLite inbox table.

Demos: `demo_staged_ingest.py` (in-memory staging) and
`demo_staged_ingest.py --inbox-db inbox.db` (real table + worker).

## Requested flow and where each piece lives

```
IoT device ──signed GNXPKT1 envelope──> gateway
   │
   ▼  POST /api/v1/telemetry/ingest   (Core-owned, NOT YET BUILT)
┌─────────────────────────────────────────────────────────┐
│ STAGING: c4_ingest_inbox  (temporary table — PROPOSED)   │
│   staging_id, raw_envelope, received_at_utc,            │
│   expected_device_id, expected_zone, source_origin,     │
│   status: RECEIVED -> ASSESSED -> ROUTED / FAILED        │
└─────────────────────────────────────────────────────────┘
   │  drain worker (Core-owned orchestration)
   ▼
components/c4_trust/ingest.py :: ingest_signed_packet()
   parse -> adapter -> CryptographicGate (IDENTITY,
   AUTHENTICATION, INTEGRITY, FRESHNESS, REPLAY)
   -> behavioral ML -> C4TrustAssessment
   │
   ├─ ACCEPT      -> DownstreamSink.accept() -> C1 credibility
   │                (+ Core persists trusted observation via
   │                 persist_telemetry_packet — same transaction)
   ├─ QUARANTINE  -> event log only; optional quarantine table (Q4)
   └─ REJECT      -> event log only; never trusted observations
```

## What already exists (implemented + tested)

| Piece | Location | Status |
|---|---|---|
| Full per-packet pipeline | `components/c4_trust/ingest.py` | ✅ 10 unit tests |
| Temporary inbox (record + stores + atomic claim + recovery) | `components/c4_trust/inbox.py` | ✅ 17 worker/store tests |
| Drain worker (claim→assess→route→status, retry, rollback) | `components/c4_trust/inbox_worker.py` | ✅ tested incl. concurrency |
| Gate + ML + fail-closed routing | `components/c4_trust/service.py` | ✅ 260 C4 tests |
| C1 handoff contract (ACCEPT only, no duplicates) | `DownstreamSink` in `ingest.py` | ✅ tested — real C1 handler MISSING (stub) |
| Event log for ALL outcomes incl. rejects | `component_evidence_events` via `append_evidence` | ✅ live |
| Per-check failure reasons | `security_checks` + `reason_codes` in evidence payload | ✅ |
| Adapter/parse failure audit | inbox `error_code`/`error_detail`; adapter rejects also get REJECT evidence event | ✅ tested |
| Malformed-packet audit | inbox FAILED row only (no packet_id → evidence contract cannot represent it) | ✅ documented limit |

## What is missing (Core-owned, needs approval)

1. **`c4_ingest_inbox` + `c4_accepted_telemetry` tables** — proposed DDL
   below; new migration, reversible, does not touch existing tables.
2. **Ingest HTTP endpoint** `POST /api/v1/telemetry/ingest` — auth (Q1),
   device→zone resolution (Q2), request-size limits.
3. **Drain worker / orchestration** — transaction ownership (Q3): one DB
   transaction per staged packet covering assessment + replay state +
   evidence + C1 handoff + trusted observation.
4. **Quarantine storage** — evidence-only vs dedicated table (Q4).
5. **Postgres security-state store** — `PostgresSecurityStateStore`
   (C4-owned code, testable after Q6 approves the 4-table migration).
6. **HTTP status conventions** for REJECT/QUARANTINE (Q5).

## Proposed staging table (Core migration — NOT created)

```sql
CREATE TABLE c4_ingest_inbox (
    staging_id        TEXT PRIMARY KEY,
    raw_envelope      BYTEA NOT NULL,          -- untouched signed bytes
    received_at_utc   TIMESTAMPTZ NOT NULL,    -- server-side receive time
    expected_device_id TEXT NOT NULL,          -- server-resolved, never packet-supplied
    expected_zone      TEXT NOT NULL,
    source_origin     TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'RECEIVED',
    assessment_id     TEXT,
    routing_outcome   TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at      TIMESTAMPTZ
);

-- C1 handoff table: ONLY verified ACCEPT telemetry, never rejects.
CREATE TABLE c4_accepted_telemetry (
    observation_id    TEXT PRIMARY KEY,
    packet_id         TEXT NOT NULL UNIQUE,    -- idempotent delivery
    device_id         TEXT NOT NULL,
    zone_id           TEXT NOT NULL,
    received_at       TIMESTAMPTZ NOT NULL,
    telemetry_data    JSONB NOT NULL,          -- measurements+health, no secrets
    c4_assessment_id  TEXT NOT NULL,
    c4_outcome        TEXT NOT NULL DEFAULT 'ACCEPT',
    source_origin     TEXT NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- C4 -> C1 delivery receipts: one row per acknowledged observation.
CREATE TABLE c4_c1_delivery_receipts (
    observation_id     TEXT PRIMARY KEY
        REFERENCES c4_accepted_telemetry(observation_id),
    c4_assessment_id   TEXT NOT NULL,
    processing_reference TEXT NOT NULL,
    acknowledged_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- C4 -> C1 delivery deferrals: bounded retry / dead-letter state so a
-- failing packet cannot block the queue (head-of-line blocking fix).
CREATE TABLE c4_c1_delivery_deferrals (
    observation_id   TEXT PRIMARY KEY
        REFERENCES c4_accepted_telemetry(observation_id),
    attempts         INTEGER NOT NULL DEFAULT 0,
    deferred_until   TIMESTAMPTZ,
    last_error       TEXT,
    status           TEXT NOT NULL DEFAULT 'DEFERRED'
        CHECK (status IN ('DEFERRED', 'DEAD_LETTER')),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_c4_c1_deferrals_due
    ON c4_c1_delivery_deferrals(status, deferred_until);
```

Rationale: raw bytes stored **before** any parsing so malformed packets
are still auditable; `expected_*` resolved server-side at enqueue time.

## C1 handoff — "pass only accepted data to component 1"

C4 already implements this. Core's wiring is ~10 lines inside the drain
transaction:

```python
class C1Sink:                                   # Core/C1-owned impl
    def accept(self, packet: TelemetryPacket,
               assessment: C4TrustAssessment,
               session=None) -> None:
        c1_credibility.ingest(packet, assessment, session)  # same txn

# Or use the built-in adapter — writes c4_accepted_telemetry, which C1
# then reads (C1 must NOT read c4_ingest_inbox):
downstream = AcceptedTelemetrySink(accepted_store)

assessment = ingest_signed_packet(
    service, row.raw_envelope, session=session,
    received_at=row.received_at_utc,
    source_origin=row.source_origin,
    expected_device_id=row.expected_device_id,   # server-side
    expected_zone=row.expected_zone,             # server-side
    downstream=C1Sink(), ...)
if assessment.routing_outcome is ACCEPT:
    persist_telemetry_packet(session, packet)    # trusted observation
# session_scope commits assessment+evidence+C1+observation atomically
```

Guarantees (tested): only ACCEPT reaches `accept()`; QUARANTINE/REJECT
never do; idempotent retransmissions are not redelivered; downstream or
evidence failure rolls back the whole transaction.

## Event log — "keep all rejected data"

Already live: **every** assessment — ACCEPT, QUARANTINE, REJECT — writes
one `component_evidence_events` row with `reason_codes`, per-check
`security_checks`, certificate fingerprint, payload SHA-256 and
`source_origin`. The C4 dashboard (Data origin = "Simulated"/"All")
reads this table. Rejected packets are additionally identifiable by
`security_event_category=MANDATORY_SECURITY_FAILURE` in the payload.

## Run the demo

```powershell
.\.venv\Scripts\python.exe experiments\c4\demo_staged_ingest.py
.\.venv\Scripts\python.exe experiments\c4\demo_staged_ingest.py --model fixed --fixed-prob 0.9   # all quarantine
```

Expected: 4 ACCEPT → 4 delivered to C1; tampered + stale → REJECT with
reason codes; 1 retransmission → ACCEPT but NOT redelivered; all 7 rows
in the event log.
