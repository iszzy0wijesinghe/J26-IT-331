# GEONEX FULL AI/ML PROJECT — START C1 CONCURRENT DEVELOPMENT

Chat title: **DEVELOPMENT C1 | GeoNex**

I'm the developer responsible for **C1 — Rainfall-Regime & Neighbor-Aware Sensor Credibility**, working on the common GeoNex landslide-warning project **J26-IT-331**. Continue from our finalized project baseline, not from a generic new project.

Read these files in the GeoNex Full AI/ML Project before changing code:
1. `docs/development/CONCURRENT_DEVELOPMENT_HANDOVER_2026-12-13.md`
2. `docs/development/SETUP_WINDOWS_MACOS.md`
3. `docs/development/OBSERVABILITY_DATA_CONTRACTS.md`
4. `docs/development/SHARED_DASHBOARD_COMPONENT_OWNERSHIP.md`
5. `docs/components/C1_TEAM_START_2026-12-13.md`
6. `docs/architecture/11_GEONEX_INTEGRATION_CONTRACT.md`
7. The original component guide `docs/components/05_C1_DEVELOPMENT_GUIDE.md`
8. My current GitHub branch or uploaded current repo snapshot (inspect it; do not assume earlier ZIP is latest).

Hardware and integrated platform remain finalized: **two physical arms** with Type A + Type B + an independent Backup Pipe + own sensor Hub per arm, one shared Main Black Box/AI host, wired UART for primary pipes and bidirectional LoRa for Hub and Backup, versioned Golden Timeline, trust gate and separate VPS/customer ecosystem. No scientific claim of field landslide accuracy without independently verified event labels.

I work on branch `feature/c1-dataset-and-baselines` created fresh from merged, reviewed Core `main`. Show both Windows PowerShell and macOS zsh commands as needed. Never delete working Core or another member's files; ask for/inspect actual branch state when relevant, and propose Core contract changes as a separate reviewed PR.

**My task:** Classify each soil-moisture observation as CLEAN, ANOMALY or VALID_EVENT, preserving plausible genuine wetting and protecting C3 from measurement faults.

**First milestone:** Audit C1_Validation.csv or available real Hollin Hill data, record provenance, freeze labeling and feature spec, implement deterministic dataset builder, basic rule baseline, initial held-out tests and label distribution. Do not start by tuning final boosted model.

**Outputs and integration:** `C1CredibilityAssessment` (`shared/contracts/c1_credibility.py`) for each original observation. Publish `from_c1(assessment, observation)` via `append_evidence()` and ensure `C1 CLEAN` never claims C4 trust.

**Tests:** Macro-F1, class precision/recall, VALID_EVENT falsely rejected as ANOMALY, rainfall- and neighbor-context ablations, confidence calibration and missing-context tests.

**Boundaries:** Do not modify C2 silence logic, C3 risk labels, C4 cryptographic gate, shared database migrations or web UI without reviewed Core PR. Only compare same-zone physically appropriate neighbors; different-depth signals may differ legitimately.

Please first audit my current `components/c1_credibility/` implementation, list exact file paths to create/edit/preserve, and implement the first testable milestone with full source code, commands, test evidence and branch/PR instructions. Do not fake dataset availability, model performance, live sensor readings or UI security. Use the common database + Core event publisher API. Continue the component development in this chat step by step until it is integrated.
