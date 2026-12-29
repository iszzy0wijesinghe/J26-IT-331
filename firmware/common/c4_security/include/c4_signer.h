#ifndef GEONEX_C4_SIGNER_H
#define GEONEX_C4_SIGNER_H

#include "c4_identity.h"

typedef enum {
    C4_SIGN_OK = 0,
    C4_SIGN_INVALID_ARGUMENT,
    C4_SIGN_IDENTITY_REJECTED,
    C4_SIGN_ENCODING_FAILED,
    C4_SIGN_CRYPTO_FAILED
} c4_sign_result;

/* Bind identity -> encode typed telemetry -> SHA-256/ECDSA/DER.
 * Caller supplies non-overlapping buffers. On failure length and signature
 * are cleared; discard any partial canonical buffer. No envelope is emitted.
 * The caller serializes changes to the provisioned key and identity state.
 */
c4_sign_result c4_signer_sign_fields(
    const c4_bound_identity *identity, const c4_signed_fields *fields,
    uint8_t *canonical, size_t capacity, size_t *canonical_len,
    c4_crypto_signature *signature);

#endif
