# C4 Threat Model

Status: **implemented baseline** — every row maps to code that exists and
is tested in `components/c4_trust/` (225+ C4 tests). Only implemented
threats are claimed; see `SECURITY_MODEL.md` for the fuller narrative
and `SECURITY_EXPERIMENT_RESULTS.md` for executed negative tests.

## Assets protected

Device identity, telemetry integrity, freshness, sequence continuity,
sensor provenance, replay/audit records, model-input eligibility.
Mode/control commands are acknowledged but their cryptographic enforcement
is **not yet implemented** (guide §77 — deferred, see limitations).

## Trust anchors

- One explicitly configured GeoNex root CA (`CertificateValidator` is
  constructed with it; devices/packets never supply anchors).
- Device identity = X.509 device certificate bound to `device_id` +
  `zone_id` in the registry (`registry.py`, `certificate_validator.py`).
- Packet auth/integrity = ECDSA P-256 + SHA-256 over canonical GNXPKT1
  encoding (`packet_envelope.py`, `packet_signer.py`,
  `signature_verifier.py`).

## Threat register

| # | Threat | Asset | Adversary capability | Attack path | Observable evidence | Deterministic protection | ML-relevant evidence | Expected response | Limitations |
|---|--------|-------|---------------------|-------------|--------------------|--------------------------|---------------------|-------------------|-------------|
| T1 | Unknown/unregistered device | identity | send validly-formed packets for a device_id absent from registry | inject envelope with arbitrary device_id/cert | cert not in registry / device record missing | IDENTITY check FAIL → REJECT | none needed | REJECT + evidence | registry availability assumed |
| T2 | Disabled device | identity | use a provisioned-then-disabled device | valid signature, disabled flag | `DEVICE_DISABLED` | IDENTITY FAIL → REJECT | n/a | REJECT | — |
| T3 | Revoked/superseded/expired cert | identity | replay old cert or use revoked credential | certificate lifecycle state | `CERTIFICATE_REVOKED/EXPIRED/SUPERSEDED` | IDENTITY FAIL → REJECT | n/a | REJECT | clock quality for expiry |
| T4 | Wrong zone binding | provenance | send zone A telemetry claiming zone B path | zone_id mismatch vs server-authorized zone | `zone_id mismatch` (adapter) or ZONE_* reason | adapter + IDENTITY → REJECT/BLOCKED | path-consistency features (partial) | REJECT | zone authority source is Core config (pending) |
| T5 | Payload tampering | integrity | modify any signed field post-signing | alter measurements/ids/timestamps | ECDSA verify fails | AUTHENTICATION+INTEGRITY FAIL → REJECT | n/a | REJECT | — |
| T6 | Invalid/forged signature | authentication | sign with wrong key / self-signed cert | bad ECDSA sig or rogue CA | `SIGNATURE_INVALID`, cert chain fail | AUTHENTICATION FAIL → REJECT | n/a | REJECT | — |
| T7 | Stale packet | freshness | delay/resend old telemetry | old observed_at | `STALE_PACKET` | FRESHNESS FAIL → REJECT | interval anomalies (secondary) | REJECT | clock drift policy bounds |
| T8 | Future timestamp | freshness | forge ahead-dated packet | observed_at > now+skew | `FUTURE_TIMESTAMP` | FRESHNESS FAIL → REJECT | n/a | REJECT | skew window configurable |
| T9 | Unauthorized replay | replay | resend a previously valid packet | identical envelope re-submitted | duplicate packet_id+payload | REPLAY: idempotent ACCEPT (no re-delivery downstream) | duplicate frequency features | ACCEPT-duplicate, suppressed from C1 | — |
| T10 | Replay w/ modified payload or sequence reuse | replay | reuse packet_id/sequence with different content | conflicting resend | `REPLAY_SEQUENCE_REUSE` / packet-id conflict | REPLAY FAIL → REJECT | sequence-gap features | REJECT | — |
| T11 | Counter rollback / session abuse | replay | reset sequence without reboot | sequence decreases same boot_id | `REPLAY_SEQUENCE_REUSE` | REPLAY FAIL → REJECT | boot/session-change features | REJECT | legit reboot handled via new boot_id |
| T12 | Legitimate reboot | availability | device power-cycles | new boot_id, sequence restarts | new boot session | REPLAY accepts new session | restart_count features | ACCEPT (new session) | — |
| T13 | Authorized C2 recovery replay | availability | C2 requests historical range | old observed_at under valid current auth + RecoveryContext | `AUTHORIZED_RECOVERY_REPLAY` | FRESHNESS accepts w/ context; REPLAY provenance kept | n/a | ACCEPT with recovery flag | RecoveryContext wiring to C2 pending integration |
| T14 | Malformed envelope | integrity | send garbage/oversized JSON | unparsable or schema-violating bytes | PacketFormatError | parse fails before gate | n/a | FAILED (inbox audit row) | no packet_id → no evidence event (documented) |
| T15 | Behavioral anomaly w/ valid creds | behavior | compromised legit device / clone | statistically abnormal timing/size/health patterns | behavioral feature vector | gate PASSES (correctly — creds are valid) | behavioral model score | QUARANTINE (`SUSPICIOUS`/`MODEL_UNAVAILABLE`) | ML never overrides gate; synthetic-data quality unproven |
| T16 | Model unavailable | availability | model artifact missing/corrupt | inference path fails | `MODEL_UNAVAILABLE` | n/a | n/a | QUARANTINE (fail closed) | — |
| T17 | Gateway/host compromise, CA key theft, physical key extraction, DoS | platform | compromise infrastructure | — | — | **out of scope** | — | — | documented limitation |

## Non-negotiable invariant (verified by tests)

`mandatory_security_pass=False` ⇒ `routing_outcome=REJECT` always;
behavioral ML output cannot change it (`test_c4_service`,
`enforce_mandatory_security_override` contract validator).

## Deferred (honest gaps)

- Authenticated **command/control path** (guide §77): acknowledged,
  not implemented — no command envelope exists yet.
- Gateway-vs-host verification split (§78–79): all verification
  currently host-side in `components/c4_trust/`.
- RSSI/SNR/path features: schema supports optional fields; no live
  radio metadata source yet.

## Addendum — Steps 21–27 attack surface (GNXRCPT1, GNXOBX01, GNXLR01, forwarder, promotion)

| # | Threat | Asset | Adversary capability | Attack path | Observable evidence | Deterministic protection | ML-relevant evidence | Expected response | Limitations |
|---|--------|-------|---------------------|-------------|--------------------|--------------------------|---------------------|-------------------|-------------|
| T18 | Receipt forgery / wrong-key receipt | delivery integrity | inject a fake GNXRCPT1 downlink claiming ACCEPT | radio downlink or compromised gateway | signature under untrusted key_id / bad ECDSA | `c4_receipt_auth_verify` against provisioned trusted-key set only; unknown/revoked/expired key rejected | n/a | frame dropped, outbox retries | device trusts only enrolled gateway keys; key compromise is T17/platform |
| T19 | Receipt replay / cross-packet confusion | delivery integrity | replay an old valid receipt for a different packet | resend captured GNXRCPT1 | `wire_sha256` binds receipt to exact transmitted bytes; packet_id+attempt correlation via in-flight outbox head | mismatch -> receipt rejected, attempt stays in-flight | n/a | retry until expiry | receipts are single-disposition; backend re-issues per staging_id |
| T20 | Outbox snapshot tampering (GNXOBX01) | queue integrity | flash a corrupted/forged snapshot to resurrect or drop packets | modify NVS/blob store | magic/version/geometry checks + fail-closed CORRUPT/MISMATCH | `c4_outbox_load` refuses partial restore; queue starts empty | n/a | degraded to empty queue, packets re-sign on resubmit | snapshot is integrity-checked but NOT encrypted — confidentiality of queued telemetry in flash is a documented gap |
| T21 | GNXLR01 fragment attacks | link integrity | inject fragments: bad CRC, wrong geometry, cross-message mixing, slot exhaustion | radio uplink/downlink | per-frame CRC-32, declared-geometry checks, (message_id,direction) slot binding, distinct-index bitmap | `c4_lora` rejects BAD_FRAME/DUPLICATE/TOO_LARGE/BUSY; incomplete never delivered | n/a | fragments dropped; upper-layer retransmission | no link-layer ACK; radio driver absence means airtime/rate limits unenforced until hardware lands |
| T22 | Gateway forwarder abuse | backend capacity | flood staging endpoint via many radio addresses or mutated bytes | repeated forward() calls | per-(address,sha256) dedup, `max_pending` bound, backend rate limiter + capacity guard | REJECTED before POST when table full; backend 429/503 surfaced | n/a | drop + device outbox retry | gateway credential scope is binding-level, not per-device — a compromised gateway can stage for its whole binding (documented) |
| T23 | Model promotion tampering | trust engine | swap champion artifact or widen origin scope | replace model files / edit metadata | pinned bundle sha256 + `production_approved` flag + dataset-audit origin ⊆ deployment allowlist | `load_operational_runtime_model` fails closed on any mismatch | n/a | worker refuses to start / record fails closed | promotion is an operator act; no HSM/root-of-trust for the pin yet |
| T24 | Provisioning channel interception | device identity | MITM device enrollment (CSR/cert issuance) | intercept provisioning session | provisioning runs over the trusted channel defined by Core; pin check (`expected_sha256`) binds restored cert | `c4_provision_restore` fails closed on pin/key mismatch | n/a | node idles unprovisioned | physical provisioning channel (UART/SECURE-BOOT) is hardware-pending |

## Addendum validation

- GNXLR01 adversarial cases: `shape` (same message_id + conflicting
  geometry rejected, original partial survives), `busy` (slot
  exhaustion fails closed), plus existing loss/reorder/corrupt/oversize.
- Forwarder adversarial cases: `test_pending_table_flood_fails_closed`,
  `test_dedup_is_scoped_per_radio_address`.
- Receipt/operational-model adversarial coverage lives in
  `test_c4_receipt_interop.py`, `test_c4_gateway_receipt.py`,
  `test_c4_operational_model.py` (tampered metadata, fingerprint
  mismatch, allowlist violations).
