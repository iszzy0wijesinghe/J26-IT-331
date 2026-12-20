# C4 — Behavioral ML Evaluation Report

**Date:** 2026-12-19 · **Branch:** `C4_V2` · **Status:** FUNCTIONAL VALIDATION ONLY

> **Honesty statement.** Every number below was measured on the bundled
> **SYNTHETIC** fixture (`generate_synthetic_records`). This validates
> pipeline mechanics — feature extraction, preprocessing, training,
> evaluation, artifact integrity, fail-closed inference — and says
> **nothing** about real-world landslide-device performance. No approved
> real dataset exists yet (see `ML_VALIDATION_PLAN.md`).

## 1. Dataset

| Property | Value |
|---|---|
| Source | `components/c4_trust/dataset_loader.py::generate_synthetic_records` |
| Origin label | `SYNTHETIC` (enforced by test `test_synthetic_records_are_labeled_synthetic`) |
| Size per run | 960 records (24 devices × 40 packets) |
| Class distribution (seed 42) | TRUSTED 680 (70.8%) / SUSPICIOUS 280 (29.2%) |
| Provenance | Programmatically generated; no physical device data |

## 2. Feature schema & leakage controls

- Schema `C4FS_BEHAVIORAL_V1`: 19 numeric + 1 categorical features,
  per-device rolling state, boot-aware, causal (no future fields, no
  retrospective scenario labels) — verified by
  `tests/unit/test_c4_behavioral_features.py`.
- Preprocessing (`FeaturePreprocessor`) is **fit on the train split
  only**; median imputation statistics never see validation/test data —
  enforced inside `train_pipeline` (`train.py:196`).
- Splits are **grouped by device/scenario** (`split_records`) to prevent
  near-duplicate leakage across splits.
- Train/runtime parity: the service transforms live features through the
  same persisted preprocessor artifact; artifact SHA-256 integrity is
  verified on load (`model_registry.py`); missing/corrupt artifacts →
  `MODEL_UNAVAILABLE` → QUARANTINE, never ACCEPT (tested in
  `test_c4_service.py`).

## 3. Models evaluated

| Candidate | Type | Dependencies |
|---|---|---|
| `anomaly_baseline` | Robust z-score anomaly detector, fit on TRUSTED train records only | none |
| `logistic_regression` | Pure-Python binary logistic regression | none |

Random Forest / XGBoost / Isolation Forest were **not** added: they need
scikit-learn/xgboost, which are not declared dependencies and require
Core approval (`pyproject.toml` change policy). The candidate interface
is model-agnostic for later addition.

## 4. Measured results (held-out test split, threshold 0.5)

| Seed | Champion | n | Accuracy | Balanced acc | Macro-F1 | Suspicious recall | FPR | FNR | ROC-AUC | PR-AUC |
|---|---|---|---|---|---|---|---|---|---|---|
| 42 | logistic_regression | 200 | 0.720 | 0.652 | 0.641 | 0.313 | 0.008 | 0.688 | 0.325 | 0.521 |
| 7 | logistic_regression | 200 | 0.745 | 0.685 | 0.685 | 0.388 | 0.017 | 0.612 | 0.774 | 0.741 |
| 123 | logistic_regression | 200 | 0.610 | 0.550 | 0.522 | 0.450 | 0.350 | 0.550 | 0.466 | 0.536 |

Seed 42 confusion matrix (test): SUSPICIOUS→SUSPICIOUS 25, →TRUSTED 55;
TRUSTED→SUSPICIOUS 1, →TRUSTED 119.

Split sizes varied by seed (grouped split): e.g. seed 42 → train 720 /
validation 40 / test 200. The seed-42 validation split was degenerate
(single-class), which is why ROC/PR-AUC are `None` for both candidates
there — reported as `null`, not fabricated.

## 5. Inference latency (Python, dev machine)

Champion `benchmark_inference`, seed 42: n=300 calls,
mean 0.0023 ms, p50 0.0024 ms, p95 0.0026 ms, max 0.0074 ms.
Test-split evaluation latency: mean 0.0042 ms, p95 0.0064 ms.
**These are host-CPU numbers for the pure-Python model — NOT ESP32
measurements.** Firmware feasibility is covered in
`HARDWARE_VALIDATION_PLAN.md`.

## 6. Interpretation — read before citing

- **High seed variance** (ROC-AUC 0.33–0.77) shows the synthetic fixture
  does not represent a stable, learnable behavioral distribution. This is
  expected: it exists to prove the pipeline runs end-to-end, not to
  demonstrate detection quality.
- Suspicious-class recall is poor on synthetic data (0.31–0.45). Under
  the fail-closed policy a missed anomaly still yields TRUSTED/ACCEPT —
  **this is the principal research risk** and the reason real-data
  validation is a hard gate before any operational claim.
- FPR is low on seeds 42/7 but degrades on 123 — threshold 0.5 was not
  tuned; threshold selection is part of the real-data plan.
- Champion selection worked mechanically (validation macro-F1 → PR-AUC →
  latency) but validation splits can be degenerate; the real-data plan
  requires stratified, leakage-checked splits with minimum class counts.

## 7. Required before any real-world claim

1. Approved dataset with provenance (collection procedure in
   `ML_VALIDATION_PLAN.md` §dataset requirements).
2. Re-run this exact pipeline; report the same metric table.
3. Threshold sweep on validation only; report FPR/FNR trade-off.
4. Per-scenario and per-device breakdowns; mode-change FPR analysis.
5. Reproducibility: fixed seed, artifact hashes, environment record.

## 8. Reproduce

```powershell
.\.venv\Scripts\python.exe -c "from components.c4_trust.dataset_loader import generate_synthetic_records; from components.c4_trust.train import train_pipeline; import json; r=train_pipeline(generate_synthetic_records(seed=42,n_devices=24,packets_per_device=40),seed=42); print(json.dumps(r.test_metrics['metrics'],indent=1))"
```

Artifacts can be persisted via `train.save_training_result(result, dir)`;
`save_champion` records model/preprocessor/metadata/evaluation JSON with
SHA-256 integrity.
