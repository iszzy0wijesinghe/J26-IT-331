# C4 Trust Label Specification

Status: **implemented** — labels are frozen shared enums; this document
maps them to actual runtime behavior. Do not redefine enums; this spec
describes what the code does.

## Labels (shared enums — frozen)

`shared/enums.py`: `C4TrustLabel` = `TRUSTED | SUSPICIOUS | UNTRUSTED`;
`C4RoutingOutcome` = `ACCEPT | QUARANTINE | REJECT`.

## Label semantics as implemented

### TRUSTED → routing ACCEPT
- All five mandatory checks PASS (IDENTITY, AUTHENTICATION, INTEGRITY,
  FRESHNESS, REPLAY — `cryptographic_gate.py`).
- Behavioral model (if present) scores below threshold, OR model absent
  is NOT this case (see below).
- `reason_codes` includes `SECURITY_CHECKS_PASSED`.
- Idempotent retransmissions also return TRUSTED/ACCEPT with
  `DUPLICATE_RETRANSMISSION` — they are re-confirmations, not new
  deliveries (ingest suppresses downstream re-delivery).

### SUSPICIOUS → routing QUARANTINE
- Mandatory checks PASS but behavioral evidence is abnormal:
  `behavioural_score >= threshold` → `SUSPICIOUS`.
- OR `processing_status = MODEL_UNAVAILABLE` (model missing/corrupt):
  fail-closed quarantine with `MODEL_UNAVAILABLE` reason — security is
  not bypassed, behavioral layer is honestly marked unavailable.

### UNTRUSTED → routing REJECT (mandatory)
- Any mandatory check FAIL → `mandatory_security_pass=False` →
  `UNTRUSTED` + `REJECT`. Contract-enforced
  (`C4TrustAssessment.enforce_mandatory_security_override`).
- Includes: unknown/disabled/revoked/expired cert, bad signature,
  tampered payload, stale/future timestamp, replay/sequence abuse,
  adapter binding mismatch (device/zone), parse-level rejection
  evidence (`PRE_ASSESSMENT_REJECTION`).

## Reason codes (machine-readable, always present)

Gate-level: `SECURITY_CHECKS_PASSED`, `DUPLICATE_RETRANSMISSION`,
`AUTHORIZED_RECOVERY_REPLAY`, plus per-check codes
(`STALE_PACKET`, `FUTURE_TIMESTAMP`, `SIGNATURE_INVALID`,
`REPLAY_SEQUENCE_REUSE`, `DEVICE_DISABLED`, `CERTIFICATE_*`,
`DEVICE_*`, `ZONE_*`, `MISSING_*`, `UNSUPPORTED_*`, `MALFORMED_*`,
`INTERNAL_VALIDATION_ERROR`).
Service-level: `MODEL_UNAVAILABLE`, behavioral suspicion codes.

## What labels do NOT mean

- TRUSTED ≠ environmentally correct measurement (that is C1's job).
- SUSPICIOUS ≠ proven attack — it means "hold for caution/quarantine".
- No single unexplained float decides the outcome: `trust_score` /
  `behavioural_score` are diagnostics; routing comes from the gate +
  policy, never from ML alone.

## Binary mapping for experiments (explicit, per guide §46)

`label_untrusted_binary`: `UNTRUSTED → 1`; `TRUSTED` and `SUSPICIOUS`
→ `0` **for the security-gate target** (mandatory failure detection).
For behavioral-model experiments the target is `TRUSTED/SUSPICIOUS`
from `dataset_loader.py` (`VALID_LABELS`), kept separate — never merged
silently across experiments.
