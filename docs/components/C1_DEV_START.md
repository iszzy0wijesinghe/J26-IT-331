# GeoNex C1 — Dedicated concurrent-development instructions

**Research task:** Sensor Credibility  
**Owner branch:** `feature/c1-dataset-and-baselines` (create from the updated `main` after starter PR merges).  
**Primary owned folders:** `components/c1_credibility/`, `experiments/c1/`, `docs/components/C1_DEV_START.md` and tests specifically for C1.

## Immutable scope and output

Classify each soil-moisture measurement as CLEAN, ANOMALY or VALID_EVENT using causal temporal features, verified rainfall and eligible same-zone neighbors.

### X — allowable causal input families

target moisture and raw/calibrated units, observed_at/age, previous deltas and rolling baseline, rainfall windows/regime, same-zone age/depth-aware neighbor consensus and agreement, device-health/sensor flags, C4 eligibility.

### Y — independently labeled training targets

CLEAN / ANOMALY / VALID_EVENT; label source, injection evidence and human review where relevant; genuine unusual moisture != independently verified landslide.

**Do not redefine shared enums or Golden Timeline semantics.** Check `shared/contracts/c1_credibility.py` and related existing tests. Preserve C4 fail-closed upstream behavior and independent sensor IDs.

## Algorithm candidates and objective selection

Rules, robust-statistics, Random Forest, XGBoost (initial preferred), LightGBM; same held-out groups and calibration evaluation.

Do not proclaim a champion without dataset/source audit, versioned splits, baseline comparisons, class-specific error or horizon performance, calibration where needed, explainability, runtime latency and staging compatibility. Training and live inference are separate workflows; do not modify live production weights automatically.

## Concrete first development milestone

Audit available C1 real/synthetic dataset; publish data dictionary, labeling rules, leakage-safe split manifest, sensor compatibility; implement deterministic physical/range and value-only baselines; then time/neighbor/rain feature builder using as-of context.

**Planned implementation files (NOT already built in this main ZIP):** under `components/c1_credibility/`: `dataset.py`, `features.py`, `labeling.py`, `baselines.py`, `train.py`, `evaluate.py`, `service.py`; separate test: `tests/unit/test_c1_features.py`. Create only the files needed for your first tested PR; keep them importable and documented. Do not generate empty files just to tick a box. Add tests and a reproducible experiment manifest in `experiments/c1/`.

## Research gap / novelty evidence

value-only → +history → +rainfall regime → +fresh neighbors → +health; report VALID_EVENT falsely rejected as ANOMALY.

## Physical and integration experiments

dry isolated spike, stuck probe, gradual drift, plausible rainfall-correlated multi-pipe rise, missing/stale neighboring sensors, wrong depth, C4 rejected upstream packet.

## Cross-team dependencies and communication

Core device/sensor registry, approved rainfall calibration, source/clock rules and C4 routing; C3 consumes leakage-safe C1 output.

If shared schema missing: write a contract change proposal and sample payload; request Core + affected owners' review before editing `shared/`, `database/`, global modes, firmware, or deployment. Do not copy sensor readings from another zone as a “neighbor” without an authorized spatial relationship and provenance.

## PR deliverables

1. Read source code **in the actual current branch**, not just old discussion.
2. Show dataset dictionary, label definitions, split manifest and source provenance.
3. Implement focused functions and unit tests, then reproducible training/evaluation scripts.
4. Export metrics/ablation/artifact manifest, never license-restricted raw training files or secrets.
5. State changed paths, compatibility impacts, exact commands/results and any open issues.

## Start with a new ChatGPT conversation

Open `docs/prompts/START_C1.md`. You can begin by saying `I'm C1` when this repository's instructions are accessible to the chat. The assistant should then stay inside C1 ownership, except explicit reviewed shared-contract requests.
