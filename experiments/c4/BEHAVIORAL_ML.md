# C4 Behavioral ML — Feature, Data and Model Specification

Status: pipeline implemented and tested on a **labeled synthetic
fixture**. No physical or previously approved C4 dataset exists in the
repository (audit below). No real-world ML performance is claimed.

## 1. Dataset audit

Searched the repository for approved C4 datasets/artifacts (`*.csv`,
`*.parquet`, `*.jsonl`, `models/`): **none found**. Previous-branch C4
model code is not present on `main`/`C4_V2` (per `components/c4_trust`
README baseline note).

Consequently `dataset_loader.generate_synthetic_records()` produces a
clearly labeled **SYNTHETIC** fixture for functional validation only:

- source: generated in-code, `source_origin="SYNTHETIC"` on every record
- labels: `TRUSTED` / `SUSPICIOUS` assigned per device-scenario
- suspicious scenarios inject interval jitter, RSSI swings (-95..-80 dBm),
  retry bursts, restarts, sensor errors — deliberately simple/separable
- provenance fields: `device_id`, `scenario_id`, `boot_id`,
  `observed_at`, `packet_id`
- leakage controls: grouped split by `scenario_id` (attack-template
  safe), so no scenario spans train/validation/test

`load_dataset()` accepts JSONL with the same schema for a future
approved dataset; it validates `schema_version`, label vocabulary,
required fields, and rejects malformed rows (`DatasetError`).

**Required before real claims**: an approved dataset with documented
provenance, physical-vs-simulated origin, security-scenario coverage
and timestamp coverage (REQUIRES_DATASET).

## 2. Feature specification (`C4FS_BEHAVIORAL_V1`)

All features are computed **causally** at prediction time from the
authenticated packet plus per-device gateway-side history. No future
fields, no retrospective labels, no fabricated sensor values — missing
inputs stay `None` and are median-imputed by the preprocessor (fit on
training data only).

| Feature | Unit | Source | Availability |
| --- | --- | --- | --- |
| packet_interval_s | s | gateway (observed_at deltas) | needs ≥2 packets/boot |
| interval_deviation_s | s | gateway | interval & expected known |
| interval_dev_ratio | — | gateway | same |
| rolling_interval_mean_s | s | gateway rolling window | ≥2 intervals |
| rolling_interval_std_s | s | gateway rolling window | ≥2 intervals |
| gap_ratio | — | gateway (intervals > 2× expected) | cumulative |
| rssi_dbm | dBm | gateway-measured (unsigned `gateway` block) | per packet |
| rssi_rolling_mean_dbm | dBm | gateway rolling | history |
| rssi_deviation_dbm | dBm | gateway vs rolling baseline excl. current | history |
| snr_db | dB | gateway-measured | per packet |
| snr_deviation_db | dB | gateway vs baseline | history |
| retry_count | count | gateway-measured | per packet |
| packet_size_bytes | bytes | gateway (canonical size) | always |
| battery_voltage | V | device-reported (`device_health`) | device-dependent |
| battery_voltage_delta | V | gateway (prev vs current) | history |
| supply_current | A/mA* | device-reported | device-dependent |
| restart_count_delta | count | device-reported | history |
| sensor_read_error | 0/1 | device-reported | device-dependent |
| expected_interval_seconds | s | operating-mode table / caller | always |
| operating_mode (cat) | — | caller context (C2 mode / config) | always |

\* unit follows the device_health contract; documented as reported.

Expected intervals mirror `shared.simulation.generator`
`MODE_INTERVALS_SECONDS`: DEEP_SLEEP 900, IDLE 300, RISK 60,
WARNING 15, EMERGENCY 5 s. Callers may override per packet
(`expected_interval_seconds`) — e.g., C2-authorized recovery context.

Design notes:

- **Causality**: rolling stats use only past+current samples; RSSI/SNR
  deviation baselines exclude the current sample.
- **Boot awareness**: a new `boot_id` resets per-device state (reboot =
  legitimate fresh start, not an attack signal by itself).
- **No target leakage**: deterministic gate results, ground-truth
  labels, and rule-generated flags are never inputs.
- **Rainfall/risk-mode caution**: `operating_mode` is context, not a
  suspicion feature; genuine mode-driven interval changes are expected
  via `expected_interval_seconds`, reducing false positives during
  WARNING/EMERGENCY/RISK reporting.
- **Overlap**: packet_interval/gap features complement (not duplicate)
  C2 silence detection — C2 diagnoses *absence*, C4 scores *behavior
  given presence*.

## 3. Preprocessing (`preprocessing.py`)

- Numeric: median imputation (train-fit) + z-score standardization
  (train-fit mean/std). Missing stays missing until transform.
- Categorical: `operating_mode` one-hot over a fixed vocabulary.
- Schema enforcement: `schema_version` must equal
  `C4FS_BEHAVIORAL_V1`; mismatches raise `PreprocessingError`.
- Serialization: `to_dict()`/`from_dict()` JSON artifact — no pickle,
  no joblib (not in environment).

## 4. Models (`behavior_model.py`)

Pure-Python (no sklearn/xgboost/joblib in the environment — see
limitations):

| Candidate | Type | Role |
| --- | --- | --- |
| `anomaly_baseline` | robust z-score distance to TRUSTED centroid (MAD scale) | unsupervised baseline; fit on TRUSTED train records only |
| `logistic_regression` | L2 logistic regression, full-batch GD | supervised baseline |

`train.CANDIDATES = ("anomaly_baseline", "logistic_regression")`.
Random Forest / XGBoost / Isolation Forest are **not implemented** —
requires an approved ML dependency decision (Core). The pipeline is
model-agnostic: any object implementing `fit/predict_proba_suspicious/
to_dict/from_dict` can be added.

## 5. Splitting, seeds, thresholds

- `split_records(records, seed)`: deterministic hash of `scenario_id`
  → ~70/15/15 train/validation/test; scenario groups never split.
- Preprocessing fit on train only; validation selects threshold +
  champion; test is unbiased final evaluation.
- Champion selection (`select_champion`): validation macro-F1 →
  PR-AUC → inference latency, deterministic.
- Default decision threshold 0.5, tunable on validation
  (`evaluate_candidate(threshold=...)`).

## 6. Evaluation (`evaluate.py`)

Accuracy, precision, recall, F1, macro-F1, balanced accuracy, per-class
metrics, confusion matrix, FPR, FNR, ROC-AUC (Mann-Whitney), PR-AUC
(average precision), inference latency (p50/mean/max ms), benchmark
record. Deterministic-gate false accept/reject is measured separately
(gate tests), not conflated with ML metrics.

## 7. Artifacts (`model_registry.py`)

```
models/c4/
  champion_model.json        # model weights + metadata + sha256
  preprocessing.json         # imputation/scaling/encoding params
  training_result.json       # split sizes, per-candidate metrics, champion justification
```

Adapted from the proposed joblib layout because joblib/pickle are not
dependencies; JSON artifacts are integrity-checked via embedded SHA-256
(`ModelArtifactError` on tamper/mismatch). Only artifacts produced by
`train.save_training_result`/`save_champion` are loadable — there is no
arbitrary-file loading path. A missing/invalid artifact → explicit
`MODEL_UNAVAILABLE` degraded quarantine, never silent trust.

## 8. Limitations (explicit)

- Synthetic fixture only → all reported metrics are **pipeline
  mechanics evidence, not model quality evidence**.
- No Random Forest/XGBoost/Isolation Forest (dependency approval needed).
- Pure-Python logistic regression is a baseline, not SOTA.
- No calibration analysis (scores are probabilities by construction of
  the link function, not empirically calibrated).
- Inference latency measured in-process; ESP32-side costs unmeasured.
