/* Development-only harness; temporary Python-generated test keys enter via
 * stdin, never command-line arguments, files, or output. */
#include "c4_signer.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int nibble(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}

static bool hex_decode(const char *s, uint8_t *out, size_t cap, size_t *len)
{
    const size_t n = strlen(s);
    if (n % 2u || n / 2u > cap)
        return false;
    for (size_t i = 0; i < n / 2u; ++i) {
        const int hi = nibble(s[i * 2u]), lo = nibble(s[i * 2u + 1u]);
        if (hi < 0 || lo < 0)
            return false;
        out[i] = (uint8_t)((hi << 4) | lo);
    }
    *len = n / 2u;
    return true;
}

static void print_hex(const uint8_t *p, size_t n)
{
    for (size_t i = 0; i < n; ++i)
        printf("%02x", (unsigned)p[i]);
    putchar('\n');
}

static bool zeros(const uint8_t *p, size_t n)
{
    for (size_t i = 0; i < n; ++i)
        if (p[i] != 0u)
            return false;
    return true;
}

static c4_string text(const char *s)
{
    return (c4_string){s, strlen(s)};
}

int main(int argc, char **argv)
{
    if (argc != 7)
        return 1;
    const char *mode = argv[1];
    uint8_t certificate[C4_MAX_CERTIFICATE_DER_BYTES + 1u];
    uint8_t fingerprint[C4_SHA256_BYTES], scalar[32];
    size_t cert_len = 0, pin_len = 0, scalar_len = 0;
    char input[68];
    if (!hex_decode(argv[2], certificate, sizeof(certificate), &cert_len) ||
        !hex_decode(argv[3], fingerprint, sizeof(fingerprint), &pin_len) ||
        pin_len != sizeof(fingerprint) || !fgets(input, sizeof(input), stdin))
        return 2;
    input[strcspn(input, "\r\n")] = '\0';
    if (!hex_decode(input, scalar, sizeof(scalar), &scalar_len) ||
        scalar_len != sizeof(scalar))
        return 2;
    psa_status_t rc = psa_crypto_init();
    if (rc != PSA_SUCCESS)
        return 3;
    psa_key_attributes_t attrs = PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_type(&attrs, PSA_KEY_TYPE_ECC_KEY_PAIR(PSA_ECC_FAMILY_SECP_R1));
    psa_set_key_bits(&attrs, 256u);
    psa_set_key_algorithm(&attrs, PSA_ALG_ECDSA(PSA_ALG_SHA_256));
    psa_key_usage_t usage = PSA_KEY_USAGE_SIGN_HASH;
    if (strcmp(mode, "no_sign") == 0)
        usage = PSA_KEY_USAGE_VERIFY_HASH;
    if (strcmp(mode, "exportable") == 0)
        usage |= PSA_KEY_USAGE_EXPORT;
    psa_set_key_usage_flags(&attrs, usage);
    psa_key_id_t key = 0;
    rc = psa_import_key(&attrs, scalar, scalar_len, &key);
    psa_reset_key_attributes(&attrs);
    /* Host-only cleanup; not a claim about secure hardware memory erasure. */
    memset(scalar, 0, sizeof(scalar));
    memset(input, 0, sizeof(input));
    if (rc != PSA_SUCCESS) {
        fprintf(stderr, "test key import: %ld\n", (long)rc);
        return 4;
    }
    c4_bound_identity identity;
    memset(&identity, 0xa5, sizeof(identity));
    c4_identity_result bind = c4_identity_bind(
        key, text(argv[4]), text(argv[5]), certificate, cert_len, fingerprint, &identity);
    printf("%d\n", (int)bind);
    if (bind != C4_IDENTITY_OK) {
        if (identity.bound || !zeros((const uint8_t *)&identity, sizeof(identity)))
            return 5;
        return psa_destroy_key(key) == PSA_SUCCESS ? 0 : 6;
    }
    if (!identity.bound)
        return 5;
    printf("%s\n", identity.certificate_id);
    if (strcmp(mode, "bind") == 0)
        return psa_destroy_key(key) == PSA_SUCCESS ? 0 : 6;

    c4_measurement m = {
        .sensor_instance_id = C4_LITERAL("S1"),
        .sensor_type = C4_LITERAL("tilt"),
        .value = {true, 0.25},
        .unit = C4_LITERAL("deg")
    };
    c4_signed_fields fields = {
        .packet_id = C4_LITERAL("C4-NATIVE-BOUND-1"),
        .device_id = {identity.device_id, identity.device_id_len},
        .zone_id = {identity.zone_id, identity.zone_id_len},
        .observed_at_ms = (int64_t)strtoll(argv[6], NULL, 10),
        .boot_id = C4_LITERAL("bench-boot"),
        .sequence_no = 1,
        .certificate_id = {identity.certificate_id, C4_CERTIFICATE_ID_LEN},
        .measurements = &m,
        .measurement_count = 1,
    };
    if (strcmp(mode, "wrong_device") == 0)
        fields.device_id = C4_LITERAL("OTHER");
    if (strcmp(mode, "wrong_zone") == 0)
        fields.zone_id = C4_LITERAL("OTHER");
    if (strcmp(mode, "wrong_certificate") == 0)
        fields.certificate_id = C4_LITERAL("sha256:invalid");
    if (strcmp(mode, "bad_fields") == 0)
        fields.packet_id = C4_LITERAL("");
    if (strcmp(mode, "clear") == 0)
        c4_identity_clear(&identity);
    if (strcmp(mode, "destroyed") == 0 && psa_destroy_key(key) != PSA_SUCCESS)
        return 6;
    uint8_t canonical[C4_MAX_CANONICAL_BYTES];
    size_t written = 999u;
    c4_crypto_signature signature;
    memset(&signature, 0xa5, sizeof(signature));
    const size_t capacity = strcmp(mode, "small_buffer") == 0 ? 8u : sizeof(canonical);
    c4_sign_result sign = c4_signer_sign_fields(
        &identity, &fields, canonical, capacity, &written, &signature);
    printf("%d\n", (int)sign);
    if (sign == C4_SIGN_OK) {
        if (!written || written > capacity || !signature.signature_der_len ||
            signature.signature_der_len > sizeof(signature.signature_der))
            return 5;
        print_hex(canonical, written);
        print_hex(signature.payload_sha256, sizeof(signature.payload_sha256));
        print_hex(signature.signature_der, signature.signature_der_len);
    } else if (written != 0u || signature.signature_der_len != 0u ||
               !zeros(signature.payload_sha256, sizeof(signature.payload_sha256)) ||
               !zeros(signature.signature_der, sizeof(signature.signature_der))) {
        return 5;
    }
    c4_identity_clear(&identity);
    if (strcmp(mode, "destroyed") != 0 && psa_destroy_key(key) != PSA_SUCCESS)
        return 6;
    return 0;
}
