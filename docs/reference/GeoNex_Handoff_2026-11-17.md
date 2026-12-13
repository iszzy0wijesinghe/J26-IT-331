# Archived earlier handoff (Nov 2026)

**Historical, not current:** use `DEVELOPMENT_HANDOVER_2026-12-07.md` for frozen two-physical-arm decision and current development kickoff. The earlier handoff is retained for traceability.

---

# GeoNex — Development Handoff and Consolidated Decision Record

**Project:** GeoNex — Smart Landslide Early Warning and Prediction Using IoT, Edge AI and Risk Analytics  
**Research reference:** J26-IT-331  
**Snapshot date:** 17 November 2026  
**Purpose:** A self-contained starting reference for a **new chat within the same GeoNex Project**. This consolidates the user's latest choices, finalized architectural boundaries, source documents, open engineering questions, and next-development rules.  
**Status:** Development/design baseline — NOT a certification of implemented features, regulatory compliance, scientific prediction accuracy, or field deployment suitability.

> **Instruction for the next development session:** Read this handoff and the referenced artifacts first. Preserve all previously finalized C1–C4 and C3 decisions. Inspect the actual uploaded ZIP/repository/firmware/model and dataset before giving file-specific implementation instructions. The user explicitly wants implementation to begin only once they give the next coding task. Do not infer that an agreed design is already implemented.

---

## 1. Reference documents and precedence

The established documentation set comprises:

1. `GeoNex_Integrated_AI_ML_IoT_System_Architecture_English.pdf` — complete 53-page finalized AI/ML + IoT conceptual architecture, English.
2. `GeoNex_Master_Requirements_Checklist_v4_Android_Survey_and_Customer_Portal.md` — **239 requirements**, A–T, prior to the most recent R01–R12 decisions. This is the latest complete checkbox register, but its UART/VPS/etc. open-choice text should be amended to reflect this handoff **without erasing original requirements or IDs**.
3. `GeoNex_System_Requirements_and_Implementation_Work_Plan.docx` and `.pdf` — **89 implementation work packages**, component/shared ownership, requirements traceability and acceptance evidence (as reported in the document-generation discussion).
4. `GeoNex_Technology_Feasibility_AI_ML_IoT_Architecture_and_Development_Blueprint.docx` and `.pdf` — technical feasibility, proposed stack, candidate algorithms, production and training flows, repo structure, release gates, risks.
5. Earlier Sinhala technical reports and requirements checklist v1–v3 retained in the archive as historical references.
6. Uploaded partial ESP32 firmware snippets: `Pasted text.txt` (Main Black Box LoRa receiver), `Pasted text (2).txt` (Centralized Sensor Hub), `Pasted text (3).txt` (Backup Pipe). Type A testing sketch was pasted in a preceding chat and may require re-upload. **Type B firmware was not supplied.**
7. Project baseline docs, when available: `00_GEONEX_SYSTEM_DEVELOPMENT_PLAN.md` through `09_GEONEX_MODEL_SELECTION_AND_JUSTIFICATION.md` and associated C1–C4 guides, plus official TAF. Read them directly if new work depends on exact contracts.

**Precedence:** Explicit latest user decisions in this handoff amend earlier open design choices. The finalized AI/ML conceptual boundaries and research objectives remain unchanged. Numeric model performance, physically supported capacity, validated geographic hazard coverage and research outcome claims require evidence.

## 2. Non-negotiable conceptual architecture

- One GeoNex platform, four distinct research components, dynamic device/site/zone registry, one shared Main Black Box / central host for demonstration.
- **C4** handles source identity, authentication/integrity/freshness, mode-aware behavioral trust, quarantine, and eligibility; deterministic security failures cannot be overridden by ML.
- **C1** handles sensor *measurement* credibility; initial target is soil moisture with time, rainfall, same-zone neighbor and device-health context. Classes: `CLEAN`, `ANOMALY`, `VALID_EVENT` (not confirmed landslide).
- **C2** independently monitors expected telemetry timing under the *applied acknowledged operating mode*, diagnoses silence episodes, initiates backup/authorized replay/derived recovery with provenance; missing data is not zero.
- **Golden Timeline** is zone-specific, as-of-time, quality-aware historical evidence. Preserve true observation vs reception times, C1/C2/C4 assessments, missingness, device/mode history, raw evidence and source origin (`DIRECT`, `BACKUP`, `REPLAY`, `DERIVED`, `MISSING`, etc.). Keep future predictions separate.
- **C3** is the main intelligence engine. Inputs: Golden Timeline with all supported sensor families, actual elapsed `Δt`, modes, C1/C2/C4 evidence and relevant context. **Primary output:** independently grounded future landslide-event risk/probability over validated horizons. **Supporting output:** future expected values/trajectories for all supported environmental sensor families with uncertainty. Maintains versioned future prediction timeline, continuously reforecasts when trustworthy evidence changes, and proposes **conditional future operating-mode schedules**.
- **Decision Engine** validates C3 recommendations against safety policies and commands hardware; only applied device **ACK** confirms an operating mode. Modes: `DEEP_SLEEP`, `IDLE`, `RISK`, `WARNING`, `EMERGENCY`. Forecast expiry must not automatically clear warnings or confirmed incidents; authorized clearance and sustained safety evidence are required.
- Training/controlled retraining is distinct from live reforecasting. False confidence, invalid input, lost telemetry, unsupported horizons and model unavailability must lead to honest `UNKNOWN`/`DEGRADED`/`UNAVAILABLE` statuses and protective policies, never invented LOW risk.
- One independently configured, instrumented monitoring zone can run and forecast for its own supported context; no automatic promise that one hub predicts nearby uninstrumented areas.

## 3. Demo physical topology and dynamic scaling

**Planned live demonstration: two arms / two zones.** Each arm comprises:

- One **Centralized Sensor Hub**;
- One **Type A Pipe** (primary, **NO LoRa**);
- One **Type B Pipe** (primary);
- One **independent Backup Pipe** with its own LoRa communication directly with the Main Black Box;
- One shared Main Black Box/gateway and local AI computing host for all zones.

The 3 pipes per demo zone are a **chosen demo configuration**, not the Hub's tested maximum. Software must support 1..N hubs/zones, configurable 0..N sensor/pipe families, registry updates, independent zone histories/forecasts/modes/incidents, and partial failure tolerance. Actual max connected pipes and field deployment scope require transport- and performance-specific tests.

**Most recent physical communication decisions (17 Nov):**

- Type A and Type B → Hub: **wired bidirectional UART (TX/RX)**. This is the selected interface, **not yet verified physically**. Finalize pin/voltage/ground, framing, addressing, checks, timeout/retry, and separate UART port allocation. If later more long-distance devices are needed, evaluate electrical-layer expansion (e.g., RS-485); do not silently pretend direct UART supports unlimited independent wired peers.
- Hub ↔ Main Black Box: **bidirectional LoRa** for authenticated telemetry, commands and ACK with half-duplex scheduling.
- Backup Pipe ↔ Main Black Box: **independent bidirectional LoRa**. Current supplied Backup code is TX-only, so implement RX/request/ACK as firmware work.
- Target radio range: **10 km clear line of sight** as an *engineering goal only*. It is not measured or guaranteed, nor is radio range the scientifically forecastable landslide area. Verify TRCSL requirements, local channel conditions, airtime, duty behavior, collisions, throughput and installed antennas.
- Existing ESP32 hardware should be reused where technically suitable; modify firmware, device configuration, telemetry/features, security provisioning, and ML training pipelines as required. **Do not assume model retraining substitutes for cryptographic packet authentication.**
- Rain gauge MVP: **plastic cup collection with water-level sensor** on the Hub, per user. Quantitative rain in mm requires calibration of collector area, container shape, sensor resolution, reset/overflow and accumulation timestamps. A binary level switch alone cannot establish continuous rainfall mm.
- Each hub/pipe/sensor requires registered position, sensor type, depth, installation geometry, calibration/unit/version and capability metadata.

## 4. State of supplied prototype firmware (not equivalent to final design)

- **Type A pasted sketch:** ESP32 Wi-Fi SoftAP/web test endpoint for MPU6050 and DHT22; no LoRa, no demonstrated final Hub UART, no complete targeted sensor inventory.
- **Main Black Box pasted sketch:** ESP32-S3 SX1278/Ra-02 433MHz LoRa receiver and AP dashboard, RSSI/SNR, in-RAM history; no complete canonical parsing/host DB forwarding/command TX/security or verified risk-driven siren.
- **Sensor Hub pasted sketch:** ESP32-S3 MPU6050, BMP280, INA226, TEMT6000, HC-SR04, SD, LoRa TX, AP; 10-second sample/transmit test loop; no verified quantitative rainfall or Type A/B UART interface, secure bidirectional LoRa or operating-mode ACK.
- **Backup pasted sketch:** ESP32-S3 LoRa, DHT22, DS18B20, MPU, INA219, FSR and soil moisture, AP; frequent LoRa TX; no documented secure RX/ACK, wake/query, canonical IDs/timestamps or C2 recovery protocol. Calibrate raw values and units.
- **Type B full firmware not supplied**; obtain and inspect before implementing.

## 5. Component X (features), Y (targets), and model selection

**One canonical operational evidence base → separate task-specific, versioned training datasets. Candidate algorithms for the same target use comparable split boundaries and evaluation examples; do not create unrelated datasets to favor algorithms.** Preserve the final independent test set, scenario/time/device/zone leakage precautions, dataset manifests and source provenance.

| Task | X / context | True Y / target | Initial recommended models | Required comparisons / constraints |
| --- | --- | --- | --- | --- |
| C1 credibility | Current soil moisture, historical baseline/rate/stuck, rainfall windows/regimes, configured same-zone neighbor consensus, health and causal context | `CLEAN`, `ANOMALY`, `VALID_EVENT` | XGBoost multiclass first; compare RF, LightGBM, rules/statistical baseline | Macro-F1, critical VALID_EVENT false-rejection, contextual ablations, stale-context robustness, confidence calibration |
| C2 silence diagnosis | Applied mode/expected deadline, missed reports, RSSI/SNR/retries, device/hub/neighbor health, eligible backup verification, recent C1/C4 | `NORMAL`, `COMMUNICATION_FAILURE`, `HARDWARE_FAILURE`, `POSSIBLE_ZONE_DAMAGE` | Mode-aware deterministic detector + RF diagnosis; XGBoost challenger | Fixed timeout vs mode aware; with/without independent backup; diagnosis and recovery metrics separate; deterministic safe recovery |
| C3 environmental forecasting | Multi-sensor Golden history, Δt, missingness, provenance, modes, quality/C1/C2/C4, known-at-origin context | **True future** values across supported sensor families | Persistence/boosted-tree baseline, standard GRU, Time-Aware GRU, GRU-D candidate | MAE/RMSE, intervals, sensor/horizon robustness, model complexity; future forecasts must be out-of-sample for downstream risk training |
| C3 landslide risk | Causal historical evidence and realistic environmental future forecasts | Independently verified event occurrence within requested horizon (and right-censoring/no-event adequacy) | Calibrated XGBoost discrete-time hazard candidate; compare simple risk, neural head if event evidence supports | Event recall, lead time, false alarms/time, PR-AUC, Brier/calibration; synthetic or C1 VALID_EVENT label is NOT independent landslide ground truth |
| C4 behavioral trust | Auth/identity/freshness as mandatory checks; behavioral interval/RSSI/SNR/retry, packet, device-health, rolling mode-aware stats | Behavioral `TRUSTED`/`SUSPICIOUS` per implemented dataset, with explicit mapping if broader `UNTRUSTED` policy state used | Keep existing RF if validated; compare XGBoost; optional Isolation Forest anomaly baseline | Hard cryptographic failures fail closed; attack recall, false accept/reject, mode-aware hybrid ablations, replay tests |

Do **not** pre-declare any model the scientific champion before benchmarking. Proposed model type and actual verified training outcome are separate. **C3 has two genuine predictive tasks** (future sensor trajectories and future independently observed landslide-event risk), so it may deploy two separately selected yet compatible champions. Forecast-informed conditional mode planning is not automatically another supervised classifier.

## 6. One system, two MLOps workflows, three logical environments

- **Offline development/training:** build audit-ready datasets, train baselines/candidates, tune on validation only, assess on locked held-out test, calibration, ablations, select champion, publish signed/versioned artifact to registry.
- **Online production inference:** selected approved C4/C1/C2/C3 models process live evidence; Decision Engine commands devices and updates alerts; no live automatic model-weight modification.
- **Model governance:** experiment tracking/model registry (MLflow is proposed), system-release manifest binds model versions with feature/label schemas, preprocessing, calibration and policy versions; staging/shadow testing, approval and rollback. Do not blindly hot-swap one component if downstream C3 expects different upstream outputs.
- **Environments:** development/research, staging/integration, production/live demo. They can initially share physical infrastructure only if logically isolated and performance/security requirements are satisfied.

## 7. Web/mobile products and administration

**Three apps sharing one backend/contracts, not three separate GeoNex systems:**

1. **Super Admin & Operations Web Dashboard**: users, custom roles, RBAC + per-site/per-zone resource scope, CRUD and fine-grained special actions (model approve/promote, incident clear, notifications send), device/site/zone registration, risk and Future Prediction Timeline, live telemetry, AI/ML candidate jobs, champion releases, C1–C4 status, mode/incident/alert management, emails/SMS history, protected audit logs, configuration, health/backup management. Backend enforces permissions; hiding frontend pages is insufficient. High-risk actions need specific authorization and auditable approval.
2. **Dedicated Android Field Survey App** (proposed Kotlin + Jetpack Compose): authenticated surveyors register customer, property and **physical device installation locations**, GPS coordinates and reported accuracy, timestamps, points/corners, photos/evidence where permitted, survey revisions, offline encrypted drafts and sync. Smartphones cannot promise zero-error/centimeter-grade survey coordinates; escalate critical boundaries to qualified GNSS/RTK survey if necessary.
3. **Customer Web Portal**: customer login, own registered property and contact details, active monitoring state, C3 prediction timeline and warnings with uncertainty/validity, notification history/preferences, request property/location corrections. Authoritative warning-recipient coordinates cannot be overwritten by unreviewed self-service changes; use pending verification and version history.

**Geospatial targeted alerts:** customer/property locations and surveyed installations in WGS84 with accuracy/provenance; PostGIS for reviewed polygon matching and near-boundary uncertainty. A demonstration polygon for MVP must remain explicitly provisional and **not** claimed as a verified landslide-impact area. Do not infer impacted area from a single hub location, radio range or arbitrary radius. Avoid excluding near-boundary customers due to GPS uncertainty. Delivery provider, retries, audit, privacy and appropriate human/safety approvals remain mandatory.

## 8. Updated VPS ↔ local AI deployment decision (17 Nov)

Two operational environments with explicit data ownership:

- **Local Main Black Box / AI Host**: IoT ingest, raw telemetry, C4/C1/C2, Golden Timeline, C3 risk/forecast, local safety Decision Engine, local DB and durable queue. Must continue safe local operation if internet/VPS unavailable.
- **Custom VPS**: Admin Dashboard, survey-app backend, Customer Portal, customer/property master registry, approved site/device configuration, customer communications, web API, VPS DB (PostgreSQL + PostGIS proposed).
- **Two-way authenticated automatic synchronization** using durable transactional outbox/inbox, event IDs, schema version, revisions, idempotency/deduplication, retries, reconciliation, timestamps, conflict management and observability. Avoid naive unrestricted two-way table replication or two simultaneous authorities per record.

Illustrative authority: customer/property & device/site registry on VPS → approved changes to local AI; immutable raw sensor events / Golden Timeline / forecasts / local status on AI → selected published summary/status to VPS; notification delivery status VPS → relevant local audit. Maintain explicit last-synced indicator in dashboards and stale-state warnings. High-risk command authorization and safety boundaries must never be bypassed by synchronization.

## 9. Proposed technical stack — verify repo before adopting

- Firmware: existing ESP32 toolchain/Arduino/ESP-IDF as supported, LoRa SX1278 with verified regulatory settings; wired UART for Type A/B.
- Backend: Python, FastAPI (candidate), PostgreSQL with TimescaleDB (timeseries) and PostGIS (spatial), transactional outbox/worker queue.
- ML: scikit-learn, XGBoost/LightGBM, PyTorch for GRU variants; experiment registry MLflow (candidate).
- Web: React/TypeScript (candidate) for Admin & Customer; role/zone-authorized backend APIs, live updates.
- Android: Kotlin/Jetpack Compose, Android GNSS/high-accuracy APIs, secure local cache.
- Hosting: local AI edge host + custom VPS, TLS, secrets, encryption, role-scoped permissions, monitoring/backup/restore testing.
- Avoid claiming SMS end-to-end encryption; standard SMS lacks E2EE. Security requires privacy notices, minimization and regulatory review.

**Proposed repository areas:** `apps/` (ingestion, APIs, decision engine, sync, notifications, web services), `components/c1_credibility/` through `c4_trust/`, `shared/contracts/`, `shared/features/`, `database/`, `firmware/`, `experiments/`, `pipelines/training/`, `pipelines/evaluation/`, `pipelines/deployment/`, `models/release_manifests/`, `tests/`, `docs/`. The actual repo is the source of truth for existing paths; do not rewrite or move code based solely on this conceptual tree.

## 10. Risk register R01–R12 — decisions and residual risks

| Risk | Latest user decision / mitigation direction | Residual verification required |
| --- | --- | --- |
| **R01** Independent C3 event labels scarce | C1/C2/C4 make C3 inputs more reliable | **Still CRITICAL:** independent landslide occurrence/time & no-event evidence required for defensible event-risk ML and calibration. Keep synthetic results experimental. |
| **R02** A/B→Hub transport not specified | **Bidirectional wired UART selected** | Physical circuit/pins/electrical range, frame schema, bus/port expansion, ACK/timeouts, firmware and tests. |
| **R03** C4 claims exceed real firmware | Reuse current ESP32 devices, update/reconfigure firmware and train C4 as needed | Cryptographic authentication/replay/secure commands must be implemented/tested, not inferred from classifier accuracy. |
| **R04** Backup TX-only | **Bidirectional LoRa required** | Implement RX, request/response, command ACK, half-duplex scheduling, retries, independent power tests. |
| **R05** Rain gauge uncalibrated | **Existing plastic-cup + water-level mechanism** | Verify quantitative depth capability, calibration, collector area, reset/overflow, timed rainfall sums. |
| **R06** Radio range/capacity unproven | **LoRa target 10 km clear LOS** | Test real range, devices/collisions/airtime, TRCSL conditions, reliability. Target not guarantee. |
| **R07** No geotechnical exposure polygon | **MVP: survey exact installation points and provisional approved demonstration polygons** | Do not claim scientifically validated affected area; separate provisional demonstration from real geotechnical impact. |
| **R08** GPS uncertainties | Android high-accuracy point capture and survey workflow | Coordinates are not physically exact; retain accuracy and verify as needed; protect near-edge recipients. |
| **R09** False LOW/ALL CLEAR | Integrate C1 sensor fault and C2 silence with C3/Decision Engine | **Still CRITICAL:** UNKNOWN/DEGRADED safe behavior, incident persistence, clearance tests; C1/C2 cannot infer missing environmental truth. |
| **R10** Resource limits | **Local AI host + custom VPS; separate DBs with bidirectional sync** | Establish resource benchmarks, outbox/inbox, data authorities, eventual sync, staleness and local offline autonomy. |
| **R11** Model dependency mismatch | Requirement: seamless compatible integrated models | Automated schema/model-bundle compatibility, staged promotion, replay/shadow tests, rollback. |
| **R12** SMS/email outage/privacy | Encryption, secure handling, reliable notification workflows | TLS/at-rest encryption, RBAC, privacy policies, authenticated providers, outbox/delivery history, failover/local alerts. |

**Risk closure policy:** `OPEN → IN_PROGRESS → TESTING → VERIFIED → CLOSED` with reproducible acceptance evidence. Selecting a solution changes the *decision status* but does not close validation.

## 11. Requirements and task register counts (as previously authored)

- Master checklist **v4 = 239 requirements**, 20 categories A–T: original architecture A–J 98; admin/MLOps K–O 60; customer/geospatial P–Q 34; Android/customer/cross-app R–T 47.
- Requirements & Implementation Work Plan = **89 work packages** organized under C1, C2, C3, C4 and Shared/Core. Refer to the work-plan document for exact work-package IDs and acceptance evidence.
- The 17 Nov R01–R12 amendments in this handoff are **not yet merged** into the 239 checkbox IDs or work-plan text. Future edits should retain unique IDs, add a design-decision log, update affected descriptions, and avoid claiming the list was already revised.

## 12. Research and testing constraints

- No unsupported claim that training on synthetic data proves accurate real-world landslide forecasts. Distinguish REAL, REAL_DERIVED, SYNTHETIC, PHYSICAL_DEMO, EXTERNAL and replayed source origins.
- Ground-truth target `Y` must not leak into model inputs `X`; post-event evidence and future features unavailable at inference are forbidden.
- Group/time/event/zone/device-aware split as appropriate; use out-of-fold / out-of-sample upstream predictions for stacked C3 training.
- C1: preserve genuine hazards (`VALID_EVENT`) while rejecting faults; context-family ablations.
- C2: fixed vs mode-aware detection and backup evidence ablations; distinct diagnosis and recovery metrics.
- C3: baseline boosted-tree/GRU vs time-aware GRU and GRU-D, missingness, Δt, forecast accuracy, risk lead time, false alerts, calibration, mode-only shortcut baseline, safety fallback.
- C4: deterministic vs behavioral vs hybrid trust, auth/replay failures, false acceptance/rejection and replay provenance.
- End-to-end: device and host loss, radio silence, SD replay, synchronization outage, model/schema rollback, customer near-edge location, SMS failures, command ACK, continued EMERGENCY after forecast window if confirmed/unresolved.

## 13. Next chat: recommended first message

> Continue GeoNex development using `GeoNex_Development_Handoff_Master_2026-11-17.md` as the latest decision record, together with the latest 239-requirement checklist, 89-work-package plan, 22-page technical blueprint, and actual repo ZIP/firmware. Preserve finalized C1–C4 and C3 architecture. Inspect existing files and report what is implemented versus planned before coding. I will give the first specific development task next.

**Do not begin changing code without that next task.**

---

*This handoff preserves the important decisions in the chat up to 17 November 2026. It is a planning reference, not a substitute for current repository inspection, original experiments, live regulatory checks or on-site tests.*
