# C4 Hardware Validation Plan — ESP32 / LoRa

Status: **PLAN ONLY — no physical testing performed or claimed.**
Blocked on: ESP32 devices, LoRa gateway/link, provisioning access.
Design reference: `INTEGRATION.md` §4; crypto spec: `SECURITY_MODEL.md`.

## 1. Scope

Validate the device-side half of C4 end-to-end on real hardware:
provisioning → key/cert lifecycle → signed telemetry → gateway
verification → replay/freshness → behavioral scoring → evidence.

## 2. Test environment

- ESP32 devkit(s) running ESP-IDF + Mbed TLS
  (`mbedtls_ecdsa_*`, `MBEDTLS_ECP_DP_SECP256R1`, SHA-256).
- LoRa link (or wired UART fallback for bench testing — document which).
- GeoNex gateway host running `components/c4_trust` service stack.
- Python `DeviceSimulator` retained as reference implementation for
  differential testing.

## 3. Test matrix

| # | Scenario | Expected result |
| --- | --- | --- |
| H1 | First-boot keygen + CSR + issuance + registration | cert ACTIVE, device can sign |
| H2 | Valid signed telemetry packet | all 5 checks PASS → behavioral → ACCEPT (normal behavior) |
| H3 | Tampered measurement field | INTEGRITY/AUTH FAIL → REJECT + evidence |
| H4 | Replay identical packet | idempotent duplicate, still ACCEPT, flagged |
| H5 | Replay with modified field (re-signed by attacker key or stale sig) | SIGNATURE_INVALID or REPLAY conflict → REJECT |
| H6 | Sequence reuse / out-of-order | REPLAY_SEQUENCE_REUSE → REJECT |
| H7 | Device reboot (new boot_id, seq restart) | SESSION_RESET accepted legitimately |
| H8 | Stale packet (> max_age) | STALE_PACKET → REJECT |
| H9 | Future timestamp (> skew) | FUTURE_TIMESTAMP → REJECT |
| H10 | Revoked certificate | CERTIFICATE_REVOKED → REJECT |
| H11 | Renewed certificate (old packet w/ old cert id) | CERTIFICATE_SUPERSEDED → REJECT; new cert ACCEPT |
| H12 | Disabled device | DEVICE_DISABLED → REJECT |
| H13 | Wrong-zone packet | ZONE_NOT_AUTHORIZED → REJECT |
| H14 | Behavioral anomaly (erratic interval/RSSI while valid creds) | gate PASS + suspicious → QUARANTINE |
| H15 | Model unavailable on gateway | QUARANTINE + MODEL_UNAVAILABLE (fail closed) |
| H16 | Power-loss mid-session → reboot | state consistent; no false replay flags |
| H17 | LoRa packet loss + legit retransmission | duplicate handled idempotently |

## 4. Interop verification (critical)

- Firmware `GNXPKT1` encoder must produce **byte-identical** canonical
  bytes to `packet_envelope.encode_signed_fields` — verify against the
  committed `tests/fixtures/c4/packet_vectors.json` vectors (public
  material only).
- Python verifier must accept firmware signatures and vice versa
  (sign in C → verify in Python; sign in Python simulator → verify on
  gateway path).
- Edge cases: optional-field presence flags, measurement count=0,
  max-size payload (≤8192 canonical / ≤16384 envelope), non-ASCII
  strings (UTF-8, u16 length prefix).

## 5. Measurements to record (no claims until measured)

| Metric | Method |
| --- | --- |
| ECDSA sign latency (ESP32) | GPIO/timestamp around `mbedtls_ecdsa_sign` |
| Gateway verify latency | time `signature_verifier.verify` per packet |
| Signed packet size | envelope bytes on air |
| Signature overhead | DER sig bytes + base64 inflation |
| LoRa airtime | SF/BW config → bytes → airtime formula/log |
| Device RAM peak | heap stats during sign |
| Energy per signature | current trace or Coulomb counter |
| End-to-end latency | device send → evidence row committed |

## 6. Security validation on hardware

- Flash readback attempt → confirm private key not extractable via
  normal means (document residual risk: software keys ARE extractable
  with physical/debug access — state this honestly).
- Secure boot + flash encryption status — document enabled/disabled;
  irreversible eFuses NOT enabled without explicit approval.
- cert-id-only transport (no full cert per packet) — verify size budget.
- Replay across gateway restart — validates DB persistence proposal.

## 7. Pass criteria

- All H1–H17 produce the expected trust label + routing + reason codes.
- Interop vectors verify byte-exact on both sides.
- No private key material in flash dumps, logs, UART output, or evidence.
- Measured latency/size/airtime within LoRa budget (thresholds set with
  hardware team once link budget is known).
- Evidence rows for every assessed packet; rejected packets absent from
  trusted observation history.

## 8. Blockers / dependencies

- Physical ESP32 devices + LoRa gateway (or approved bench rig).
- Firmware development is Core/IoT-owned — C4 supplies spec + vectors.
- DB persistence (replay/registry) improves H16 realism — can run
  in-memory for bench, must rerun post-migration.
- No ATECC608A assumed; if added later, secure-element path is a
  separate work item.
