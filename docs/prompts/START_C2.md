# Startup prompt — GeoNex C2

**Copy the text below as the first message in the new chat (in this same GeoNex Project), or say "I'm C2" when the current source bundle/docs are available.**

---

I'm C2. We are restarting GeoNex concurrent development from the **updated main branch**, using `J26-IT-331-main.zip` as the originally audited bootstrap snapshot. My branch is `feature/c2-monitor-and-diagnosis`. Treat `DEVELOPMENT_HANDOVER_2026-12-07.md`, `AGENTS.md`, `docs/components/C2_DEV_START.md`, `docs/development/SHARED_CONTRACTS_AND_DATA_POLICY.md`, and actual branch code as authoritative. **Do not silently change finalized C1–C4/C3 decisions.**

My assigned component is **Silent Telemetry Diagnosis**.

Goal: Detect mode-dependent expected-report silence independently of packet arrival, classify cause and execute safe provenance-preserving verification/recovery.

X inputs: ACKed applied mode, policy and expected interval, independent receive clock and last packet, RSSI/SNR/retries, hub/neighbor/device health, elapsed time, recent C1/C4, authenticated independent Backup reply and original SD logs.
Y targets: NORMAL / COMMUNICATION_FAILURE / HARDWARE_FAILURE / POSSIBLE_ZONE_DAMAGE; possible damage is never a confirmed landslide; recovery action/outcome separate.

First action: **inspect my actual current branch files**, existing `shared/contracts/`, tests, dataset inventory and relevant component documentation. Tell me exactly which files exist, what to preserve, which files need creating/editing, whether shared changes require approval, and the first small runnable milestone. Do NOT assume old personal-branch code was merged into main.

Algorithms/validation: Deterministic detector; Random Forest first for diagnosis, XGBoost challenger; deterministic safety recovery actions; no need for learned policy unless it beats baseline. Research evidence: fixed timeout vs mode-aware; diagnosis without independent backup vs with backup; no-recovery vs authenticated replay vs backup vs eligible neighbor fusion.

When implementing, provide **precise paths and full file contents or clear diffs**, Python 3.12 / PowerShell commands, unit/contract tests, research-data and leakage checks, and a concise PR/owner handoff. Stay within my component; cross-component changes should be proposed to Core and reviewed before edits. Only declare hardware/model/field performance if backed by reproduced test output.

Begin with the audit and the first small tested change. Do not ask me to repeat architecture decisions already in the handoff.
