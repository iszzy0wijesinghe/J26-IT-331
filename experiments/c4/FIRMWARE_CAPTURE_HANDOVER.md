# GeoNex C4 Firmware Capture Handover

## Status

C4 software interoperability verification is implemented.
Physical ESP32 and LoRa validation remains pending.

## Responsibilities

### C4 developer

- Maintain the reference packet encoding and verification implementation.
- Supply public interoperability test vectors.
- Compare firmware-generated canonical bytes and hashes.
- Verify independently provisioned device signatures during bench testing.
- Record security verification evidence.

### IoT/Core developer

- Implement device-side GNXPKT1 encoding.
- Implement ECDSA P-256/SHA-256 packet signing.
- Maintain device identity, boot ID and sequence number.
- Provision device keys and certificates through the agreed process.
- Export independently generated firmware test captures.

## Required reference files

- experiments/c4/FIRMWARE_INTEROP_SPEC.md
- tests/fixtures/c4/packet_vectors.json
- tests/fixtures/c4/packet_vectors_edge.json

## Firmware capture format

For each reference vector, independently encode its signed_fields
using the firmware implementation.

Export the resulting canonical bytes and their SHA-256 hash:

```json
{
  "canonical_hex": "FIRMWARE_GENERATED_HEX",
  "payload_sha256": "FIRMWARE_GENERATED_SHA256"
}
```

Do not copy the expected canonical_hex or payload_sha256
from the reference fixture. That would not test the firmware encoder.

Export only public test material. Never include private keys,
authentication tokens or production secrets.

## Running verification

Standard fixture:

```powershell
python -m components.c4_trust.firmware_interop --fixture tests/fixtures/c4/packet_vectors.json --capture standard_capture.json
```

Edge-case fixture:

```powershell
python -m components.c4_trust.firmware_interop --fixture tests/fixtures/c4/packet_vectors_edge.json --capture edge_capture.json
```

## Exit codes

| Code | Meaning |
|---|---|
| 0 | All applicable reference and capture checks passed |
| 1 | Reference or capture comparison failed |
| 2 | Document or input validation error |

## Expected passing result

- reference_pass: true
- capture_comparison_pass: true
- passed: true

The signature check in this tool applies to the committed reference
envelope only. The capture comparison validates canonical encoding
and hash compatibility, not actual firmware-generated signatures.

The reference verification time is selected inside the reference
certificates' shared validity period. It does not establish current
physical device certificate validity.

## Evidence required from physical hardware

Record separately:

- Device type and hardware revision.
- Firmware version and Git commit.
- Capture generation procedure.
- Verification result.
- Device signing latency.
- Packet size.
- Communication method.
- Results of physical security and reliability tests.

## Current software validation

- Existing interoperability tests: 3 passed.
- Packet encoding/signing/verification tests: 42 passed.
- New firmware interoperability unit tests: 7 passed.
- Simulated capture CLI checks: 6 passed.

These results are software checks, not physical hardware measurements.

## Remaining requirements

- Independent ESP32 canonical encoding.
- Physical device provisioning.
- Verification of actual firmware-generated signatures.
- Hardware freshness and replay validation.
- LoRa transport and reliability testing.
- Physical device behavioral telemetry collection.

Physical hardware verified: False

Production approved: False
