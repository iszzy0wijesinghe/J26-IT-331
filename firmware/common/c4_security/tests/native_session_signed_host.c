/* Development-only harness; temporary Python-generated test keys enter via
 * stdin, never command-line arguments, files, or output. */
#include "c4_session_wire.h"
#include <inttypes.h>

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

    c4_session state = {0};
    c4_measurement m = {
        .sensor_instance_id = C4_LITERAL("S1"),
        .sensor_type = C4_LITERAL("tilt"),
        .value = {true, 0.25},
        .unit = C4_LITERAL("deg")
    };
    c4_telemetry_sample sample = {
        .clock_synchronized = true,
        .observed_at_ms = (int64_t)strtoll(argv[6], NULL, 10),
        .measurements = &m,
        .measurement_count = 1
    };
    if (strcmp(mode, "unbound_start") == 0) c4_identity_clear(&identity);
    bool destroyed = false;
    if (strcmp(mode, "destroyed_start") == 0) {
        if (psa_destroy_key(key) != PSA_SUCCESS) return 6;
        destroyed = true;
    }
    if (strcmp(mode, "not_started") != 0) {
        c4_session_result start = c4_session_start_secure(&state, &identity);
        printf("%d\n", (int)start);
        if (start != C4_SESSION_OK) {
            if (state.active || state.next_sequence) return 5;
            return destroyed || psa_destroy_key(key) == PSA_SUCCESS ? 0 : 6;
        }
    } else puts("SKIP");
    if (strcmp(mode, "wrong_device") == 0) identity.device_id[0] = 'X';
    if (strcmp(mode, "wrong_zone") == 0) identity.zone_id[0] = 'X';
    if (strcmp(mode, "clock") == 0) sample.clock_synchronized = false;
    if (strcmp(mode, "invalid_time") == 0) sample.observed_at_ms = 0;
    if (strcmp(mode, "bad_sample") == 0) m.value.present = false;
    if (strcmp(mode, "destroyed") == 0) {
        if (psa_destroy_key(key) != PSA_SUCCESS) return 6;
        destroyed = true;
    }
    uint8_t canonical[C4_MAX_CANONICAL_BYTES];
    char output[C4_MAX_ENVELOPE_BYTES + 1u];
    size_t written = 999u;
    const size_t capacity = strcmp(mode, "small_output") == 0 ? 8u : sizeof(output);
    const size_t scratch_cap = strcmp(mode, "small_scratch") == 0 ? 8u : sizeof(canonical);
    c4_session_result session_rc = c4_session_prepare_wire(
        &state, &identity, &sample, canonical, scratch_cap, output, capacity, &written);
    printf("%d %" PRIu64 "\n", (int)session_rc, state.next_sequence);
    if (session_rc == C4_SESSION_OK) {
        if (!written || written >= capacity || output[written]) return 5;
        print_hex((const uint8_t *)output, written);
    } else if (written || output[0]) return 5;
    if (strcmp(mode, "pair") == 0 || strcmp(mode, "small_output") == 0 ||
        strcmp(mode, "bad_sample") == 0) {
        m.value.present = true;
        m.value.value = 0.5;
        session_rc = c4_session_prepare_wire(&state, &identity, &sample, canonical, sizeof(canonical),
                                     output, sizeof(output), &written);
        printf("%d %" PRIu64 "\n", (int)session_rc, state.next_sequence);
        if (session_rc != C4_SESSION_OK || !written || output[written]) return 5;
        print_hex((const uint8_t *)output, written);
    }
    if (strcmp(mode, "pair") == 0) {
        /* Simulate a real reboot, with independent newly zero-initialized RAM. */
        c4_session reboot = {0};
        session_rc = c4_session_start_secure(&reboot, &identity);
        printf("%d\n", (int)session_rc);
        if (session_rc != C4_SESSION_OK) return 5;
        session_rc = c4_session_prepare_wire(&reboot, &identity, &sample, canonical, sizeof(canonical),
                                     output, sizeof(output), &written);
        printf("%d %" PRIu64 "\n", (int)session_rc, reboot.next_sequence);
        if (session_rc != C4_SESSION_OK || !written || output[written]) return 5;
        print_hex((const uint8_t *)output, written);
    }
    c4_identity_clear(&identity);
    if (!destroyed && psa_destroy_key(key) != PSA_SUCCESS) return 6;
    return 0;
}
