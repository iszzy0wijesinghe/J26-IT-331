# GeoNex — Canonical Development Handover (7 December 2026)

**Project:** J26-IT-331 • GeoNex, smart landslide early-warning and prediction using IoT, edge AI and risk analytics.  
**Purpose:** Carry finalized decisions into new chats and parallel component-development branches.  
**Evidence:** Source ZIP `J26-IT-331-main.zip` (Oct 10 main snapshot) reviewed on Dec 7; previous component implementations remain in personal branches and were **not** supplied in this snapshot.  
**Classification:** Finalized design decisions + proposed implementation plan; **not** a field certification or a claim of all features being implemented.

## A. Scope and research invariants (DO NOT CHANGE SILENTLY)

C1 — Rainfall-regime/neighbor/temporal-aware soil-moisture **measurement credibility**: X = current and historical moisture, rainfall windows/regime, same-zone neighbors, timestamps and device health. Y = `CLEAN`, `ANOMALY`, `VALID_EVENT`. `VALID_EVENT` ≠ landslide. Compare rules, RF, XGBoost (initial preferred), LightGBM; prioritize preserving real unusual events, context ablation, leakage-safe validation.

C2 — **Mode-aware expected-report monitor** (deterministic) + silence **episode diagnosis** (RF initial candidate, XGBoost challenger) + independent Backup Pipe verification + deterministic constrained recovery. Y = `NORMAL`, `COMMUNICATION_FAILURE`, `HARDWARE_FAILURE`, `POSSIBLE_ZONE_DAMAGE`. Last is a hypothesis, not landslide confirmation. Device's **ACKed applied mode** controls expected reporting; SD replay retains original timestamp and provenance. Compare fixed timeout vs mode aware, no backup vs backup.

C3 — **risk-first, variable-horizon, continuous** zone-specific intelligence with two genuine tasks: (A) all supported environmental sensor future trajectories with uncertainty; (B) future independently verified landslide-event risk. X = as-of Golden Timeline (sensor history, actual Δt, missingness, modes, C1/C2/C4, provenance). Compare persistence/boosted trees, GRU, Time-Aware GRU and GRU-D. Proposed risk model: calibrated discrete-time XGBoost hazard if independent labels exist; neural alternative only if justified. Publish a **versioned Future Prediction Timeline**; conditional future mode schedules; continuously reforecast. C3 **proposes** protective policies; Decision Engine checks and executes with ACK. No horizon-expiry auto-clear; confirmed incident persists until authorized clearance. Do not claim landslide risk accuracy based solely on synthetic events, C1 VALID_EVENT or C2 possible zone damage.

C4 — mandatory cryptographic **identity, authenticity, integrity, freshness and replay** gate, fail-closed; behavioral ML (validate existing RF if available, XGBoost challenger, optional Isolation Forest). No ML score may override a failed mandatory check. Current design reuses ESP32 hardware when capable; firmware provisioning and authenticated TX/RX still need implementation verification. Distinguish behavioral labels from policy outcomes. Demonstrate attack/replay scenarios and hybrid-vs-deterministic ablation.

Shared core — immutable raw evidence -> C4 -> C1, parallel C2 timer/episodes -> provenance-aware Golden Timeline -> C3 -> Decision Engine -> authorized commands/ACK/alerts. Simulation/replay never mislabeled physical. Store observed/sent/received/processed timestamps separately; no future leakage. Dynamic number of zones/pipes.

## B. FINALIZED PHYSICAL MVP

**Two REAL monitoring arms**, each: Centralized Sensor Hub (ESP32 + rain assembly / sensors) with Type A Pipe (wired UART), Type B Pipe (wired UART), and independent Backup Pipe (own battery/solar, direct bidirectional LoRa to Main Black Box). Hub also has bidirectional LoRa to Black Box. Shared main gateway/AI host, no duplicate AI computer/VPS. User reports first complete arm built and chooses to build second. Shared power arrangement is prototype only; backup independence must be real. Two arms permit physical isolation/fault and two-zone testing, but do not prove prediction for uninstrumented slopes.

**Sensor set target**: Type A MPU9250, 2 soil, 2 FSR402, DHT22, DS18B20, INA219, ADS1115; Type B MPU9250, 2 soil, 1 FSR402, INA219, ADS1115; Backup 2 soil, 2 FSR402, DHT22, DS18B20, INA219, ADS1115, SX1278, independent power; Hub IMU MPU6050, barometer/BMP280, INA226, RTC, SD, LoRa, plastic cup/water-level rain mechanism (quantitative mm requires calibration). Differences between intended inventory and supplied test firmware must be reconciled from physical build records, not assumed.

**Radio:** 10 km clear-line-of-sight is an engineering **target, not guaranteed field range**. Real throughput, collision rate, regulatory conditions, UART link distance/levels and device capacity require testing. A long wire may require RS-485 transceivers although chosen messaging is UART. Backup TX+RX and independent power must be experimentally demonstrated.

## C. APPLICATIONS AND DATABASE OWNERSHIP

Three front-end applications: (1) **Super Admin/Operations Web**: custom roles CRUD/resource-scoped permissions, users, sites, devices, forecasts, training/jobs/champion approval/rollback, communication history, audit, incidents; (2) **Android Survey App**: authorized field property/customer/device onboarding, GNSS accuracy+timestamp and repeated outdoor fixes, offline sync; (3) **Customer Web Portal**: personal properties, statuses, forecasts/uncertainty, warning history and proposed location/profile updates (location corrections require verification).

**Two deployment environments:** local AI host/DB owns raw telemetry, C1/C2/C3/C4 assessments, Golden Timeline, safety/Decisions. Custom VPS/DB owns customer/property/identity, admin/portal/survey APIs, mapping and external notifications. Durable, authenticated **bidirectional application-level outbox/inbox synchronization**, versioning/idempotency, clear data authority, no blind two-master table replication. Local alarms must remain possible during internet outage; dashboard must show staleness.

Geospatial alerts: distinguish physical sensor monitoring zone from externally verified landslide exposure polygon. For MVP use reviewed, explicitly **provisional demonstration polygons**, not scientific impact maps. Record GNSS measurement uncertainty (phone cannot promise exact centimeter GPS); near-boundary conservative matching; customer consent/legal basis and private location protection. Public warnings not replaced by research prototype.

## D. RESEARCH AND MODEL LIFECYCLE

One repo with separate offline candidate model development/training and online production inference; development/staging/production logical environments. Frozen versioned task datasets derived from canonical evidence; common split policies, real held-out tests, calibration, scenario/event/device/zone and time-aware leakage prevention. Model registry/experiment tracking (MLflow candidate), approve per-task champion; C3 may have *two* deployed models because environmental forecasting and event risk have different Y. Use bundle manifest, staging/shadow tests, rollback; do not auto-retrain live models. R01 independent event labels remain critical and may be sought from NBRO and external approved data; C1/C2 cannot supply independent landslide truth.

## E. KNOWN RISKS / OPEN VALIDATIONS

- R01 C3 real event labels and no-event observation coverage; critical.
- R02 UART selected, actual wiring/protocol/short-vs-long-distance load tests outstanding.
- R03 cryptographic packet/command verification on firmware needs implementation and tests.
- R04 bidirectional LoRa selected, real wake/receive windows/ACK/retries still to prove.
- R05 cup rain sensor quantitation and accuracy calibration not yet established.
- R06 10 km LoRa aspirational; traffic capacity and regulatory constraints not verified.
- R07 provisional demo polygons ≠ validated landslide exposure extents.
- R08 Android GPS requires quality checks; numeric coordinates not physical exactness.
- R09 UNKNOWN/DEGRADED, no false SAFE/all-clear; critical safety tests required.
- R10 local/VPS split requires secure bidirectional outbox/inbox and staleness behavior.
- R11 model-feature-schema compatibility, release manifest and rollback required.
- R12 SMS/email delivery, encryption, RBAC/MFA and legal/privacy safeguards required.

## F. STARTER REPOSITORY AUDIT (Actual main ZIP)

Main snapshot has `shared/contracts/*.py`, `shared/enums/domain.py`, `shared/simulation/*.py`, SQLAlchemy telemetry tables/migration, `apps/ingestion`, Docker compose, tests and docs. The four `components/c?_...` folders have only `__init__.py`; no actual component model implementations or field firmware are in this ZIP. **Do not delete these foundations.** Existing previous code from personal branches must be audited separately. `.git` history is absent from ZIP: cannot confirm live remote HEAD or branch contents. In local limited environment Python 3.13/missing psycopg: 83 contract/unit tests passed with one DB-dependent test excluded; broad test run 84 passed, 1 failed, 10 errored due missing psycopg. Official project requires Python 3.12, psycopg, running PostgreSQL to verify full suite.

## G. HOW TO RESUME IN NEW CHAT

Use this exact opening:

> Continue GeoNex development from `DEVELOPMENT_HANDOVER_2026-12-07.md` and `DEVELOPMENT_START_HERE.md` in the same project. The finalized design has two physical monitoring arms and C1–C4 with risk-first C3. Read actual current repository files and component guide before edits. Do not overwrite or delete shared baseline code. I will now work on [C1/C2/C3/C4/Core]. Follow `docs/prompts/START_<COMPONENT>.md` and the assigned branch. List changed paths and tests after every implementation.

For component conversation, typing `I'm C1` etc is a **trigger phrase for the team instructions**, not software that automatically routes in any ChatGPT context. The chat must have access to this repository/attached guide for accurate continuity.

---

## 2026-12-07 Core UI and Repository MD Browser Addendum

The new Core UI bootstrap introduces:

- `apps/api/bootstrap.py`: FastAPI local-only read-only design fixture and Markdown catalog API; disabled by default, requires loopback source and `GEONEX_UI_PREVIEW_ENABLED=1`.
- `web/shared/{config.js,api.js,app.js,styles.css}`: shared responsive browser UI foundation.
- `web/admin/index.html` and `web/customer/index.html`: distinct, working local preview routes and consistent design system.
- `Admin → Project documents`: searchable browser for allowlisted repository Markdown files, including `AGENTS.md` and `docs/**/*.md`, no edit support.
- `tests/unit/test_ui_bootstrap.py` and `tests/contract/test_ui_shared_navigation.py`: safety/route/UI contract tests.
- `docs/development/CORE_UI_BOOTSTRAP_RUNBOOK.md`, `UI_SERVICE_OWNERSHIP.md`, `MARKDOWN_ACCESS_AND_SECURITY.md`, `CONCURRENT_DEVELOPMENT_READY.md`, `docs/prompts/START_CORE_UI.md`.

**Status:** UI skeleton and developer documentation viewer IMPLEMENTED and testable, but NOT authenticated, not connected to physical telemetry, not an ML training dashboard, and not suitable for deployment on a public VPS. C1–C4 research, Golden Timeline, Decision Engine and IoT production modules remain separate planned implementation tasks.

**Next team workflow:** Merge this safe Core bootstrap to main by reviewed PR; then all C1–C4 members branch from the same updated main commit and follow their existing owner-specific `.md` prompts. The two physical arms and all agreed frozen research objectives are unchanged.
