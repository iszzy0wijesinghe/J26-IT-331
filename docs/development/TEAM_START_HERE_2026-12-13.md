# GeoNex Team — Start Here

**Prerequisite:** Core observability/dashboard update merged into main and validated, including new DB migration and tests. Physical Arm 02 remains to build/verify separately.

1. Read `CONCURRENT_DEVELOPMENT_HANDOVER_2026-12-13.md` and `SETUP_WINDOWS_MACOS.md`.
2. Clone clean `main` after the Core PR. Create your **own C1–C4 feature branch**; never develop directly on main.
3. Open your component's `docs/components/C*_TEAM_START_2026-12-13.md`. Follow the X/Y, tests, models, interfaces and data provenance rules.
4. Create a **new chat in ChatGPT Project “GeoNex Full AI/ML Project”** named **DEVELOPMENT C1 | GeoNex**, **DEVELOPMENT C2 | GeoNex**, **DEVELOPMENT C3 | GeoNex**, or **DEVELOPMENT C4 | GeoNex**.
5. Paste the **entire** corresponding file `docs/prompts/START_C*_TEAM_2026-12-13.md` as the first message. Ensure the handover and current repo are accessible as ChatGPT Project files or attached to the chat; Library is not automatic Project knowledge.
6. Implement only your approved component folder and owned tests; publish typed evidence to Core's shared event store, and open a PR for review.
7. Synchronize with others by versioned contracts, not by copying untracked changes between personal branches. Core handles Admin UI, gateway, Golden data ownership, DB migrations, RBAC and integration.
