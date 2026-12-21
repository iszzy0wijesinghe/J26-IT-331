# GeoNex C4 - C2 Recovery Handover

## Current Status

Simulation-only recovery prototype implemented and tested.
Actual C2 integration and physical firmware validation remain pending.

## Implemented Modules

- components/c4_trust/research_recovery.py
- components/c4_trust/research_recovery_store.py
- components/c4_trust/research_historical_recovery.py

## Recovery Workflow

1. C2 detects a missing historical observation.
2. A trusted C2/Core workflow authorizes an exact recovery grant.
3. The device returns the original signed telemetry packet.
4. The device supplies a separate signed recovery proof.
5. C4 verifies the original packet and recovery proof.
6. PostgreSQL verifies the unused authorization and historical gap.
7. Authorization consumption and historical recording occur atomically.
8. The original observation timestamp and latest live sequence are preserved.

## Authorization Binding

The research grant binds:

- Recovery request ID
- Random challenge
- Device ID and zone ID
- Boot ID
- Exact missing sequence number
- Authorized historical timestamp range
- Issue and expiry timestamps

The signed recovery proof additionally binds the original packet ID,
certificate identity and canonical payload SHA-256 digest.

## Responsibilities

### C4 Developer

- Maintain mandatory cryptographic validation.
- Validate the recovery proof and trusted authorization.
- Prevent duplicate recovery.
- Preserve replay state and recovery evidence.

### C2 Developer

- Detect missing telemetry.
- Identify the required historical observation.
- Coordinate recovery authorization with Core.
- Preserve recovery request identity and provenance.

### Core and IoT Developers

- Approve the recovery command and response protocol.
- Implement authenticated recovery requests.
- Provide trusted authorization and device identity bindings.
- Generate fresh device-signed recovery responses.
- Review persistent schema and integration requirements.

## Validation

- Recovery proof unit tests: 17 passed.
- PostgreSQL recovery integration tests: 17 passed.
- Concurrent grant consumption: one successful consumer.
- Original live sequence protection preserved.

## Limitations

- The recovery proof encoding is a proposed research protocol.
- The historical recovery processor requires temporary test tables.
- No recovered telemetry is delivered to the actual C1 component.
- Recovered telemetry behavioral assessment is not yet integrated.
- Actual C2, Core and firmware interoperability is not verified.
- Certificate rotation scenarios require additional design and testing.

Source origin: SIMULATED

Physical hardware verified: False

Production approved: False
