#include "c4_signed_wire.h"

c4_send_result c4_prepare_signed_wire(
    const c4_bound_identity *identity, const c4_signed_fields *fields,
    uint8_t *canonical_scratch, size_t canonical_capacity,
    char *output, size_t capacity, size_t *written)
{
    if (output && capacity) output[0] = '\0';
    if (!written) return C4_SEND_INVALID;
    *written = 0;
    if (!identity || !fields || !canonical_scratch || !canonical_capacity ||
        !output || !capacity)
        return C4_SEND_INVALID;
    c4_crypto_signature signature;
    size_t canonical_len = 0;
    if (c4_signer_sign_fields(identity, fields, canonical_scratch,
                              canonical_capacity, &canonical_len, &signature) != C4_SIGN_OK)
        return C4_SEND_SIGN_FAILED;
    if (c4_wire_from_canonical(canonical_scratch, canonical_len,
                               signature.signature_der, signature.signature_der_len,
                               output, capacity, written) != C4_WIRE_OK)
        return C4_SEND_WIRE_FAILED;
    return C4_SEND_OK;
}
