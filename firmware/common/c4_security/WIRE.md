# C4 device-generated wire envelope

Status: host software implementation; target ESP32 / LoRa validation pending.

The native signing path now emits the existing `c4pkt/1` UTF-8 JSON
format. `c4_prepare_signed_wire()` signs typed fields using the bound
identity and then renders the exact canonical GNXPKT1 byte snapshot that
was signed. It does not reread sensor values to construct JSON. The P-256
DER signature is Standard Base64; no private key material, full certificate,
receiver timestamp, RSSI, SNR or other gateway metadata is emitted. Those
receiver-side fields must originate at the gateway, not the device.

## API use

Include `c4_signed_wire.h`. After authenticated provisioning and identity
binding, populate a `c4_signed_fields` structure. Supply two distinct
caller-owned buffers, up to 8192 canonical scratch bytes and 16385 output
bytes (16384 JSON bytes plus a NUL terminator). Use the returned byte
length, excluding the NUL, when transmitting. Do not send anything unless
`c4_prepare_signed_wire()` returns `C4_SEND_OK`. On failure the output
length is zero; any partial data is unusable. Do not serialize the private
key or the identity state. Do not send an unsigned fallback.

The formatter enforces the encoding and wire byte limits independently,
UTF-8 and JSON control-character escaping, canonical schema ordering,
presence flags, exact 64-bit integer formatting, and round-trip binary64
precision (`%.17g`, explicit `-0.0`). The C runtime must use the default
round-to-nearest mode and decimal point `.`; a different decimal separator
is rejected without changing global locale. Do not build with fast-math.
Floating-point printf behavior and memory use must also be verified on the
actual target. The raw formatting API performs no cryptographic check:
only use `c4_prepare_signed_wire()` for normal production-intent send paths.

A receiver re-encodes the JSON signed fields into GNXPKT1 before verifying
ECDSA. Signatures are not over the JSON text itself. Identical packets
must be retried from the originally prepared byte buffer, not re-signed.
The gateway must still enforce certificate, freshness, replay, behavioral
and routing policy. This module does not implement radio framing,
reassembly, retry scheduling, durable buffering, or provisioning policy.
The 16384-byte JSON limit is not a claim that an envelope fits in one
LoRa frame. The transport budget must be measured and agreed with IoT/Core.

## Windows verification

```powershell
$env:Path = "C:\msys64\ucrt64\bin;$env:Path"
$env:GEONEX_C4_REQUIRE_NATIVE_CRYPTO = "1"
python -m pytest tests/unit/test_c4_firmware_wire.py -v -x --tb=short
```

29 pure formatting cases cover both committed vectors (including actual
Python signature verification of the C-emitted JSON), optional and Unicode
fields, extreme integers and floats, Base64 padding, malformed canonical
inputs, signature length, buffer boundaries and JSON limits. Nine additional
cases exercise native key binding, signing and serialization end-to-end
with the existing gateway verifier or check fail-closed behavior. The
full native test harness uses disposable development keys passed via stdin,
and is not a production provisioning procedure.

Next: session/boot ID and sequence handling, retry state, target build and
hardware bench validation. No production or field safety approval is
implied by host test results.
