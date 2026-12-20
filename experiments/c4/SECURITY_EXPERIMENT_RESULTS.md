# C4 — Security Experiment Results (H1–H17)

**Date:** 2026-12-19 · **Branch:** `C4_V2`
**Runner:** `experiments/c4/run_security_experiments.py` (executable, real pipeline)
**Environment:** Windows, Python 3.12, `.venv`; in-memory registry/replay;
behavioral model = deterministic stub (no approved real model).

All 17 experiments were **executed** against the real
`CryptographicGate` + `C4TrustService` + persistence code. No mocks of
security logic. Raw JSON output reproduced below.

| ID | Scenario | Expected | Actual | Result |
|---|---|---|---|---|
| H1 | Valid device + valid packet, normal behavior | TRUSTED/ACCEPT | TRUSTED/ACCEPT | PASS |
| H2 | Unknown device (valid CA cert, unregistered) | UNTRUSTED/REJECT | UNTRUSTED/REJECT (`CERTIFICATE_NOT_REGISTERED`) | PASS |
| H3 | Invalid signature | UNTRUSTED/REJECT | UNTRUSTED/REJECT (`SIGNATURE_INVALID`) | PASS |
| H4 | Revoked certificate | UNTRUSTED/REJECT | UNTRUSTED/REJECT (`CERTIFICATE_REVOKED`) | PASS |
| H5 | Expired certificate | UNTRUSTED/REJECT | UNTRUSTED/REJECT (`CERTIFICATE_EXPIRED`) | PASS |
| H6 | Modified signed payload | UNTRUSTED/REJECT | UNTRUSTED/REJECT (`SIGNATURE_INVALID`) | PASS |
| H7 | Stale packet (>300 s) | UNTRUSTED/REJECT | UNTRUSTED/REJECT (`STALE_PACKET`) | PASS |
| H8 | Future timestamp (>30 s skew) | UNTRUSTED/REJECT | UNTRUSTED/REJECT (`FUTURE_TIMESTAMP`) | PASS |
| H9 | Exact duplicate packet | idempotent duplicate | gate PASS + `DUPLICATE_RETRANSMISSION` | PASS |
| H10 | Same packet_id, modified content | REJECT | UNTRUSTED/REJECT (`REPLAY_PACKET_ID_CONFLICT`) | PASS |
| H11 | Repeated sequence number | REJECT | UNTRUSTED/REJECT (`REPLAY_SEQUENCE_REUSE`) | PASS |
| H12 | New legitimate boot session | accepted | TRUSTED/ACCEPT + `SESSION_RESET` | PASS |
| H13 | Suspicious behavior (stub p=0.9) | QUARANTINE | SUSPICIOUS/QUARANTINE | PASS |
| H14 | Model unavailable | QUARANTINE | SUSPICIOUS/QUARANTINE (`MODEL_UNAVAILABLE`) | PASS |
| H15 | Mandatory failure + normal-looking behavior | REJECT (ML cannot override) | UNTRUSTED/REJECT (`SIGNATURE_INVALID`) | PASS |
| H16 | Restart with persisted state | old sequence rejected | `REPLAY_SEQUENCE_REUSE` after restore | PASS |
| H17 | Evidence publication failure | propagate, never ACCEPT | RuntimeError propagated; no commit | PASS |

**Summary: 17/17 PASS** (executed 2026-12-19, runner exit code 0).

## Per-experiment detail

- **H9** evaluated at gate level: second identical submission returns
  `mandatory_security_pass=True` with `is_idempotent_duplicate=True` —
  the packet is valid but flagged; downstream dedup is the caller's
  transaction concern.
- **H12** `SESSION_RESET` reason code recorded; new `boot_id` legitimately
  restarts the sequence session while all other checks still apply.
- **H15** is the critical fail-closed proof: even with the behavioral
  stub reporting normal (p=0.1), a tampered zone claim produced
  UNTRUSTED/REJECT — the model never saw or influenced the decision.
- **H16** used `persistence.py` snapshot → fresh `DeviceRegistry` +
  `ReplayGuard` → restored state still rejected sequence reuse. This is
  the C4-owned store abstraction; the Postgres-backed store awaits the
  approved DB migration.
- **H17** publisher raised `RuntimeError("simulated evidence store
  failure")`; `assess_and_publish` propagated it — no assessment was
  returned and no evidence could be committed by the caller.

## Limitations

- Behavioral layer used an injected-probability stub, not the trained
  model — H13/H14 prove the *decision policy*, not detection quality.
- H16 verifies the snapshot/restore mechanism; multi-process concurrency
  and durable Postgres replay state are covered by unit tests + pending
  DB approval (DB_MIGRATION_PROPOSAL.md).
- H17 simulates failure at the publisher boundary; a real DB rollback
  test belongs to the Core integration test plan
  (CORE_API_INTEGRATION_HANDOVER.md §8, T2).
