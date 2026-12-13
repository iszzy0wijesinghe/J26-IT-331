# GeoNex UI and API Integration Ownership

**Canonical rule:** UI modules do not directly invoke model training or IoT commands. Backend services own decisions, authorization and system side effects.

| UI route | Future backend owner | Input source / future API | Required safeguards |
| --- | --- | --- | --- |
| Admin / Overview | Core | Health + zone registry summaries | Source, last-updated, quality |
| Admin / Sites | Core + Android Survey | Registered sites, positions and zone boundaries | GPS precision, verified location versions |
| Admin / Devices | Core IoT | Registry, calibration, UART/LoRa state | Secure device enrollment, health not conflated with safety |
| Admin / Monitoring | IoT + C1/C2/C4 via Core | Time series / credibility / silence / trust | No synthetic as physical; missing != zero |
| Admin / Forecasts | C3 via Core | Versioned future prediction timeline | Probability calibration, uncertainty, as-of timestamps, UNKNOWN status |
| Admin / ML experiments | MLOps + C1–C4 | Candidate runs, reproducibility, approved release | Training isolation; challenger ≠ champion |
| Admin / Incidents | Decision Engine | Safe policy, ACK and incident lifecycle | No client-side control authority; audited privileged clearance |
| Admin / Users | Core Identity | Users, roles, permissions and scope | Backend RBAC, MFA and deny-by-default |
| Admin / Customers | Core VPS | Survey enrollment, verified properties | Location correction review, privacy controls |
| Admin / Communications | Core VPS | Email/SMS outbox, receipts | Consent/legal basis, dedup, fallback and audit |
| Admin / Audit | Core | Immutable event evidence | Retention, integrity, scoped read, no arbitrary delete |
| Admin / Project documents | Core (dev only) | Repo `docs/**/*.md` | Loopback gated, catalog allowlisted, no arbitrary file IO |
| Customer / Overview | Customer/Core/C3 | Authorized properties + forecast summary | Never display missing risk as LOW/SAFE |
| Customer / Predictions | C3 through Core | Only supported horizons and uncertainty | Scoped properties + freshness |
| Customer / Warnings | Decision Engine through Core | Authorized notifications | Reviewed polygon and uncertain-boundary safeguards |
| Customer / Properties | Core | Approved registry and proposals | Two-phase location change + audit |
| Customer / Profile | Core Identity | Own account, notification preferences | Authentication, validation, protection |

## Public/Production API design proposal — not implemented

Example future versioned API paths (subject to shared-team review):

```text
/api/v1/auth/session
/api/v1/sites
/api/v1/devices
/api/v1/monitoring/zones/{zone_id}/observations
/api/v1/forecasts/zones/{zone_id}/timeline
/api/v1/ml/experiments
/api/v1/ml/releases
/api/v1/incidents
/api/v1/communications/outbox
/api/v1/customers/me/properties
/api/v1/audit/events
```

The actual implemented development API routes live only under `/api/v1/bootstrap/` and provide **design fixture and Markdown content only**.

## Concurrent contributions

- **C1:** Publish C1 inference/data response contract; no frontend permission code.
- **C2:** Publish silence episode/status, backup request/ACK and recovery provenance contract.
- **C3:** Publish versioned Future Prediction Timeline and out-of-support reasons; no direct siren command.
- **C4:** Publish authentication and behavioral trust evidence, with hard security rejection semantics.
- **Core:** Own shared UI files, data adapters, auth, documents, gateway, DB, Decision Engine and release controls.

Changing any shared API route or C1–C4 field requires a documented contract proposal, review and integration tests. Developers may build mock adapters only when labeled simulation, never silently replace runtime outputs with fixtures.
