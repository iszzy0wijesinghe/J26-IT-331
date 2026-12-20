# C4 Security Model

## Threat model

GeoNex telemetry arrives at the gateway over LPWAN/field networks where
an attacker may:

- impersonate a registered device or inject packets for an unknown one;
- replay captured signed packets (identical or with modified fields);
- modify any device-controlled field (payload, timestamps, ids);
- use expired, revoked, superseded, wrong-zone or wrong-device
  certificates;
- present self-signed or rogue-CA certificates;
- exploit clock skew (stale or future-dated telemetry);
- behave anomalously while holding valid credentials (credential theft,
  firmware tampering, jamming patterns) — the behavioral layer's scope;
- flood/reorder packets, reuse packet ids, reset sessions illegitimately.

Out of scope (documented limitations): gateway host compromise, CA key
compromise, physical device extraction of software-protected keys,
insider attacks on the registry store, denial-of-service on the gateway
itself.

## Trust anchors

- Exactly one explicitly configured GeoNex root CA certificate
  (`CertificateValidator` is constructed with it). Devices and packets
  never supply trust anchors.
- The gateway path (`certificate_validator.py`,
  `signature_verifier.py`, `cryptographic_gate.py`) uses **public
  material only** — it cannot sign or issue.
- All CA private-key operations live in `certificate_authority.py`
  (provisioning). `write_private_key_pem` refuses paths inside the repo
  root; private keys are never logged, serialized into datasets,
  evidence, or test fixtures.

## Cryptographic mechanism

- ECDSA over NIST P-256 (secp256r1) with SHA-256, X.509 v3 certificates.
- Device identity bound via SAN URI `geonex:device:<device_id>`.
- Random certificate serials; SHA-256 fingerprint is the registry key
  and the `certificate_id` (`sha256:<hex>`) carried in packets.
- Key usage / extended key usage / basic constraints enforced by path
  validation; algorithm restrictions reject non-P-256/non-SHA-256.
- **No HMAC** is used anywhere for telemetry authentication.

## Certificate lifecycle

States: `ACTIVE` → `REVOKED` | `SUPERSEDED` (renewal). Disabled devices
are rejected regardless of certificate state. Renewal issues a new
certificate and supersedes the old; the old fingerprint stops being
accepted for new packets. All state transitions are auditable via
reason codes (`CERTIFICATE_REVOKED`, `CERTIFICATE_SUPERSEDED`,
`CERTIFICATE_EXPIRED`, `DEVICE_DISABLED`, ...).

Current limitation: registry and revocation state are **in-memory**
(development only). A persistent store is proposed in INTEGRATION.md and
requires Core-owned schema approval.

## Signed packet representation (`c4pkt/1`)

Transport: one UTF-8 JSON envelope, ≤ 16 384 bytes:

```json
{
  "envelope_version": "c4pkt/1",
  "signature_algorithm": "ECDSA-P256-SHA256",
  "certificate_id": "sha256:<64 lowercase hex>",
  "signature": "<base64 DER>",
  "signed_fields": { "...": "device-controlled fields" },
  "gateway": { "received_at": "...", "rssi_dbm": -70.0 }
}
```

Canonical signed bytes: `GNXPKT1` binary encoding — ASCII magic, then a
fixed-order field list (see `packet_envelope.py` docstring): big-endian
integers, u16-length-prefixed UTF-8 strings (≤256 B), u8 presence flags
for optionals, IEEE-754 binary64 big-endian floats (NaN/Inf rejected),
u32 measurement count (≤64), ≤ 8192 canonical bytes.

Rules: signature excluded from signed bytes; duplicate JSON keys,
unknown keys, missing mandatory fields, non-finite numbers, oversized
payloads → `PacketFormatError` → fail closed. `observed_at_ms` is
Unix epoch milliseconds UTC.

Cross-language note: the format is deliberately simple TLV-free fixed
order so ESP32 firmware (C) can reproduce it byte-for-byte; committed
interop vectors live under `tests/` fixtures (public material only).

## Freshness policy (`freshness.py`)

Trusted time = gateway UTC at evaluation. Device `observed_at` is
authenticated but device-claimed.

| Parameter | Proposed default | Meaning |
| --- | --- | --- |
| `max_age_seconds` | 300 s | max accepted packet age |
| `max_future_skew_seconds` | 30 s | tolerated device-clock lead |

Rejects: stale packets, future timestamps beyond skew, missing/invalid
timestamps. `RecoveryContext` (from the C2 recovery contract) allows an
authorized historical packet inside an explicitly validated
`[observed_not_before, observed_not_after]` window tied to a recovery
request id — never a blanket bypass. Invalid recovery contexts fail
closed.

## Replay protection (`replay_guard.py`)

Authenticated state only — invalid packets cannot advance it:

- **Packet-id index**: first-seen `payload_sha256` per packet id is
  recorded; identical retransmission → idempotent duplicate (still
  passes, flagged `DUPLICATE_RETRANSMISSION`); same id with different
  content → `REPLAY_PACKET_ID_CONFLICT` → REJECT.
- **Session sequence**: per `(device_id, boot_id)` last accepted
  sequence must strictly increase; reuse → `REPLAY_SEQUENCE_REUSE`.
- **Session reset**: a new `boot_id` legitimately restarts sequence at
  1 (`SESSION_RESET` reason, still evaluated fresh).
- Replay detection keys on device identity + session + sequence +
  packet id + payload hash — never on signature bytes.

State updates are atomic per evaluation. **Limitation**: in-memory;
durable replay storage across restarts is a Core-schema proposal
(INTEGRATION.md).

## Five mandatory checks — decision table

| # | Check | Establishes |
| --- | --- | --- |
| 1 | IDENTITY | registered, enabled, zone-authorized device; valid cert chain to trusted root; fingerprint/SAN/status match |
| 2 | AUTHENTICATION | ECDSA-P256-SHA256 signature valid under certified key |
| 3 | INTEGRITY | all device-controlled fields covered by the signature (same ECDSA operation) |
| 4 | FRESHNESS | device timestamp within policy window vs gateway UTC (or authorized recovery) |
| 5 | REPLAY | packet not previously accepted; sequence monotonic per session; no packet-id conflict |

All five must pass → eligible for behavioral evaluation. Checks are
ordered; skipped checks are reported `SKIPPED`, never claimed.
Reason codes follow the proposed convention (`UNKNOWN_DEVICE`,
`STALE_PACKET`, `REPLAY_DETECTED` family, `SECURITY_CHECKS_PASSED`,
`INTERNAL_VALIDATION_ERROR`, ...).

## Behavioral layer scope

Detects suspicious *behavior* among packets that already passed all
mandatory checks (e.g., statistically anomalous timing, RSSI, battery,
restart patterns). It cannot authenticate, cannot override a mandatory
failure, and its score is a suspicious-class probability — not a
cryptographic trust measure.
