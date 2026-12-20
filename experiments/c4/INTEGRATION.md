# C4 Integration, Evidence, Dashboard and ESP32 Plan

## 1. C1 / C2 / C3 / Golden Timeline integration

| Peer | Contract used | C4 obligation | Status |
| --- | --- | --- | --- |
| C1 credibility | `TelemetryPacket` / `SensorObservation` in, security-eligible data out | ACCEPTed packets carry trust provenance (`trust_label`, `c4_assessment_id` on Golden observations); REJECT/QUARANTINE never enter trusted observation history | IMPLEMENTED at contract level; downstream wiring owned by C1/Core |
| C2 silence diagnosis | `RecoveryContext` (freshness.py) for authorized historical/backup packets | Recovery packets still pass identity+signature+replay; freshness uses the validated recovery window, not a bypass | IMPLEMENTED (`AUTHORIZED_RECOVERY_REPLAY` path tested) |
| C3 risk forecasting | trust provenance preserved on accepted telemetry | C4 does not compute risk; rejected telemetry is excluded upstream | CONTRACT-READY |
| Golden Timeline | `C4TrustAssessment` → `GoldenObservation.trust_label` / `c4_assessment_id` | Assessment generated per packet with shared contract | IMPLEMENTED |

Idempotent retransmission (`DUPLICATE_RETRANSMISSION`) is distinguished
from replay attacks so legitimate retries are not punished; conflicting
packet-id reuse is rejected.

## 2. Database and evidence integration (Part 8)

**Implemented (component-owned):**

- `service.C4TrustService.assess_and_publish(raw, packet=..., session=...)`
  builds a `C4TrustAssessment`, converts it via Core's
  `apps.observability.publish.from_c4`, enriches it in
  `components/c4_trust/evidence.c4_security_event` (per-check results,
  certificate fingerprint/serial, payload SHA-256, replay/recovery flags,
  event category, provenance), and stages it with
  `apps.observability.write.append_evidence` inside the **caller's**
  transaction. Publication errors propagate → fail closed.
- Evidence contains no private keys, signatures, or certificate PEM.
- Rejected packets still produce audit evidence
  (`MANDATORY_SECURITY_FAILURE`) without entering trusted history.

**Proposals requiring Core approval (NOT implemented):**

1. **Persistent device registry / certificate lifecycle** — tables for
   devices (id, zone auth, enabled), certificate records (fingerprint,
   serial, status ACTIVE/REVOKED/SUPERSEDED, validity), with the current
   `DeviceRegistry` API as the interface. Needs Core migration.
2. **Durable replay state** — packet-id index + per-session sequence
   high-water marks, ideally atomic upsert keyed by
   `(device_id, boot_id)` / `packet_id`. Needs Core migration; current
   `ReplayGuard` is in-memory and resets on restart (development only).
3. **CRL/OCSP or short-lived cert alternative** — for revocation
   propagation latency in production.

Until approved: registry, revocation and replay state are **in-memory,
development-only** — a gateway restart forgets revocations and replay
windows. This is the main production-readiness gap.

## 3. Dashboard integration (Part 9)

Security Management dashboard (`web/shared/observability.js`,
Core-owned) reads `/api/v1/bootstrap/evidence/{page}` served by
`apps/api/bootstrap.py` → `apps/observability/read.py`. C4 evidence now
carries everything the page renders: routing outcome, trust scores,
reason codes, per-check detail, model/policy versions, provenance.

Status mapping already supported by the API contract:
`NO_DATA` / `NOT_ASSESSED` / `MODEL_UNAVAILABLE` (via
`processing_status`) / `SECURITY_FAILURE` are distinguishable; actual
zero-event states are reported as `NO_DATA`, not fabricated.

### Empty-zone HTTP 400 — root cause and fix proposal

**Confirmed cause (Core-owned files, NOT changed):**

- `web/shared/observability.js:5` initializes `filters.zone = ''` and
  line ~188 sets it from the zone input; `api.js` serializes filters via
  `URLSearchParams`, so requests send `zone=` (empty string).
- `apps/api/bootstrap.py:172-174` rejects any non-`None` zone that is
  empty or invalid → HTTP 400 "Invalid zone identifier".
- `apps/observability/read.py:192` has the same `not zone` rejection as
  defense-in-depth.

**Minimal fix proposal (for Core approval):**

- Backend (preferred, one-line semantics): in `bootstrap.py`, normalize
  before validation — `zone = zone or None` — so an empty parameter
  means "all zones". Optionally relax `read.py:192` identically.
- Frontend alternative: in `observability.js`, strip falsy filter values
  before `URLSearchParams` so `zone=` is never sent.

Either change is backward compatible; backend normalization also fixes
any other client that sends `zone=`. No C4 file is affected.

## 4. ESP32 / physical IoT plan (Part 11 — plan only, no hardware claims)

Target: ESP32-class device, ECDSA P-256 + SHA-256, X.509 v3 device certs.

- **Crypto**: Mbed TLS (ESP-IDF built-in) `mbedtls_ecdsa_*` with
  `MBEDTLS_ECP_DP_SECP256R1` + `mbedtls_sha256`; verify against the
  committed `GNXPKT1` interop vectors before deployment.
- **Key generation/provisioning**: device generates keypair on first
  boot (or during manufacturing), creates CSR equivalent, gateway
  operator runs `certificate_authority` issuance, cert flashed/provisioned
  to device. Private key in flash (software-protected) or
  ATECC608A/secure element **only if hardware requirements change** —
  not assumed.
- **Packet signing**: implement `GNXPKT1` encoder in C (fixed field
  order, big-endian, u16 strings, opt flags, f64 BE — all
  microcontroller-friendly); sign canonical bytes; base64-DER
  signature in the `c4pkt/1` JSON envelope.
- **Session/sequence**: persist `boot_id` + monotonic `sequence_no` in
  NVS; increment per packet; new boot_id on reboot.
- **Renewal/revocation**: renewal = new CSR → new cert → old fingerprint
  superseded; revocation propagates via registry (persistent store
  pending Core approval).
- **LoRa constraint**: send `certificate_id` (`sha256:` + 64 hex ≈ 71
  chars) not the full certificate; envelope stays small. Measure before
  finalizing MTU/airtime budget.
- **Security caveats to document in deployment guide**: software-protected
  ESP32 keys are extractable via flash/physical attack — weaker than a
  secure element; recommend secure boot + flash encryption; do NOT enable
  irreversible eFuses without explicit approval.
- **Required measurements (not yet performed — no hardware)**:
  ECDSA sign latency, gateway verify latency, packet size, base64/DER
  overhead, LoRa airtime, device RAM, power per signature.
- Firmware files are Core/IoT-owned — no changes made.

## 5. Running the complete C4 component

```powershell
# Tests
.venv\Scripts\python -m pytest -q tests/unit -k c4
.venv\Scripts\python -m pytest -q --tb=short
.venv\Scripts\python -m ruff check components/c4_trust

# End-to-end smoke: provision -> register -> sign -> assess -> publish
# (see tests/unit/test_c4_service.py::test_assess_and_publish_stages_evidence
#  for the canonical wiring)
```

Wiring sketch for an ingest path (component-owned caller):

```python
service = C4TrustService(gate, extractor, model=champion.model,
                         model_preprocessor=champion.preprocessor)
with session_factory() as session:
    assessment = service.assess_and_publish(
        raw_bytes, packet=telemetry_packet, session=session,
        expected_device_id=..., expected_zone=...,
    )
    session.commit()  # caller owns transaction boundary
    if assessment.routing_outcome is C4RoutingOutcome.ACCEPT:
        ...  # forward to C1/C2/C3/Golden
```

## 6. Remaining tasks before PP2 / final validation

1. Core approval: persistent registry + replay-state schema (proposal §2).
2. Core approval: empty-zone 400 fix (§3).
3. Core approval: ML dependency decision for RF/XGBoost/Isolation Forest
   (or accept pure-Python baselines).
4. Approved real dataset → rerun train/evaluate, publish real metrics.
5. Hardware validation on ESP32 (sign/verify latency, airtime, power).
6. Production CA key management (HSM/KMS, rotation, CRL/OCSP).
7. Wire `assess_and_publish` into the actual ingestion path (Core/Backend
   owned) and dashboard evidence queries against real C4 rows.
