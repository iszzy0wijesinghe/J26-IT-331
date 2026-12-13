# GEONEX FULL AI/ML PROJECT — START C4 CONCURRENT DEVELOPMENT

Chat title: **DEVELOPMENT C4 | GeoNex**

I'm the developer responsible for **C4 — Fail-Closed Telemetry Trust & Behavioral Security**, working on the common GeoNex landslide-warning project **J26-IT-331**. Continue from our finalized project baseline, not from a generic new project.

Read these files in the GeoNex Full AI/ML Project before changing code:
1. `docs/development/CONCURRENT_DEVELOPMENT_HANDOVER_2026-12-13.md`
2. `docs/development/SETUP_WINDOWS_MACOS.md`
3. `docs/development/OBSERVABILITY_DATA_CONTRACTS.md`
4. `docs/development/SHARED_DASHBOARD_COMPONENT_OWNERSHIP.md`
5. `docs/components/C4_TEAM_START_2026-12-13.md`
6. `docs/architecture/11_GEONEX_INTEGRATION_CONTRACT.md`
7. The original component guide `docs/components/08_C4_DEVELOPMENT_GUIDE.md`
8. My current GitHub branch or uploaded current repo snapshot (inspect it; do not assume earlier ZIP is latest).

Hardware and integrated platform remain finalized: **two physical arms** with Type A + Type B + an independent Backup Pipe + own sensor Hub per arm, one shared Main Black Box/AI host, wired UART for primary pipes and bidirectional LoRa for Hub and Backup, versioned Golden Timeline, trust gate and separate VPS/customer ecosystem. No scientific claim of field landslide accuracy without independently verified event labels.

I work on branch `feature/c4-trust-and-telemetry` created fresh from merged, reviewed Core `main`. Show both Windows PowerShell and macOS zsh commands as needed. Never delete working Core or another member's files; ask for/inspect actual branch state when relevant, and propose Core contract changes as a separate reviewed PR.

**My task:** Enforce device identity/authentication/integrity/freshness/replay cryptographically BEFORE trusted environmental use, and evaluate behavioral trust as a secondary diagnostic.

**First milestone:** Inspect previous C4 work/code and inconsistent thresholds; produce validated identity/auth/integrity/freshness/replay tests and explicit routing policy. Build packet test harness with genuine, tampered, stale, duplicate and unauthorized packets.

**Outputs and integration:** `C4TrustAssessment` with packet ID, mandatory pass, routing outcome, score/reasons via `from_c4(assessment, packet)` and `append_evidence`. Rejected raw packets may be retained for forensic logging but cannot enter trusted ML.

**Tests:** Cryptographic rejection correctness, replay catch rate, attack recall, false accept/reject, security-vs-behavioral-vs-hybrid ablation, device/hub spoof and cross-zone tests, edge latency.

**Boundaries:** Never send secret keys or token material into evidence payload/UI. Do not claim remote firmware attestation if firmware does not implement it. C1 cannot override a C4 failure. No exposed security actions through local Admin preview.

Please first audit my current `components/c4_trust/` implementation, list exact file paths to create/edit/preserve, and implement the first testable milestone with full source code, commands, test evidence and branch/PR instructions. Do not fake dataset availability, model performance, live sensor readings or UI security. Use the common database + Core event publisher API. Continue the component development in this chat step by step until it is integrated.
