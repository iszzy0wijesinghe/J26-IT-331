# GEONEX FULL AI/ML PROJECT — START C3 CONCURRENT DEVELOPMENT

Chat title: **DEVELOPMENT C3 | GeoNex**

I'm the developer responsible for **C3 — Risk-First Variable-Horizon Forecasting and Golden Timeline**, working on the common GeoNex landslide-warning project **J26-IT-331**. Continue from our finalized project baseline, not from a generic new project.

Read these files in the GeoNex Full AI/ML Project before changing code:
1. `docs/development/CONCURRENT_DEVELOPMENT_HANDOVER_2026-12-13.md`
2. `docs/development/SETUP_WINDOWS_MACOS.md`
3. `docs/development/OBSERVABILITY_DATA_CONTRACTS.md`
4. `docs/development/SHARED_DASHBOARD_COMPONENT_OWNERSHIP.md`
5. `docs/components/C3_TEAM_START_2026-12-13.md`
6. `docs/architecture/11_GEONEX_INTEGRATION_CONTRACT.md`
7. The original component guide `docs/components/07_C3_DEVELOPMENT_GUIDE.md`
8. My current GitHub branch or uploaded current repo snapshot (inspect it; do not assume earlier ZIP is latest).

Hardware and integrated platform remain finalized: **two physical arms** with Type A + Type B + an independent Backup Pipe + own sensor Hub per arm, one shared Main Black Box/AI host, wired UART for primary pipes and bidirectional LoRa for Hub and Backup, versioned Golden Timeline, trust gate and separate VPS/customer ecosystem. No scientific claim of field landslide accuracy without independently verified event labels.

I work on branch `feature/c3-forecasting-and-risk` created fresh from merged, reviewed Core `main`. Show both Windows PowerShell and macOS zsh commands as needed. Never delete working Core or another member's files; ask for/inspect actual branch state when relevant, and propose Core contract changes as a separate reviewed PR.

**My task:** Produce future landslide-event risk timeline as primary outcome, plus future trajectories for all supported sensor families; propose conditional mode schedules for Core Decision Engine.

**First milestone:** Audit Golden-as-of availability, build time-aware environmental forecasting dataset with a real/provenance split, implement persistence baseline and horizon validation. Draft independent-event label audit before claiming a landslide-risk trained model.

**Outputs and integration:** Versioned environmental trajectories and future risk timeline via `shared/contracts/c3_forecasting.py`; use recorded eligible Golden snapshots. Mode proposals never execute directly; route through Core Decision Engine.

**Tests:** Sensor MAE/RMSE and interval coverage by horizon, missingness/mode ablations; event recall, precision, Brier/calibration, false alerts per time and lead time ONLY with independent landslide event truth.

**Boundaries:** Do not use C1 VALID_EVENT or C2 possible zone damage as event labels. Do not relabel missing as low risk. Reforecast with new evidence, not online weight retraining. No fabricated accuracy based on synthetic-only events.

Please first audit my current `components/c3_forecasting/` implementation, list exact file paths to create/edit/preserve, and implement the first testable milestone with full source code, commands, test evidence and branch/PR instructions. Do not fake dataset availability, model performance, live sensor readings or UI security. Use the common database + Core event publisher API. Continue the component development in this chat step by step until it is integrated.
