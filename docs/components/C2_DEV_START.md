# GeoNex C2 — Dedicated concurrent-development instructions

**Research task:** Silent Telemetry Diagnosis  
**Owner branch:** `feature/c2-monitor-and-diagnosis` (create from the updated `main` after starter PR merges).  
**Primary owned folders:** `components/c2_diagnostics/`, `experiments/c2/`, `docs/components/C2_DEV_START.md` and tests specifically for C2.

## Immutable scope and output

Detect mode-dependent expected-report silence independently of packet arrival, classify cause and execute safe provenance-preserving verification/recovery.

### X — allowable causal input families

ACKed applied mode, policy and expected interval, independent receive clock and last packet, RSSI/SNR/retries, hub/neighbor/device health, elapsed time, recent C1/C4, authenticated independent Backup reply and original SD logs.

### Y — independently labeled training targets

NORMAL / COMMUNICATION_FAILURE / HARDWARE_FAILURE / POSSIBLE_ZONE_DAMAGE; possible damage is never a confirmed landslide; recovery action/outcome separate.

**Do not redefine shared enums or Golden Timeline semantics.** Check `shared/contracts/c2_diagnostics.py` and related existing tests. Preserve C4 fail-closed upstream behavior and independent sensor IDs.

## Algorithm candidates and objective selection

Deterministic detector; Random Forest first for diagnosis, XGBoost challenger; deterministic safety recovery actions; no need for learned policy unless it beats baseline.

Do not proclaim a champion without dataset/source audit, versioned splits, baseline comparisons, class-specific error or horizon performance, calibration where needed, explainability, runtime latency and staging compatibility. Training and live inference are separate workflows; do not modify live production weights automatically.

## Concrete first development milestone

Implement ExpectedReportMonitor + SilenceEpisode and scenario builder; freeze applied-mode/expected-report timeline; compare fixed timeout against mode-aware deterministic monitor; add failure-injection labels.

**Planned implementation files (NOT already built in this main ZIP):** under `components/c2_diagnostics/`: `expected_report_monitor.py`, `episode_builder.py`, `features.py`, `diagnosis.py`, `recovery_policy.py`, `backup_client.py`, `train.py`, `evaluate.py`; separate test: `tests/unit/test_c2_expected_reports.py`. Create only the files needed for your first tested PR; keep them importable and documented. Do not generate empty files just to tick a box. Add tests and a reproducible experiment manifest in `experiments/c2/`.

## Research gap / novelty evidence

fixed timeout vs mode-aware; diagnosis without independent backup vs with backup; no-recovery vs authenticated replay vs backup vs eligible neighbor fusion.

## Physical and integration experiments

legitimate DEEP_SLEEP no false trigger; primary UART broken vs Hub off; Backup awake and directly answering; Backup no reply; SD original timestamp preservation; authorized replay differentiated from attack.

## Cross-team dependencies and communication

IoT/Core acked mode+policy, LoRa independent bidirectional backup, C4 trust checks, C1 quality and Golden Timeline provenance.

If shared schema missing: write a contract change proposal and sample payload; request Core + affected owners' review before editing `shared/`, `database/`, global modes, firmware, or deployment. Do not copy sensor readings from another zone as a “neighbor” without an authorized spatial relationship and provenance.

## PR deliverables

1. Read source code **in the actual current branch**, not just old discussion.
2. Show dataset dictionary, label definitions, split manifest and source provenance.
3. Implement focused functions and unit tests, then reproducible training/evaluation scripts.
4. Export metrics/ablation/artifact manifest, never license-restricted raw training files or secrets.
5. State changed paths, compatibility impacts, exact commands/results and any open issues.

## Start with a new ChatGPT conversation

Open `docs/prompts/START_C2.md`. You can begin by saying `I'm C2` when this repository's instructions are accessible to the chat. The assistant should then stay inside C2 ownership, except explicit reviewed shared-contract requests.
