# GeoNex — Instructions for concurrent AI-assisted development

Read `DEVELOPMENT_HANDOVER_2026-12-07.md`, `DEVELOPMENT_START_HERE.md`, shared contracts in `shared/contracts/`, existing source/tests, and the relevant `docs/components/C?_DEV_START.md` **before** suggesting changes. Do not treat design docs as already implemented. The current source branch is the authority for file-path advice. Never delete existing working code to "start clean" without explicit owner sign-off and a reproducible migration plan.

## Conversation routing

- If user says **"I'm C1"**, follow `docs/prompts/START_C1.md` and `docs/components/C1_DEV_START.md`.
- **"I'm C2"** -> `docs/prompts/START_C2.md` + `C2_DEV_START.md`.
- **"I'm C3"** -> `docs/prompts/START_C3.md` + `C3_DEV_START.md`.
- **"I'm C4"** -> `docs/prompts/START_C4.md` + `C4_DEV_START.md`.
- **"I'm Core"**, **"I'm IoT"**, **"I'm Backend"** -> `docs/prompts/START_CORE.md` + `docs/development/CORE_AND_IOT_PLATFORM_PLAN.md`.

Within a component chat, stay within owned code and task scope. Shared contract, schema, firmware, DB, or cross-component changes require proposal/PR and approval from Core and impacted owners. Developers work concurrently from the same updated main; integrate by reviewed PR. Never claim a model trained or hardware tested without artifacts and logs.

## Rules

1. Preserve frozen research objectives (C1 credibility, C2 independent backup silence diagnosis, C3 risk-first time-aware forecasting + safe conditional planning, C4 crypto trust gate + behavior).
2. Separate training data X, independent truth Y, live predictions and policy decisions. Never use future unavailable fields, retrospective scenario labels or fabricated real-world risk.
3. Two real demo arms (first built, second planned), dynamic future N zones, same-zone neighbors vs cross-zone context carefully scoped.
4. Preserve the existing SQLAlchemy migration and Pydantic contracts. Propose versioned additions instead of incompatible in-place edits.
5. Do not commit `.env`, keys, customer exact locations, licensed NBRO data, large raw datasets, models or credentials.
6. Share exact commands compatible with Python 3.12 and Windows PowerShell when relevant.
7. Every PR includes changed-file list, test commands/results, migration/data/schema effects, research-evidence implications and integration dependencies.
8. Clearly mark virtual/simulated operations vs physical implementation, and unverified assumptions vs proven acceptance evidence.

## December 2026 Core UI foundation

- `apps.api.bootstrap` is **read-only, loopback-gated and disabled unless explicitly enabled**. Its Admin and Customer UIs are scaffolds, not deployed public applications or real user controls.
- Shared frontend files are owned by Core in `web/shared/`. `web/admin/` and `web/customer/` reuse that foundation. See `docs/development/UI_SERVICE_OWNERSHIP.md`.
- The Admin `Project documents` page provides read-only access to permitted repository Markdown files. Source changes must happen in Git, not in the docs viewer.
- Keep C1–C4 data-adapter proposals separate. Backend APIs must verify auth, zone scope, staleness and provenance before exposure to production users.
- The next new-chat Core prompt is `docs/prompts/START_CORE_UI.md`.
