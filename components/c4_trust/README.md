# C4 — Fail-Closed Telemetry Trust and Behavioral Security

Two-layer telemetry trust for GeoNex: a deterministic cryptographic gate
(ECDSA P-256 + X.509) followed by a behavioral ML layer that can only
narrow trust, never override a mandatory security failure.

## Module map

| Module | Responsibility |
| --- | --- |
| `certificate_authority.py` | Dev-side GeoNex CA: root key/cert, device keys, CSR create/verify, authorized issuance. Private keys never leave this provisioning path. |
| `registry.py` | In-memory device registry: devices, zone authorization, certificate records (ACTIVE/REVOKED/SUPERSEDED), renewal, fingerprints. No private keys. |
| `certificate_validator.py` | X.509 path validation against the configured trusted root + registry status/zone/device checks. Fail-closed `ValidationResult`. |
| `packet_envelope.py` | `c4pkt/1` JSON envelope + `GNXPKT1` deterministic binary canonical encoding. Strict parsing, duplicate-key rejection, size limits. |
| `packet_signer.py` | Device-side signing (Python simulator) over canonical bytes; DER ECDSA, base64 transport. |
| `signature_verifier.py` | Gateway-side: registry lookup by `sha256:` cert id, certificate validation, ECDSA verify. Structured reason codes. |
| `freshness.py` | Device-timestamp vs trusted gateway UTC; configurable max age / future skew; C2 recovery context support. |
| `replay_guard.py` | Authenticated replay protection: packet-id index, per-session sequence monotonicity, idempotent retransmission, packet-id conflict, session reset. |
| `cryptographic_gate.py` | Five mandatory checks (identity, authentication, integrity, freshness, replay) → `GateResult`. Any failure → UNTRUSTED/REJECT. |
| `behavioral_features.py` | Versioned (`C4FS_BEHAVIORAL_V1`) causal feature extraction with per-device rolling state. |
| `preprocessing.py` | Numeric imputation (train-fit medians), z-score scaling, categorical encoding, schema-version enforcement, JSON-serializable artifact. |
| `behavior_model.py` | Pure-Python models: logistic regression (mini-batch GD) and robust z-score anomaly baseline. JSON artifacts with integrity hash. |
| `dataset_loader.py` | JSONL dataset loading + labeled SYNTHETIC fixture generator for functional validation only. |
| `evaluate.py` | Accuracy, precision/recall/F1, macro-F1, balanced accuracy, confusion matrix, FPR/FNR, ROC-AUC, PR-AUC, latency. |
| `model_registry.py` | Champion artifact save/load under `models/c4/` with SHA-256 integrity verification. |
| `train.py` | Reproducible pipeline: grouped scenario-aware split → preprocessing fit on train → candidate training → validation selection → test evaluation → artifact save. |
| `service.py` | `C4TrustService`: gate + behavioral inference → shared `C4TrustAssessment`; `assess_and_publish` stages evidence via Core's adapter. |
| `evidence.py` | Component-owned evidence builder extending `from_c4` with per-check results, cert fingerprint/serial, payload hash, replay/recovery flags. |

## Decision policy (fail closed)

| Mandatory gate | Behavioral model | Trust label | Routing |
| --- | --- | --- | --- |
| FAIL | any | UNTRUSTED | REJECT |
| PASS | normal | TRUSTED | ACCEPT |
| PASS | suspicious | SUSPICIOUS | QUARANTINE |
| PASS | unavailable/error | SUSPICIOUS | QUARANTINE (`MODEL_UNAVAILABLE`) |

`trust_score`/`behavioural_score` = model suspicious-class probability in
[0,1]. It is NOT a cryptographic strength measure.

## Quick start

```powershell
# Run all C4 unit tests
.venv\Scripts\python -m pytest -q tests/unit -k c4

# Lint
.venv\Scripts\python -m ruff check components/c4_trust

# Train/evaluate the pipeline on the labeled synthetic fixture
.venv\Scripts\python -c "from components.c4_trust.train import train_pipeline; from components.c4_trust.dataset_loader import generate_synthetic_records; import json; r = generate_synthetic_records(seed=11); res = train_pipeline(r, seed=42); print(json.dumps(res.test_metrics, indent=2))"
```

See `experiments/c4/` for the architecture, security model, behavioral ML
specification, dataset audit, integration guide (C1/C2/C3/Golden, evidence,
dashboard) and the ESP32 device plan.
