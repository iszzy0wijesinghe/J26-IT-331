#include "c4_persistent_key.h"

#include <string.h>

static bool valid_id(psa_key_id_t id)
{
    return id >= PSA_KEY_ID_USER_MIN && id <= PSA_KEY_ID_USER_MAX;
}

static psa_status_t describe_key(psa_key_id_t id, c4_persistent_key *out)
{
    psa_key_attributes_t attrs = PSA_KEY_ATTRIBUTES_INIT;
    psa_status_t rc = psa_get_key_attributes(id, &attrs);
    if (rc != PSA_SUCCESS) {
        psa_reset_key_attributes(&attrs);
        return rc;
    }
    const psa_key_usage_t usage = psa_get_key_usage_flags(&attrs);
    const psa_key_usage_t allowed = PSA_KEY_USAGE_SIGN_HASH | PSA_KEY_USAGE_SIGN_MESSAGE;
    const bool compatible =
        psa_get_key_lifetime(&attrs) == PSA_KEY_LIFETIME_PERSISTENT &&
        psa_get_key_type(&attrs) == PSA_KEY_TYPE_ECC_KEY_PAIR(PSA_ECC_FAMILY_SECP_R1) &&
        psa_get_key_bits(&attrs) == 256u &&
        (usage & PSA_KEY_USAGE_SIGN_HASH) != 0u &&
        (usage & ~allowed) == 0u &&
        psa_get_key_algorithm(&attrs) == PSA_ALG_ECDSA(PSA_ALG_SHA_256);
    psa_reset_key_attributes(&attrs);
    if (!compatible)
        return PSA_ERROR_NOT_PERMITTED;

    size_t written = 0;
    uint8_t point[C4_P256_PUBLIC_POINT_LEN];
    rc = psa_export_public_key(id, point, sizeof(point), &written);
    if (rc != PSA_SUCCESS)
        return rc;
    if (written != sizeof(point) || point[0] != 0x04u)
        return PSA_ERROR_CORRUPTION_DETECTED;
    memcpy(out->public_point, point, sizeof(point));
    out->key = id;
    return PSA_SUCCESS;
}

psa_status_t c4_persistent_key_open(psa_key_id_t id, bool storage_ready,
                                    c4_persistent_key *out)
{
    if (!out)
        return PSA_ERROR_INVALID_ARGUMENT;
    memset(out, 0, sizeof(*out));
    if (!valid_id(id))
        return PSA_ERROR_INVALID_ARGUMENT;
    if (!storage_ready)
        return PSA_ERROR_BAD_STATE;
    psa_status_t rc = psa_crypto_init();
    if (rc != PSA_SUCCESS)
        return rc;
    return describe_key(id, out);
}

psa_status_t c4_persistent_key_create(psa_key_id_t id, bool storage_ready,
                                      bool authorized, bool entropy_ready,
                                      c4_persistent_key *out)
{
    if (!out)
        return PSA_ERROR_INVALID_ARGUMENT;
    memset(out, 0, sizeof(*out));
    if (!valid_id(id))
        return PSA_ERROR_INVALID_ARGUMENT;
    if (!authorized)
        return PSA_ERROR_NOT_PERMITTED;
    if (!storage_ready || !entropy_ready)
        return PSA_ERROR_BAD_STATE;
    psa_status_t rc = psa_crypto_init();
    if (rc != PSA_SUCCESS)
        return rc;

    psa_key_attributes_t attrs = PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_lifetime(&attrs, PSA_KEY_LIFETIME_PERSISTENT);
    psa_set_key_id(&attrs, id);
    psa_set_key_type(&attrs, PSA_KEY_TYPE_ECC_KEY_PAIR(PSA_ECC_FAMILY_SECP_R1));
    psa_set_key_bits(&attrs, 256u);
    psa_set_key_usage_flags(&attrs, PSA_KEY_USAGE_SIGN_HASH);
    psa_set_key_algorithm(&attrs, PSA_ALG_ECDSA(PSA_ALG_SHA_256));

    psa_key_id_t generated = 0;
    rc = psa_generate_key(&attrs, &generated);
    psa_reset_key_attributes(&attrs);
    if (rc != PSA_SUCCESS)
        return rc;
    if (generated != id)
        return PSA_ERROR_CORRUPTION_DETECTED;
    return describe_key(id, out);
}
