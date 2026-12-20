# C4 API Integration Proposal — for Core review

Status: **PROPOSAL — no Core-owned files modified.**
Target owner: Core (`apps/api/`). Component side is ready:
`components/c4_trust/service.py::C4TrustService`.

## 1. Goal

Expose one authenticated ingestion path that runs the full C4 pipeline
(gate → behavioral → decision → evidence) per telemetry packet and
returns the frozen `C4TrustAssessment` so the caller can route
ACCEPT / QUARANTINE / REJECT.

## 2. Proposed endpoint structure

New router, e.g. `apps/api/telemetry_ingest.py` (Core-owned), mounted on
the existing FastAPI app alongside `bootstrap.py`:

```
POST /api/v1/telemetry/ingest          # primary path
POST /api/v1/telemetry/c4/assess       # alias for explicitness (optional)
GET  /api/v1/c4/devices/{device_id}    # optional read: trust status summary
```

`GET /api/v1/c4/devices/...` is optional phase 2 — device trust status
can initially be served from `component_evidence_events` via the
existing evidence read path; a dedicated endpoint is only needed if Core
wants registry-state reads (depends on DB_MIGRATION_PROPOSAL approval).

### Authentication / transport

- Same transport security as other ingestion endpoints (mTLS or the
  approved device/gateway credential — **not** C4's job; C4 verifies the
  *packet*, the API verifies the *caller*).
- Request body: the raw `c4pkt/1` JSON envelope bytes (the exact signed
  document). The API must not re-serialize or normalize it before C4 —
  signature verification is over canonical bytes derived from
  `signed_fields`, but the envelope must parse strictly.

## 3. Request contract

```jsonc
// POST /api/v1/telemetry/ingest
{
  "envelope": { /* raw c4pkt/1 JSON object, unmodified */ },
  "expected_device_id": "DEV-001",      // from authenticated channel context
  "expected_zone": "Z01",               // from route/topology binding
  "operating_mode": "IDLE",             // optional; default IDLE
  "expected_interval_seconds": 300.0,   // optional override
  "recovery_context": null              // optional C2 RecoveryContext dict
}
```

Alternative preferred shape: `envelope` as the raw request body plus
identity/zone in headers or a thin wrapper — Core's choice. What matters:
`expected_device_id`/`expected_zone` must come from **server-side
context** (authenticated device credential, zone routing table), never
from device-supplied fields, because the gate compares them against the
signed claims.

### Response contract (200 — assessment always returned when parseable)

```jsonc
{
  "schema_version": "1.0",
  "assessment_id": "c4a-...",
  "packet_id": "...",
  "device_id": "...",
  "trust_label": "TRUSTED|SUSPICIOUS|UNTRUSTED",
  "trust_score": 0.12,                  // behavioral suspicious prob; null if N/A
  "mandatory_security_pass": true,
  "reason_codes": ["SECURITY_CHECKS_PASSED"],
  "behavioural_score": 0.12,
  "routing_outcome": "ACCEPT|QUARANTINE|REJECT",
  "model_version": "...",
  "security_policy_version": "...",
  "processing_status": "OK|MODEL_UNAVAILABLE|...",
  "generated_at": "...",
  "correlation_id": "..."
}
```

This is exactly `shared.contracts.c4_trust.C4TrustAssessment` serialized —
**no new response contract is proposed**. HTTP status can be 200 for all
assessed packets (the routing outcome carries the decision) or map
REJECT→422 if Core prefers REST semantics; recommend 200 + outcome field
to keep evidence/response consistent.

## 4. Field mapping: packet → TelemetryPacket → evidence

The API layer (or a component-owned adapter) must build the shared
`TelemetryPacket` that `assess_and_publish` requires for evidence:

| `TelemetryPacket` field | Source |
| --- | --- |
| `packet_id`, `device_id`, `zone_id`, `boot_id`, `sequence_no` | `signed_fields` (authenticated) |
| `observed_at` | `signed_fields.observed_at_ms` → UTC datetime |
| `received_at` | gateway receipt time (server clock) |
| `measurements[]` | `signed_fields.measurements` → `MeasurementEntry` |
| `device_health` | `signed_fields.device_health` → `DeviceHealth` |
| `transport` | `gateway` block → `TransportMetadata` (rssi/snr/retry/gateway_id) |
| `security.session_id` | `signed_fields.boot_id` (session identity) |
| `source_origin` | deployment config (`PHYSICAL_DEMO`/`SIMULATED`/...) |
| `correlation_id`, `test_run_id` | request context |

Component-owned helper proposal: `components/c4_trust/telemetry_adapter.py`
(`signed_packet_to_telemetry(...)`) — C4-owned, no Core change needed,
unit-testable against `SignedPacket`.

Evidence mapping is already implemented:
`components/c4_trust/evidence.c4_security_event` extends Core's
`from_c4` with per-check results, `certificate_fingerprint`,
`certificate_serial`, `payload_sha256`, `is_idempotent_duplicate`,
`is_recovery`, `security_event_category`, `data_provenance`.

## 5. Transaction boundaries

Recommended (matches `write.append_evidence` contract — stages, never
commits):

```python
with session_factory() as session:          # request-scoped session
    assessment = c4_service.assess_and_publish(
        raw_envelope_bytes,
        packet=telemetry_packet,            # built by adapter
        session=session,                    # same tx as packet storage
        expected_device_id=..., expected_zone=...,
        ...
    )
    # caller decides routing:
    if assessment.routing_outcome is ACCEPT:
        store trusted observations/packet record   # same transaction
    else:
        store rejection/quarantine audit only      # same transaction
    session.commit()                        # single commit point
```

- Evidence write and trusted-history write must be **one transaction** —
  a packet cannot be ACCEPTed without its evidence row, and evidence
  failure must roll back acceptance (fail closed).
- For QUARANTINE: store packet + evidence, mark quarantine state; do not
  emit trusted `SensorObservation`s.
- For REJECT: store evidence only (audit), never trusted observations.

## 6. Error handling / fail-closed behaviour

| Condition | HTTP | Behaviour |
| --- | --- | --- |
| Malformed envelope / bad JSON | 400 | reject before C4; no state touched |
| Contract validation failure (missing expected ids) | 422 | reject |
| C4 assessment = REJECT | 200 + outcome | evidence stored; nothing trusted |
| C4 assessment = QUARANTINE | 200 + outcome | evidence stored; quarantined |
| Evidence DB failure | 503 | **fail closed** — exception propagates, no acceptance, transaction rolled back |
| Registry/model unavailable | n/a | C4 returns SUSPICIOUS/QUARANTINE (`MODEL_UNAVAILABLE`) or gate REJECT — never silent trust |
| Internal C4 error | 500 | `INTERNAL_VALIDATION_ERROR` assessment + reject |

Never convert a C4 REJECT into HTTP 200-with-ACCEPT, never bypass
`assess_and_publish`'s publisher for "convenience", never retry a packet
with mutated fields (replay guard would flag conflicts anyway).

## 7. Core ownership boundaries

| Item | Owner |
| --- | --- |
| `apps/api/*` router, auth, rate limiting, request lifecycle | **Core** |
| `shared/contracts/*` (C4TrustAssessment, TelemetryPacket, EvidenceEvent) | **frozen — Core** |
| `apps/observability/*` adapters | **Core** (C4 only calls them) |
| DB schema/migrations | **Core** (see DB_MIGRATION_PROPOSAL) |
| `components/c4_trust/*` incl. proposed `telemetry_adapter.py` | **C4** |
| Frontend (`web/shared`) | **Core** |

C4 will not modify `apps/api/`, shared contracts, or migrations. This
document is the review artifact; implementation begins only after Core
approval of endpoint shape + transaction semantics.

## 8. Open questions for Core

1. Dedicated router vs extending `bootstrap.py`? (bootstrap is
   loopback-gated/read-only — ingest needs a separate authenticated app
   or router; recommend separate).
2. Raw-body envelope vs wrapped JSON — Core transport preference.
3. Where `expected_device_id`/`expected_zone` come from (device cert
   credential? zone routing table?).
4. Whether QUARANTINE packets get a separate storage table or a status
   column on `telemetry_packets` (schema decision — Core).
