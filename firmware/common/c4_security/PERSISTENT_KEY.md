# GeoNex C4 persistent PSA key lifecycle

Status: portable development module. Real target storage integration, physical
device provisioning, hardware security and production approval are pending.

## Interface and trust boundary

The application must reserve a stable PSA user key ID and initialize the
approved persistent storage and cryptographic entropy sources. It must
serialize all operations affecting the reserved identity and key lifetime.

- Normal startup uses c4_persistent_key_open only. A missing key, a storage
  error or an unexpected policy is a provisioning/recovery failure, not a
  reason to manufacture a replacement key.
- An independently authorized first-provisioning process may call
  c4_persistent_key_create. The caller's authorized, storage_ready and
  entropy_ready arguments assert prerequisites; Boolean values are not
  authentication, storage attestation or entropy measurements.
- Creation requests default local persistent PSA storage with a P-256 key
  pair, SHA-256 ECDSA signing policy and no private export or copy permission.
  PSA may also imply SIGN_MESSAGE when SIGN_HASH is requested.
- Successful open or creation returns the PSA ID and uncompressed SEC1
  public point only. No private key bytes enter or leave this module.
- A key already occupying the requested ID is never overwritten, even if
  the existing key has an unsuitable policy. Creation errors are surfaced
  unchanged. If generation succeeded but the readback failed, do not
  automatically destroy, regenerate or fall back to a volatile key.
- An open result is not a certificate or an authenticated device. Before
  telemetry, authenticate the provisioning record, verify the approved
  certificate pin, and use the existing c4_identity_bind and
  c4_session_start_secure interfaces. The gateway still verifies the CA,
  certificate lifetime, revocation, device registration and all other checks.

This module deliberately does not implement deletion, key rotation, CSR
generation, automatic boot provisioning, certificate storage, flash mounting,
or production authorization. Those are separate work items.

## Native host tests

From the repo root in the project's Python 3.12 environment:

    $env:Path = "C:\msys64\ucrt64\bin;$env:Path"
    $env:GEONEX_C4_REQUIRE_NATIVE_CRYPTO = "1"
    python -m pytest tests/unit/test_c4_firmware_persistent_key.py -v -x --tb=short

These require Mbed TLS with functioning persistent PSA storage and a
writable per-test temporary directory. Each test uses an isolated random
test ID. The tests use separate processes, so the reload cannot rely on
the original process's in-memory key slot. Only test keys are generated;
test private keys may exist in the host ITS storage files (which are not
secure storage). Do not copy, commit, publish or reuse those files.
The test harness can destroy its own test keys; the library cannot.
A missing compiler/header is a failure in required mode. Unsupported
persistence, storage errors or unexpected key policy are failures, not
skipped/converted-to-volatile tests.

## ESP-IDF target

The CMake component builds the portable module. No SDK configuration,
partitions, secrets, drivers or operational IoT firmware are modified.

The observed ESP-IDF 5.5.7 smoke sdkconfig has CONFIG_MBEDTLS_FS_IO=y. Its
esp_config.h only undefines PSA file/storage macros in the opposite branch.
This observation does not prove those macros are defined by the effective
Mbed TLS config or that a compatible durable backend is configured/mounted.

Target integrators must verify the effective Mbed TLS backend, storage
prefix/path, filesystem partition and initialization sequence, approved
entropy availability and rollback/corruption handling before setting
storage_ready / entropy_ready. For the selected ESP32, coordinate ADC and
radio use with IoT/Core. Do not manually edit bundled SDK headers.
Default file-backed software keys may be extractable from storage or
compromised/debuggable firmware even if API-level private export is denied.
Do not enable irreversible security fuses, secure boot, or flash encryption
as part of this development installer.

Compile-only and host-process tests do not demonstrate device power-loss
persistence, physical nonextractability, encrypted storage, provisioning
authorization, target entropy, or a successful LoRa/C1 handoff. Record these
as pending until approved physical-device verification.

References:
- https://arm-software.github.io/psa-api/crypto/1.2/api/keys/policy.html
- https://docs.espressif.com/projects/esp-idf/en/v5.5.6/esp32/api-guides/file-system-considerations.html
- https://docs.espressif.com/projects/esp-idf/en/v5.5.3/esp32/api-reference/system/random.html
