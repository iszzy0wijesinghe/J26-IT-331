#ifndef GEONEX_C4_CERTIFICATE_STORE_H
#define GEONEX_C4_CERTIFICATE_STORE_H

#include "c4_persistent_key.h"

/* Backend statuses distinguish absence from storage failure. */
typedef enum {
    C4_STORE_OK = 0,
    C4_STORE_NOT_FOUND,
    C4_STORE_TOO_LARGE,
    C4_STORE_IO_ERROR,
    C4_STORE_ALREADY_EXISTS
} c4_store_result;

/* The read callback must set length on success. The write_new callback
 * commits an absent record and must not replace existing content.
 * The caller serializes all operations and owns the backend/context.
 * Only public certificate DER is stored, not the certificate pin, policy
 * or private key. A successful commit is not a hardware durability claim.
 */
typedef struct {
    void *context;
    c4_store_result (*read)(void *context, uint8_t *out, size_t capacity, size_t *length);
    c4_store_result (*write_new)(void *context, const uint8_t *der, size_t length);
} c4_certificate_store;

typedef struct {
    psa_key_id_t key_id;
    c4_string device_id;
    c4_string zone_id;
    uint8_t expected_sha256[C4_SHA256_BYTES];
    bool storage_ready;
} c4_certificate_policy;

/* Authenticated policy MUST be obtained independently of stored certificate.
 * Never derive expected_sha256 from whatever is read from the backend. */
typedef enum {
    C4_CERT_STORE_OK = 0,
    C4_CERT_STORE_INVALID_ARGUMENT,
    C4_CERT_STORE_NOT_PROVISIONED,
    C4_CERT_STORE_STORAGE_ERROR,
    C4_CERT_STORE_OVERSIZED,
    C4_CERT_STORE_KEY_UNAVAILABLE,
    C4_CERT_STORE_BIND_FAILED,
    C4_CERT_STORE_CONFLICT,
    C4_CERT_STORE_NOT_AUTHORIZED,
    C4_CERT_STORE_READBACK_FAILED
} c4_certificate_result;

/* Caller-owned non-overlapping scratch of at least
 * C4_MAX_CERTIFICATE_DER_BYTES; do not persist the bound output structure.
 * Clears output on every failure. No key generation, replacement, deletion,
 * or automatic provisioning. The gateway remains authoritative for full
 * certificate chain, validity, revocation and registration checks. */
c4_certificate_result c4_certificate_restore(
    const c4_certificate_store *store, const c4_certificate_policy *policy,
    uint8_t *scratch, size_t scratch_capacity, c4_bound_identity *out);

/* Explicit first installation; verify before writing. An exact already
 * installed certificate is idempotent; a different record is never replaced.
 * Commit and readback must succeed before returning a bound identity.
 * On an uncertain write/commit, do not erase/retry blindly: reopen and
 * restore with independently authenticated policy under authorized recovery.
 */
c4_certificate_result c4_certificate_install(
    const c4_certificate_store *store, const c4_certificate_policy *policy,
    bool authorized, const uint8_t *certificate_der, size_t certificate_len,
    uint8_t *scratch, size_t scratch_capacity, c4_bound_identity *out);

#endif
