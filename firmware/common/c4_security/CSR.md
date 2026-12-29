# GeoNex C4 firmware CSR generation

Status: portable development implementation; not approved provisioning.
The firmware creates a public PKCS#10 DER request from its existing persistent
PSA key ID. It never creates a new key as a side effect of requesting a
certificate and does not export private-key material.

## Profile

- Version 0 PKCS#10 CertificationRequestInfo, encoded in canonical DER.
- Device ID in commonName and exactly one noncritical SAN URI within the
  extensionRequest attribute: geonex:device: followed by the device ID.
- P-256 public key with named prime256v1 curve and uncompressed SEC1 point.
- ECDSA-with-SHA256 AlgorithmIdentifier without parameters.
- Hash the complete DER request info once and sign the hash with PSA. Convert
  the raw signature with the existing C4 P-256 DER converter.
- The certificate request is at most 512 bytes in this fixed profile.
- This implementation chooses URI-unreserved ASCII device identifiers of
  1..64 bytes (letters, digits, hyphen, underscore, dot, tilde) so they fit
  both the X.509 common name and the URI without escaping. Coordinate that
  narrower enrollment policy with the IoT/Core owner; it does not alter
  the existing telemetry string limits or reassign existing IDs.

## Workflow

1. Approved enrollment controller reserves a stable key ID, initializes
   approved PSA entropy and storage and explicitly provisions the key.
2. Invoke c4_csr_create with that key ID and the assigned device ID.
   Authorization, entropy and storage flags assert conditions checked by
   the caller. They are not substitute authentication or security checks.
3. Transfer only the public CSR through an authenticated enrollment channel.
4. The **separate** GeoNex CA verifies the signature and the requested
   identity. The CA must independently authorize the enrolling device and
   request, not trust possession of a CSR or a device-written identifier.
   The existing development CA implements a device allowlist; it is not
   by itself production enrollment authentication.
5. Return issued certificate DER and an independently authenticated pin
   and assigned zone. Reopen the same key and use c4_identity_bind.
   Gateway validation remains authoritative for certificate path, expiry,
   revocation and registration. CSR generation does not issue a certificate,
   perform enrollment networking, register the device or activate telemetry.

## Tests

In the repo Python environment, using the installed native GCC and Mbed TLS:

    $env:Path = "C:\msys64\ucrt64\bin;$env:Path"
    $env:GEONEX_C4_REQUIRE_NATIVE_CRYPTO = "1"
    python -m pytest tests/unit/test_c4_firmware_csr.py -v -x --tb=short

The host tests create isolated development persistent keys in temporary
directories. The native CSR is parsed by Python cryptography, verified by the
existing CA, and used for authorized certificate issuance. The new certificate
is bound in a separate C process using the existing local binder and a
test-only trusted pin. Unauthorized and wrong-device issuance, request
tampering, input and capacity errors and missing-key cases are tested.
Do not treat these temporary host key files as secure physical storage;
do not copy, commit or reuse them.

No SDK source changes, flash or eFuse changes, or physical tests are carried
out by this module. Cross-compilation, persistent target storage, approved
provisioning transport, lifecycle/recovery and hardware measurements remain
separate evidence.

Standards references: RFC 2986 (PKCS#10), RFC 5758 (ECDSA SHA-2 identifiers),
RFC 5280 (X.509 URI SAN).
