# C1 — Sensor Credibility

This main baseline contains only the package initializer for this component; it does not contain the prior personal-branch model code. This README is an **implementation guide**, not completed model functionality.

Read [`C1_DEV_START.md`](../../docs/components/C1_DEV_START.md) and [`START_C1.md`](../../docs/prompts/START_C1.md) before coding. Branch: `feature/c1-dataset-and-baselines`.

**First milestone:** Audit available C1 real/synthetic dataset; publish data dictionary, labeling rules, leakage-safe split manifest, sensor compatibility; implement deterministic physical/range and value-only baselines; then time/neighbor/rain feature builder using as-of context.

**Planned files:** dataset.py (canonical observed-time builder), features.py (causal rolling features), labeling.py (label contract), baselines.py (rules/RF), train.py, evaluate.py, service.py, tests/unit/test_c1_features.py. Add incrementally with tests, not as empty stubs.

**Research invariant:** Classify each soil-moisture measurement as CLEAN, ANOMALY or VALID_EVENT using causal temporal features, verified rainfall and eligible same-zone neighbors.
