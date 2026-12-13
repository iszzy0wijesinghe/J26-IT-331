# Research training -> approved champion -> production (MLOps)

## Separate workflows, one GeoNex project

**Research/offline:** audit -> datasets/manifests -> leakage-safe splits -> baselines -> challengers -> validation/tuning -> independent locked final test -> metrics/ablation/calibration -> recommendation -> review. Track dataset/source/split/git SHA/runtime/model hash. Training runs can use dedicated machine/cloud and must not compete with live risk inference.

**Production/online:** approved artifact + exact feature/calibrator schema -> inference on eligible as-of evidence -> versioned predictions -> Decision Engine/safe control -> audit. Production never automatically modifies model weights based solely on new readings. Model champion approval is a controlled action, not normal dashboard CRUD.

## Tasks and candidate families

- C1: rules, robust stats, RF, XGBoost (first), LightGBM; evaluate VALID_EVENT false rejection and neighbor/rainfall ablations.
- C2: fixed timeout vs **mode-aware deterministic monitor**; RF (first) vs XGBoost diagnosis; recovery deterministic with independent Backup and SD provenance.
- C3 sensors: persistence/boosted tree, GRU, Time-Aware GRU, GRU-D; compare same origins/horizons and uncertainty coverage.
- C3 event risk: simple risk baseline vs calibrated discrete-time hazard (initial XGBoost), additional neural head if events sufficient. **Do not use C1 or synthetic event labels as independent landslide Y**.
- C4: mandatory fail-closed security (unchanged) with RF vs XGBoost behavioral; Isolation Forest optional anomaly challenger.

## Approved release manifest example (non-live)

```json
{
  "release_id": "proposed-not-deployed",
  "status": "DRAFT",
  "shared_schema_version": "review-required",
  "models": {
    "c1": null,
    "c2_diagnosis": null,
    "c3_sensor_forecast": null,
    "c3_event_risk": null,
    "c4_behavior": null
  },
  "calibration_versions": {},
  "decision_policy_version": null,
  "tested_at": null
}
```

Never populate a model as approved unless an actual artifact and validation report exist. To promote: explicit approver -> integration contract checks -> staging/shadow full replay -> system signoff -> atomic activate -> monitor -> rollback path. Keep the previous compatible bundle recoverable.
