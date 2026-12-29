#include "c4_crypto.h"
#include "c4_encoder.h"

#include <string.h>

psa_status_t c4_crypto_sha256(const uint8_t *input, size_t length,
                              uint8_t digest[C4_SHA256_BYTES])
{
    if (!digest)
        return PSA_ERROR_INVALID_ARGUMENT;
    memset(digest, 0, C4_SHA256_BYTES);
    if (!input && length != 0u)
        return PSA_ERROR_INVALID_ARGUMENT;
    static const uint8_t empty = 0;
    psa_status_t rc = psa_crypto_init();
    if (rc != PSA_SUCCESS)
        return rc;
    size_t written = 0;
    rc = psa_hash_compute(PSA_ALG_SHA_256, input ? input : &empty,
                          length, digest, C4_SHA256_BYTES, &written);
    if (rc != PSA_SUCCESS || written != C4_SHA256_BYTES) {
        memset(digest, 0, C4_SHA256_BYTES);
        return rc == PSA_SUCCESS ? PSA_ERROR_CORRUPTION_DETECTED : rc;
    }
    return PSA_SUCCESS;
}

psa_status_t c4_crypto_sign_canonical(psa_key_id_t key,
                                      const uint8_t *canonical,
                                      size_t canonical_len,
                                      c4_crypto_signature *out)
{
    if (!out)
        return PSA_ERROR_INVALID_ARGUMENT;
    memset(out, 0, sizeof(*out));
    if (!canonical || canonical_len < 7u ||
        canonical_len > C4_MAX_CANONICAL_BYTES ||
        memcmp(canonical, "GNXPKT1", 7u) != 0)
        return PSA_ERROR_INVALID_ARGUMENT;

    psa_status_t rc = psa_crypto_init();
    if (rc != PSA_SUCCESS)
        return rc;

    psa_key_attributes_t attrs = PSA_KEY_ATTRIBUTES_INIT;
    rc = psa_get_key_attributes(key, &attrs);
    if (rc != PSA_SUCCESS) {
        psa_reset_key_attributes(&attrs);
        return rc;
    }
    const bool compatible =
        psa_get_key_type(&attrs) == PSA_KEY_TYPE_ECC_KEY_PAIR(PSA_ECC_FAMILY_SECP_R1)
        && psa_get_key_bits(&attrs) == 256u;
    psa_reset_key_attributes(&attrs);
    if (!compatible)
        return PSA_ERROR_INVALID_ARGUMENT;

    rc = c4_crypto_sha256(canonical, canonical_len, out->payload_sha256);
    if (rc != PSA_SUCCESS)
        goto fail;

    uint8_t raw[C4_P256_RAW_SIGNATURE_BYTES];
    size_t raw_len = 0;
    rc = psa_sign_hash(key, PSA_ALG_ECDSA(PSA_ALG_SHA_256),
                       out->payload_sha256, C4_SHA256_BYTES,
                       raw, sizeof(raw), &raw_len);
    if (rc != PSA_SUCCESS)
        goto fail;

    if (!c4_p256_raw_to_der(raw, raw_len, out->signature_der,
                            sizeof(out->signature_der), &out->signature_der_len)) {
        rc = PSA_ERROR_CORRUPTION_DETECTED;
        goto fail;
    }
    return PSA_SUCCESS;

fail:
    memset(out, 0, sizeof(*out));
    return rc;
}

psa_status_t c4_crypto_import_p256_public(const uint8_t raw_point[65],
                                         psa_key_id_t *key_id)
{
    if (!raw_point || !key_id)
        return PSA_ERROR_INVALID_ARGUMENT;
    psa_status_t rc = psa_crypto_init();
    if (rc != PSA_SUCCESS)
        return rc;
    psa_key_attributes_t attrs = PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_type(&attrs, PSA_KEY_TYPE_ECC_PUBLIC_KEY(PSA_ECC_FAMILY_SECP_R1));
    psa_set_key_bits(&attrs, 256u);
    psa_set_key_algorithm(&attrs, PSA_ALG_ECDSA(PSA_ALG_SHA_256));
    psa_set_key_usage_flags(&attrs, PSA_KEY_USAGE_VERIFY_HASH);
    rc = psa_import_key(&attrs, raw_point, 65u, key_id);
    psa_reset_key_attributes(&attrs);
    return rc;
}

psa_status_t c4_crypto_verify_hash(psa_key_id_t key,
                                   const uint8_t hash[C4_SHA256_BYTES],
                                   const uint8_t signature_raw[C4_P256_RAW_SIGNATURE_BYTES])
{
    if (!hash || !signature_raw)
        return PSA_ERROR_INVALID_ARGUMENT;
    psa_status_t rc = psa_crypto_init();
    if (rc != PSA_SUCCESS)
        return rc;
    return psa_verify_hash(key, PSA_ALG_ECDSA(PSA_ALG_SHA_256),
                           hash, C4_SHA256_BYTES,
                           signature_raw, C4_P256_RAW_SIGNATURE_BYTES);
}
