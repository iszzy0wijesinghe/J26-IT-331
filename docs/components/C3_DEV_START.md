# GeoNex C3 — Dedicated concurrent-development instructions

**Research task:** Risk-first Temporal Intelligence  
**Owner branch:** `feature/c3-forecasting-and-risk` (create from the updated `main` after starter PR merges).  
**Primary owned folders:** `components/c3_forecasting/`, `experiments/c3/`, `docs/components/C3_DEV_START.md` and tests specifically for C3.

## Immutable scope and output

Forecast all supported environmental sensor trajectories and **primary** future independently observed landslide-event risk over justified variable horizons; publish versioned Future Prediction Timeline and conditional future mode proposals.

### X — allowable causal input families

as-of Golden Timeline by zone, environmental histories, observed elapsed Δt, missingness/age masks, actual applied modes, quality, causal C1/C2/C4 decisions, known-at-origin exogenous variables, forecast horizon.

### Y — independently labeled training targets

(A) true future environmental measurements; (B) independent event-within-horizon ground truth with time and spatial/no-event coverage; NOT C1 VALID_EVENT, C2 possible-zone-damage, mode or synthetic event as real truth.

**Do not redefine shared enums or Golden Timeline semantics.** Check `shared/contracts/c3_forecasting.py` and related existing tests. Preserve C4 fail-closed upstream behavior and independent sensor IDs.

## Algorithm candidates and objective selection

Sensor forecasts: persistence/tree, standard GRU, Time-Aware GRU, GRU-D; event-risk: simple baseline vs calibrated discrete-time XGBoost hazard if labeled events support; conditional mode planning deterministic safety constrained.

Do not proclaim a champion without dataset/source audit, versioned splits, baseline comparisons, class-specific error or horizon performance, calibration where needed, explainability, runtime latency and staging compatibility. Training and live inference are separate workflows; do not modify live production weights automatically.

## Concrete first development milestone

Audit and version causal Golden Timeline/forecast origins, valid horizons and two separate Y definitions; implement persistence and XGBoost forecasting baselines, mode-only shortcut test, evaluation by horizon, and reject unsupported event-risk claims.

**Planned implementation files (NOT already built in this main ZIP):** under `components/c3_forecasting/`: `timeline_builder.py`, `sensor_forecasting.py`, `risk_target.py`, `event_risk.py`, `future_timeline.py`, `conditional_planner.py`, `train.py`, `evaluate.py`; separate test: `tests/unit/test_c3_asof_horizon.py`. Create only the files needed for your first tested PR; keep them importable and documented. Do not generate empty files just to tick a box. Add tests and a reproducible experiment manifest in `experiments/c3/`.

## Research gap / novelty evidence

sensors/current → +history → +Δt → +mode → +C1 → +C2 → +C4 + future sensors; mode-only shortcut; no perfect future sensor leakage into event-risk training.

## Physical and integration experiments

unequal sampling interval, missing/stale sensor, mode transitions, risk window expiry but no auto all-clear, confirmed incident persistence, unsupported horizon unknown, physical Zone 01 and Zone 02 isolated histories.

## Cross-team dependencies and communication

C1/C2/C4 versioned eligible outputs; Core Golden Timeline, independent external event inventory, Decision Engine guarded commands.

If shared schema missing: write a contract change proposal and sample payload; request Core + affected owners' review before editing `shared/`, `database/`, global modes, firmware, or deployment. Do not copy sensor readings from another zone as a “neighbor” without an authorized spatial relationship and provenance.

## PR deliverables

1. Read source code **in the actual current branch**, not just old discussion.
2. Show dataset dictionary, label definitions, split manifest and source provenance.
3. Implement focused functions and unit tests, then reproducible training/evaluation scripts.
4. Export metrics/ablation/artifact manifest, never license-restricted raw training files or secrets.
5. State changed paths, compatibility impacts, exact commands/results and any open issues.

## Start with a new ChatGPT conversation

Open `docs/prompts/START_C3.md`. You can begin by saying `I'm C3` when this repository's instructions are accessible to the chat. The assistant should then stay inside C3 ownership, except explicit reviewed shared-contract requests.
