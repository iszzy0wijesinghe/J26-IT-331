# C4 ESP-IDF platform startup bridge

## Scope and evidence

This is a reusable ESP-IDF adapter, not the complete sensor-node firmware.
Native tests link the actual startup, provisioning, certificate-store and NVS
adapter code to simulated NVS and key/CSR/session primitives. They test lifecycle
and failure behavior, not real flash reliability or cryptography. Separate
native provisioning tests exercise real Mbed TLS and the Python gateway.
The ESP-IDF smoke project links the target adapter but deliberately passes
unready/unauthorized configuration; it does not open NVS or generate keys.

## Platform responsibilities (Core/IoT)

1. Allocate a dedicated NVS partition for public certificate DER, and a
   namespace dedicated to one device identity. Select names with 1..15 ASCII
   letters, digits, underscores or hyphens: for example partition
   `c4_cert` and namespace `identity`. Examples are not committed partition
   table selections. Core must choose them with its actual flash/OTA layout.
2. Initialize that specific partition using the appropriate ESP-IDF
   NVS initialization API, with the approved partition/security configuration.
   If initialization fails, stop. Do not erase or format as a recovery step.
   NVS namespace open requires an initialized partition.
3. Independently establish PSA persistent-key storage. Public-certificate
   NVS is NOT the private-key backend. Confirm the chosen Mbed TLS build has
   persistent storage support and that its backend is initialized and
   appropriately protected on the actual target. File-based ITS requires an
   appropriate mounted storage backend and controlled file paths; the C4
   adapter intentionally does not select or mount one. Do not assume that
   `CONFIG_MBEDTLS_FS_IO=y` alone proves working persistence or protection.
4. Establish platform entropy readiness before enrollment or boot-session
   construction. Load independently authenticated device/zone/key-slot policy
   and, after issuance, the independently authenticated certificate pin.
   A trusted configuration/provisioning channel must supply these values;
   never accept a pin calculated from the NVS certificate as trusted input.
5. Use a single owner for the complete lifecycle, not multiple concurrent
   tasks, including NVS, PSA key management, provisioning, session and outbox.
   Keep the policy valid for the entire call. A fresh runtime starts as {0}
   only on genuine boot/loss of continuity.

## Calls

- `c4_esp_idf_boot_restore`: read-only NVS open; restore identity and start
  secure session only if trusted policy, storage and entropy are ready.
  Missing namespace or certificate is not provisioned. No implicit enrollment.
- `c4_esp_idf_enroll_request`: explicit NEW/RESUME plus authorization; read-only
  NVS open. Absent namespace indicates no stored certificate. The portable
  coordinator determines whether the persistent key can be created/opened.
  The CSR is public. No device is activated yet.
- `c4_esp_idf_enroll_finish`: explicit authorized certificate completion.
  Open read/write lazily, after the actual coordinator validates the candidate.
  Creating an empty namespace is possible at this stage. A successful result
  requires bind, durable-backend commit/readback, and secure boot-session start.
  On an ambiguous commit failure, investigate and restore rather than erasing.

All handles opened successfully by these calls are closed before returning.
The module will not initialize/deinitialize partitions, erase NVS, mount a
filesystem, change global cryptographic configuration, modify flash encryption,
enable secure boot, burn eFuses or manage LoRa. Existing active/exhausted runtime
is never reset by the adapter. Buffers must be non-overlapping and remain valid
throughout each synchronous call.

The readiness booleans are explicit claims by the trusted platform caller;
they are not an attestation of actual hardware security. If any readiness
condition is not established, leave it false and do not activate telemetry.
Remaining physical work: persistent key restart/power-loss test, certified
entropy behavior, protected storage and approved policy loading, real
provisioning, sensor integration, LoRa and measured field validation.

Reference: ESP-IDF v5.5 ESP32 Non-Volatile Storage API:
https://docs.espressif.com/projects/esp-idf/en/v5.5/esp32/api-reference/storage/nvs_flash.html
