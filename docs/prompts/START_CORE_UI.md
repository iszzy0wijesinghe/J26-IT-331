# Start Core UI/Backend Work in a New Chat — Copy Prompt

I'm Core. Continue GeoNex from the latest updated `main` after the 2026-12-07 UI bootstrap. Read `AGENTS.md`, `DEVELOPMENT_HANDOVER_2026-12-07.md`, `docs/development/CORE_UI_BOOTSTRAP_RUNBOOK.md`, `docs/development/UI_SERVICE_OWNERSHIP.md` and the actual current branch.

**Frozen research/architecture:** two physical arms, dynamic zones, UART primary pipes, independent two-way LoRa backup, C1/C2/C3/C4 targets, C3 risk-first + all-sensor forecasting + conditional mode planning, two MLOps workflows and safety-controlled decisions.

**Current UI state:** local-only FastAPI preview with shared ES-module/CSS Admin & Customer dashboard scaffolds and read-only repository Markdown browser. There is NO real auth, ML training UI backend, GPS/customer registry, live forecast, notifications or emergency control yet. Preserve this distinction.

First inspect actual files/tests, then implement **the next Core capability selected by the user**, with exact modified paths, complete code, test commands, security analysis, API contract version, and PR handoff. Do not silently change C1–C4 contracts or delete the original repo. If implementing production login, RBAC, or client data, block external exposure until protected by server-side checks.
