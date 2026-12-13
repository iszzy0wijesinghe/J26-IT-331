# Actual main branch snapshot — file-by-file change map

**Source analyzed:** `J26-IT-331-main.zip`, directory `J26-IT-331-main`, last archive timestamps 2026-10-10. ZIP has no `.git` database and excludes older personal branches. No assumption that repository remote `main` is identical today.

## Preserve exactly — DO NOT DELETE / OVERWRITE

- `shared/contracts/{telemetry,c1_credibility,c2_diagnostics,c3_forecasting,c4_trust,golden_timeline,decision,commands,alerts,common}.py` and `shared/contracts/__init__.py`.
- `shared/enums/domain.py` and enum exports.
- `shared/simulation/{generator,runner,topology,scheduled_telemetry,mode_schedule,faults}.py`.
- `database/{models,session,base}.py`, all migrations including `70edc0f1d309_create_initial_telemetry_tables.py`.
- `apps/ingestion/{persistence,simulation_loader}.py`.
- All existing `tests/{contract,unit,integration}/*.py`.
- `compose.yaml`, `alembic.ini`, `pyproject.toml`, `.env.example`, `.gitignore`, `CONTRIBUTING.md`.
- `docs/architecture/01..04,11`, `docs/components/05..08`, `docs/research/09,10,13`, `docs/testing/12`, `docs/development/00,14`.

These constitute the working baseline, even if not full feature implementation. Keep placeholder `.gitkeep` files (harmless) until reviewed replacement is checked in.

## Edited by this starter (additive, no changed behavior)

- `README.md`: append links to development handoff.
- `.gitignore`: append ignores for private/external data, model artifacts, web/mobile build products and experiment runs.

## Added by this starter

- `AGENTS.md`, `DEVELOPMENT_START_HERE.md`, `DEVELOPMENT_HANDOVER_2026-12-07.md`.
- `docs/development/*_2026-12-07.md` or other new named development plans; `docs/components/C[1-4]_DEV_START.md`; `docs/prompts/START_{C1,C2,C3,C4,CORE}.md`.
- `configs/demo/two_arm_topology.json`: descriptive fixture with two zones and distinct device IDs, **not** proof that Arm 02 is built.
- `shared/config/topology_registry.py`: new, separate topology fixture validation without changing existing shared schemas or simulation.
- `scripts/setup/validate_demo_topology.py`: read-only CLI validator.
- `tests/unit/test_demo_topology.py`: tests for variable zone counts, duplicates, UART/LoRa invariants.
- `components/*/README.md`, `experiments/c*/README.md`, `firmware/*/README.md`: scope/first-task guides. No trained model implementation is fabricated.
- Empty/planning `web/*`, `mobile/android-survey`, `apps/*` and `services/*` directories have documentation only; implementation starts in separate reviewed PRs.

## Future proposed edits (NOT implemented here)

1. `shared/contracts/telemetry.py`: versioned registry fields / real clock-quality status if approved; preserve current model compatibility or add v2 contracts.
2. `shared/contracts/c3_forecasting.py`: full future sensor trajectories, multi-horizon timelines and conditional plan interfaces in **new versioned models**, because v1 C3Forecast expresses one risk horizon.
3. `database/models.py` + Alembic **new revision**: device registry, site/zone/installation, raw inbound frame audit, quality/provenance, silences, risk forecasts, model releases, outbox/inbox; never rewrite existing revision in place.
4. `apps/runtime_orchestrator/`, `apps/decision_engine/`: real inference, C2 independent scheduler, commands/ACK, policy, incident state.
5. `firmware/*`: migrate/inspect actual personal-branch sketches, implement framed UART, LoRa TX/RX, authentication, sampling/ACK, calibrated rain gauge.
6. `pyproject.toml`: register **new Python packages** as created (explicit setuptools list); add separately reviewed optional `ml`, `api`, `ops` dependencies, pinned and tested.
7. `compose.yaml`: pin validated DB image, introduce safe service additions for local stack; VPS deploy separately. Do not expose DB publicly.
8. `web/admin`, `web/customer`, `mobile/android-survey`: initialize React/TypeScript and Kotlin/Compose applications only after API/auth contracts.

## Deletions

**None.** No existing executable/main files should be removed merely to start from main. After auditing personal branches, create a dated deprecation PR for obsolete duplicates, with replacement paths, migration tests, and maintainer approval. Never run `git reset --hard`, `git clean -fdx` or `rm -rf` as default onboarding instructions.

## Observed local test result / test environment limitations

- Baseline configured for **Python 3.12**. The execution container used Python **3.13.5** and did not have `psycopg`.
- `python -m pytest -q tests/contract tests/unit -k 'not session_factory_configuration'` returned **83 passed, 1 deselected**.
- An all-tests run returned **84 passed, 1 failed and 10 errors**, with the failed/error cases blocked by missing `psycopg` driver; PostgreSQL itself was not provisioned. This cannot establish whether DB integration passes under the intended development environment.
- Rerun `pip install -e ".[dev]"`, `docker compose up -d`, `alembic upgrade head`, `pytest` on Python 3.12 and actual database before claiming baseline green.
