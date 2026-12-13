# GeoNex repository — inspected main + proposed implementation tree

**Legend:** `[EXISTING]` code/docs in the 2026-10-10 main snapshot; `[STARTER]` files actually added in this overlay; `[NEXT]` files/folders to implement in future tested PRs. An empty/planning README folder does NOT mean functional source code.

```text
J26-IT-331/                                   one Git monorepo
├── README.md                                   [EXISTING, appended]
├── CONTRIBUTING.md                             [EXISTING]
├── pyproject.toml                              [EXISTING] Python 3.12 & explicit setuptools packages
├── compose.yaml, alembic.ini, .env.example      [EXISTING] local TimescaleDB/PostgreSQL
├── AGENTS.md                                   [STARTER] conversation ownership and safety
├── DEVELOPMENT_START_HERE.md                   [STARTER] setup/branch instructions
├── DEVELOPMENT_HANDOVER_2026-12-07.md          [STARTER] frozen decisions; new-chat context
├── apps/
│   ├── api/                                    [EXISTING] init only; [NEXT] v1 REST/API
│   ├── ingestion/                              [EXISTING] persistence, simulation loader
│   ├── decision_engine/                        [EXISTING] init only; [NEXT] policy, commands, incidents
│   ├── runtime_orchestrator/                   [EXISTING] init only; [NEXT] C2 clock, C1–C4 orchestration
│   ├── vps_api/                                [STARTER] README; [NEXT] secured VPS APIs
│   ├── local_sync/                             [STARTER] README; [NEXT] outbox/inbox sync
│   ├── notifications/                          [STARTER] README; [NEXT] SMS/email adapters
│   ├── geospatial/                             [STARTER] README; [NEXT] PostGIS exposure logic
│   └── model_ops/                              [STARTER] README; [NEXT] training jobs/champion approval
├── components/
│   ├── c1_credibility/                         [EXISTING] __init__; [STARTER] README
│   ├── c2_diagnostics/                         [EXISTING] __init__; [STARTER] README
│   ├── c3_forecasting/                         [EXISTING] __init__; [STARTER] README
│   └── c4_trust/                               [EXISTING] __init__; [STARTER] README
├── shared/
│   ├── contracts/                              [EXISTING] typed C1-C4, telemetry, mode, decision contracts
│   ├── enums/                                  [EXISTING] canonical labels and operating modes
│   ├── simulation/                             [EXISTING] generators/multi-pipe/topology tests
│   ├── config/                                 [EXISTING] settings; [STARTER] topology_registry.py
│   ├── features/                               [EXISTING] package placeholder; [NEXT] shared causal builders
│   └── logging/, telemetry/, time/, schemas/    [EXISTING] packages or placeholders
├── database/
│   ├── models.py, session.py, base.py          [EXISTING]
│   └── migrations/versions/70ed...py          [EXISTING] keep initial migration unchanged
├── firmware/
│   ├── type_a/, type_b/                        [STARTER] READMEs; [NEXT] real UART firmware
│   ├── backup_pipe/                            [STARTER] README; [NEXT] independent LoRa TX/RX
│   ├── sensor_hub/                             [STARTER] README; [NEXT] primary UART + rain + LoRa
│   ├── main_gateway/                           [STARTER] README; [NEXT] LoRa host adapter
│   └── common/                                 [STARTER] README; [NEXT] framing/auth/clock protocol
├── configs/
│   └── demo/two_arm_topology.json              [STARTER] two arms DESIGN_ONLY, unlimited runtime registry intended
├── experiments/c1...c4/                       [EXISTING] placeholders; [STARTER] experiment READMEs
├── models/registry/, artifacts/, ...          [EXISTING] model storage scaffolds, no champions in main ZIP
├── data/external/, physical/, synthetic/      [EXISTING] directories; sensitive/raw content ignored
├── scripts/
│   ├── setup/validate_demo_topology.py         [STARTER] read-only validator
│   └── load_demo_simulation.py                 [EXISTING]
├── tests/
│   ├── contract/, unit/, integration/          [EXISTING] test suite preserved
│   └── unit/test_demo_topology.py              [STARTER] dynamic topology tests
├── docs/
│   ├── architecture/01..04,11                 [EXISTING]
│   ├── development/00,14                      [EXISTING]
│   ├── research/09,10,13                      [EXISTING]
│   ├── components/05..08                      [EXISTING] frozen component guides
│   ├── testing/12                             [EXISTING]
│   ├── components/C1..C4_DEV_START.md          [STARTER] concurrent owner-specific briefs
│   ├── prompts/START_C1..C4,START_CORE.md      [STARTER] new-chat prompts
│   ├── reference/                              [STARTER] preserved previous handoff/requirements
│   └── development/*_2026-12-07.md and other  [STARTER] decisions, handoff, gates, cross-team tasks
├── web/
│   ├── admin/                                  [STARTER] README; [NEXT] React admin dashboard
│   └── customer/                               [STARTER] README; [NEXT] customer self-service portal
├── mobile/android-survey/                     [STARTER] README; [NEXT] Kotlin/Compose app
├── services/sync/, notifications/, geospatial/[STARTER] READMEs; [NEXT] workers/adapters
└── deployment/vps/                           [STARTER] README; [NEXT] secure VPS deployment
```

## Explicit per-component file creation plan (not present yet)

- **C1:** `components/c1_credibility/{dataset,features,labeling,baselines,train,evaluate,service}.py`, plus `tests/unit/test_c1_features.py` and `experiments/c1/*` manifests.
- **C2:** `components/c2_diagnostics/{expected_report_monitor,episode_builder,features,diagnosis,recovery_policy,backup_client,train,evaluate}.py`, plus silence/backup tests.
- **C3:** `components/c3_forecasting/{timeline_builder,sensor_forecasting,risk_target,event_risk,future_timeline,conditional_planner,train,evaluate}.py`, plus as-of/timeline and safety tests.
- **C4:** `components/c4_trust/{registry,cryptographic_gate,replay_guard,behavioral_features,behavior_model,service,train,evaluate}.py`, plus auth/replay tests.
- **Core:** additional versioned shared contracts, new Alembic revisions, gateway/UART/LoRa firmware, services, VPS APIs, web/mobile applications and sync logic.

These are paths reserved for planned functionality. **Do not create empty code pretending a trained model or authenticated firmware exists.** Implement in small PRs with unit/e2e evidence and training artifacts.

## Content source of truth

- Existing `docs/components/05..08` + dated C1–C4 briefs are scientific requirements.
- Actual `shared/contracts/*.py` + `shared/enums/domain.py` are current runtime interfaces. New demands (full future C3 sensor trajectories, condition plans, registry site metadata) need *versioned* reviewed additions.
- `docs/reference/GeoNex_Requirements_v4_2026-11-17.md` holds the previous 239 requirements; `docs/development/DECISION_BASELINE_2026-12-07.md` captures later changes. Do not silently treat v4 as updated with December decisions.
