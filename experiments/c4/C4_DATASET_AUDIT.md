# C4 Dataset Audit

Scope: the ONLY dataset currently available to C4 is the synthetic
generator `components/c4_trust/dataset_loader.py::
generate_synthetic_records` plus any hand-authored JSONL/CSV loaded via
`load_dataset`. **No approved real-world `C4_Trust.csv` exists in this
repository** — that is a hard blocker for any real-data ML claim
(guide §29–31, §120).

## Generator audit (`generate_synthetic_records`)

| Check (guide §30) | Finding |
|---|---|
| Target-generation logic | Label chosen per-device up front (`suspicious_fraction`); suspicious devices emit erratic intervals/RSSI/retries ~30% of packets, else normal. Labels are rule-generated, not measured. |
| Security-field leakage | **None** — features are purely behavioral (intervals, RSSI/SNR, retries, restarts, sensor errors, battery); no signature/auth/replay fields are inputs. Deterministic gate results never enter the feature vector. Good — matches guide §32 separation. |
| Scenario duplication | One `scenario_id` per device-role (`scenario-SYN-DEV-XX-attack|normal`); `split_records` groups by `scenario_id` → no scenario crosses train/val/test. |
| Device-ID shortcut | `device_id` is stored on the record but **excluded from the feature vector** (`behavioral_features.py` schema `C4FS_BEHAVIORAL_V1`). Device identity is metadata, not an ML feature — guide §50 satisfied. |
| Attack-template leakage | Single simple template (erratic bursts); held out only by scenario grouping, not by template family. Weakness: all "attacks" share one pattern — generalization to unseen attack types is NOT demonstrated. |
| Time leakage | `observed_at` ordered; rolling features computed causally within record stream. Split is group-based, not time-based — acceptable for synthetic, would need time-aware split for physical data (guide §51). |
| Class balance | `suspicious_fraction` configurable (default 0.25); per-device all-suspicious-or-normal → scenario-level imbalance possible. |
| Synthetic/physical origin | Explicitly `SYNTHETIC`; `source_origin` tracked separately in evidence. Never mixed with physical claims. |
| Feature availability | RSSI/SNR/retries/restarts/sensor-error/battery — all optional-tolerant (`_f` returns None → preprocessor handles). |

## Leakage verdict

- **No deterministic-target shortcut**: the label is not derivable from
  any single feature deterministically; suspicious packets only *tend*
  to have extreme values (30% of the time the suspicious device emits
  normal-looking packets too — deliberate overlap).
- **Real leakage risk that remains**: attack template is trivially
  separable (interval_jitter up to 900s vs normal ~±15s) → high
  separability inflates metrics; results prove pipeline mechanics only.
- Confirmed by `ML_EVALUATION_REPORT.md`: synthetic ROC-AUC ranged
  0.33–0.77 across seeds — honest, unproven detection quality.

## Required before any real-data claim

1. Approved `C4_Trust.csv` (or equivalent) with provenance + license.
2. Re-run this audit on the real file: label rule, leakage, class
   balance, scenario/device grouping, time-aware split.
3. Versioned split manifest + artifact SHA-256 (partially implemented
   via `model_registry.py` / `train.py` metadata).
4. Report per guide §59–62: deterministic vs behavioral metrics
   separately, per-class P/R/F1, calibration if scores are fused.

## Current honest status

Dataset = **SYNTHETIC, pipeline-validation only**. Champion model
(logistic regression on synthetic data) is a mechanics proof, not a
deployment model. XGBoost/Isolation Forest candidates are blocked on
undeclared third-party dependencies (`train.py` documents this).
