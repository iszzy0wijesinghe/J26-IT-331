# C4 device provisioning coordinator

## Status

Portable software and host tests; ESP-IDF smoke integration. No physical
hardware, secure-storage attestation, radio test or production approval.

## Lifecycle

1. Platform/Core initializes a dedicated storage backend and cryptographic
   entropy, selects a stable reserved PSA key ID, device ID and zone.
2. For a genuinely new device, an authorized operator calls
   `c4_provision_request(..., C4_PROVISION_NEW, ...)`. A definite missing
   certificate is required. The existing key API rejects duplicate IDs.
3. Send the returned public PKCS#10 DER CSR over an authenticated provisioning
   channel. The approved CA verifies proof of possession and authorizes
   the identity/zone/registration; the device never self-authorizes.
4. Obtain the issued DER and the independently authenticated policy
   (device, zone, key ID and SHA-256 pin). Do not derive the expected pin
   from the same untrusted certificate being installed.
5. With caller-owned scratch and a zero-initialized, fresh boot runtime,
   call `c4_provision_finish`. Only a verified install/readback and secure
   session start activate the runtime. The key is never exported.
6. On subsequent real boots call `c4_provision_restore`; no enrollment
   request or key generation happens on this path. The current session
   and identity can be supplied to the existing signed wire/outbox APIs.

An explicit authorized RESUME generates a CSR from the existing key only
when the certificate is definitively absent. This is the recovery option
if key creation succeeded but CSR/CA completion did not. Do not retry NEW
after uncertain storage/crypto failures. If installation may have
committed, reopen storage and restore using authenticated policy before
deciding the next action. A failed session start leaves the certificate
stored but runtime inactive. Restore after investigating the failure.

Never duplicate, clear or rewind an active runtime. Repeated finish or
restore calls on an active/exhausted session are rejected without
modifying it or touching storage. New boot state is appropriate only on
a genuine reboot or genuine loss of continuity.

## Return codes

| Status | Meaning |
|---|---|
| OK | CSR produced or runtime activated, depending on call |
| INVALID | Inputs, sizes or identifier invalid |
| NOT_AUTHORIZED | Explicit enrollment approval missing |
| NOT_READY | Caller has not confirmed storage/entropy |
| CERT_PRESENT | Existing record blocks enrollment request |
| STORE_FAILED | Storage/readback failure or oversized record |
| KEY_FAILED | Cannot create/open required key |
| CSR_FAILED | CSR generation failed after key operation |
| NOT_PROVISIONED | Restore found no certificate |
| CERT_FAILED | Certificate binding, conflict or other certificate failure |
| SESSION_FAILED | Certificate bound but secure boot session could not start |
| ALREADY_ACTIVE | Existing runtime preserved; no reset |

## Ownership and limitations

Core/IoT must provide authenticated provisioning transport, a durable and
protected PSA storage backend, dedicated NVS lifecycle, independently
authenticated pin/policy persistence, real entropy and trusted wall time.
This module does not enable flash encryption, secure boot, burn eFuses,
implement key rotation, or establish hardware resistance to key extraction.
Gateway C4 performs authoritative CA/registry, expiry/revocation, integrity,
freshness/replay and behavioral checks. C4 acceptance is not a landslide
warning decision. No firmware smoke test is a field-safety certification.

The host workflow uses disposable test keys and public certificates in a
temporary directory. The target smoke remains deliberately unprovisioned:
it calls coordinator refusal paths and references the NVS adapter, but
does not initialize/write NVS, generate keys or transmit packets.
