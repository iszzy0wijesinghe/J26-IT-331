# GeoNex C4 local identity binding and typed signing

Status: host development code. Hardware and production approval pending.

This layer connects the native C canonical encoder and PSA cryptography
primitives to a separately trusted provisioning record.

## Local binding interface

- A trusted configuration supplies the device ID, authorized zone, SHA-256
  certificate DER fingerprint and PSA key handle.
- `c4_identity_bind` parses a single bounded DER certificate using Mbed TLS,
  checks the independent certificate pin, requires exactly one matching
  GeoNex URI SAN, and compares the certificate's P-256 public key against
  the public key exported from the PSA key handle.
- The key must be P-256, permit ECDSA(SHA-256) hash signing and not permit
  private-key export. The fixed SubjectPublicKeyInfo serialization prefix
  identifies the id-ecPublicKey algorithm and prime256v1 curve.
- The certificate ID emitted is `sha256:` plus lowercase DER SHA-256 hex.
- The zone is the approved provisioning value, not a field in the certificate.
  This iteration admits printable ASCII, nonempty device and zone identifiers
  (up to 256 bytes) and single DER certificates up to 4096 bytes.
- Failed binding clears the output identity. Caller owns the key handle;
  the binder never imports, exports or generates a private key.

`c4_signer_sign_fields` requires a bound identity, checks exact device,
zone and certificate ID, rechecks the key's public point and policy,
encodes typed fields, then hashes and signs the canonical bytes once.
Failures clear the usable length and signature; discard partial bytes.
It requires caller-allocated non-overlapping buffers and serialized key
lifecycle operations. Store bound state in trusted firmware memory; it
is not an authorization token against compromised firmware.

## Trust boundaries

A certificate pin must be delivered through an authenticated provisioning
process independent of the certificate being checked. The host tests derive
pins from newly issued development certificates; this is not a production
provisioning ceremony. Local binding does not perform CA path validation,
expiry checks, device registry authorization, revocation, freshness or
replay checks. The existing gateway remains authoritative for these.

The host-only test program accepts a temporary Python-generated test key
through stdin, imports it into a volatile PSA key slot, exports only public
material and signatures, and destroys the slot when finished. It is not
suitable for production device provisioning; device keys should be generated
and retained on the real device under approved secure storage. This test
does not prove hardware key nonextractability. Deploy the firmware only
after approval and actual target testing.

## Windows test

```powershell
$env:Path = "C:\msys64\ucrt64\bin;$env:Path"
$env:GEONEX_C4_REQUIRE_NATIVE_CRYPTO = "1"
python -m pytest tests/unit/test_c4_firmware_identity.py -v -x --tb=short
```

The native host tests link Mbed TLS 3.6's X.509 and crypto libraries. The
positive integration test creates a development CA and matching device
certificate with the existing Python code, signs typed telemetry in C and
assembles an envelope in Python to exercise the existing SignatureVerifier.
It also checks measurement tampering rejection. This is specifically
signature-verifier integration, not a full route-to-C1 or LoRa test.

Next: device-generated JSON/Base64 envelope, boot/sequence management,
approved production provisioning, ESP-IDF target integration, and physical
validation. Check the team's ESP-IDF/Mbed TLS API version at port time.
