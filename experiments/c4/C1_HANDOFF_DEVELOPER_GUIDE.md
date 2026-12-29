# GeoNex C4-to-C1 Developer Handover Guide

## Current status

Branch: C4_V2

Status: C4-side handoff implemented and regression tested.

Actual C1 credibility processing remains dependent on integration
with the C1 developer's implementation.

## 1. Integration architecture

Signed telemetry
-> C4 mandatory security gate
-> C4 behavioral security assessment
-> Eligible ACCEPT telemetry
-> c4_accepted_telemetry
-> PostgresC1HandoffWorker
-> Actual C1 credibility processor
-> c4_c1_delivery_receipts

Rejected and quarantined packets must never enter the accepted
telemetry delivery path.

## 2. C4-owned integration files

- components/c4_trust/accepted_telemetry.py
- components/c4_trust/postgres_accepted.py
- components/c4_trust/c1_handoff.py
- tests/integration/test_c4_postgres_accepted.py
- tests/contract/test_c1_c4_contracts.py

Do not create a duplicate handoff implementation.

## 3. Accepted telemetry requirements

The accepted telemetry boundary requires:

- ACCEPT routing outcome.
- Mandatory security pass.
- TRUSTED trust label.
- No MODEL_UNAVAILABLE processing status or reason.
- No DUPLICATE_RETRANSMISSION reason.
- Consistent packet and device identities.

Inconsistent assessment objects are refused.

## 4. C1 processing interface

The existing PostgresC1HandoffWorker accepts:

- A SQLAlchemy session factory.
- A C1 processing callback.
- An explicit SourceOrigin.

Callback signature:

    processor(session, item: C1HandoffItem) -> str

The item provides:

- observation_id: accepted packet record identifier.
- c4_assessment_id: reference to the C4 security assessment.
- packet: reconstructed normalized TelemetryPacket.

The callback must use the supplied database session.

## 5. Measurement processing

One telemetry packet may contain multiple measurements.

For each eligible measurement, C1/Core must:

1. Create or resolve the appropriate SensorObservation.
2. Preserve packet, device, zone and sensor instance identities.
3. Preserve observed and received timestamps.
4. Preserve raw and normalized measurement values.
5. Preserve units and calibration versions.
6. Preserve source origin, correlation ID and test-run ID.
7. Associate downstream evidence with the C4 assessment reference.
8. Apply the actual C1 credibility model and context processing.

Use the approved Core observation identity and persistence
mechanism. The packet-level accepted record identifier must not
be reused indiscriminately for all measurements.

## 6. Transaction and retry requirements

- The callback must not commit or roll back independently.
- The callback must not perform irreversible external side effects.
- C1 result persistence and acknowledgement must use the same
  transaction.
- Return a non-empty processing reference only after the required
  C1 processing and evidence writes have been staged.
- If processing fails, raise an exception.

### Deferral semantics (implemented)

Processor failures no longer propagate to the caller or block the
queue. For every failed candidate the worker:

1. Rolls back the delivery work (processor writes + receipt insert)
   via a SAVEPOINT, leaving the outer transaction intact.
2. Upserts `c4_c1_delivery_deferrals` (attempts + 1,
   `deferred_until = now + backoff`, `last_error`, status).
3. Continues with the next eligible packet in the same call.

Backoff is exponential: `min(max_backoff, base * multiplier**(n-1))`
with defaults base=30s, multiplier=2, max=3600s, max_attempts=5
(configurable on `PostgresC1HandoffWorker`). After `max_attempts`
failures the row moves to `DEAD_LETTER` and is never selected again;
the accepted telemetry record is preserved for operator review.
`worker.requeue(observation_id)` returns a dead-lettered packet to
the queue; `worker.list_deferrals()` exposes the table.

Monitoring reports `handover.c1_deferred` and
`handover.c1_dead_lettered` (unacknowledged packets only).

Important for C1: **any** exception — including a missing retry pin
or an unprocessable packet shape — is treated uniformly as a
retryable failure. C4 cannot distinguish "temporarily blocked" from
"permanently ineligible"; both get bounded retries then dead-letter.
If C1 wants to acknowledge a packet without full processing (e.g.
rainfall-only context), the processor should still return a
processing reference describing what it did.

### Retry pin

There is no "retry pin" field in the C4 telemetry contract. Packet
identity for idempotent delivery is `observation_id` (receipt PK),
backed by `packet_id` (UNIQUE on accepted telemetry), `boot_id` and
`sequence_no` on the packet itself. If C1 requires an additional pin,
it is a contract change needing Core + C1 agreement — C4 will not
invent one. Until then, treat a missing pin as an ordinary processor
failure: it defers and eventually dead-letters instead of blocking.

Existing delivery receipts prevent repeated consumption of
acknowledged packet records.

Do not create artificial receipts in operational or demonstration
databases to imitate completed C1 analysis.

## 7. Source origin separation

The consumer requires an explicit source origin.

- SIMULATED: simulated software experiments.
- SYNTHETIC: synthetic dataset experiments.
- PHYSICAL_DEMO: physical demonstration telemetry.
- EXTERNAL: imported external evidence where applicable.

Never relabel simulated or synthetic records as physical telemetry.

## 8. Handoff projection limitations

The accepted record retains environmental measurements, device
health, packet identity, timing and selected provenance fields.

It is not a complete lossless copy of the original signed envelope
or every normalized packet metadata field.

The reconstructed packet currently uses schema version 1.0 and
contract defaults for fields not retained in the accepted store.
Transport and security metadata are not fully restored.

#### Forwarded field status (verified against the contract)

Packet identity — forwarded: `packet_id`, `device_id`, `zone_id`,
`schema_version` ("1.0"), `message_type`, `source_origin`,
`test_run_id`, `correlation_id`.

Timing/sequence — forwarded: `observed_at`, `received_at`,
`boot_id`, `sequence_no`.

Measurements — forwarded verbatim: `sensor_instance_id`,
`sensor_type`, `channel`, `raw_value`, `value`, `unit`,
`calibration_version`. `sensor_type` is a free-form string, not an
enum; observed values include `soil_moisture`, `temperature`,
`tilt`, `rainfall`, `RAINGAUGE`. Rainfall-only and mixed packets are
delivered complete — C4 performs no measurement filtering; C1 owns
eligibility.

Device health — forwarded: `battery_voltage`, `supply_current`,
`restart_count`, `sensor_read_error`, `sd_status`, `extra_metrics`.

Transport — **NOT forwarded**: `rssi_dbm`, `snr_db`, `retry_count`,
`gateway_id`, `extra_metadata`. These exist upstream
(`telemetry_adapter._map_transport`) but are dropped by
`record_from_assessment` before storage.

Security — **NOT forwarded**: `credential_id`,
`integrity_present`, `freshness_counter`, `session_id`,
`extra_metadata`. Populated upstream but not retained.

If C1 needs transport/security fields, that is an additive
projection change to `telemetry_data` (JSONB) requiring Core + C1
agreement per component ownership — proposed, not yet implemented.

## 9. Automatically tested behavior

- ACCEPT persistence.
- REJECT and QUARANTINE exclusion.
- Duplicate suppression and content conflict detection.
- Packet and measurement provenance preservation.
- Multi-measurement packet delivery.
- Source-origin isolation.
- Oldest-record-first selection in the tested worker scenario.
- Transaction rollback and retry.
- Invalid acknowledgement rejection.
- Duplicate delivery prevention across worker recreation.
- Refusal of inconsistent trust labels and model-unavailable
  assessments.
- Rainfall-only packet delivery (context preserved).
- Mixed rainfall/moisture/tilt packet delivery (all measurements).
- Failed packet deferral without queue blocking.
- Deferred-packet retry after backoff expiry.
- Dead-letter after max attempts + operator requeue.
- Deferral persistence across processing failures.
- Concurrent-worker row-lock safety (SKIP LOCKED, two connections).

The worker implements PostgreSQL row-locking safeguards.
Independent multi-process concurrency and real C1 execution remain
separate validation activities.

## 10. Validation results

C4 software regression checkpoint:

| Test category | Passed |
|---|---:|
| C4 unit tests | 495 |
| C4 integration tests | 185 |
| C1-C4 contract tests | 7 |
| Combined selected tests | 687 |

Accepted telemetry integration tests: 24 passed, included in the
185 integration tests.

Ruff and Git diff validation passed.

## 11. Remaining integration tasks

C1 developer:
- Implement the real C1 callback using the existing C1 service.
- Coordinate sensor-level observation identity and persistence.
- Publish genuine C1 credibility assessments.

Core developer:
- Confirm production application and transaction ownership.
- Approve deployment and downstream orchestration.
- Coordinate the C1, C2, C3 and C4 branch integration.

C4 developer:
- Verify live accepted telemetry delivery.
- Validate actual physical ESP32 and LoRa telemetry.
- Continue physical behavioral-model validation.

No production approval or real C1 classification results are
claimed by this handover.
