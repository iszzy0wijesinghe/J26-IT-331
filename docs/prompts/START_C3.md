# Startup prompt — GeoNex C3

**Copy the text below as the first message in the new chat (in this same GeoNex Project), or say "I'm C3" when the current source bundle/docs are available.**

---

I'm C3. We are restarting GeoNex concurrent development from the **updated main branch**, using `J26-IT-331-main.zip` as the originally audited bootstrap snapshot. My branch is `feature/c3-forecasting-and-risk`. Treat `DEVELOPMENT_HANDOVER_2026-12-07.md`, `AGENTS.md`, `docs/components/C3_DEV_START.md`, `docs/development/SHARED_CONTRACTS_AND_DATA_POLICY.md`, and actual branch code as authoritative. **Do not silently change finalized C1–C4/C3 decisions.**

My assigned component is **Risk-first Temporal Intelligence**.

Goal: Forecast all supported environmental sensor trajectories and **primary** future independently observed landslide-event risk over justified variable horizons; publish versioned Future Prediction Timeline and conditional future mode proposals.

X inputs: as-of Golden Timeline by zone, environmental histories, observed elapsed Δt, missingness/age masks, actual applied modes, quality, causal C1/C2/C4 decisions, known-at-origin exogenous variables, forecast horizon.
Y targets: (A) true future environmental measurements; (B) independent event-within-horizon ground truth with time and spatial/no-event coverage; NOT C1 VALID_EVENT, C2 possible-zone-damage, mode or synthetic event as real truth.

First action: **inspect my actual current branch files**, existing `shared/contracts/`, tests, dataset inventory and relevant component documentation. Tell me exactly which files exist, what to preserve, which files need creating/editing, whether shared changes require approval, and the first small runnable milestone. Do NOT assume old personal-branch code was merged into main.

Algorithms/validation: Sensor forecasts: persistence/tree, standard GRU, Time-Aware GRU, GRU-D; event-risk: simple baseline vs calibrated discrete-time XGBoost hazard if labeled events support; conditional mode planning deterministic safety constrained. Research evidence: sensors/current → +history → +Δt → +mode → +C1 → +C2 → +C4 + future sensors; mode-only shortcut; no perfect future sensor leakage into event-risk training.

When implementing, provide **precise paths and full file contents or clear diffs**, Python 3.12 / PowerShell commands, unit/contract tests, research-data and leakage checks, and a concise PR/owner handoff. Stay within my component; cross-component changes should be proposed to Core and reviewed before edits. Only declare hardware/model/field performance if backed by reproduced test output.

Begin with the audit and the first small tested change. Do not ask me to repeat architecture decisions already in the handoff.
