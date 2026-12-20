# C4 — Core API Integration Handover

**Status:** AWAITING CORE APPROVAL — no Core-owned files were modified.
**Companion documents:** `API_INTEGRATION_PROPOSAL.md` (endpoint design),
`DB_MIGRATION_PROPOSAL.md` (persistence schema),
`CORE_INTEGRATION_HANDOVER.md` (component-level handover).

This document is the actionable handover for wiring C4 into the Core API.
Everything C4-owned is already implemented and tested; what remains is
Core-owned endpoint, authentication and transaction work.

---

## 1. What C4 already provides (implemented, tested)

| Piece | Location | Status |
|---|---|---|
| Signed-packet parsing (`c4pkt/1`, GNXPKT1) | `components/c4_trust/packet_envelope.py` | TESTED |
| Device simulator / signer (dev only) | `components/c4_trust/packet_signer.py` | TESTED |
| Cryptographic gate (identity→auth→integrity→freshness→replay) | `components/c4_trust/cryptographic_gate.py` | TESTED |
| Decision service + evidence publication | `components/c4_trust/service.py` | TESTED |
| Evidence event builder | `components/c4_trust/evidence.py` | TESTED |
| **Telemetry adapter** (signed packet → `TelemetryPacket`) | `components/c4_trust/telemetry_adapter.py` | TESTED (13 unit tests) |
| **Persistence abstraction** (registry+replay snapshot store port) | `components/c4_trust/persistence.py` | TESTED (reference stores; Postgres store awaits schema approval) |
| Registry/replay snapshot export/import | `registry.py`, `replay_guard.py` | TESTED |

## 2. Proposed endpoint

`POST /api/v1/telemetry/ingest` — new Core-owned router (NOT the read-only
`apps/api/bootstrap.py`, which is loopback preview only).

### Request contract (proposed)

The request body is the **raw signed C4 envelope** — either the JSON wire
document or base64. C4 must receive the *original* envelope bytes/dict;
the API must NOT re-serialize or normalize `signed_fields` before C4
validation (canonicalization happens inside `parse_envelope`).

Suggested envelope (exact shape is Core's choice — see open questions):

```json
{
  "envelope": { "...original c4pkt/1 JSON document..." },
  "device_credential": "<API caller auth token/header, NOT the packet>",
  "correlation_id": "optional-request-id",
  "test_run_id": "optional-experiment-id"
}
```

### Response contract

Return the existing frozen `shared.contracts.c4_trust.C4TrustAssessment`
**as-is**. No new response contract. On transport/contract errors return
standard HTTP errors (see §6).

## 3. Required server-side context (never device-supplied)

| Value | Source | Rule |
|---|---|---|
| `expected_device_id` | Authenticated API caller → device binding, or gateway-attested device registry lookup | NEVER from packet fields |
| `expected_zone` | Approved topology/device configuration (`shared/config/topology_registry` or Core device registry) | NEVER from packet fields |
| `received_at` | Server clock at ingest (`datetime.now(UTC)`) | Gateway `received_at` metadata may corroborate but is unsigned |
| `source_origin` | Deployment configuration | e.g. `PHYSICAL_DEMO` for pilot, `SIMULATED` for tests |
| `correlation_id` / `test_run_id` | Request context | propagated into evidence |

The C4-owned adapter enforces this: `signed_packet_to_telemetry(...,
expected_device_id=..., expected_zone=...)` raises
`TelemetryAdapterError` on any mismatch — defense in depth behind the
gate's own identity check.

## 4. Call sequence (single transaction)

```
1. Authenticate API caller (Core mechanism — OPEN QUESTION Q1).
2. Resolve expected_device_id / expected_zone server-side.
3. received_at = server now(UTC).
4. signed = parse_envelope(raw_envelope)            # strict, may raise
5. packet = signed_packet_to_telemetry(             # C4 adapter
       signed, received_at=received_at,
       source_origin=<config>, expected_device_id=..., expected_zone=...,
       correlation_id=..., test_run_id=...)
6. assessment = service.assess_and_publish(         # C4 service
       raw_envelope, packet=packet, session=session,
       expected_device_id=..., expected_zone=...,
       at_time=received_at, publisher=append_evidence)
7. Route by assessment.routing_outcome:
     ACCEPT     -> eligible for trusted SensorObservation writes
     QUARANTINE -> store assessment/quarantine record only
     REJECT     -> evidence/audit only
8. session.commit()  # caller controls commit; evidence + observations
                    # commit atomically or not at all
```

`assess_and_publish` stages the `EvidenceEvent` via Core's
`apps.observability.write.append_evidence` inside the caller's session.
Publication failure propagates → the endpoint must roll back and return
5xx; the packet must NOT be accepted.

## 5. Routing behavior

| `routing_outcome` | Trusted observations | Evidence | Response |
|---|---|---|---|
| ACCEPT | Yes (downstream ingestion may proceed) | Published | 200 + assessment |
| QUARANTINE | **No** | Published | 200 + assessment (or 202 — Core choice) |
| REJECT | **No** | Published where possible | 200 + assessment (assessment IS the rejection record) or 4xx — Core choice |

Rejected packets still return the `C4TrustAssessment` so callers/auditors
see `trust_label=UNTRUSTED`, `mandatory_security_pass=false`, and
`reason_codes`. Whether the HTTP status is 200 or 4xx is a Core API-design
decision; the assessment body must be returned either way.

## 6. Error handling matrix

| Condition | Where detected | HTTP | Behavior |
|---|---|---|---|
| Malformed envelope (bad JSON, dup keys, oversize) | `parse_envelope` → `PacketFormatError` | 400 | No assessment; log audit |
| Missing server-side identity context | API layer | 400/403 | Reject before C4 call |
| Unknown device / disabled device | Gate IDENTITY check | 200 + assessment | UNTRUSTED/REJECT |
| Invalid signature / cert / binding | Gate AUTHENTICATION | 200 + assessment | UNTRUSTED/REJECT |
| Stale / future-skewed packet | Gate FRESHNESS | 200 + assessment | UNTRUSTED/REJECT |
| Replay conflict | Gate REPLAY | 200 + assessment | UNTRUSTED/REJECT |
| Idempotent duplicate | Gate REPLAY | 200 + assessment | TRUSTED/SUSPICIOUS per behavior; flagged `is_idempotent_duplicate` in evidence |
| Behavioral anomaly | Service | 200 + assessment | SUSPICIOUS/QUARANTINE |
| Model unavailable | Service | 200 + assessment | SUSPICIOUS/QUARANTINE, `MODEL_UNAVAILABLE` |
| Evidence/DB failure | `append_evidence` raises | 503 | Rollback; never ACCEPT |
| Adapter contract violation | `TelemetryAdapterError` | 422 | Defense-in-depth; should be unreachable after gate pass |
| Unexpected internal error | — | 500 | Fail closed; never ACCEPT |

## 7. Required Core-owned changes

1. New router + endpoint in `apps/api/` (Core-owned).
2. API authentication/authorization for ingest callers (Q1).
3. Server-side device→zone binding source (Q2).
4. DB session/transaction wiring to `assess_and_publish` (Q3).
5. DB migration for `c4_devices`, `c4_device_certificates`,
   `c4_replay_packets`, `c4_replay_sessions` per `DB_MIGRATION_PROPOSAL.md`,
   plus a Postgres implementation of `SecurityStateStore`
   (`components/c4_trust/persistence.py`).
6. Optional: quarantine-record storage decision (Q4).

## 8. Integration test plan (for Core, post-approval)

- T1: valid packet → 200, ACCEPT, evidence row + observation committed.
- T2: kill DB mid-transaction → 503, zero rows committed (rollback).
- T3: unknown device → REJECT assessment, evidence row, no observation.
- T4: replayed packet → idempotent-duplicate evidence, no double observation.
- T5: model absent → QUARANTINE, `MODEL_UNAVAILABLE`, no observation.
- T6: device-supplied `expected_*` fields in request are ignored/rejected.
- T7: two concurrent submissions of same packet → exactly one advances
  replay state (requires durable store; DB-level test).

## 9. Approval decisions required from Core

| # | Decision |
|---|---|
| Q1 | API authentication mechanism for ingest callers (mTLS? token? gateway identity?) |
| Q2 | Authoritative source for `expected_device_id`/`expected_zone` |
| Q3 | Transaction boundary ownership: does Core own session, or does C4 expose a unit-of-work wrapper? |
| Q4 | Quarantine storage: dedicated table vs. evidence-only |
| Q5 | HTTP status convention for REJECT/QUARANTINE (200+assessment vs. 4xx) |
| Q6 | Approval of `DB_MIGRATION_PROPOSAL.md` schema |

## 10. C4-side readiness checklist

- [x] Adapter implemented + 13 unit tests
- [x] Service publication path tested (ACCEPT/QUARANTINE/REJECT + failure propagation)
- [x] Persistence port defined + reference stores tested
- [x] Contract test enforces frontend/backend field consistency
- [ ] Postgres `SecurityStateStore` — blocked on Q6
- [ ] Ingest endpoint — blocked on Q1–Q5
