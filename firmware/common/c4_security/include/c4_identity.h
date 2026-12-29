#ifndef GEONEX_C4_IDENTITY_H
#define GEONEX_C4_IDENTITY_H

#include "c4_crypto.h"
#include "c4_encoder.h"

#define C4_MAX_CERTIFICATE_DER_BYTES 4096u
#define C4_CERTIFICATE_ID_LEN 71u
#define C4_P256_PUBLIC_POINT_LEN 65u

typedef enum {
    C4_IDENTITY_OK = 0,
    C4_IDENTITY_INVALID_ARGUMENT,
    C4_IDENTITY_PIN_MISMATCH,
    C4_IDENTITY_CERTIFICATE_INVALID,
    C4_IDENTITY_SAN_MISMATCH,
    C4_IDENTITY_KEY_MISMATCH,
    C4_IDENTITY_CRYPTO_ERROR,
    C4_IDENTITY_NOT_BOUND,
    C4_IDENTITY_PACKET_MISMATCH
} c4_identity_result;

/* Caller-owned state. Treat as read-only after bind. Never serialize it.
 * The caller owns the PSA key handle and its lifetime. */
typedef struct {
    bool bound;
    psa_key_id_t key;
    char device_id[C4_MAX_STRING_BYTES + 1u];
    size_t device_id_len;
    char zone_id[C4_MAX_STRING_BYTES + 1u];
    size_t zone_id_len;
    char certificate_id[C4_CERTIFICATE_ID_LEN + 1u];
    uint8_t public_point[C4_P256_PUBLIC_POINT_LEN];
} c4_bound_identity;

/* Local binding to a separately trusted provisioning record: exact DER
 * SHA-256 pin, matching unique GeoNex URI SAN and P-256 signing key.
 * The zone is trusted provisioning metadata, NOT a certificate attribute.
 * This does not replace CA path, expiry, revocation or registry validation.
 * Inputs and output must not overlap. On failure output remains unbound.
 */
c4_identity_result c4_identity_bind(
    psa_key_id_t key, c4_string device_id, c4_string zone_id,
    const uint8_t *certificate_der, size_t certificate_len,
    const uint8_t expected_sha256[C4_SHA256_BYTES], c4_bound_identity *out);

void c4_identity_clear(c4_bound_identity *identity);

/* Check exact packet identity and that the bound handle still has the same
 * public key and signing policy. Caller serializes key lifecycle operations.
 */
c4_identity_result c4_identity_check_fields(
    const c4_bound_identity *identity, const c4_signed_fields *fields);

#endif
