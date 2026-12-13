# Shared/Core Platform + IoT Implementation Plan

**Workstream owner:** Core lead with IoT, backend, frontend/mobile, MLOps and safety reviewers. Not owned by a single C1/C2/C3/C4 research member.

## Phase 0: baseline protection

- Read `DEVELOPMENT_START_HERE.md`, actual `shared/contracts/`, DB migrations and test suite. Apply starter overlay via reviewed PR; no deletion.
- Identify actual existing firmware/personal-branch files; compare hardware sensor inventory to current code and pins. Record firmware hash/version.
- Freeze two-arm fixture identities and hardware installation metadata; no GPS invented for devices that have not been surveyed.

## Phase 1: integration contracts and registry

- Define and approve device registry/site/zone/sensor-instance lifecycle schema. Supply time-varying installation position/depth, sensor role, unit/calibration version, capabilities and active status.
- Review v1 `TelemetryPacket` and propose versioned `TelemetryFrameV2`, mode-policy/command ACK and C3 multi-horizon timeline additions only if gaps are real.
- Add new Alembic migration (never rewrite existing initial migration). Split immutable originals and derived scores; add audit/source provenance.
- Define safety unknown/degraded state, incident lifecycle, command authorization policy and alert decision contracts.

## Phase 2: field firmware

- Type A/Type B => Hub via wired bidirectional UART (framed, IDs, sequence, CRC, timeouts, retries, ACK, common ground/physical layer check; for long cable validate RS-485 electrical transceivers). Type B firmware must be obtained/implemented and pin-reviewed.
- Hub => Main Black Box bidirectional LoRa with authenticated command ACK/response and measured radio schedule; Backup => Black Box direct LoRa independent power (C2 query/wake, receive scheduling, replay evidence).
- Hub rain collector cup + water-level sensor physical calibration; no fabricated mm. IMU/FSR/soil raw ADC unit conversions and calibration; consistent timestamp/clock quality.
- Gateway host adapter: decode compact frames into existing canonical telemetry schema; record gateway-origin RSSI, SNR and received_at; local SD replay and provenance.
- Deploy/tune two arms; test Zone 01 fail without Zone 02 interruption, and vice versa.

## Phase 3: online inference and decisions

- Implement C4 fail-closed gate, C1 credible observations, independent C2 expected-report timer, Golden Timeline, C3 sensor/risk forecasts and conditional plan, and standalone Decision Engine. Use real source/quality flags.
- Local siren/visual behavior must work when VPS fails; pending notifications/outbox persisted. Never auto-clear an incident on expired forecast.
- Define release manifest binding all model/feature/policy versions and stage/rollback checks.

## Phase 4: VPS applications and geospatial

- VPS authoritative for customer/property/role registry; build admin role CRUD/action permissions with server-side object checks; no global superuser bypass for dangerous decisions without audit.
- Android survey Kotlin/Compose: signed-in surveyor, high-accuracy GNSS capture with actual reported accuracy/timestamp, offline queue and resurvey; users can correct location by verified request, not silently move their property outside an alert polygon.
- Customer web portal: properties, zone coverage status, C3 supported forecast horizons, uncertainty, notices, warning history and approved edits. Clearly mark stale/unavailable/experimental.
- PostGIS provisional demonstration polygons marked `DEMO_NOT_VALIDATED`; geotechnical evidence required before real impact-area claims. Near-edge uncertainty conservative alert policy.
- Email/SMS outbox/retry/provider callback and audit; encrypted API transport and sensitive storage. SMS itself is not end-to-end encrypted.

## Phase 5: two-way local/VPS synchronization

- **Local AI authoritative:** raw physical packets, C1/C2/C3/C4 assessments, forecasts, local decisions, Golden Timeline.
- **VPS authoritative:** customer and property/verified location, onboarding and account roles, provider deliveries and portal content.
- Use authenticated TLS sync, event IDs, outbox/inbox, idempotent handlers, replay, version numbers and explicit conflict owner. Avoid blind two-way DB replication.
- Test local continued operation and dashboard staleness on network outage; no duplicate SMS after reconnect; no feedback-loop synchronization.

## Core mandatory acceptance demonstrations

1. One arm full UART/LoRa end-to-end with real observed_at and security metadata.
2. Second physical arm integrated with separate IDs and histories.
3. Hub 01 dies -> Backup 01 replies independently, Zone 02 remains monitored; then inverse.
4. Untrusted/tampered/replayed packets cannot become eligible C3 inputs.
5. High risk forecast expires -> no automatic LOW/ALL CLEAR; uncertain inputs -> DEGRADED/UNKNOWN.
6. One site/customer authorization cannot access another; location changes reviewed.
7. Outbox/inbox processes duplicate/reordered/retried events safely; VPS outage does not disable local alarm.
8. Real benchmark log for range/capacity; no 10 km/landslide coverage promise without tests.

## Proposed concrete future paths (create in separate PRs, do not pretend implemented)

- `apps/runtime_orchestrator/{service,clock_scheduler}.py`, `apps/decision_engine/{policy,commands,incident_state}.py`, `apps/api/`.
- `apps/vps_api/`, `apps/local_sync/`, `apps/notifications/`, `apps/geospatial/` — add `__init__.py` AND update explicit `pyproject.toml` packages upon implementation.
- `web/admin/` and `web/customer/` (React/TypeScript), `mobile/android-survey/` (Kotlin/Jetpack Compose), `deployment/vps/`, `services/sync/`.
- `database/migrations/versions/*_add_registry_events_and_outbox.py`; `shared/contracts/v2_*.py` only after contract review.
