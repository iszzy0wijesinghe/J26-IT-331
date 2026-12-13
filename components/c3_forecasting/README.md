# C3 — Risk-first Temporal Intelligence

This main baseline contains only the package initializer for this component; it does not contain the prior personal-branch model code. This README is an **implementation guide**, not completed model functionality.

Read [`C3_DEV_START.md`](../../docs/components/C3_DEV_START.md) and [`START_C3.md`](../../docs/prompts/START_C3.md) before coding. Branch: `feature/c3-forecasting-and-risk`.

**First milestone:** Audit and version causal Golden Timeline/forecast origins, valid horizons and two separate Y definitions; implement persistence and XGBoost forecasting baselines, mode-only shortcut test, evaluation by horizon, and reject unsupported event-risk claims.

**Planned files:** timeline_builder.py, sensor_forecasting.py, risk_target.py, event_risk.py, future_timeline.py, conditional_planner.py, train.py, evaluate.py, tests/unit/test_c3_asof_horizon.py. Add incrementally with tests, not as empty stubs.

**Research invariant:** Forecast all supported environmental sensor trajectories and **primary** future independently observed landslide-event risk over justified variable horizons; publish versioned Future Prediction Timeline and conditional future mode proposals.
