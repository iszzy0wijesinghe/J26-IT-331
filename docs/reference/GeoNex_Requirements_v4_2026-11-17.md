# Historic requirement list (239 requirements, Nov 2026)

**Source preserved exactly below.** Later December decisions about two physical arms, UART/LoRa/VPS and testing **supersede any older conflicting statements**. This is not automatically a revised 239-item checklist. See `docs/development/DECISION_BASELINE_2026-12-07.md`.

---

# GeoNex — Master System Requirements Verification Checklist

**Basis:** *GeoNex — Integrated AI/ML and IoT System Architecture* (53-page English PDF).  
**Scope:** Finalized system design, two-zone demonstration requirements, implementation gaps, admin/operations dashboard, MLOps governance, customer/property onboarding, geospatial exposure assessment, targeted alerts, dedicated Android field-survey app, customer web portal, and testing/validation conditions.  
**Interpretation:** Every box is **unchecked** because this checklist is not an independent certification that the requirement is implemented. Mark a box only after reviewing/accepting it; keep separate implementation proof as needed.  

**Requirements extensions:** K–O are retained from v2; P–Q are retained from v3. New modules R–T cover Android surveying, the customer web portal and cross-platform safety governance. Requirements A–Q and finalized C1–C4/C3 boundaries remain unchanged.
**Requirement totals:** A–Q = 192 preserved; R = 17 Android, S = 18 customer web, T = 12 shared governance; **239 total**.
**Non-negotiable boundaries:** Dynamic one-to-many zone support; C1/C2/C3/C4 roles unchanged; C3 risk-first and conditional planning; independent incident confirmation; safe Decision Engine command/ACK separation; real vs synthetic evidence separation.  
**Demo configuration:** 2 zones × (1 Sensor Hub + 1 Type A + 1 Type B + 1 independent Backup Pipe), with one shared Main Black Box and computing host.  
**Not certified:** physical maximum per hub; effective ft² landslide coverage; field-grade risk/impact polygons; survey-grade GPS accuracy; full integration and field-grade prediction accuracy.  

---

## A. SYSTEM ARCHITECTURE & DYNAMIC MULTI-ZONE OPERATION (10 requirements)
_Source: English report pp. 2-7, 18, 21._
- [ ] **A-01** — System continuously operates with 1, 2, or N registered zones/hubs; no fixed-count logic.
- [ ] **A-02** — The planned demo comprises two independent zones, each with one hub, one Type A, one Type B, and one Backup Pipe.
- [ ] **A-03** — Only the currently online and instrumented zone(s) receive live forecasts; no invented predictions for nearby uninstrumented areas.
- [ ] **A-04** — Zone 01 keeps operating when Zone 02 or a hub fails; failed zone reports degraded/unavailable state.
- [ ] **A-05** — Each hub aggregates a configurable number of primary pipes; the Backup Pipe belongs logically to the zone but retains an appropriately independent verification path.
- [ ] **A-06** — Zone/Hub/Device/Sensor registry supports dynamic authorized additions, removals, relocation and re-registration.
- [ ] **A-07** — Sensor type/capabilities and available feature masks—not a fixed count or a fixed sensor tensor—govern processing.
- [ ] **A-08** — Record installation location, surveyed zone boundary, slope context and sensor depth; preserve placement history.
- [ ] **A-09** — Zone-scoped forecasts, mode histories, alerts and incident states remain logically independent.
- [ ] **A-10** — Adding another hub/pipe does not require rewriting C1-C4 or the Decision Engine; new domains still require validation.

## B. IOT HARDWARE & SENSOR READINESS (10 requirements)
_Source: English report pp. 5, 8-11, 17, 19._
- [ ] **B-01** — Complete and inventory the second demo arm; distinguish planned, assembled, operational and physically tested counts.
- [ ] **B-02** — Verify installed Type A sensors and implement primary soil-moisture, FSR, IMU and climate acquisition where physically fitted.
- [ ] **B-03** — Verify the exact Type B sensor inventory, wiring and firmware; implement its local Hub connection.
- [ ] **B-04** — Preserve Type A as a non-LoRa node; finalize its actual local transport into the Hub.
- [ ] **B-05** — Verify Backup Pipe soil/FSR/DHT22/DS18B20/INA219/IMU and independent power; maintain its direct LoRa path to the Main Black Box.
- [ ] **B-06** — Verify Hub MPU6050, BMP280, INA226, TEMT6000, HC-SR04, SD and LoRa functions without mistaking nonrain sensors for calibrated rainfall.
- [ ] **B-07** — Complete the actual rainfall assembly and calibrate accumulation (mm) and rainfall intensity (mm/h).
- [ ] **B-08** — Calibrate soil moisture, IMU orientation and vibration features, force proxy, power and temperature measurements; preserve raw and converted units.
- [ ] **B-09** — Document device IDs, serial/board types, sensor instances, pin maps, firmware versions, power paths and installation depths/locations.
- [ ] **B-10** — Test regulator, fuse, common ground, interface voltage and independent backup battery/solar safety.

## C. FIRMWARE, TELEMETRY, NETWORKING & CONTROL TRANSPORT (14 requirements)
_Source: English report pp. 8-9, 12, 14-16, 19-20._
- [ ] **C-01** — Create and version the shared logical telemetry schema for all node families with a transport-specific compact encoding where needed.
- [ ] **C-02** — Include schema_version, packet_id, device_id, zone_id, hub_id, sensor_instance_id and message_type.
- [ ] **C-03** — Capture observed_at, sent_at and gateway received_at with clock quality, boot/session IDs and sequence numbers.
- [ ] **C-04** — Send measurement value, unit, raw/calibrated form and explicit validity/error flag; missing is not zero.
- [ ] **C-05** — Expose applied_mode, policy_version, sensor errors, reboot and power/health telemetry.
- [ ] **C-06** — Normalize IMU axes/units across the different libraries and standardize moisture value scales.
- [ ] **C-07** — Make Main Black Box decode Type A/B/Backup/Hub packets with real identities rather than parsing a sequence number as a device ID.
- [ ] **C-08** — Record RSSI, SNR, packet size, retries, loss context and receive timestamp at appropriate endpoints.
- [ ] **C-09** — Forward raw authenticated gateway packets to durable host ingestion/database, beyond RAM-only dashboard history.
- [ ] **C-10** — Support application-level send/receive ACK, bounded retries, duplicate handling and timeouts.
- [ ] **C-11** — Implement rate-aware radio scheduling for variable sensor acquisition, aggregation and reporting intervals; evaluate aggregate LoRa airtime.
- [ ] **C-12** — Support authenticated Gateway->Hub/pipe control commands, apply/ACK responses and actual-mode reporting.
- [ ] **C-13** — Protect operational credentials and enforce region-appropriate radio power/frequency licensing checks before field tests.
- [ ] **C-14** — Preserve functioning dashboards/SD acquisition while implementing upgrades incrementally and testing regression.

## D. SECURITY / C4 TRUST (8 requirements)
_Source: English report pp. 11-13, 28-29, 46-48._
- [ ] **D-01** — Preserve immutable raw packets even when they fail security checks.
- [ ] **D-02** — Register identities, authorized zone/path, credentials and lifecycle states; authenticate packets with cryptographic integrity.
- [ ] **D-03** — Enforce freshness, counter/nonce/sequence replay protection and a distinct authorized historical replay protocol.
- [ ] **D-04** — Apply deterministic hard failures before behavioral ML; quarantine ineligible observations and record reason codes.
- [ ] **D-05** — Calculate mode-aware C4 behavioral timing, RSSI/SNR, retries, packet size, device health and historical rolling features.
- [ ] **D-06** — Represent battery percentage only where physically meaningful; do not invent power or timing values.
- [ ] **D-07** — Verify reverse-path commands and protect keys/configuration; make no unimplemented hardware-attestation claims.
- [ ] **D-08** — Evaluate C4 deterministic-only, behavioral-only, and hybrid detection, false rejection and replay attack tests.

## E. C1 SENSOR CREDIBILITY (7 requirements)
_Source: English report pp. 10, 13, 27, 30-31, 46-48._
- [ ] **E-01** — C1 primarily classifies eligible target soil-moisture observations as CLEAN, ANOMALY or VALID_EVENT.
- [ ] **E-02** — Build causal history, baseline, rate of change, spike/drift/stuck features using elapsed observation time.
- [ ] **E-03** — Provide calibrated rain totals and justified rainfall regimes as sensor-change context.
- [ ] **E-04** — Compute configured same-zone eligible-neighbor features with age/staleness thresholds; do not use future neighbors.
- [ ] **E-05** — Use relevant device health and C4 eligibility without confusing C1 credibility with C2 absence or C4 security.
- [ ] **E-06** — Return class, score/context status, model provenance and preserve raw observations.
- [ ] **E-07** — Validate against held-out sensors/scenarios/time; evaluate anomaly and VALID_EVENT recall and genuine-event false rejection.

## F. C2 SILENCE DETECTION & BACKUP RECOVERY (9 requirements)
_Source: English report pp. 10, 13-14, 32-33, 43-44._
- [ ] **F-01** — Track the actual ACK-confirmed mode/policy and calculate device-specific expected report deadlines with grace.
- [ ] **F-02** — Detect silent/missing telemetry as episodes even when no packet arrives; not via a global fixed timeout.
- [ ] **F-03** — Collect prior power/health, RSSI/SNR, packet loss, hub/neighbor, C1 and C4 history.
- [ ] **F-04** — Diagnose NORMAL, COMMUNICATION_FAILURE, HARDWARE_FAILURE and POSSIBLE_ZONE_DAMAGE as evidence-based classes.
- [ ] **F-05** — Implement independent authenticated Backup Pipe query/response, latency, health and coverage evidence.
- [ ] **F-06** — Support authorized SD replay/recovery where actually implemented and preserve observed_at versus received_at.
- [ ] **F-07** — Re-run C4/C1 eligibility for backup/recovered readings; distinguish DIRECT/BACKUP/REPLAY/DERIVED/MISSING provenance.
- [ ] **F-08** — On recovery failure, report explicit degraded/unknown state and escalate; do not fabricate missing values.
- [ ] **F-09** — Evaluate episode-grouped splits, diagnostic F1, detection delay, false escalations and backup latency/success.

## G. CANONICAL DATA FOUNDATION & GOLDEN TIMELINE (9 requirements)
_Source: English report pp. 12-13, 24-27, 34, 46, 49._
- [ ] **G-01** — Maintain operational entities for raw telemetry packets, normalized observations, C1/C2/C4 assessments, commands, ACKs and alerts.
- [ ] **G-02** — Build Golden Timeline as time-aligned trusted/quality-aware history, not as the sole raw storage.
- [ ] **G-03** — Preserve observed_at, received_at, available_at/as-of-time, source, quality, missingness, and model evidence links.
- [ ] **G-04** — Separate current/historical observations from C3 versioned Future Prediction Timeline; predictions are not observations.
- [ ] **G-05** — Support variable reporting intervals, mode changes, sensor family differences and staleness/missing masks.
- [ ] **G-06** — Retain recovered, late original and derived data provenance; avoid hindsight leakage in prior forecasts.
- [ ] **G-07** — Make ingestion/replay idempotent and resilient to duplicates, delayed packets and host/network outages.
- [ ] **G-08** — Use one data foundation but separately version C1 observation, C2 episode, C4 packet/behavior and C3 forecast-window ML datasets.
- [ ] **G-09** — Retain dataset, model, feature schema, split, code, run and origin versions for reproducible training and inference.

## H. C3 FINALIZED RISK-FIRST INTELLIGENCE (13 requirements)
_Source: English report pp. 13, 27, 35-41, 45-48, 49-50._
- [ ] **H-01** — C3 uses Golden Timeline and C1/C2/C4 evidence, time gaps, modes, environmental history and uncertainty.
- [ ] **H-02** — Forecast trajectories/intervals for every supported relevant environmental sensor family; report unsupported/unavailable channels explicitly.
- [ ] **H-03** — Use sensor forecasts and causal historical features to produce the PRIMARY independently validated future landslide-event-risk timeline.
- [ ] **H-04** — Support explicit forecast origins and validated variable future horizons; distinguish cumulative-by-time and interval-at-time risk.
- [ ] **H-05** — Use independently confirmed landslide-event timing and adequate no-event observation coverage for event target Y; respect censoring.
- [ ] **H-06** — Version every forecast by zone, model, horizon, input manifest, issue time, target time and uncertainty; never overwrite old forecast snapshots.
- [ ] **H-07** — Continuously reforecast after new trusted observations or significant component/mode state changes; do not automatically retrain model weights.
- [ ] **H-08** — Provide conditional time-indexed future mode recommendations that extend beyond the initial predicted risk window.
- [ ] **H-09** — Explicitly handle predicted risk, persistent risk, verified incidents, improving conditions and missing/degraded evidence.
- [ ] **H-10** — Never equate C1 VALID_EVENT or C3 predicted high risk with an independently confirmed landslide.
- [ ] **H-11** — Return FORECAST_UNAVAILABLE or UNSUPPORTED_HORIZON when evidence/validation is inadequate, never a fabricated low risk.
- [ ] **H-12** — Evaluate direct-history risk baselines versus multi-stage sensor-forecast->risk models and validate forecast uncertainty/cascade effects.
- [ ] **H-13** — Test event recall, false alarms over time, calibration, lead time, PR-AUC, robustness across horizons/zones/seasons and sensor MAE/interval coverage.

## I. DECISION ENGINE, MODES, INCIDENTS & ALERTS (8 requirements)
_Source: English report pp. 13-14, 35, 40-43, 48-49._
- [ ] **I-01** — Keep the five modes DEEP_SLEEP, IDLE, RISK, WARNING, EMERGENCY with versioned per-family acquisition/report profiles.
- [ ] **I-02** — C3 proposes but never directly activates modes, sirens or messages; Decision Engine validates safety and executes.
- [ ] **I-03** — Store desired_mode separately from physical applied_mode and only confirm after ACK.
- [ ] **I-04** — Use rapid safety escalation, hysteresis, minimum dwell and sustained evidence before de-escalation.
- [ ] **I-05** — If 2-4 PM risk ends, do not automatically lower a protective mode at 4 PM.
- [ ] **I-06** — Keep separately confirmed incidents under EMERGENCY/protective management until authorized clearance and safe evidence.
- [ ] **I-07** — Manage alerts by zone, severity, change-driven/periodic updates, deduplication, retry, delivery audit and local safety fallback.
- [ ] **I-08** — On C3, network or sensor failure apply a configured protective/degraded response rather than assuming low risk.

## J. SPATIAL COVERAGE, CAPACITY, VALIDATION & RELEASE (10 requirements)
_Source: English report pp. 15-21, 47-51._
- [ ] **J-01** — Use 2 primary + 1 independent Backup Pipe per demo zone; do not describe 3 as a verified maximum.
- [ ] **J-02** — Treat 8 associated pipes per zone only as an optional unverified expansion test target.
- [ ] **J-03** — Determine actual hub capacity by tested Type A/B transport, message rate, LoRa airtime, collision/retry load, power, and worst-case EMERGENCY mode.
- [ ] **J-04** — Treat proposed 10m x 10m / 1,076.39 ft2 as a surveyed demo plot only if physically established; it is NOT validated landslide coverage.
- [ ] **J-05** — Survey each monitoring zone; distinguish geographic polygon, sensor influence, wireless link range and validated risk applicability.
- [ ] **J-06** — Physically test end-to-end readings, timestamps, identities, security, C2 backup, mode/ACK and rain/soil/IMU calibration.
- [ ] **J-07** — Test 0/1/2/many zone configurations, pipe additions, partial sensors, hub unplugged, packet replay, outage, duplicate and delayed recovery.
- [ ] **J-08** — Establish prospective measurable acceptance thresholds and store test logs, plots, source versions, hardware identifiers and failure evidence.
- [ ] **J-09** — Separate simulator/synthetic/physical/real/external evidence; never claim broad field prediction accuracy from synthetic/demo-only data.
- [ ] **J-10** — Build and validate IoT and AI tracks in parallel; verify the existing repository, tests and migrations before changing implementation.

---
## K. DASHBOARD IDENTITY, USER MANAGEMENT, ROLES & ACCESS CONTROL (12 requirements)
_New agreed scope: Integrated Administration and Operations Dashboard. Engineering guidance: OWASP Authorization Cheat Sheet and NIST SP 800-162 (ABAC)._
- [ ] **K-01** — Provide a secure login/logout, account recovery and session lifecycle, with MFA required for privileged users and stronger authentication for high-impact actions.
- [ ] **K-02** — Super Admin can create/invite users, view, edit, suspend/reactivate and retire accounts; preserve user-action history rather than hard-delete identities tied to audits.
- [ ] **K-03** — Super Admin can create, name, describe, clone, edit, disable and assign **custom roles**; avoid a fixed-only role list.
- [ ] **K-04** — Implement a central **resource/action permission catalog**, including `create`, `read`, `update`, `delete` where meaningful, plus `export`, `send`, `train`, `cancel_training`, `approve`, `promote`, `rollback`, `command`, `acknowledge_incident`, `clear_incident` and `manage_permissions`.
- [ ] **K-05** — Provide a UI permission matrix per dashboard module/page, but **enforce authorization on every backend API operation and background job** (not just visibility of a menu/button).
- [ ] **K-06** — Support scoped access (assigned `site_id`, `zone_id`, device groups, and approved environment), so one site's operator cannot automatically access another site.
- [ ] **K-07** — Enforce least privilege, deny-by-default, safe defaults for new pages/actions, and prevention of cross-site object access (including direct URLs and guessed IDs).
- [ ] **K-08** — Introduce safety-specific permissions and safeguards for live mode commands, sirens, incident clearance, model deployment and security/credential changes; do not equate `update` with safety authority.
- [ ] **K-09** — Support independent reviewer/approver authority and separation of duties for critical model promotions or incident clearance where policy requires; protect against self-approval.
- [ ] **K-10** — Record actor, time, affected resource, scope, change before/after, reason and correlation ID for role grants, privilege changes and high-risk administrative actions.
- [ ] **K-11** — Provide credential/session revocation, secure password/SSO handling, session timeouts and protection against credential exposure; no secrets in frontend/browser logs.
- [ ] **K-12** — Unit/integration tests must verify allowed and denied CRUD, specialized permissions, cross-zone isolation, role changes, token revocation and direct API access.

## L. DASHBOARD SITE, DEVICE, LIVE MONITORING & FORECASTING MANAGEMENT (14 requirements)
_New agreed scope: One UI serving 1..N registered hubs/zones, without hardcoded counts._
- [ ] **L-01** — Deliver a clear operations home page: total/healthy/degraded zones and hubs, live incidents, risk status, latest trusted telemetry, pending actions and communication health.
- [ ] **L-02** — Provide **Site Management** CRUD for editable site metadata with activation/retirement workflows; never delete historical measurement evidence when a site is retired.
- [ ] **L-03** — Provide **Zone Management** with surveyed boundaries/coordinates, elevation/slope context when known, assigned hub, coverage status and effective periods of zone definitions.
- [ ] **L-04** — Render an interactive site/zone map with monitored vs uninstrumented areas clearly distinguished, not a fabricated prediction footprint.
- [ ] **L-05** — Provide **Hub/Pipe Management**: register, reassign, activate, retire and inspect Type A, Type B, independent Backup Pipe and sensor instances dynamically.
- [ ] **L-06** — Device detail pages must show firmware version, sensor/pin inventory, communication route, battery/power where applicable, health, calibration history and last-seen timestamps.
- [ ] **L-07** — Device operations require authorization and support safe configuration/firmware workflows, confirmation, command IDs, applied-status ACK and failure reporting where physically implemented.
- [ ] **L-08** — Live monitoring pages provide sensor charts with accurate units, observed_at vs received_at, sensor validity, provenance, C1 credibility and C4 trust context.
- [ ] **L-09** — Show C2 silence episodes, mode-aware expected reporting, Backup Pipe request/response, SD replay status and explicit MISSING/DEGRADED indications.
- [ ] **L-10** — Display **C3 Future Prediction Timeline** as risk-first: per-zone event-risk curve, forecast origin/horizon, uncertainty, status, version and all-supported-sensor forecast details.
- [ ] **L-11** — Provide forecast history navigation, old-versus-new version comparison, predicted-versus-actual charts and clear distinction between measured, derived and predicted data.
- [ ] **L-12** — Provide per-zone mode/policy screens showing desired vs ACK-confirmed applied modes, reasons, next reassessment and command delivery history.
- [ ] **L-13** — Provide incident workflow views that distinguish predicted risk from independently confirmed incidents and require authorized, evidenced clearance.
- [ ] **L-14** — Support permission-scoped search, filters, export, responsive charts and honest `INSUFFICIENT_DATA`, `FORECAST_UNAVAILABLE` and offline-state displays.

## M. DASHBOARD AI/ML RESEARCH, CHAMPION MODEL & RELEASE MANAGEMENT (12 requirements)
_New agreed scope: Dashboard controls *separate* offline training and approval services; it is not a training engine inside web requests._
- [ ] **M-01** — Show versioned C1, C2, C3-sensor, C3-risk and C4 task definitions with X/Y schemas, target semantics, candidate models and champion versions.
- [ ] **M-02** — Manage authorized access to **versioned datasets** (origins, labels, time/event/zone split manifests, quality checks); prohibit treating synthetic targets as real landslide ground truth.
- [ ] **M-03** — Allow privileged AI users to submit training/evaluation runs via validated asynchronous job queues with resource quotas; web/IoT processing must remain operational.
- [ ] **M-04** — Present job queue, progress, inputs, environment, code/dataset versions, metrics, errors, cancellation and result artifact references.
- [ ] **M-05** — Compare algorithm candidates on consistent evaluation sets, operational metrics, ablations, probability calibration, robustness, latency and critical-class failures.
- [ ] **M-06** — Integrate with a versioned **Model Registry** (e.g. MLflow) storing model artifacts, lineage, input schema, feature transformer, calibration and training metadata.
- [ ] **M-07** — Expose draft/candidate/challenger/champion/retired statuses with independent approval gates and traceable decision reasons; a test score alone never auto-deploys a model.
- [ ] **M-08** — Maintain a **compatible system release manifest** covering C1, C2, C3 environmental forecaster, C3 risk model, C4, shared contracts, calibration versions and Decision Engine policy.
- [ ] **M-09** — Allow only authorized users to approve, stage, promote, shadow-test, activate or roll back model/system releases, with audit and rollback readiness.
- [ ] **M-10** — Training, validation and staging have no live-device command/siren authority; only approved production services may request controlled operations through the Decision Engine.
- [ ] **M-11** — Monitor post-deployment drift, missingness, prediction calibration, false alarms, feature schema mismatch, latency and forecast errors; raise review requests, not silent self-retraining.
- [ ] **M-12** — Preserve full finalized C3 task split: all-sensor multi-output forecasting -> independent landslide-event risk -> conditional future mode proposals; require sufficient event-label validation before displaying risk as field-calibrated.

## N. DASHBOARD COMMUNICATIONS, NOTIFICATIONS & AUDIT LOGS (12 requirements)
_New agreed scope: email/SMS management and delivery history, integrated with the safety-controlled Alert Service._
- [ ] **N-01** — Configure supported email/SMS providers, sender identities, service availability, credentials via secret storage and environment-specific test/live settings.
- [ ] **N-02** — Manage approved **message templates** by event type, zone, language, severity and channel; version templates and record approvals.
- [ ] **N-03** — Manage recipients and zone-scoped groups, notification preferences, consent/opt-out where applicable, and contact verification with privacy controls.
- [ ] **N-04** — Show triggered and manually initiated notifications with origin (forecast/risk, verified incident, recovery, system fault), actor, zone and template revision.
- [ ] **N-05** — Gate manual sends, template edits and group changes behind separate permissions; ordinary page CRUD must not authorize sending public hazard warnings.
- [ ] **N-06** — Use durable queues, idempotency keys, deduplication, throttling, bounded retries and escalation/fallback handling so a failed provider does not block sensor processing.
- [ ] **N-07** — Track states accurately: queued -> submitted/sent -> provider accepted -> delivered/failed/unknown (when supported); never claim delivery or reading without evidence.
- [ ] **N-08** — Support changed-severity and configured periodic updates for confirmed incidents, controlled cancellation/clearance messages, and no message storms.
- [ ] **N-09** — Keep local siren/visual command pathways independent of Internet-based email/SMS provider availability when physically supported.
- [ ] **N-10** — Provide filterable and exportable **application, device, security, model, training, communication, login and operational logs**, with permission-scoped access.
- [ ] **N-11** — Maintain access-protected, tamper-evident high-risk audit trails for users/roles, model promotion, incident changes, device commands and notifications; no ordinary delete of historical evidence.
- [ ] **N-12** — Define retention, redaction/masking, privacy controls, timezone handling and restricted access to message bodies, credentials, tokens and security evidence.

## O. DASHBOARD RELIABILITY, SECURITY & ACCEPTANCE TESTING (10 requirements)
_New agreed scope: Industry-grade administration UI without turning browser state into the safety authority._
- [ ] **O-01** — Build the dashboard as a modular frontend backed by versioned APIs and dedicated ingestion, forecast, training, alert and command services; the UI must not duplicate C1-C4 algorithms.
- [ ] **O-02** — Use live push/polling with reconnect, stale-data indicators and bounded loading; show correct as-of timestamps rather than deceptively permanent 'online' values.
- [ ] **O-03** — Use backend API and job authorization with rate limiting, request validation, secure sessions/MFA, protected configuration and strong secrets management.
- [ ] **O-04** — Separate infrastructure logs, application events and immutable security/audit evidence; show health metrics, alerts and traces/correlation IDs to diagnose failures.
- [ ] **O-05** — Provide appropriate database backup, configuration backup, recovery validation, monitoring of failed jobs/queues and service outage/degraded fallback views.
- [ ] **O-06** — Dashboard/API failures must never interrupt independent IoT acquisition, C2 expected-report monitoring, production C3 inference or authorized safety control.
- [ ] **O-07** — Enforce confirmation, reason capture, optimistic conflict protection and idempotency on potentially destructive actions (retiring devices, role updates, model promotions, commands).
- [ ] **O-08** — Verify accessible/responsive desktop/tablet behavior, navigation, filters, error states, date/zone consistency, and correct handling of large multi-zone datasets.
- [ ] **O-09** — End-to-end access tests cover cross-zone privilege escalation, forged API calls, role changes while logged in, model-training misuse, message duplicates and incident clearance authorization.
- [ ] **O-10** — Use a staged acceptance process: simulated one-zone and multi-zone operations -> staging with no actuator authority -> controlled physical demo with rollback and evidence collection.

### Dashboard and governance architecture (logical, not proof of implementation)

```mermaid
flowchart TD
 U[Users: Super Admin / Site Ops / AI Engineer / Safety Officer / Auditor] --> UI[GeoNex Web Dashboard]
 UI --> AUTH[Identity + RBAC + Zone-Scoped Authorization]
 AUTH --> API[Versioned Backend APIs]
 API --> SITE[Site / Zone / Device Registry]
 API --> MON[Monitoring + C1/C2/C4 + Golden Timeline Views]
 API --> FCAST[C3 Future Prediction Timeline]
 API --> JOBS[Training Job Orchestrator]
 JOBS --> REG[Experiment Tracker + Model Registry]
 REG --> APPROVAL[Release Approval + Compatibility Gates]
 APPROVAL --> PRODUCTION[Approved Production Model Bundle]
 API --> EVENTS[Incidents + Alert Service + Email/SMS Audit]
 API --> CMD[Authorized Command Requests]
 CMD --> SAFETY[Decision Engine: Safety Validation]
 SAFETY --> GATEWAY[Main Black Box / IoT ACK]
 API --> AUDIT[Central Audit / Security Logs]
```

### Permission design example (illustrative only)

A role grants operations on named resources, optionally constrained by site/zone. Example: `SiteManager` can `sites.read`, `zones.update`, `devices.read`, `devices.update` in `site=S01`, but cannot use `models.promote`, `incidents.clear`, or `notifications.send` without separately granted authority. New resources/actions default to **DENY**. Super Admin may create roles, but irreversible evidence deletion and critical safety overrides must remain protected by system policy.

### Additional guidance references (external standards; implementation not verified)
- OWASP Authorization Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html
- OWASP Logging Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html
- OWASP Multifactor Authentication Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/Multifactor_Authentication_Cheat_Sheet.html
- NIST ABAC guidance, SP 800-162: https://csrc.nist.gov/pubs/sp/800/162/upd2/final
- MLflow Model Registry documentation: https://mlflow.org/docs/latest/registry/

---
## P. CUSTOMER / PROPERTY ONBOARDING & LOCATION-QUALITY MANAGEMENT (16 requirements)
_New agreed scope: register real customers and the fixed properties/assets they want to protect, without requiring 24/7 customer tracking._
- [ ] **P-01** — Define distinct Customer/Household, Property/Asset, Location, Contact, Notification Preference, and Enrollment records; do not equate a person's live phone position with their fixed property.
- [ ] **P-02** — Support a customer owning/occupying multiple properties, several verified contacts per property, and effective-dated customer-to-property relationships.
- [ ] **P-03** — Implement role-authorized field-officer onboarding and optional self-service registration with review/approval; connect role/zone restrictions to existing RBAC.
- [ ] **P-04** — Capture minimum justified identity/contact details, property address/description, relevant local administrative area, contact verification and emergency recipient roles.
- [ ] **P-05** — Explain location collection, intended safety alerts, processing purposes and privacy notice; record the appropriate legal basis/permissions, with separately managed nonessential messaging preferences.
- [ ] **P-06** — Capture the actual on-site property entrance/building reference or separately surveyed points—not the field worker's location while they are elsewhere.
- [ ] **P-07** — Offer permission-based HTTPS geolocation with high-accuracy request; store latitude, longitude, reported horizontal accuracy in metres, acquisition timestamp and collection method/device provenance.
- [ ] **P-08** — Allow repeated outdoor readings and document quality policy (freshness, reported uncertainty, sample count, obstruction concerns), prompting recapture or human verification when insufficient.
- [ ] **P-09** — Show the GPS point and its uncertainty circle on an interactive map; require human confirmation, and record any manual pin adjustment separately from raw GPS evidence.
- [ ] **P-10** — Where useful/authorized, capture several property corner/entrance points or an approximate property polygon; label boundaries as verified survey, estimated, or user-drawn rather than claiming survey accuracy.
- [ ] **P-11** — Use explicit WGS84 EPSG:4326 latitude/longitude storage and tested longitude/latitude geometry construction; validate coordinate ranges and CRS transformations.
- [ ] **P-12** — Support manual map pin, address and field-verification workflows when GPS permission is denied, indoor fixes are poor, or a device has no GPS; never invent accuracy.
- [ ] **P-13** — Store location quality/verification status, property-to-zone exposure links, responsible verifier, approved time, source, version history and audit trail.
- [ ] **P-14** — Support customer/property relocation, contact updates, duplicate detection, verified deactivation and re-verification without deleting previous alert evidence.
- [ ] **P-15** — Default to a registered fixed property rather than continuous personal location tracking; any live/mobile whereabouts feature requires separate, purposeful opt-in and safeguards.
- [ ] **P-16** — Encrypt and restrict precise customer coordinates/contacts, minimize public map exposure, apply retention/access audit and legal privacy review in Sri Lanka.

## Q. GEOSPATIAL EXPOSURE MAPPING & TARGETED RISK NOTIFICATIONS (18 requirements)
_New agreed scope: expose affected registered properties and reliably notify eligible customers, while not claiming that an instrumented zone equals a validated landslide-runout area._
- [ ] **Q-01** — Extend PostgreSQL with PostGIS geometry/geography storage and spatial indexes for property points/polygons, zone geometry, approved hazard/exposure footprints and their versions.
- [ ] **Q-02** — Distinguish registered monitoring-zone boundary, sensor footprint, model-valid region, observed incident footprint and prospective exposure/impact polygon; never use a hub's arbitrary radius as a landslide-impact boundary.
- [ ] **Q-03** — Store any hazard/exposure polygon with method, geography source, source date, professional review/approver, confidence/limitations, validity window, and supporting C3 forecast/incident reference.
- [ ] **Q-04** — Only assign a forecast to zones/areas supported by validated evidence; do not automatically extend predictions to an uninstrumented neighbouring slope.
- [ ] **Q-05** — Select direct exposure with spatial relationships such as PostGIS ST_Covers / ST_Intersects, including properties on polygon boundaries and intersecting property geometry.
- [ ] **Q-06** — Apply geolocation uncertainty when matching near boundaries (uncertainty-radius intersection or approved conservative margin); preserve threshold and reasoning instead of a misleading exact in/out flag.
- [ ] **Q-07** — Distinguish DIRECT_MATCH, POTENTIAL_MATCH_UNCERTAIN, LOCATION_UNVERIFIED, OUTSIDE_APPROVED_AREA and NOT_EVALUATED statuses; never equate no alert with physical safety.
- [ ] **Q-08** — Provide the Alert Service with a versioned, deduplicated, access-controlled recipient snapshot linked to the risk/incident event and the approved spatial footprint.
- [ ] **Q-09** — Route C3 forecasts into the Decision Engine and approved alert rules; neither C3 nor a dashboard map may send public warning messages merely because a geometry intersects.
- [ ] **Q-10** — Separate early risk advisories, verified incident alerts, evolving threat updates and authorized clearance; use appropriate wording, thresholds, severity and geography per alert type.
- [ ] **Q-11** — Manage multiple contacts per property, verified delivery channels, language preferences (Sinhala/Tamil/English where supported), deduplication, retry and escalation within legal/operational policy.
- [ ] **Q-12** — Save the recipient-selection audit including customer/property/location snapshot, spatial rule, accuracy, forecast/geometry version, channel, template, decision and message-delivery outcome.
- [ ] **Q-13** — Automatically re-evaluate targeting when the authorized exposure footprint, forecast severity, customer location or incident state changes; avoid duplicate message storms and missed newly affected recipients.
- [ ] **Q-14** — Map the approved monitoring zones, sensor-hub locations, registered properties (role-limited), active risk/exposure polygons, uncertainty circles and alert statuses with filters.
- [ ] **Q-15** — Enforce permission-scoped precise-coordinate visibility; use aggregation/masking on wide-area dashboards and exports, and separately authorize sensitive customer/contact downloads.
- [ ] **Q-16** — Test spatial correctness for points on polygon boundaries, uncertain fixes, intersecting building polygons, stale locations, overlapping zones, invalid geometry and customers with multiple properties.
- [ ] **Q-17** — Preserve geospatial uncertainty in incident decisions: a model risk estimate alone does not establish confirmed landslide occurrence or an exact affected-area polygon.
- [ ] **Q-18** — Include resilience for unmapped/unverified customers, uncertain hazard footprints and failed SMS/email delivery (manual review, supplementary outreach/approved broader messaging); do not imply that customer-only notifications replace official public warnings.

### Geospatial / customer alert pipeline (logical proposed design)

```mermaid
flowchart TD
    E[Authorized Field Enrollment / Self-service] --> LOC[Property Coordinate Capture + Accuracy + Consent]
    LOC --> VER[Map Pin / Property Verification]
    VER --> GEO[Customer & Property Registry + PostGIS]
    IOT[IoT C4/C1/C2 -> Golden Timeline] --> RISK[C3 Future Risk by Validated Zone]
    RISK --> DE[Decision Engine: Safe Alert / Incident Decision]
    HAZ[Reviewed, versioned exposure footprint] --> MATCH[Geospatial Exposure Matching]
    GEO --> MATCH
    DE --> MATCH
    MATCH --> QUAL{Match / uncertainty / coverage?}
    QUAL -->|Eligible confirmed spatial match| SEND[Approved Recipient Snapshot + Alert Queue]
    QUAL -->|Uncertain / invalid location| REVIEW[Conservative policy + Manual Review / Escalation]
    SEND --> HIST[SMS / Email Delivery Outcomes + Audit]
    REVIEW --> HIST
```

**Critical boundaries:** The approved exposure polygon is *not* automatically computed from a single sensor's prediction or a hub radio range. The professional hazard/spatial review and as-of-time exposure assumptions require separate validation. GPS reported accuracy is an uncertainty estimate, not an error-free coordinate or proof of a property's surveyed boundary. All selections and alert dispatches must be auditable and enforce safety authorization.

### Recommended low-cost technical stack
- Field enrollment: responsive secure web/PWA + browser Geolocation API with `enableHighAccuracy`, followed by map-based human verification.
- Property and risk geometry: PostgreSQL + PostGIS (spatial indexes, polygon/point relationships, meter-distance checks).
- Admin map: open-source Leaflet or MapLibre with OpenStreetMap-derived data, subject to chosen tile provider and usage terms; self-host/contract suitable tiles for service reliability.
- Location quality: preserve original GPS coordinate, timestamp, reported accuracy and verification; use controlled resurvey/RTK only where necessary and funded.
- Notification targeting: authorization-controlled Decision Engine -> exposure matcher -> durable queue -> SMS/email provider(s) -> delivery/audit.
- Privacy: apply minimization, explicit location notice, restricted admin roles, audit, retention, security and current Sri Lankan PDPA commencement requirements before production.

### Important external references and caveats
- Browser geolocation and accuracy: https://developer.mozilla.org/en-US/docs/Web/API/Geolocation/getCurrentPosition
- Sri Lanka Survey Department SLCORSnet network RTK equipment/pricing: https://www.slcorsnet.survey.gov.lk/how-to-use/pricing/
- PostGIS point/polygon overlap and uncertainty rules: https://postgis.net/docs/ST_Covers.html and https://postgis.net/docs/ST_Intersects.html
- OSM tile server terms: https://operations.osmfoundation.org/policies/tiles/ ; Nominatim public geocoder restrictions: https://operations.osmfoundation.org/policies/nominatim/
- Sri Lanka Data Protection Authority official commencement notice (2026): https://www.dpa.gov.lk/privacy-notice

---
## R. DEDICATED ANDROID FIELD SURVEY & CUSTOMER ENROLLMENT APP (17 requirements)
_Newly adopted direction: dedicated Android app for authorized field surveyors; refines the earlier PWA-first *implementation suggestion* in v3. The historical requirements P-01 through P-16 remain valid. A web/PWA may remain a fallback, but the Android app is now the primary field capture tool._
- [ ] **R-01** — Deliver a dedicated Android field-survey application (initially surveyor/officer-facing) sharing the canonical GeoNex backend, not an independent customer/device database; decide Kotlin + Jetpack Compose versus cross-platform UI with native Android location integration based on team skills.
- [ ] **R-02** — Enforce authenticated Surveyor/FieldOfficer accounts, explicit customer-enrollment and property-verification permissions, assigned-site scope, session/device security and offline permission checks.
- [ ] **R-03** — Provide step-by-step customer enrollment: minimum contact/identity details, property/household relationships, verified phone/email, accessible privacy notice, lawful processing basis, and signed/evidenced enrollment acknowledgement where appropriate.
- [ ] **R-04** — Support one customer with multiple properties/households and multiple verified emergency recipients; keep Customer, Property, Contact and Location records separate and deduplicate safely.
- [ ] **R-05** — Request foreground precise location (`ACCESS_FINE_LOCATION`) with clear user explanation and support denied/approximate permissions through explicit nonverified/manual-location flows; do not require continuous background tracking.
- [ ] **R-06** — Acquire fresh on-site fixes using Android's Fused Location Provider with `PRIORITY_HIGH_ACCURACY`, `getCurrentLocation` and bounded foreground updates when needed; never assume `getLastLocation` is fresh.
- [ ] **R-07** — Capture consecutive fixes when needed, retain reported horizontal `accuracy_m`, sample timestamp/age, positioning method and device provenance; reject impossible/stale readings and detect unstable/multipath samples rather than promising meter- or centimeter-level guarantees.
- [ ] **R-08** — Use a configurable location-quality gate (illustrative acceptance target e.g. reported accuracy ≤10 m, subject to site tests, not a guaranteed actual error), with `RESAMPLE`, `PROVISIONAL`, `FIELD_VERIFIED` and `SURVEY_GRADE` evidence tiers; verify reported uncertainty against control points.
- [ ] **R-09** — Capture the actual house/building/entrance reference point and optionally multiple point-by-point corners with separate accuracy metadata; label a smartphone-derived polygon as *approximate*, not a legal cadastral or geotechnical boundary.
- [ ] **R-10** — Display fixes and accuracy circles on a permission-scoped map, allow human-confirmed pin corrections, and preserve original raw fixes, manual edits, reasons and surveyor identity in audit history.
- [ ] **R-11** — Require explicit property/site confirmation and `submitted → review → approved/needs_resurvey/rejected` workflow, including reviewer, verification method, version, effective time and approval reason.
- [ ] **R-12** — Provide offline-first encrypted draft capture for limited-network hillside visits, idempotent submission, persistent retry/sync, conflict resolution, queued attachments and visible sync/approval status.
- [ ] **R-13** — Optionally attach geotag-free or access-controlled property photos, landmark descriptions and survey notes; minimize personal photographs, strip unnecessary EXIF and secure attachment storage.
- [ ] **R-14** — Identify suspicious mock/spoofed positions or implausible travel as quality flags for follow-up, not as foolproof proof of GPS authenticity; allow manual review and approved survey/RTK workflows where needed.
- [ ] **R-15** — Preserve original and corrected location versions with `latitude`, `longitude`, CRS/WGS84, method, uncertainty, collected_at, verified_at, verifier, location_type and property relationship.
- [ ] **R-16** — Expose secure survey status to the admin dashboard: unsubmitted, pending sync, pending review, approved, rejected, resurvey required, and contact-verification exceptions.
- [ ] **R-17** — Field-test Android accuracy and usability across devices, tree cover, buildings and variable terrain; test permission denial, fake/stale location, offline sync, duplicate enrollment, unauthorized accounts and wrong-property capture.

## S. SEPARATE CUSTOMER WEB DASHBOARD / SELF-SERVICE PORTAL (18 requirements)
_Newly adopted direction: separate responsive web frontend (customer UX) on the same identity, data, geospatial and AI backend. No direct customer authorization to change a model, live prediction, safety threshold or official incident state._
- [ ] **S-01** — Publish a dedicated responsive customer web portal separate from the Super Admin UX, backed by shared GeoNex APIs/services rather than a duplicated independent customer database or prediction engine.
- [ ] **S-02** — Provide secure invitation/self-registration activation, phone/email verification, login/session management, password/account recovery and accessible privacy disclosures.
- [ ] **S-03** — Enforce customer self-service resource scope: access only owned/authorized property, contact, forecast, risk and alert resources; prevent IDOR, cross-customer access and unsafe zone overexposure.
- [ ] **S-04** — Provide a customer homepage with their registered property/properties, current monitored-zone status, overall advisory severity, alert state, as-of time, freshness and evidence quality.
- [ ] **S-05** — Display the finalized C3 Future Prediction Timeline per supported property/zone: probability, target interval/horizon, model/forecast version, uncertainty and clearly separated risk/advisory/incident states.
- [ ] **S-06** — Show supported environmental future trends and selected historical actuals with units, timestamps, missing-data markers and plain-language interpretation, without exposing other customers' raw data.
- [ ] **S-07** — Show the customer's property pin and permitted map overlays of approved monitoring/exposure areas; distinguish `DIRECT_MATCH`, `POTENTIAL_MATCH_UNCERTAIN`, `UNVERIFIED`, `OUTSIDE_APPROVED_AREA` and `NOT_EVALUATED` with no implication of guaranteed safety.
- [ ] **S-08** — Show warning/advisory history, delivery channels/status where meaningful, issue/update/expiry times, emergency guidance, and acknowledgements; a customer's acknowledgement must not clear a physical incident or prove safety.
- [ ] **S-09** — Allow customers to edit profile, language, contact methods and communication preferences, with OTP/reverification for critical contact changes and lawful, separately managed optional messages.
- [ ] **S-10** — Let customers request a location correction or property relocation via pin/address/evidence proposal; NEVER silently overwrite the approved alert-targeting location immediately on submission.
- [ ] **S-11** — Display `CURRENT_VERIFIED_LOCATION` separately from `PROPOSED_LOCATION_PENDING_REVIEW`, explaining whether targeting is under review and retaining effective-dated audit history.
- [ ] **S-12** — Make customer location updates an authorized review workflow, with resurvey when necessary; protect against deliberate relocation of a property away from an active risk area.
- [ ] **S-13** — Allow customers to manage multiple registered properties, authorized household contacts and notification methods without gaining access to another customer's data.
- [ ] **S-14** — Support accessible mobile-first pages, low-bandwidth behavior, readable risk explanations and selectable Sinhala/Tamil/English text where translated content is validated.
- [ ] **S-15** — Display truthful `DATA_STALE`, `FORECAST_UNAVAILABLE`, `NOT_MONITORED`, `LOW_CONFIDENCE`, `INCIDENT_ACTIVE` and similar operational states; missing forecasts must never appear as safe/green by default.
- [ ] **S-16** — Provide a privacy/consent center, account audit history, correction requests and lawful data-access/retention request workflows consistent with the applicable Sri Lankan legal status.
- [ ] **S-17** — Deliver customer alert history and important notifications over the web, with email/SMS and optional browser push if available; do not assume customers are logged in or have internet access at alert time.
- [ ] **S-18** — Test role isolation, mapping, stale forecasts, household/property permissions, accessibility, phone validation, location change attacks, error states and customer comprehension of probabilities and uncertainty.

## T. SHARED CUSTOMER LOCATION GOVERNANCE, WARNING INTEGRITY & RELEASE TESTING (12 requirements)
_These cross-cutting requirements ensure the Android app and customer portal do not become ungoverned alternative sources of emergency-targeting truth._
- [ ] **T-01** — Keep one canonical, versioned backend Customer → Property → Location → Contact model; both clients use APIs with identical ownership, authorization and event/audit semantics.
- [ ] **T-02** — Support distinct account roles `CUSTOMER`, `FIELD_SURVEYOR`, `SITE_ADMIN`, `SAFETY_OFFICER` and `SUPER_ADMIN` (or equivalent configurable roles); separate resource-scoped `read`, `propose_update`, `verify`, `approve` and `alert_send` permissions.
- [ ] **T-03** — Maintain an approved active property location alongside any proposed location, enforce reviewer independence as applicable, and retain historical versions; do not allow customer-edited coordinates to suppress safety alerts before verification.
- [ ] **T-04** — On a pending property relocation or uncertainty near a boundary, apply reviewed conservative notification and outreach policies (including possible provisional matches at old/new locations) while respecting privacy and avoiding indiscriminate mass warnings.
- [ ] **T-05** — Associate customer property-to-zone/exposure with a reviewed risk footprint and PostGIS matching; GPS coordinates do not establish the landslide hazard polygon or scientifically expand a zone's validated forecasting scope.
- [ ] **T-06** — Tie all customer-facing risk values to the approved C3 forecast, Decision Engine advisory/incident authority, source freshness, scope, horizon and uncertainty; no client calculates independent live risk classes from raw readings.
- [ ] **T-07** — Generate immutable recipient selection snapshots per alert event including property geometry version, location uncertainty, hazard footprint version, forecast/incident references, policy, delivery attempts and outcomes.
- [ ] **T-08** — Implement reliable notification delivery via durable queue, deduplication, bounded retries, provider callbacks and channel fallback; SMS/email fees, mobile connectivity and recipient device availability remain external limitations.
- [ ] **T-09** — Protect precise location and personal contact data with encryption in transit/at rest, least privilege, audit logging, request rate limits, attachment controls, data minimization and application security testing.
- [ ] **T-10** — Default to *fixed property monitoring*, not background tracking of customers; only foreground location for an authorized surveying action unless separately justified, noticed and permitted.
- [ ] **T-11** — Maintain geo/identity/safety release tests for end-to-end enrollment → verification → customer portal → active forecast → approved exposure matching → targeted notification → correction/review → alert retargeting.
- [ ] **T-12** — Keep C1/C2/C3/C4 X/Y, model champions, Golden Timeline, incident definitions, two-arm demo and Decision Engine safety boundaries unchanged; new apps are operational access channels, not new AI model targets.

### Finalized user-journey and service-boundary proposal

```mermaid
flowchart TD
   A[Android Surveyor App] -->|Encrypted onboarding, GPS, quality evidence| API[Shared authenticated GeoNex API]
   B[Customer Web Portal] -->|Profile and location change requests| API
   C[Super Admin/Reviewer Dashboard] -->|Approve, verify, audit| API
   API --> DB[(Canonical Customer / Property / Contact / Location Registry + PostGIS)]
   DB --> SP[Reviewed exposure polygon matching]
   AI[IoT -> C4/C1/C2 -> Golden Timeline -> C3] --> DE[Decision Engine / approved alert decision]
   DE --> SP
   SP --> QUEUE[Versioned recipient snapshot + SMS / Email / optional Push]
   QUEUE --> B
   API --> AUDIT[(Append-only audit + location version history)]
```

**Architecture decision:** Three frontends (Admin web, Surveyor Android, Customer web) + one shared backend/service foundation + one approved GeoNex AI/ML production pipeline. Training/registry stays separate from the live inference workflow. Android smartphone 'high accuracy' is a **best-effort positioning request**, not a centimeter or legal-survey guarantee. Customer edits of risk-sensitive property locations are requests subject to verification, not instantly authoritative updates.

### Recommended technologies (proposals; verify with existing repository before choosing dependencies)
- Surveyor Android: Kotlin, Jetpack Compose, Google Fused Location Provider (`getCurrentLocation`, `PRIORITY_HIGH_ACCURACY`); optional native GNSS diagnostics; Room for encrypted/offline-compatible drafts plus Android WorkManager for queued sync. If choosing Flutter for team velocity, keep the same Android-native position-quality contract.
- Customer web: responsive React/Next.js or existing GeoNex frontend framework, shared auth/API with strict customer ownership and property permissions; no separate database.
- Spatial registry: PostgreSQL + PostGIS, GeoJSON/GeoPackage export as needed, Leaflet or MapLibre for map UX; observe tile/provider terms and plan for low-bandwidth support.
- Alerts: existing Decision Engine + durable notification worker, supported SMS/email providers and optional browser push; do not rely on customer web session availability for safety warnings.
- Reference docs: Android Fused Location https://developers.google.com/android/reference/com/google/android/gms/location/FusedLocationProviderClient ; Android location accuracy https://developer.android.com/reference/android/location/Location ; Android offline-first https://developer.android.com/topic/architecture/data-layer/offline-first ; OWASP authorization https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html ; DPA https://www.dpa.gov.lk/privacy-notice .

---
## Validation sign-off (fill manually)

| Workstream | Reviewed by | Accepted / Needs revision | Evidence / issue reference |
|---|---|---|---|
| A — SYSTEM ARCHITECTURE & DYNAMIC MULTI-ZONE OPERATION | | | |
| B — IOT HARDWARE & SENSOR READINESS | | | |
| C — FIRMWARE, TELEMETRY, NETWORKING & CONTROL TRANSPORT | | | |
| D — SECURITY / C4 TRUST | | | |
| E — C1 SENSOR CREDIBILITY | | | |
| F — C2 SILENCE DETECTION & BACKUP RECOVERY | | | |
| G — CANONICAL DATA FOUNDATION & GOLDEN TIMELINE | | | |
| H — C3 FINALIZED RISK-FIRST INTELLIGENCE | | | |
| I — DECISION ENGINE, MODES, INCIDENTS & ALERTS | | | |
| J — SPATIAL COVERAGE, CAPACITY, VALIDATION & RELEASE | | | |
| K — IDENTITY / ROLES & ACCESS | | | |
| L — FIELD OPERATIONS DASHBOARD | | | |
| M — AI/ML TRAINING & MODEL RELEASES | | | |
| N — COMMUNICATIONS & AUDIT LOGS | | | |
| O — DASHBOARD RELIABILITY & TESTING | | | |
| P — CUSTOMER / PROPERTY ONBOARDING & LOCATION QUALITY | | | |
| Q — GEOSPATIAL EXPOSURE & TARGETED ALERTS | | | |
| R — ANDROID FIELD SURVEY & CUSTOMER ENROLLMENT | | | |
| S — CUSTOMER WEB DASHBOARD / SELF-SERVICE | | | |
| T — SHARED LOCATION, SAFETY & CROSS-APP GOVERNANCE | | | |

### Open decisions that must be resolved with evidence
- Type A / Type B actual physical transport and electrical pinout to Hub.
- Final calibrated rainfall measurement assembly and units.
- Verified number of simultaneous connected primary pipes and worst-case mode traffic budget.
- Actual surveyed plot / zone boundaries and scientifically defensible hazard coverage.
- Exact firmware versions and complete working Type B code.
- Verified external landslide-event labels and supported C3 forecast horizons.
- Final security protocol and legal/approved radio configuration.
- Measured integration tests and acceptance thresholds.

### Additional open dashboard decisions
- Decide the user authentication provider / SSO, MFA and account recovery methods.
- Finalize protected permissions for safety-critical actions (incident clearance, mode command, alert send, model promotion) and any independent-approval requirements.
- Decide notification providers, retry policy, contact consent/retention and local-alarm dependencies.
- Confirm frontend/backend technology against the actual GeoNex repository and existing services before implementation.
- Establish measurable reliability and role/security acceptance tests before live deployment.

### Additional open customer/geospatial decisions
- Establish field-onboarding identity verification, location collection wording, precision quality tiers and property relocation lifecycle.
- Source and professionally validate risk/exposure polygons, especially beyond the instrumented-zone boundary; no unvalidated circular coverage promises.
- Decide approved uncertainty margins, conservative escalation for near-boundary and unverified properties, and alert recipient-selection tests.
- Confirm SMS/email provider availability/cost, emergency contact preferences, language support and public-authority integration policy.
- Perform a current Sri Lankan legal/privacy assessment against the 2025 amendment and 2026 commencement Gazette before production.

### Additional open Android/customer portal decisions
- Choose Kotlin + Jetpack Compose versus a cross-platform Android implementation, based on current team capacity and existing code.
- Set evidence-based GPS acceptance rules using actual phone/site comparison tests; decide when GNSS/RTK professional verification is required.
- Define the specific enrollment/approval permissions, customer account ownership verification and site/zone review queue.
- Set the policy for old-versus-proposed property coordinates during risk alerts; test it before live sending.
- Decide multi-language scope, low-bandwidth/offline map behavior, optional portal push and SMS provider integration.
- Confirm lawful personal-location processing, data retention, emergency notification rules and applicable Sri Lankan privacy commencement before operational use.
