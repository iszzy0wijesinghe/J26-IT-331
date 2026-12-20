# C4 — Hardware Validation Report

**Date:** 2026-12-19 · **Branch:** `C4_V2` · **Status:** AWAITING HARDWARE

## 1. What exists today (software-verified)

- Complete Python reference implementation of the device side:
  `DeviceSimulator` + `PacketSigner` produce spec-conformant signed
  envelopes (development stand-in, NOT hardware).
- Two committed public interop vectors with byte-exact `canonical_hex`
  and `payload_sha256` for firmware conformance testing
  (`tests/fixtures/c4/packet_vectors*.json`).
- Gateway-side verification of those vectors passes in CI
  (`test_c4_signature_verifier.py`).
- Full firmware interop specification: `FIRMWARE_INTEROP_SPEC.md`.
- Test plan H1–H17 with hardware-relevant cases:
  `HARDWARE_VALIDATION_PLAN.md`.

## 2. What has NOT been done

**No ESP32, LoRa module, gateway hardware or oscilloscope/energy
measurement has been used.** Specifically unverified:

- ECDSA P-256 signing on ESP32 (CPU time, energy, stack/RAM use).
- SHA-256 and GNXPKT1 canonical encoding in C on target.
- Secure key storage (secure element / flash encryption / eFuse).
- Real LoRa airtime for actual packet sizes; retry behavior over RF.
- Behavior during gateway restart, network partition, brown-out.
- Interop between real firmware bytes and the Python verifier
  (vectors are Python-generated; firmware must reproduce them).

## 3. Measurements — all PENDING (no values invented)

| Metric | Status |
|---|---|
| Sign latency (ESP32) | PENDING |
| Verify latency (gateway) | PENDING on hardware; Python verify ~sub-ms (see PERFORMANCE report) |
| Packet size on air | PENDING (envelope JSON ≤16 KB; typical ~0.5–1 KB) |
| LoRa airtime | PENDING |
| Energy per packet | PENDING |
| Memory/CPU headroom | PENDING |
| Comms reliability / range | PENDING |
| Gateway-restart recovery | PENDING |
| Network-interruption behavior | PENDING |

## 4. Readiness checklist for the hardware session

1. Flash firmware implementing `FIRMWARE_INTEROP_SPEC.md` §3–§5.
2. Provision device cert via approved CA ceremony (no private keys in
   firmware repo/logs).
3. Run vector conformance: firmware canonical bytes == `canonical_hex`,
   signature verifies gateway-side.
4. Execute H1–H17 hardware subset (see plan): identity, auth, integrity,
   freshness, replay, boot reset, quarantine path.
5. Record the §3 measurements with equipment notes.
6. File results here; only then mark hardware validation COMPLETE.

## 5. Blockers

- Physical ESP32 + LoRa hardware not available to this component.
- Firmware implementation ownership: IoT/Core track (C4 supplies spec +
  vectors only).
- Production key-provisioning ceremony undefined (pre-pilot task).
