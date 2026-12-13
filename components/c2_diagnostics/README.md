# C2 — Silent Telemetry Diagnosis

This main baseline contains only the package initializer for this component; it does not contain the prior personal-branch model code. This README is an **implementation guide**, not completed model functionality.

Read [`C2_DEV_START.md`](../../docs/components/C2_DEV_START.md) and [`START_C2.md`](../../docs/prompts/START_C2.md) before coding. Branch: `feature/c2-monitor-and-diagnosis`.

**First milestone:** Implement ExpectedReportMonitor + SilenceEpisode and scenario builder; freeze applied-mode/expected-report timeline; compare fixed timeout against mode-aware deterministic monitor; add failure-injection labels.

**Planned files:** expected_report_monitor.py, episode_builder.py, features.py, diagnosis.py, recovery_policy.py, backup_client.py, train.py, evaluate.py, tests/unit/test_c2_expected_reports.py. Add incrementally with tests, not as empty stubs.

**Research invariant:** Detect mode-dependent expected-report silence independently of packet arrival, classify cause and execute safe provenance-preserving verification/recovery.
