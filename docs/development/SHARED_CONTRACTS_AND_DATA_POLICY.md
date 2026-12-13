# Shared contracts, X/Y data governance and versioning

**Keep shared integration v1 intact until a reviewed change.** Existing `shared/contracts/` contains actual validation for telemetry, C1/C2/C3/C4, Golden Timeline, decisions, commands and alerts. Do not clone or redefine them independently inside components. `shared/enums/domain.py` freezes five modes and important label/status enums.

## Canonical IoT telemetry

- Each packet has packet_id, device_id, zone_id, schema_version, sequence_no/boot_id, observed_at, received_at, separate measurement entries (sensor_instance_id, calibrated value/raw ADC, unit, calibration_version), device health, transport RSSI/SNR/retries, non-secret security metadata and source_origin.
- UART/LoRa framing != gateway normalized JSON != DB rows != supervised training rows. Design compact transport frames, verify checksums/auth tags, then normalize at ingress.
- Unique installation records include zone, hub, device, pipe type, sensor instance, position/depth, calibration and time validity; any number of devices/zones. Two zones in the fixture are not a software limit.
- A missing reading is never `0`. Record missing/fault/stale and last-known timestamp separately. `observed_at`, `received_at`, `processed_at` represent different events.
- `PHYSICAL_DEMO`, `SYNTHETIC`, `EXTERNAL`, `SIMULATED` are currently defined SourceOrigin values; adding NBRO-specific provenance values requires versioned contract review, not arbitrary new enum values.

## Per-component X and independent Y

| Component | Causal X | Ground truth Y | Candidate and acceptance focus |
|---|---|---|---|
| C1 | Soil moisture target, time-series baseline/stuck/rates, rainfall windows/regime, fresh same-zone neighbors, health | `CLEAN`, `ANOMALY`, `VALID_EVENT` | XGBoost/RF/LightGBM + rules; preserve VALID_EVENT |
| C2 | applied mode/report deadline, gap, link health, neighbor/hub health, authenticated fresh backup, recent C1/C4 | `NORMAL`, `COMMUNICATION_FAILURE`, `HARDWARE_FAILURE`, `POSSIBLE_ZONE_DAMAGE` | deterministic monitor + RF/XGBoost diagnosis; physically verify recovery |
| C3-Sensors | historical environmental vectors, Δt/masks/ages, mode, C1/C2/C4/provenance | future actual environmental measurements over supported horizon | persistence/tree + GRU/Time-Aware GRU/GRU-D; per-horizon errors and intervals |
| C3-Risk | causal past evidence and **out-of-sample** future sensor forecasts | independently verified landslide event within horizon with censoring and spatial/temporal definition | simple baseline and calibrated hazard model where labels exist |
| C4-behavior | interval, latency, RSSI/SNR/retry, battery/current/reboots, packet and rolling features | behavioral trusted/suspicious or approved class map | deterministic hard gate + RF/XGBoost; optional Isolation Forest; never let ML override auth fail |

**One evidence foundation, task-specific datasets.** Different algorithms for one target must share evaluation origin/events/split boundaries. Store immutable data manifests and origin, label source, sensor calibration, feature schema, frozen splits, code version. No trained model artifact is accepted as champion until documented evaluation and staging compatibility.

## Versioned change request (required for shared schema modifications)

1. State need + affected contract, e.g., the existing `C3Forecast` v1 outputs one risk horizon and not a full future sensor timeline.
2. Draft parallel `v2` schema or backward-compatible adapter; include sample JSON, feature names/units, availability and timestamp semantics.
3. Get review from Core + C3 + any upstream/downstream owners.
4. Add contract tests, DB migration (new revision), converters, old-version support/rejection logic.
5. Merge shared contract PR before feature implementation PRs; pin release-manifest compatibility.

**Do not confuse** client display data (VPS), provisional exposure polygons, inferred C1 VALID_EVENT and actually observed landslide-event truth.
