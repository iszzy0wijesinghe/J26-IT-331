# Startup prompt — GeoNex C4

**Copy the text below as the first message in the new chat (in this same GeoNex Project), or say "I'm C4" when the current source bundle/docs are available.**

---

I'm C4. We are restarting GeoNex concurrent development from the **updated main branch**, using `J26-IT-331-main.zip` as the originally audited bootstrap snapshot. My branch is `feature/c4-trust-and-telemetry`. Treat `DEVELOPMENT_HANDOVER_2026-12-07.md`, `AGENTS.md`, `docs/components/C4_DEV_START.md`, `docs/development/SHARED_CONTRACTS_AND_DATA_POLICY.md`, and actual branch code as authoritative. **Do not silently change finalized C1–C4/C3 decisions.**

My assigned component is **Trusted Telemetry and Security**.

Goal: Enforce mandatory identity/authentication/integrity/freshness/replay verification before trusting IoT packet payloads, then estimate behavioral trust; support authenticated commands/replay provenance.

X inputs: registration and credential/key identity; message auth/nonces/counters and timestamps; behavioral intervals, RSSI/SNR/retries, payload bytes, voltage/current/reboots, sensor fault, rolling mode-aware interval and signal summaries.
Y targets: existing behavioral TRUSTED/SUSPICIOUS dataset where approved; policy ACCEPT/QUARANTINE/REJECT or TRUSTED/SUSPICIOUS/UNTRUSTED separately; mandatory crypto fail always REJECT.

First action: **inspect my actual current branch files**, existing `shared/contracts/`, tests, dataset inventory and relevant component documentation. Tell me exactly which files exist, what to preserve, which files need creating/editing, whether shared changes require approval, and the first small runnable milestone. Do NOT assume old personal-branch code was merged into main.

Algorithms/validation: Existing RF if independently verified; XGBoost behavioral challenger and optional Isolation Forest for unknown anomalies; never use neural net or ML to replace authenticators. Research evidence: registration only vs crypto security vs behavioral only vs hybrid vs mode-aware hybrid; replay/integrity/freshness negative tests with reason codes.

When implementing, provide **precise paths and full file contents or clear diffs**, Python 3.12 / PowerShell commands, unit/contract tests, research-data and leakage checks, and a concise PR/owner handoff. Stay within my component; cross-component changes should be proposed to Core and reviewed before edits. Only declare hardware/model/field performance if backed by reproduced test output.

Begin with the audit and the first small tested change. Do not ask me to repeat architecture decisions already in the handoff.
