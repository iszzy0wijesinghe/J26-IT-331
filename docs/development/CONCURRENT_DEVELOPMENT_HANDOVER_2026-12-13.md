# GeoNex — Core Dashboard and Concurrent Team Development Handover

**Date:** 13 December 2026 | **Project:** J26-IT-331 / GeoNex Full AI/ML Project | **Status:** proposed Core feature branch ready for review, **not merged into GitHub from this chat**.

## 1. Frozen design decisions

- **Two physical monitoring arms**, each with one Centralized Sensor Hub, Type A Pipe, Type B Pipe and independent Backup Pipe; one shared Main Black Box + local AI host. **Arm 01 has been reported built, not field-verified here; Arm 02 is finalized to build but not claimed constructed.**
- Type A/B ↔ their own Hub over wired, bidirectional UART. Hub ↔ Black Box and independently powered Backup Pipe ↔ Black Box over bidirectional LoRa. An actual physical 2-zone validation is still required.
- C4 mandatory identity, authentication, integrity, freshness and replay gates fail closed; C1 measurement credibility `CLEAN/ANOMALY/VALID_EVENT`; C2 mode-aware silence diagnosis and live backup verification; C3 risk-first future landslide-event timeline + secondary supported sensor forecasts over validated variable horizons, as-of Golden Timeline history and safe conditional mode proposals.
- C3 landslide *ground truth* needs independent verified events. C1 VALID_EVENT or C2 POSSIBLE_ZONE_DAMAGE is not a landslide label. No missing/untrusted data may be interpreted as LOW risk.
- Training/research vs production inference are separate workflows; component model versions are evaluated and released as a compatible bundle. Core Decision Engine alone enforces operating-mode transitions and incident lifecycle.
- Local AI host/DB is separate from VPS/DB; sync via per-entity ownership and durable authenticated outbox/inbox; Super Admin web, customer portal and Android field-survey app remain requirements, **not finished applications**.

## 2. What this Core update implements

- Existing repository baseline preserved: component contracts, telemetry persistence and initial PostgreSQL migration, simulation, research docs and tests.
- New additive `component_evidence_events` table and versioned validated non-secret `EvidenceEvent` contract.
- Producer adapters for existing C1, C2, C4 and Golden model contracts (`apps/observability/publish.py`) and a transaction-scoped append helper (`write.py`). No new write API is exposed publicly.
- Local-only, opt-in, read-only API `/api/v1/bootstrap/evidence/{page}` with time/origin/zone filters and bounded event samples.
- Shared Admin navigation now includes **Data & Integrity (C1/C2)**: overview and actual raw/C1 CLEAN/Golden/Backup plot, C1 log, C2 log, Backup history, 30-minute suspicious-time linkage, Golden DB preview.
- Admin **Security Management (C4)**: counts and accepted/flagged shares, packet assessment feed (optional 15-second polling), alerts, rejection reasons. Zero C4 events yields `NOT ASSESSED`, not 100% security.
- Existing Admin/Customer UI previews, Project Markdown browser and all prior functionality stay intact. **No authentication or production hazard controls** are introduced. Physical IoT ingestion and component publication are still integration tasks.
- Cross-platform Windows/macOS setup, four scoped team guides and four named-chat prompts; contract/API and ownership Markdown.

## 3. What is not yet implemented

- Actual online C1/C2/C4 producer services, authenticated streaming, automatic alert dispatch, hardware LoRa RX/ACK or fully verified physical Arm 02.
- Secure production Admin login, RBAC, TLS, DB read-only role, remote access/role-scoped history and security alert acknowledgement policy.
- C3 validated landslide forecasts or event-grounded ground truth, actual Golden Timeline builder and confirmed independent zone risk predictions.
- VPS synchronization, Android surveyor app and production customer portal. No simulated values are shown as physical data.

## 4. GitHub order / merge gate

1. In an actual clone of current `main`, **review `git status` before switching**. Apply provided safe overlay to a new `feature/core-observability-20261213` branch; do not blindly replace the repo or delete `.git`.
2. Run `python -m pip install -e '.[dev,ui]'`, `docker compose up -d timescaledb`, `python -m alembic upgrade head`, `python -m pytest -q`, `python -m scripts.setup.validate_demo_topology`, optional Node JS checks. Validate UI using real local DB if populated, otherwise honest `NO_DATA`.
3. Confirm migration preserves historical rows and adds the new evidence table. Review UI/navigation in browser and ensure no secrets or direct production controls are exposed.
4. Merge **one reviewed Core bootstrap PR** into `main`.
5. All C1–C4 members create fresh feature branches from the exact same updated `main` commit and follow component ownership policies. No component developer independently changes frozen shared contracts without a Core interface-change PR.

## 5. Ownership

| Area | Owning team | Other teams may do |
|---|---|---|
| `shared/contracts/`, `shared/enums/`, `database/migrations/`, `apps/api/`, `apps/observability/` | Core | Propose a documented schema change; call published interfaces; write tests in own branch |
| `components/c1_credibility/`, C1 experiments/tests | C1 | Consume its versioned output, do not edit its internals |
| `components/c2_diagnostics/`, C2 experiments/tests | C2 | Consume expected-report, diagnosis and recovery outputs |
| `components/c3_forecasting/`, C3 experiments/tests | C3 | Consume Golden Timeline/C1/C2/C4 and publish validated trajectories/risk |
| `components/c4_trust/`, C4 experiments/tests | C4 | Consume C4 routing outcomes, never bypass mandatory checks |
| `firmware/`, gateway, Decision Engine, Admin UI and VPS | Core/IoT | Declare required metrics and test on real hardware via PR |

## 6. Component team entry point

Each developer uses `docs/development/SETUP_WINDOWS_MACOS.md`, then reads:

- C1 `docs/components/C1_TEAM_START_2026-12-13.md` → `docs/prompts/START_C1_TEAM_2026-12-13.md` → new **DEVELOPMENT C1 | GeoNex** chat.
- C2 `docs/components/C2_TEAM_START_2026-12-13.md` → `docs/prompts/START_C2_TEAM_2026-12-13.md` → new **DEVELOPMENT C2 | GeoNex** chat.
- C3 `docs/components/C3_TEAM_START_2026-12-13.md` → `docs/prompts/START_C3_TEAM_2026-12-13.md` → new **DEVELOPMENT C3 | GeoNex** chat.
- C4 `docs/components/C4_TEAM_START_2026-12-13.md` → `docs/prompts/START_C4_TEAM_2026-12-13.md` → new **DEVELOPMENT C4 | GeoNex** chat.

The prompts are plain Markdown files and include the first milestone, tests and integration contract. Each chat must inspect its user's *current* branch/files before changing code.

## 7. Keeping project MD files visible

- On GitHub, all team docs live in `docs/`, are displayed by source control, and appear in the **local Admin Project documents** browser.
- In ChatGPT, manually upload the new master handover + component guides/prompts (or Markdown archive) as **Project files/knowledge under GeoNex Full AI/ML Project**. A chat attachment, Library file or Git commit is not automatically a Project file. User manages which docs persist as Project attachments.
- Treat `docs/development/CONCURRENT_DEVELOPMENT_HANDOVER_2026-12-13.md` as this update's canonical record, superseding only *implementation status* from 7 December, not prior scientific requirements.

## 8. Acceptance evidence before team handover

- Full `pytest` against configured DB; migration and env tests; Node syntax; UI manual review; empty database states; at least one controlled real publisher-to-UI integration test; offline/device-failure safety policy review. Tests in the generated ZIP are not evidence that the user's remote `main` has been updated. See `docs/development/OBSERVABILITY_DATA_CONTRACTS.md` for limitations.
