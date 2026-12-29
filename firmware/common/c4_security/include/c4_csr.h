#ifndef GEONEX_C4_CSR_H
#define GEONEX_C4_CSR_H

#include "c4_persistent_key.h"

#define C4_CSR_MAX_DEVICE_ID_BYTES 64u
#define C4_CSR_MAX_DER_BYTES 512u

/* Generate one DER PKCS#10 request from an existing persistent P-256 key.
 * Device ID must consist of 1..64 URI-unreserved ASCII bytes. It appears
 * identically in CN and the geonex:device: URI SAN.
 * Caller owns authorization, storage and entropy readiness and serializes
 * access to the key lifecycle. These flags are not authentication.
 * No keys are created, exported (private), replaced or destroyed here.
 * Input/output memory must not overlap. On failure *written = 0 if provided;
 * output bytes are not changed. The CSR is public, not a certificate, and
 * does not authorize issuance or telemetry. */
psa_status_t c4_csr_create(psa_key_id_t id, c4_string device_id,
                           bool storage_ready, bool authorized,
                           bool entropy_ready, uint8_t *out,
                           size_t capacity, size_t *written);

#endif
