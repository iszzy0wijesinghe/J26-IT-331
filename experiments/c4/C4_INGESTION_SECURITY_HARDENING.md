# GeoNex C4 Ingestion Security Hardening

> Current status: see the latest development checkpoint dated 2026-12-21 below. Earlier sections are retained as historical implementation evidence.


## 1. Purpose

Protect the C4 telemetry ingestion pipeline against unauthorized
requests, excessive traffic and uncontrolled PostgreSQL inbox
growth before full cryptographic and behavioral assessment.

## 2. Protected ingestion architecture

IoT Gateway
    -> Authenticated ingestion API
    -> Authorized device and zone binding
    -> Rate limiting
    -> Content type and request size validation
    -> Transactional PostgreSQL capacity guard
    -> c4_ingest_inbox
    -> C4 security verification
    -> Behavioral ML assessment
    -> ACCEPT / QUARANTINE / REJECT
    -> Accepted telemetry handover to C1

Authenticated but invalid packet contents may still be staged
for controlled security assessment and evidence preservation.

## 3. Existing transport protection

- Bearer token authentication in the research API.
- Server-resolved device, zone and source binding.
- Maximum incoming envelope size of 16384 bytes.
- Streaming request size enforcement.
- JSON content-type enforcement.
- Compressed envelope rejection.
- Parameterized PostgreSQL operations.

## 4. Rate limiting

Implementation:
components/c4_trust/ingest_admission.py

Research defaults:

- Sliding window: 60 seconds.
- Per authenticated binding: 60 requests.
- Global limit: 600 requests.

Rate-limited submissions receive HTTP 429 with Retry-After.

Unauthorized requests do not consume the authenticated
binding quota.

The limiter is thread-safe and process-local.
Distributed deployment requires equivalent shared or
gateway-level admission protection.

## 5. PostgreSQL capacity protection

Implementation:
components/c4_trust/postgres_ingest_capacity.py

Research defaults:

- Active records per binding: 120.
- Total active records: 1200.
- Total stored records: 10000.

Active records include PENDING and PROCESSING.

Capacity checks and inbox insertion use the same
database transaction.

Transaction-level advisory locking protects cooperating
ingestion transactions from concurrent capacity bypass.

Capacity and busy responses use HTTP 503.

No direct database writer should bypass these controls.
Database-wide enforcement and restricted production
database roles require Core integration.

## 6. Retention review

Implementation:
components/c4_trust/postgres_inbox_retention.py

Proposed research review age: 30 days.

Only eligible simulated REJECTED, QUARANTINED and
FAILED records are identified for retention review.

PENDING, PROCESSING and ACCEPTED records remain protected.

The planner is read-only and does not delete or archive
records.

Production retention and evidence archival require approval
before automated cleanup is enabled.

## 7. HTTP response semantics

- 202: Packet durably staged, not necessarily security accepted.
- 401: Authentication required.
- 403: Invalid authorized binding.
- 400: Invalid transport information.
- 413: Payload exceeds maximum size.
- 415: Unsupported content type or encoding.
- 429: Ingestion rate exceeded.
- 503: Inbox busy, capacity unavailable or staging failure.

Rejected admission requests are not acknowledged as staged.

The future IoT gateway must handle retry and backpressure
without silently losing eligible observations.

## 8. Local PostgreSQL inspection

Schema: c4_research_local
Source origin: SIMULATED

- Total inbox records: 24.
- Raw envelope bytes: 27650.
- Accepted records retained: 10.
- Active records retained: 0.
- Retention review candidates: 0.
- Deleted records: 0.

Read-only transaction verified.

## 9. Validation results

Previous C4 tests: 575.
New C4 tests: 36.
Total C4 unit tests passed: 475.
Total C4 integration tests passed: 136.
Total C4 tests passed: 611.

Ruff checks passed.

The existing Starlette TestClient dependency deprecation
warning does not represent a test failure.

## 10. Remaining integration requirements

- Physical ESP32 and LoRa traffic validation.
- Production gateway authentication and TLS.
- Distributed rate limiting and network-level DoS controls.
- Production database roles and shared migration approval.
- Capacity and throughput validation with actual device counts.
- Validated emergency-mode and recovery traffic handling.
- Approved evidence archival and retention execution.
- Actual C1 and C2 integration.
- Monitoring of throttling, saturation and telemetry delays.

The configured research limits are not approved production
limits.

Physical hardware verified: False.
Production approved: False.

## Latest development checkpoint: 2026-12-21

### Ingestion monitoring integration

The research ingestion pipeline now exposes an authorized,
read-only operational snapshot through:

GET /api/v1/c4/monitoring/summary

Implementation:
- components/c4_trust/research_ingestion_monitoring.py
- components/c4_trust/monitoring_api.py
- components/c4_trust/research_api.py

The snapshot reports:
- Research authentication configuration.
- Maximum envelope size.
- Process-local rate-limit configuration.
- Current PostgreSQL inbox usage and capacity.
- Raw envelope storage bytes.
- Simulated retention review candidates.

Global ingestion monitoring requires explicit global access,
all-zone authorization, SIMULATED source selection and no
individual zone filter.

Capacity measurements describe the current global inbox.
Retention review is restricted to simulated records.

Blocked-before-staging request counts are not currently
measured. The corresponding response field remains null.

### Dashboard validation

The C4 overview displays actual ingestion configuration,
capacity utilization and retention review information.

Observed research snapshot:
- Stored inbox records: 24 / 10000.
- Active inbox records: 0 / 1200.
- Raw envelope storage: 27650 bytes.
- Retention candidates: 0.
- Retention deletion enabled: False.

These are observed research values, not fixed dashboard data
or guaranteed future database totals.

### Latest regression evidence

- Unit tests: 489 passed.
- Integration tests: 175 passed.
- Combined C4 tests: 664 passed.
- Ruff checks: Passed.
- JavaScript syntax checks: Passed.

The earlier 611-test result remains a historical checkpoint.

Physical hardware verification and production approval remain
pending. No retention deletion has been enabled.
