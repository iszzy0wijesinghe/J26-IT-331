#include "c4_signer.h"

#include <string.h>

c4_sign_result c4_signer_sign_fields(
    const c4_bound_identity *identity, const c4_signed_fields *fields,
    uint8_t *canonical, size_t capacity, size_t *canonical_len,
    c4_crypto_signature *signature)
{
    if (signature)
        memset(signature, 0, sizeof(*signature));
    if (canonical_len)
        *canonical_len = 0;
    if (!identity || !fields || !canonical || !canonical_len || !signature)
        return C4_SIGN_INVALID_ARGUMENT;
    if (c4_identity_check_fields(identity, fields) != C4_IDENTITY_OK)
        return C4_SIGN_IDENTITY_REJECTED;
    if (c4_encode_signed_fields(fields, canonical, capacity, canonical_len) != C4_ENCODE_OK)
        return C4_SIGN_ENCODING_FAILED;
    if (c4_crypto_sign_canonical(identity->key, canonical, *canonical_len,
                                  signature) != PSA_SUCCESS) {
        *canonical_len = 0;
        return C4_SIGN_CRYPTO_FAILED;
    }
    return C4_SIGN_OK;
}
