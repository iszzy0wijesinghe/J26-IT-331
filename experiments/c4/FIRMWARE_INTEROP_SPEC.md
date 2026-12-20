# C4 — ESP32 / Firmware Interoperability Specification

**Status:** SPECIFICATION COMPLETE — physical hardware validation PENDING.
**Audience:** IoT/Core firmware owner implementing the device side.

This document specifies exactly what ESP32 firmware must implement to be
interoperable with the tested Python C4 gateway. The Python side is the
reference implementation; firmware must match it **byte-exactly**.

## 1. Scope

Firmware runs on ESP32 (approved target; no Raspberry Pi assumption).
It must: hold a provisioned device key + certificate, build telemetry
packets, canonicalize signed fields to `GNXPKT1`, sign with ECDSA
P-256/SHA-256, and emit the `c4pkt/1` JSON envelope for gateway transport
(LoRa → gateway). Gateway-side receipt metadata (`gateway.*`) is added
by the receiver and is **never** firmware's responsibility.

## 2. Cryptographic requirements

| Item | Requirement |
|---|---|
| Curve | NIST P-256 (secp256r1 / `prime256v1`) |
| Signature | ECDSA over SHA-256, **DER-encoded**, base64 in the envelope `signature` field |
| Certificate | X.509 v3 device certificate issued by the GeoNex C4 CA; public cert only on device trust chain — **private key never leaves the device** |
| Device binding | SAN URI `geonex:device:<device_id>` must equal the packet `device_id` |
| Key storage | Secure element / flash encryption / eFuse-backed key slot — production requirement; development may use RAM (documented risk) |
| RNG | Hardware RNG for `packet_id`/`boot_id` entropy |

## 3. Packet construction (all values device-generated)

| Field | Rule |
|---|---|
| `protocol_version` | constant `"c4pkt/1"` |
| `packet_id` | unique per packet, e.g. `<device_id>-<boot_id>-<seq:08d>` or UUID; ≤256 UTF-8 bytes |
| `device_id` | provisioned identity; must match certificate SAN binding |
| `zone_id` | provisioned authorized zone; must match server-side registry |
| `observed_at_ms` | i64 Unix epoch **milliseconds**, UTC, device RTC; plausibility bounds enforced gateway-side (2000–2100) |
| `boot_id` | regenerated on every boot; stable within a boot session |
| `sequence_no` | u64, **monotonic per boot_id**, starts at 1 (or 0 — gateway accepts any increasing sequence within a session); persisted across deep-sleep if feasible |
| `certificate_id` | `"sha256:"` + lowercase hex SHA-256 of the device certificate **DER** encoding |
| `signature_algorithm` | constant `"ECDSA-P256-SHA256"` |
| `message_type` | `"TELEMETRY"` |
| `measurements` | ≤64 entries; each requires `sensor_instance_id`, `sensor_type`, and `raw_value` or `value` (non-null) |
| `device_health` | optional fields only; unknown keys rejected gateway-side |

## 4. GNXPKT1 canonical encoding (byte-exact)

The signature input is **NOT** the JSON text — it is the canonical binary
encoding of `signed_fields`. Firmware must reproduce this exactly:

- Magic: ASCII `GNXPKT1` (7 bytes)
- All integers **big-endian**; strings = u16-BE length + UTF-8 bytes (≤256 B)
- Optional fields = u8 flag (0/1) + value when present
- Floats = IEEE-754 binary64 big-endian; **NaN/Inf forbidden**
- Fixed field order (order is the schema — no tags):
  `protocol_version, packet_id, device_id, zone_id, observed_at_ms(i64),
   boot_id, sequence_no(u64), certificate_id, signature_algorithm,
   message_type, measurements[u32 count + entries], device_health`
- Measurement entry order: `sensor_instance_id, sensor_type,
  channel(opt-str), raw_value(opt-f64), value(opt-f64), unit(opt-str),
  calibration_version(opt-str)`
- `device_health` order: `battery_voltage(opt-f64), supply_current(opt-f64),
  restart_count(opt-u64), sensor_read_error(opt-u8 0/1), sd_status(opt-str)`
- Limits: canonical ≤ 8192 bytes; JSON envelope ≤ 16384 bytes

Python reference: `components/c4_trust/packet_envelope.py`
(`encode_signed_fields`, `decode_signed_fields`).

## 5. Envelope format

```json
{
  "envelope_version": "c4pkt/1",
  "signature_algorithm": "ECDSA-P256-SHA256",
  "certificate_id": "sha256:<64 hex>",
  "signature": "<base64 DER>",
  "signed_fields": { ... },
  "gateway": null
}
```

- No duplicate JSON keys; no unknown keys (gateway rejects both).
- `gateway` may be omitted/null on the device; the gateway receiver fills
  `received_at`, `rssi_dbm`, `snr_db`, `retry_count`, `gateway_id`.
- JSON whitespace/key-order is irrelevant — signature covers canonical
  bytes only.

## 6. Interop test vectors (committed, public material only)

| File | Coverage |
|---|---|
| `tests/fixtures/c4/packet_vectors.json` | Full packet: 2 measurements, partial health fields |
| `tests/fixtures/c4/packet_vectors_edge.json` | Optional-field edge cases: channel, raw_value, calibration_version, sd_status, sensor_read_error=true, absent battery_voltage/restart_count |

Each vector contains: trusted root PEM, device certificate PEM, envelope,
`canonical_hex`, `payload_sha256`, expected identity fields.

**Firmware acceptance test:** for each vector, firmware-side canonical
encoding of `signed_fields` must equal `canonical_hex` byte-for-byte,
`SHA-256(canonical)` must equal `payload_sha256`, and the gateway must
return `verified=true` for the envelope.

Python-side verification: `tests/unit/test_c4_signature_verifier.py`
(`test_committed_interop_vector`, `test_interop_vector_canonical_bytes_match`,
`test_edge_case_interop_vector`).

## 7. Gateway-side behaviors firmware must tolerate

- **Freshness:** `observed_at` older than `max_age` (default 300 s) or
  >30 s in the future → REJECT. RTC discipline matters; firmware should
  re-sync time and treat unsynchronized clocks as a fault.
- **Replay:** same `packet_id`+payload = idempotent duplicate; same
  `packet_id` different payload = REJECT; `sequence_no` ≤ session
  high-water mark = REJECT; new `boot_id` = new session.
- **Retries:** transport retries MUST reuse the identical envelope
  (same packet_id, same signature) — never re-sign with a new sequence
  for the same telemetry sample, or retries look like replays/conflicts.
- **Certificate renewal:** on receipt of a new certificate, update
  `certificate_id` derivation and sign with the new key; old cert becomes
  SUPERSEDED gateway-side.
- **Revocation:** a REVOKED cert → all packets REJECT until renewed.

## 8. Failure handling

- Signing/RNG/cert failure → do not transmit; log locally; retry next
  cycle. Never transmit unsigned or partially-signed packets.
- Gateway unreachable → buffer bounded (document size); drop oldest;
  never fabricate timestamps or sequence resets.
- Deep sleep → preserve monotonic sequence across boots where possible;
  a `boot_id` change legitimately resets the session.

## 9. Explicit non-goals / pending

- No firmware code is included in this repository component; implementation
  belongs to the IoT/Core firmware track.
- Secure boot, flash encryption, OTA signing and key provisioning
  ceremony are deployment requirements documented in
  `HARDWARE_VALIDATION_PLAN.md` — not yet validated on hardware.
- LoRa payload fragmentation for the ≤16 KB envelope is a transport
  concern; typical telemetry packets are a few hundred bytes.
