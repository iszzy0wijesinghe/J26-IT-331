# GeoNex C4 Physical Telemetry Collection Procedure

## 1. Objective

Collect genuine device behavioral observations for independent
evaluation of the C4 behavioral trust model.

## 2. Current implementation status

- Cryptographic security gate implemented.
- Firmware interoperability software implemented.
- Shared behavioral feature extraction implemented.
- Independent research capture collector implemented.
- Capture storage and integrity manifests implemented.
- Controlled simulation labelling implemented.
- JSONL and CSV export implemented.
- Simulation capture experiment: 60 observations from six devices.
- Latest C4 regression: 414 unit and 101 integration tests passed.
- Offline signed capture entry point implemented and tested with simulated inputs.
- Physical hardware validation remains pending.
- Production approval has not been granted.

## 3. Required hardware inputs

- Physical ESP32 device or authorized telemetry signing hub.
- Actual firmware-generated signed telemetry envelope.
- Independently provisioned device certificate.
- Trusted research certificate authority.
- Authoritative device and monitoring zone binding.
- Gateway receive timestamps and available radio measurements.
- Firmware version and hardware revision.

Never export device private keys or authentication secrets.

## 4. Collection workflow

1. Register the authorized research device and certificate.
2. Establish the collection run and experiment schedule.
3. Record actual gateway receive timestamps.
4. Verify identity, cryptographic signature, freshness and replay state.
5. Exclude invalid and duplicate packets from behavioral collection.
6. Extract features with the existing C4 feature extractor.
7. Preserve the chronological feature history within the collection run.
8. Record operating mode and expected reporting interval.
9. Save unlabelled observations and their SHA-256 manifest.
10. Preserve independent evidence of the physical experiment.
11. Review and assign research labels using documented evidence.
12. Export and audit eligible labelled datasets.

## 5. Controlled experiment scenarios

| Scenario | Intended observation |
|---|---|
| Normal reporting | Stable expected packet interval |
| Operating mode transition | Legitimate reporting interval change |
| Controlled burst | Unexpected rapid reporting |
| Communication degradation | Changing RSSI, SNR or retry counts |
| Restart | Boot session and device health changes |
| Delayed reporting | Timing and gap changes |
| Duplicate transmission | Replay and duplicate handling |
| Invalid signature | Mandatory security rejection |

A communication fault or legitimate mode transition is not automatically
evidence of a malicious device.

## 6. Research data provenance

Use PHYSICAL_DEMO only for authorized physical collection sessions.

The origin declaration and file hashes alone do not establish genuine
physical-device provenance.

Record the following independent evidence:

- Device identity and hardware revision.
- Firmware Git commit or version.
- Certificate fingerprint.
- Collection operator and collection date.
- Experiment scenario and operating mode.
- Original capture reference.
- Observed experimental events and label justification.

Keep simulated and physical records separate.

## 7. Labelling rules

Initially collected observations must remain unlabelled.

Do not use the current ML model predictions as ground truth.

Do not interpret successful cryptographic verification as evidence
that device behavior is normal.

The existing simulated labelling module must not label physical data.

Physical labels require independent review and documented evidence.

## 8. ML evaluation requirements

- Preserve the existing frozen research model.
- Audit the physical dataset before evaluation.
- Separate devices and related scenarios across dataset partitions.
- Avoid training and test leakage.
- Evaluate false positive and false negative rates.
- Evaluate performance across operating modes and devices.
- Select thresholds using validation data rather than final test data.
- Keep the final holdout independent of model development.
- Require a separate review before approving operational use.

The small 60-record simulated capture is a functional software
experiment, not a substitute for a physical research dataset.

## 9. Integration boundaries

- Do not modify C1, C2 or C3.
- Research capture does not deliver telemetry to C1.
- Do not create artificial C1 processing acknowledgements.
- Do not enable simulated research models for physical production routing.
- Keep the local research database separate from production infrastructure.

## 10. Current limitations

- No independent physical-device signatures have been validated.
- Physical telemetry provenance has not been established.
- Continuous physical telemetry collection is not yet connected.
- Physical dataset labelling and model evaluation remain pending.
- Actual C1 integration remains dependent on the C1 developer.

Physical hardware verified: False

Production approved: False

## 11. Offline signed capture CLI

### Implementation

- components/c4_trust/research_capture_runner.py
- components/c4_trust/research_capture_cli.py

The CLI processes bounded signed research batches without
PostgreSQL, ML inference or C1 processing.

### Trusted configuration fields

File: config.json

- schema_version: c4-research-collection/1.0
- collection_run_id
- source_origin
- trusted_root_pem
- bindings

Each binding contains:

- binding_id
- device_id
- zone_id
- device_certificate_pem

The configuration must come from an independently trusted
device provisioning process.

Never export or include device private keys.

### Capture file fields

File: capture.jsonl

Each JSONL observation contains:

- binding_id
- received_at
- operating_mode
- expected_interval_seconds
- scenario_id
- raw_envelope_base64

Preserve the original signed envelope bytes in Base64 format.
Use trusted gateway receive timestamps and chronological order.

### CLI arguments

- --config: trusted collection configuration
- --capture: signed telemetry input file
- --output: new result directory
- --config-sha256: independently recorded configuration hash
- --capture-sha256: independently recorded capture hash

Use the following command to inspect the CLI:

    python -m components.c4_trust.research_capture_cli --help

### Output files

- observations.jsonl
- manifest.json
- runner_report.json

If all packets are rejected, only the runner report is produced.

### Exit codes

- 0: At least one observation collected.
- 1: No eligible observations collected.
- 2: Input or supported processing error.

Always inspect rejection and duplicate counts separately.

### Verified simulated demonstration

- Submitted: 12
- Collected: 10
- Duplicates excluded: 1
- Invalid signatures rejected: 1
- ML inference used: False
- Source origin: SIMULATED
- Physical hardware verified: False
- Production approved: False

Local demonstration directory:

    data/captures/c4/cli_demo_v1/

### Limitations

- Replay detection is isolated within each collection batch.
- The trusted registry configuration is a research snapshot.
- Current certificate revocation requires independent confirmation.
- File hashes alone do not establish physical-device authenticity.
- Physical research labels require independently reviewed evidence.
- This tool is not a live production ingestion service.
- Actual physical hardware validation remains pending.

### Final software regression checkpoint

- Unit tests: 414 passed.
- Integration tests: 101 passed.
- Total: 515 passed.
- Failed tests: 0.

Physical hardware verified: False

Production approved: False
