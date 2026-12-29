# GeoNex C4 portable firmware encoder

Status: native-host development only. No ESP32 build, physical device,
hardware timing, LoRa communication, signing or provisioning has been verified.

## Contents

- `include/c4_encoder.h`: typed structures and public encoding API.
- `src/c4_encoder.c`: bounded, allocation-free GNXPKT1 canonical encoding.
- `tests/unit/test_c4_firmware_encoder.py` (repository-relative): compiles
  a native C runner from the committed public fixtures and compares
  bytes and SHA-256 to the fixture and bytes to the Python reference.

The encoder accepts only typed C values for the supported telemetry schema.
It emits the 7-byte magic, fixed schema constants, big-endian integers,
binary64 values, UTF-8 byte-length-prefixed strings and optional presence
flags. The certificate ID is validated as 64 ASCII hexadecimal digits
after the lowercase sha256: prefix and normalized to lowercase. This
intentionally rejects malformed IDs that permissive integer parsing
might otherwise accept. Missing strings use NULL/0; present empty
strings use a non-NULL pointer and length zero. Missing numerics use
present=false. Measurements retain input order.

Use a caller-owned buffer (at most 8192 output bytes). A nonzero result
means discard the output; written length will be zero. Do not overlap
the inputs and output, use invalid pointers, or compile with fast-math.
The code assumes conventional binary64 and matching integer/float
byte order on its target; the actual target must run conformance tests.

## Windows native test

In an activated repository Python virtual environment and PowerShell:

```powershell
$env:Path = "C:\msys64\ucrt64\bin;$env:Path"
gcc --version
python -m pytest tests/unit/test_c4_firmware_encoder.py -v -x --tb=short
```

GCC is required for these tests; if it is absent they are skipped.
Do not treat skipped tests as a conformance pass. The test builds
executables in pytest temporary directories and creates no private keys.

## Remaining work

1. ESP-IDF build and target conformance, with the IoT/Core developer.
2. SHA-256 and ECDSA P-256 signing via the approved crypto library.
3. Device identity/key provisioning, persistent boot/sequence handling,
   JSON envelope, transport and independently generated signature checks.
4. Actual ESP32 and LoRa integration, reliability, timing, energy,
   security validation and evidence for the H1-H17 hardware plan.

See experiments/c4/FIRMWARE_INTEROP_SPEC.md and
experiments/c4/FIRMWARE_CAPTURE_HANDOVER.md. A matching canonical encoder
does not prove the signature, transport, hardware or production security.
