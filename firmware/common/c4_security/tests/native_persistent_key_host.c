/* Software-only test harness; never deploy or provision production keys. */
#include "c4_persistent_key.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void print_hex(const uint8_t *data, size_t len)
{
    for (size_t i = 0; i < len; ++i)
        printf("%02x", (unsigned)data[i]);
    puts("");
}

static bool zeroed(const c4_persistent_key *out)
{
    if (out->key != 0)
        return false;
    for (size_t i = 0; i < sizeof(out->public_point); ++i)
        if (out->public_point[i] != 0)
            return false;
    return true;
}

/* Test-only wrong-policy key to exercise fail-closed reopening. */
static psa_status_t seed_wrong_policy(psa_key_id_t id, const char *mode)
{
    psa_key_attributes_t attrs = PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_lifetime(&attrs, PSA_KEY_LIFETIME_PERSISTENT);
    psa_set_key_id(&attrs, id);
    psa_set_key_type(&attrs, PSA_KEY_TYPE_ECC_KEY_PAIR(PSA_ECC_FAMILY_SECP_R1));
    psa_set_key_bits(&attrs, 256u);
    psa_set_key_usage_flags(&attrs,
        strcmp(mode, "seed_exportable") == 0 ?
        PSA_KEY_USAGE_SIGN_HASH | PSA_KEY_USAGE_EXPORT : PSA_KEY_USAGE_VERIFY_HASH);
    psa_set_key_algorithm(&attrs, PSA_ALG_ECDSA(PSA_ALG_SHA_256));
    psa_key_id_t generated = 0;
    const psa_status_t rc = psa_generate_key(&attrs, &generated);
    psa_reset_key_attributes(&attrs);
    return rc;
}

int main(int argc, char **argv)
{
    if (argc != 3)
        return 2;
    char *end = NULL;
    errno = 0;
    const unsigned long parsed = strtoul(argv[2], &end, 10);
    if (errno || end == argv[2] || *end != '\0' || parsed > UINT32_MAX)
        return 2;
    const psa_key_id_t id = (psa_key_id_t)parsed;
    const char *mode = argv[1];

    c4_persistent_key result;
    memset(&result, 0xa5, sizeof(result));
    psa_status_t rc;
    if (strcmp(mode, "create") == 0)
        rc = c4_persistent_key_create(id, true, true, true, &result);
    else if (strcmp(mode, "no_auth") == 0)
        rc = c4_persistent_key_create(id, true, false, true, &result);
    else if (strcmp(mode, "no_entropy") == 0)
        rc = c4_persistent_key_create(id, true, true, false, &result);
    else if (strcmp(mode, "no_storage_create") == 0)
        rc = c4_persistent_key_create(id, false, true, true, &result);
    else if (strcmp(mode, "no_storage_open") == 0)
        rc = c4_persistent_key_open(id, false, &result);
    else if (strcmp(mode, "open") == 0 || strcmp(mode, "sign") == 0 ||
             strcmp(mode, "policy") == 0)
        rc = c4_persistent_key_open(id, true, &result);
    else if (strcmp(mode, "duplicate") == 0) {
        rc = c4_persistent_key_create(id, true, true, true, &result);
        if (rc != PSA_ERROR_ALREADY_EXISTS || !zeroed(&result))
            return 3;
        puts("DUPLICATE_REFUSED");
        return 0;
    } else if (strcmp(mode, "null") == 0) {
        if (c4_persistent_key_open(id, true, NULL) != PSA_ERROR_INVALID_ARGUMENT ||
            c4_persistent_key_create(id, true, true, true, NULL) != PSA_ERROR_INVALID_ARGUMENT)
            return 3;
        puts("NULL_REFUSED");
        return 0;
    } else if (strcmp(mode, "cleanup") == 0 ||
               strcmp(mode, "seed_exportable") == 0 ||
               strcmp(mode, "seed_no_sign") == 0) {
        rc = psa_crypto_init();
        if (rc == PSA_SUCCESS)
            rc = strcmp(mode, "cleanup") == 0 ? psa_destroy_key(id) :
                 seed_wrong_policy(id, mode);
        printf("%ld\n", (long)rc);
        return 0;
    } else {
        return 2;
    }

    printf("%ld\n", (long)rc);
    if (rc != PSA_SUCCESS)
        return zeroed(&result) ? 0 : 3;
    if (result.key != id || result.public_point[0] != 0x04u)
        return 3;
    print_hex(result.public_point, sizeof(result.public_point));

    if (strcmp(mode, "policy") == 0) {
        /* Only an approved, isolated test key. Never print private bytes. */
        uint8_t bytes[32];
        size_t written = 0;
        rc = psa_export_key(id, bytes, sizeof(bytes), &written);
        volatile uint8_t *wipe = bytes;
        for (size_t i = 0; i < sizeof(bytes); ++i)
            wipe[i] = 0;
        if (rc != PSA_ERROR_NOT_PERMITTED)
            return 4;
        puts("PRIVATE_EXPORT_REFUSED");
    }
    if (strcmp(mode, "sign") == 0) {
        static const uint8_t message[] = "GeoNex C4 persistent identity host test";
        uint8_t hash[C4_SHA256_BYTES];
        size_t size = 0;
        rc = psa_hash_compute(PSA_ALG_SHA_256, message, sizeof(message) - 1,
                              hash, sizeof(hash), &size);
        if (rc != PSA_SUCCESS || size != sizeof(hash))
            return 4;
        uint8_t signature[C4_P256_RAW_SIGNATURE_BYTES];
        rc = psa_sign_hash(id, PSA_ALG_ECDSA(PSA_ALG_SHA_256), hash, sizeof(hash),
                           signature, sizeof(signature), &size);
        if (rc != PSA_SUCCESS || size != sizeof(signature))
            return 4;
        print_hex(signature, size);
    }
    return 0;
}
