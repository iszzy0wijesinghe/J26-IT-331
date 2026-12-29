/* Host-only public test harness; no production key or certificate material. */
#include "c4_p256_der.h"

#include <stdio.h>
#include <string.h>

#ifndef C4_DER_ONLY
#include "c4_crypto.h"
#include "c4_encoder.h"
#endif

static int nibble(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static bool unhex(const char *s, uint8_t *out, size_t cap, size_t *len)
{
    const size_t n = strlen(s);
    if (n % 2u || n / 2u > cap)
        return false;
    for (size_t i = 0; i < n / 2u; ++i) {
        int hi = nibble(s[2u * i]), lo = nibble(s[2u * i + 1u]);
        if (hi < 0 || lo < 0)
            return false;
        out[i] = (uint8_t)((hi << 4) | lo);
    }
    *len = n / 2u;
    return true;
}

static void print_hex(const uint8_t *bytes, size_t len)
{
    for (size_t i = 0; i < len; ++i)
        printf("%02x", (unsigned)bytes[i]);
    putchar('\n');
}

#ifndef C4_DER_ONLY
static bool zeroed(const uint8_t *bytes, size_t len)
{
    for (size_t i = 0; i < len; ++i)
        if (bytes[i] != 0u)
            return false;
    return true;
}

static int hash_mode(const char *mode, uint8_t *data, size_t n)
{
    uint8_t hash[C4_SHA256_BYTES];
    memset(hash, 0xa5, sizeof(hash));
    const bool null_input = strcmp(mode, "hash_null") == 0;
    psa_status_t rc = c4_crypto_sha256(null_input ? NULL : data, n, hash);
    printf("%ld\n", (long)rc);
    if (rc == PSA_SUCCESS)
        print_hex(hash, sizeof(hash));
    else if (!zeroed(hash, sizeof(hash)))
        return 5;
    return 0;
}

static int sign_mode(const char *mode, uint8_t *data, size_t n)
{
    psa_status_t rc = psa_crypto_init();
    if (rc != PSA_SUCCESS) {
        fprintf(stderr, "psa_crypto_init: %ld\n", (long)rc);
        return 2;
    }
    psa_key_attributes_t attrs = PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_type(&attrs, PSA_KEY_TYPE_ECC_KEY_PAIR(PSA_ECC_FAMILY_SECP_R1));
    psa_set_key_bits(&attrs, 256u);
    psa_set_key_algorithm(&attrs, PSA_ALG_ECDSA(PSA_ALG_SHA_256));
    psa_set_key_usage_flags(&attrs, strcmp(mode, "no_sign") == 0 ?
                            PSA_KEY_USAGE_VERIFY_HASH : PSA_KEY_USAGE_SIGN_HASH);

    psa_key_id_t key = 0;
    rc = psa_generate_key(&attrs, &key);
    psa_reset_key_attributes(&attrs);
    if (rc != PSA_SUCCESS) {
        fprintf(stderr, "psa_generate_key: %ld\n", (long)rc);
        return 3;
    }

    uint8_t public_key[65];
    size_t public_len = 0;
    rc = psa_export_public_key(key, public_key, sizeof(public_key), &public_len);
    if (rc != PSA_SUCCESS || public_len != sizeof(public_key)) {
        fprintf(stderr, "psa_export_public_key: %ld\n", (long)rc);
        (void)psa_destroy_key(key);
        return 4;
    }

    if (strcmp(mode, "destroyed_key") == 0) {
        rc = psa_destroy_key(key);
        if (rc != PSA_SUCCESS)
            return 6;
    } else if (strcmp(mode, "public_only") == 0) {
        rc = psa_destroy_key(key);
        if (rc != PSA_SUCCESS)
            return 6;
        psa_set_key_type(&attrs, PSA_KEY_TYPE_ECC_PUBLIC_KEY(PSA_ECC_FAMILY_SECP_R1));
        psa_set_key_bits(&attrs, 256u);
        psa_set_key_algorithm(&attrs, PSA_ALG_ECDSA(PSA_ALG_SHA_256));
        psa_set_key_usage_flags(&attrs, PSA_KEY_USAGE_VERIFY_HASH);
        rc = psa_import_key(&attrs, public_key, public_len, &key);
        psa_reset_key_attributes(&attrs);
        if (rc != PSA_SUCCESS) {
            fprintf(stderr, "psa_import_key: %ld\n", (long)rc);
            return 7;
        }
    }

    c4_crypto_signature result;
    memset(&result, 0xa5, sizeof(result));
    rc = c4_crypto_sign_canonical(key, data, n, &result);
    if (strcmp(mode, "destroyed_key") != 0 && psa_destroy_key(key) != PSA_SUCCESS)
        return 8;

    printf("%ld\n", (long)rc);
    if (rc == PSA_SUCCESS) {
        if (!result.signature_der_len || result.signature_der_len >
            C4_P256_DER_SIGNATURE_MAX_BYTES)
            return 9;
        print_hex(result.payload_sha256, sizeof(result.payload_sha256));
        print_hex(result.signature_der, result.signature_der_len);
        print_hex(public_key, public_len);
    } else if (result.signature_der_len != 0u ||
               !zeroed(result.payload_sha256, sizeof(result.payload_sha256)) ||
               !zeroed(result.signature_der, sizeof(result.signature_der))) {
        return 5;
    }
    return 0;
}
#endif

int main(int argc, char **argv)
{
    if (argc != 3)
        return 1;
    uint8_t input[8193];
    size_t n = 0;
    if (!unhex(argv[2], input, sizeof(input), &n))
        return 1;
    if (strcmp(argv[1], "der") == 0 || strcmp(argv[1], "der_small") == 0) {
        uint8_t output[C4_P256_DER_SIGNATURE_MAX_BYTES + 1u];
        memset(output, 0xa5, sizeof(output));
        size_t cap = strcmp(argv[1], "der_small") == 0 ? 5u :
                     C4_P256_DER_SIGNATURE_MAX_BYTES;
        size_t written = 999;
        const bool ok = c4_p256_raw_to_der(input, n, output, cap, &written);
        for (size_t i = cap; i < sizeof(output); ++i) {
            if (output[i] != 0xa5u)
                return 5;
        }
        if (!ok) {
            if (written != 0u)
                return 5;
            printf("1\n");
            return 0;
        }
        if (!written || written > cap)
            return 5;
        printf("0\n");
        print_hex(output, written);
        return 0;
    }
#ifndef C4_DER_ONLY
    if (strcmp(argv[1], "hash") == 0 || strcmp(argv[1], "hash_null") == 0)
        return hash_mode(argv[1], input, n);
    if (strcmp(argv[1], "sign") == 0 || strcmp(argv[1], "no_sign") == 0 ||
        strcmp(argv[1], "public_only") == 0 || strcmp(argv[1], "destroyed_key") == 0)
        return sign_mode(argv[1], input, n);
#endif
    return 1;
}
