# C4 ML Validation Plan — blocked on approved dataset

Status: **PLAN ONLY — no real-dataset results exist or are claimed.**
Current state: pipeline validated end-to-end on the labeled SYNTHETIC
fixture (`dataset_loader.generate_synthetic_records`), which exercises
mechanics only. Every metric below must be produced from the approved
dataset before any performance claim.

## 1. Dataset requirements (gate for starting)

An approved dataset must provide, per record:

- `features` conforming to `C4FS_BEHAVIORAL_V1` (or a documented schema
  migration path — see §3)
- `label` in {TRUSTED, SUSPICIOUS} per the approved C4 label spec
- `device_id`, `scenario_id` (or grouping key), `observed_at`,
  `packet_id`, `boot_id` where available
- `source_origin` marking physical vs simulated provenance

Plus documentation: source, collection method, physical-vs-synthetic
origin, security-scenario coverage, timestamp coverage, known
limitations, licensing/permission to use.

## 2. Validation procedure (once dataset approved)

1. **Ingest audit** — `load_dataset()`; report: record count, feature
   coverage, missing-value rates per feature, duplicate packet_ids,
   label distribution, device/scenario/mode distributions, timestamp
   range, provenance mix. Produce descriptive statistics BEFORE training
   (writes to `experiments/c4/` as `DATASET_AUDIT.md`).
2. **Leakage review** — verify no feature derives from labels, gate
   outcomes, or future observations; confirm `scenario_id` grouping
   prevents scenario-level leakage in splits.
3. **Split** — `split_records(seed=...)` scenario-grouped 70/15/15;
   document seed; keep split membership immutable (record list hash).
4. **Preprocessing** — fit on train only; apply to val/test; verify
   schema-version match.
5. **Training** — all `C4D` candidates (`anomaly_baseline`,
   `logistic_regression`, + approved additions if deps land); fixed
   seeds; record hyperparameters.
6. **Threshold selection** — on validation only; document chosen
   threshold and the FPR/FNR trade-off curve.
7. **Champion selection** — `select_champion` (val macro-F1 → PR-AUC →
   latency); record justification in `training_result.json`.
8. **Test evaluation** — `evaluate.classification_metrics` + latency +
   artifact size; save under `models/c4/` via `save_training_result`.
9. **Artifact integrity** — reload via `load_champion`, verify SHA-256,
   schema compatibility, inference smoke test.

## 3. Specific analyses required

- **Train/runtime feature compatibility**: features extracted online by
  `BehavioralFeatureExtractor` must equal offline-computed features for
  the same packet stream — add a parity test replaying dataset records
  through the extractor vs stored feature vectors.
- **False positives during legitimate mode changes**: evaluate FPR
  stratified by `operating_mode` transitions (IDLE→WARNING→EMERGENCY),
  adverse RF (low RSSI/SNR), and battery decline — genuine rainfall/
  risk-mode reporting must not be flagged.
- **False negatives**: per-scenario recall for each attack type present
  in the dataset.
- **Anomaly classification sanity**: `anomaly_baseline` scores should
  rank suspicious > trusted on validation (report PR-AUC, not just
  accuracy).
- **Threshold evaluation**: report metrics at the selected threshold AND
  the full precision/recall curve; justify the operating point.
- **Reproducibility**: same seed + same data → identical artifacts
  (hash compare); document Python/dependency versions.
- **Model versioning**: `model_version` string, schema version, training
  data hash recorded in `model_metadata`/`training_result.json`.

## 4. Comparisons to report (research requirement)

| Configuration | What it measures |
| --- | --- |
| Deterministic gate only | security false-accept/reject baseline (already covered by gate tests — extend to dataset packets if applicable) |
| Behavioral ML only (offline research baseline) | ML detection power WITHOUT gate — analysis only, never deployable |
| Combined gate + ML (production config) | final trust metrics; ML sees only gate-passed packets |

Do NOT deploy or recommend an ML-only configuration — it bypasses
mandatory controls.

## 5. Reporting rules

- Label every number with its dataset provenance; synthetic-fixture
  numbers are mechanics evidence only.
- Report per-class precision/recall/F1, macro-F1, balanced accuracy,
  confusion matrix, FPR, FNR, per-scenario recall, ROC-AUC, PR-AUC,
  inference latency (p50/mean/max), model artifact size.
- Separate deterministic-gate metrics from behavioral-ML metrics —
  never conflate.
- If dataset is partially physical, report physical-only and
  mixed-provenance results separately.

## 6. Current blockers

- No approved dataset in repository (audit: `BEHAVIORAL_ML.md` §1).
- ML dependency decision pending (pure-Python candidates only).
- Dataset must carry or permit computing `C4FS_BEHAVIORAL_V1` features —
  raw telemetry needs the same causal extractor applied offline.
