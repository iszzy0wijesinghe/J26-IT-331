# Shared Dashboard Integration Ownership — C1, C2, C3, C4, Core

Every component must continue to own its model logic in `components/cN_...` and **publish non-secret versioned output** through its original `shared/contracts/*` and the Core-provided event adapter (`apps/observability/publish.py`). The frontend MUST NOT implement classification, silence diagnosis, trust decisions, risk scoring or incident clearance.

| UI page | Owner / authoritative source | Stored events needed | No-data behavior |
|---|---|---|---|
| Data & Integrity overview / charts | Core raw ingestion, C1, C2, Golden | `sensor_observations` + `C1 ASSESSMENT` + `GOLDEN OBSERVATION` | Empty chart, no false 0 readings |
| C1 log | C1 | C1 `ASSESSMENT` linked to observation | No classifications yet |
| C2 log | C2 | `SILENCE_DETECTED`, `DIAGNOSIS`, `RECOVERY` | No diagnosis history yet |
| Backup history | C2 + IoT | `BACKUP_REQUEST`, `BACKUP_RESPONSE`, `BACKUP_TIMEOUT` | No activity yet, not “backup successful” |
| Suspicious-time correlations | Core presentation using C1+C2 evidence | Date/zone-aligned prior C1 and later Backup | No correlation evidence yet |
| Golden DB | Core Golden Timeline and C3 consumer | `GOLDEN OBSERVATION` with provenance | No eligible Golden evidence yet |
| C4 security overview / log / alerts / rejection reasons | C4 | C4 `ASSESSMENT` for real assessed packets | `NOT ASSESSED`; no “100% secure” |

Raw captured packet count and C4 evaluated event count may legitimately differ. If C4 rejects a packet, the raw record may still be retained for immutable forensic evidence while downstream trusted ML ignores it. **A C4 rejected packet must never be silently changed to accepted because C1 says CLEAN.**

Charts use one sensor instance at a time to avoid mixing units; physical and synthetic sources are separate. Time filters reflect read query windows, not a promise that a device should report every 15 seconds. Source and zone are explicit.

### Ownership changes

Frontend and API routes are Core-owned. C1–C4 developers should NOT simultaneously rewrite `web/shared/observability.js`, `apps/api/bootstrap.py`, migrations, or contracts. Submit interface proposals in a small PR with schema diff, migration plan, tests and consumer compatibility; Core merges centrally and notifies all teams.

### Before production

RBAC, independent authorization, least privilege, secure logging and secrets redaction, retained evidence policy, chart performance, API pagination and rate limits, explicit local-vs-VPS site scoping, authenticated audited alert actions. `bootstrap.py` must remain loopback-only until replaced with a real authenticated Admin API.
