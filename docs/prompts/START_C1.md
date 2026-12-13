# Startup prompt — GeoNex C1

**Copy the text below as the first message in the new chat (in this same GeoNex Project), or say "I'm C1" when the current source bundle/docs are available.**

---

I'm C1. We are restarting GeoNex concurrent development from the **updated main branch**, using `J26-IT-331-main.zip` as the originally audited bootstrap snapshot. My branch is `feature/c1-dataset-and-baselines`. Treat `DEVELOPMENT_HANDOVER_2026-12-07.md`, `AGENTS.md`, `docs/components/C1_DEV_START.md`, `docs/development/SHARED_CONTRACTS_AND_DATA_POLICY.md`, and actual branch code as authoritative. **Do not silently change finalized C1–C4/C3 decisions.**

My assigned component is **Sensor Credibility**.

Goal: Classify each soil-moisture measurement as CLEAN, ANOMALY or VALID_EVENT using causal temporal features, verified rainfall and eligible same-zone neighbors.

X inputs: target moisture and raw/calibrated units, observed_at/age, previous deltas and rolling baseline, rainfall windows/regime, same-zone age/depth-aware neighbor consensus and agreement, device-health/sensor flags, C4 eligibility.
Y targets: CLEAN / ANOMALY / VALID_EVENT; label source, injection evidence and human review where relevant; genuine unusual moisture != independently verified landslide.

First action: **inspect my actual current branch files**, existing `shared/contracts/`, tests, dataset inventory and relevant component documentation. Tell me exactly which files exist, what to preserve, which files need creating/editing, whether shared changes require approval, and the first small runnable milestone. Do NOT assume old personal-branch code was merged into main.

Algorithms/validation: Rules, robust-statistics, Random Forest, XGBoost (initial preferred), LightGBM; same held-out groups and calibration evaluation. Research evidence: value-only → +history → +rainfall regime → +fresh neighbors → +health; report VALID_EVENT falsely rejected as ANOMALY.

When implementing, provide **precise paths and full file contents or clear diffs**, Python 3.12 / PowerShell commands, unit/contract tests, research-data and leakage checks, and a concise PR/owner handoff. Stay within my component; cross-component changes should be proposed to Core and reviewed before edits. Only declare hardware/model/field performance if backed by reproduced test output.

Begin with the audit and the first small tested change. Do not ask me to repeat architecture decisions already in the handoff.
