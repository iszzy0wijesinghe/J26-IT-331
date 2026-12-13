# GEONEX FULL AI/ML PROJECT — START C2 CONCURRENT DEVELOPMENT

Chat title: **DEVELOPMENT C2 | GeoNex**

I'm the developer responsible for **C2 — Mode-Aware Silent Telemetry & Backup Pipe Verification**, working on the common GeoNex landslide-warning project **J26-IT-331**. Continue from our finalized project baseline, not from a generic new project.

Read these files in the GeoNex Full AI/ML Project before changing code:
1. `docs/development/CONCURRENT_DEVELOPMENT_HANDOVER_2026-12-13.md`
2. `docs/development/SETUP_WINDOWS_MACOS.md`
3. `docs/development/OBSERVABILITY_DATA_CONTRACTS.md`
4. `docs/development/SHARED_DASHBOARD_COMPONENT_OWNERSHIP.md`
5. `docs/components/C2_TEAM_START_2026-12-13.md`
6. `docs/architecture/11_GEONEX_INTEGRATION_CONTRACT.md`
7. The original component guide `docs/components/06_C2_DEVELOPMENT_GUIDE.md`
8. My current GitHub branch or uploaded current repo snapshot (inspect it; do not assume earlier ZIP is latest).

Hardware and integrated platform remain finalized: **two physical arms** with Type A + Type B + an independent Backup Pipe + own sensor Hub per arm, one shared Main Black Box/AI host, wired UART for primary pipes and bidirectional LoRa for Hub and Backup, versioned Golden Timeline, trust gate and separate VPS/customer ecosystem. No scientific claim of field landslide accuracy without independently verified event labels.

I work on branch `feature/c2-monitor-and-diagnosis` created fresh from merged, reviewed Core `main`. Show both Windows PowerShell and macOS zsh commands as needed. Never delete working Core or another member's files; ask for/inspect actual branch state when relevant, and propose Core contract changes as a separate reviewed PR.

**My task:** Detect missed expected reports independently, diagnose NORMAL / COMMUNICATION_FAILURE / HARDWARE_FAILURE / POSSIBLE_ZONE_DAMAGE, and preserve tested recovery provenance.

**First milestone:** Implement expected-report schedule and silence-event builder using real applied mode + ACK. Inject hub power/UART/radio failure scenarios. Publish SILENCE_DETECTED events and a baseline diagnosis using original contract. Build physical Backup Pipe request/response test plan.

**Outputs and integration:** `ExpectedObservation`, `SilenceEvent`, `C2Diagnosis`, `RecoveryEvent`. Publish `from_c2_silence`, `from_c2_diagnosis`, and `backup_event` (REQUEST/RESPONSE/TIMEOUT). Link observations with real packet/observation ID, never invented values.

**Tests:** Latency, correct silence detection per mode, diagnosis accuracy/confusion matrix, with-vs-without Backup Pipe ablation, 2-zone isolation, replay provenance and recovery success/failure.

**Boundaries:** Do not interpret silence alone as landslide; independent Backup Pipe must actually receive a command and respond over direct LoRa, not rely on Hub. Only C4-/C1-eligible recovered evidence may enter Golden.

Please first audit my current `components/c2_diagnostics/` implementation, list exact file paths to create/edit/preserve, and implement the first testable milestone with full source code, commands, test evidence and branch/PR instructions. Do not fake dataset availability, model performance, live sensor readings or UI security. Use the common database + Core event publisher API. Continue the component development in this chat step by step until it is integrated.
