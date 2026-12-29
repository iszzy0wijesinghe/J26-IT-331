# GeoNex C4 native firmware cryptographic primitives

Status: development host implementation; ESP32, LoRa and production approval
remain pending. This module uses PSA Crypto with Mbed TLS rather than
implementing SHA-256 or elliptic curve mathematics.

## Interfaces

- `c4_crypto_sha256`: compute a 32-byte SHA-256 digest.
- `c4_crypto_sign_canonical`: take already encoded GNXPKT1 bytes and a
  caller-owned P-256 key handle, hash once, sign with ECDSA(SHA-256), and
  return the digest plus the DER signature.
- `c4_p256_raw_to_der`: bounded format conversion from the 64-byte PSA
  representation (r || s) to the variable-length DER representation
  expected by the Python C4 verifier. This does not verify a signature.

The private key is not passed to or exported by the production-facing API.
PSA enforces its usage policy. The signer checks the key type and curve size;
the provisioner must separately check that the key corresponds to the device's
issued certificate and authenticated identity before invoking it. The host
test harness creates and destroys ephemeral in-memory test keys and exports
only their public points and signatures. It does not issue or register
certificates. Signing a reference vector with a test key proves signature
format compatibility, not that the reference certificate belongs to that key.

## Integration rules

Pass the successful output of `c4_encode_signed_fields`, not JSON, and never
hash twice. The signing primitive checks magic and length but is not a full
packet parser; the typed encoder and provisioning layer must validate fields.
If a function fails, do not transmit or use the output. Use separate,
non-overlapping valid input and output memory. Keep the original envelope
and signature for retries. Encoding and Base64/JSON transport integration,
certificate binding, target key storage and provisioning are later tasks.

The implementation uses the ordinary PSA key identifier type in a native
host build. Confirm the ESP-IDF version and key-owner configuration when
porting, including library dependencies, entropy, persistent storage, and
hardware-backed key support.

## Native-host tests (PowerShell)

Prerequisites: GCC on PATH, the Mbed TLS development package, pytest and
cryptography in the repository Python environment.

```powershell
$env:Path = "C:\msys64\ucrt64\bin;$env:Path"
$env:GEONEX_C4_REQUIRE_NATIVE_CRYPTO = "1"
python -m pytest tests/unit/test_c4_firmware_crypto.py -v -x --tb=short
```

Required mode makes a missing compiler or PSA header a failure rather than
a skip. With general CI defaults the PSA-dependent cases are skipped if
the development headers are absent, but genuine compile/link errors fail.
Temporary executables are built outside the working tree.

Tests check SHA-256 against Python and committed fixture digests, DER
against Python serialization, native-generated signatures with the same
Python ECDSA verification call as the C4 verifier, mutation rejection,
and invalid inputs or unusable key handles. Signature bytes may vary
between calls because randomized ECDSA is used; verify the result rather
than demanding equality to a committed signature.

## Validation limitations

Do not treat a host test or a successful compile as evidence of hardware
security, a provisioned device signature, full gateway acceptance, a
validated LoRa payload, or a production-ready cryptographic library.
Physical testing remains subject to the approved H1-H17 validation plan.
