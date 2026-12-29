# GeoNex C4 persistent public certificate storage and identity restoration

Status: development module and ESP-IDF NVS adapter; physical storage,
key recovery, provisioning authentication and fleet deployment pending.

## Storage boundaries

The backend stores exactly one public DER certificate (1..4096 bytes).
It neither stores nor derives the expected certificate pin. The authorized,
independently authenticated provisioning configuration must supply the
assigned device ID, authorized zone, reserved PSA key ID, expected DER
SHA-256 fingerprint and a readiness assertion for both key and certificate
storage. The pin must NEVER be calculated from the untrusted stored bytes
and then treated as trust evidence. Do not serialize c4_bound_identity.

The application owns synchronization, approved storage configuration and
provisioning authentication. Device allocation and CA issuance are separate
from the C4 gateway's full CA-path, expiration, revocation, registry and
packet checks. Local binding is not a replacement for these checks.

## First installation and recovery

- First installation is an explicitly authorized operation. Open the existing
  PSA key and validate the candidate via c4_identity_bind before making a
  persistent write. Commit the public certificate, read it back byte-exactly,
  and rebind. Only then return a bound identity.
- A byte-identical already committed certificate is idempotent. Different
  existing content is a conflict, including a newly issued certificate.
  Rotation needs a separate authorized lifecycle protocol. No overwrite,
  fallback, blind erase or automatic recreation on a missing key or bad
  certificate.
- Restart: initialize approved persistent storage, obtain independent policy,
  read the certificate, reopen the existing key, recheck pin, exact SAN and
  matching public point. Only on success may the application start a fresh
  C4 session, with approved RNG and synchronized observation time.
- Missing, malformed, truncated, wrong key/SAN/pin, oversized or unreadable
  certificate records fail closed and leave the bound output cleared.
- A failed write/commit/readback is uncertain. Do NOT retry blindly or use
  an identity produced by an unsuccessful call. Stop telemetry, close the
  affected handle and follow the approved recovery workflow. Independently
  reopen/verify durable storage before considering it ready. Power-loss
  behavior is a hardware test, not established by this software contract.
- Caller provides at least 4096 bytes of separate scratch space. Buffers and
  state must not overlap; prefer static caller-owned device workspace where
  stack constraints require it. Bound identity is in memory only.

## ESP-IDF NVS adapter

Initialize a dedicated, approved NVS partition/namespace in the IoT
application, then give its open handle to c4_nvs_certificate_store_init.
The adapter uses the fixed 11-character key c4_cert_der:
- nvs_get_blob: read bounded certificate, map only NOT_FOUND to absence.
- nvs_get_blob with NULL output: check absence again before insertion.
- nvs_set_blob followed by nvs_commit: write an absent blob. No replacement
  through this adapter, provided all access is serialized by the sole owner.
- If commit or any storage error occurs, fail closed. No erasure, partition
  reconfiguration or automatic initialization. The caller owns the handle.
  A read-only handle can be used for recovery, not provisioning.

NVS here is for PUBLIC CERTIFICATE BYTES ONLY. It is not a private-key
backend or an independently authenticated policy store. This adapter
does not implement PSA ITS storage or prove NVS encryption or hardware
security. Those are separate decisions with IoT/Core. Do not enable
irreversible eFuses or change the partition table to make a test pass.

API reference:
https://docs.espressif.com/projects/esp-idf/en/v5.5.6/esp32/api-reference/storage/nvs_flash.html

## Testing

Use the project's native GCC/Mbed TLS setup and pytest:

    $env:Path = "C:\msys64\ucrt64\bin;$env:Path"
    $env:GEONEX_C4_REQUIRE_NATIVE_CRYPTO = "1"
    python -m pytest tests/unit/test_c4_firmware_certificate_store.py -v -x --tb=short

21 native certificate tests exercise isolated temporary test key files,
real PSA signing, device-generated CSR, the existing Python development
CA, and the existing C local binder. The temporary public DER file is a
software-only certificate backend, not a flash durability demonstration.
13 additional tests exercise the NVS adapter with a deliberately mocked
NVS SDK interface; they do not establish target storage behavior.

Never copy, reuse or commit temporary test private-key files. No tests
flash an ESP32 or change the SDK. Once the native suite is passing, rebuild
the existing isolated ESP-IDF smoke example. A successful compile/link
still requires runtime ESP32 verification and the hardware H1-H17 plan.
