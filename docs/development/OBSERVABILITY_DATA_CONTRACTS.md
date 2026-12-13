# GeoNex Data & Integrity + Security Management — Shared Contracts

**Version:** 2026-12-13 Core observability v1 (developer preview). **Owners:** Core contracts/database/API; C1, C2, C4, C3/Golden publish. **Status:** Implemented local read-only UI + DB schema; real component producers are NOT yet connected.

## Research invariants

1. Immutable original telemetry stays in `telemetry_packets` and `sensor_observations` (created previously). Never overwrite a raw sample with its C1, C2, C4 or Golden result.
2. New `component_evidence_events` is an **append-only evidence view** (business-layer convention; formal DB-level write permissions/retention remain Core tasks). Each event has `event_id`, `schema_version`, `component`, `event_type`, `occurred_at`, `zone_id`, optional `device_id`, `packet_id`, `observation_id`, `correlation_id`, `source_origin` and a **non-secret** JSON payload.
3. `PHYSICAL_DEMO` means actually acquired from research prototype; `SYNTHETIC`, `SIMULATED`, `EXTERNAL` stay explicitly distinguished. Default dashboard filter is physical only. “All origins” is a deliberate user choice, never silently mixed.
4. C4 deterministic mandatory checks are authoritative. **Failure means REJECT**; do not send failed packets into trusted C1/Golden. C1 `CLEAN` is only *measurement* credibility, **not evidence of C4 ACCEPT**. `VALID_EVENT` is not confirmation of a landslide.
5. `GOLDEN/OBSERVATION` should only be produced by a trusted, credibility-eligible downstream processor. Its `payload.observed_at` is measurement time; its `occurred_at` is the actual available/published time. Keep recovery source and original observation identity.
6. C2 silence events may occur without any arriving packet; they belong in the evidence table without invented sensor data. The Backup Pipe has a direct independent LoRa path. `BACKUP_REQUEST` is not proof of `BACKUP_RESPONSE`. C2 must verify C4/C1 before using recovered values.
7. Never replace missing values with zero or infer LOW risk / safe state. C3 actual risk is not computed by this preview.
8. Different monitoring zones are stored and filtered independently, allowing physical Zone 01 and planned physical Zone 02.

## Database migration

- New additive migration: `database/migrations/versions/79d2e4f0c136_component_evidence_events.py`.
- SQLAlchemy record: `database/evidence_models.py`.
- Shared validated envelope: `shared/contracts/evidence.py`. Producer-side helper: `apps/observability/write.py`.
- Frozen upstream contracts remain in `shared/contracts/{telemetry,c1_credibility,c2_diagnostics,c4_trust,golden_timeline}.py`.
- To apply locally: `python -m alembic upgrade head`. **Do not regenerate the initial migration or drop existing tables.**

## How component developers publish

After validating their original frozen component model contract, produce an `EvidenceEvent` using adapters in `apps/observability/publish.py` and append it in the *same or controlled transaction* with `apps.observability.write.append_evidence`. For example:

```python
from apps.observability.publish import from_c1
from apps.observability.write import append_evidence

# These are real, validated C1CredibilityAssessment and SensorObservation objects:
evidence = from_c1(c1_assessment, sensor_observation)
with session_factory.begin() as session:
    append_evidence(session, evidence)
```

`publish.py` also provides `from_c2_silence`, `from_c2_diagnosis`, `backup_event`, `from_c4`, and `from_golden`.

### Event type / payload conventions

| Component | Event type | Required payload / reference | Owner |
|---|---|---|---|
| C1 | `ASSESSMENT` | `observation_id`, `credibility_label` CLEAN/ANOMALY/VALID_EVENT; confidence, context status, reason codes, model version | C1 |
| C2 | `SILENCE_DETECTED` | zone, device, actual mode, policy, expected/deadline times, state | C2 |
| C2 | `DIAGNOSIS` | failure_type, confidence, evidence codes, backup_verification_used, recommended_action | C2 |
| C2 | `BACKUP_REQUEST`, `BACKUP_RESPONSE`, `BACKUP_TIMEOUT` | backup device, request/response timestamps, status, packet or observation ref where available; source/recovery provenance | C2 + IoT |
| C2 | `RECOVERY` | recovery_event_id, action, status, original source timestamp and provenance; no fake direct observations | C2 |
| C4 | `ASSESSMENT` | `packet_id`, `mandatory_security_pass`, `routing_outcome` ACCEPT/REJECT/QUARANTINE, trust_label, trust_score, reason_codes | C4 |
| GOLDEN | `OBSERVATION` | source `observation_id`, sensor_instance_id, measured value/unit, observed_at, available_at, C1 and C4 evidence refs, recovery_provenance | Core / Golden |

Producer adapters must reject mismatching IDs or failed hard-security checks. Do not pass raw keys, tokens, certificate private material, full secrets or unredacted sensitive payloads through the JSON event record.

## Local preview APIs

All are **GET-only** and protected by loopback + `GEONEX_UI_PREVIEW_ENABLED=1`; actual DB reads additionally require `GEONEX_OBSERVABILITY_DB_ENABLED=1`. Routes:

```
GET /api/v1/bootstrap/evidence/integrity
GET /api/v1/bootstrap/evidence/c1
GET /api/v1/bootstrap/evidence/c2
GET /api/v1/bootstrap/evidence/backup
GET /api/v1/bootstrap/evidence/correlations
GET /api/v1/bootstrap/evidence/golden
GET /api/v1/bootstrap/evidence/security
GET /api/v1/bootstrap/evidence/c4
GET /api/v1/bootstrap/evidence/security-alerts
GET /api/v1/bootstrap/evidence/rejections
```

Query params: `window_hours=24|168|720|2160`, `source=PHYSICAL_DEMO|SYNTHETIC|SIMULATED|EXTERNAL|ALL`, optional `zone=Z01`. All metrics use bounded time filters; recent detail lists have hard limits. Default period is the last 7 days and source is `PHYSICAL_DEMO`.

Status `NOT_CONNECTED` means DB read disabled. `NO_DATA` means no matching records in the selected period/origin. `STORED_RECORDS` means the database returned stored evidence. **None implies the system is physically online or a hill is safe.**

### Data & Integrity dashboard

- Overview shows counts, source, scope, last raw observation timestamp and chart lines from persisted sensor observations; C1 CLEAN only if the referenced observation was really labeled by C1, Golden only for published Golden events, Backup line only for Golden records with `BACKUP` provenance.
- C1 Logs show model assessment label, score and reasons per original observation.
- C2 Logs show silence, diagnosis, recovery events; Backup Activity shows requests/responses/timeouts separately.
- Suspicious Time displays C1 ANOMALY/VALID_EVENT assessments in the 30 minutes *before* a recorded C2 silence and backup events in the next 30 minutes, **within the same zone**. These chronological associations are not causal determinations and are bounded to recent events in the read view.
- Golden DB page previews downstream records and their original evidence reference.

### Security Management dashboard

- Total C4 evaluations and per-outcome assessment counts are counted from persisted C4 results. Distinct accepted/rejected/quarantined **packet IDs** are displayed separately. A packet reassessed with different outcomes can appear in multiple distinct-outcome counts until Core adopts an authoritative single runtime assessment rule; do not sum distinct-outcome packet counts as if mutually exclusive.
- **Accepted share** = ACCEPT/evaluations; **flagged share** = (REJECT+QUARANTINE)/evaluations. **Neither is a calibrated security attack probability or landslide risk percentage**. If zero evaluations, percentages are unavailable (NOT ASSESSED), never 100% secure.
- Security Alerts are the subset with REJECT/QUARANTINE; Rejected Packets show recorded reason codes.
- C4 activity log supports user-enabled 15-second polling from the local DB. It is a stored-event feed, **not** a guaranteed real-time authenticated production security monitor.

## Required Core work before production

Implement real authenticated Admin API, RBAC (including site/zone and audit scope), TLS, DB read-only account, mutation restrictions, encrypted transport and data-at-rest policies, pagination/audit retention, throughput benchmarks, and role-appropriate event redaction. **Never deploy the current bootstrap UI directly on a public VPS.**
