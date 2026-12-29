/* Host-only CSR interop harness. Never deploy or reuse its generated keys. */
#include "c4_csr.h"
#include "c4_signer.h"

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

static int nibble(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}

static bool parse_pin(const char *s, uint8_t pin[C4_SHA256_BYTES])
{
    if (strlen(s) != 2u * C4_SHA256_BYTES) return false;
    for (size_t i = 0; i < C4_SHA256_BYTES; ++i) {
        int a = nibble(s[2u * i]), b = nibble(s[2u * i + 1u]);
        if (a < 0 || b < 0) return false;
        pin[i] = (uint8_t)((a << 4) | b);
    }
    return true;
}

static int bind_mode(psa_key_id_t id, c4_string device, const char *path, const char *pin_hex)
{
    uint8_t pin[C4_SHA256_BYTES];
    if (!parse_pin(pin_hex, pin)) return 2;
    uint8_t cert[C4_MAX_CERTIFICATE_DER_BYTES];
    FILE *f = fopen(path, "rb");
    if (!f) return 2;
    size_t n = fread(cert, 1, sizeof(cert), f);
    const bool ok = feof(f) != 0 || fgetc(f) == EOF;
    const bool io_error = ferror(f) != 0;
    fclose(f);
    if (!ok || io_error || n == 0u) return 2;
    c4_persistent_key key;
    if (c4_persistent_key_open(id, true, &key) != PSA_SUCCESS) return 3;
    c4_bound_identity identity;
    const c4_identity_result rc = c4_identity_bind(
        key.key, device, C4_LITERAL("Z01"), cert, n, pin, &identity);
    printf("%d\n", (int)rc);
    if (rc != C4_IDENTITY_OK)
        return identity.bound ? 3 : 0;
    if (!identity.bound) return 3;
    print_hex(identity.public_point, sizeof(identity.public_point));
    puts(identity.certificate_id);
    c4_identity_clear(&identity);
    return 0;
}

int main(int argc, char **argv)
{
    if (argc < 3) return 2;
    char *end = NULL;
    errno = 0;
    unsigned long value = strtoul(argv[2], &end, 10);
    if (errno || end == argv[2] || *end != '\0' || value > UINT32_MAX) return 2;
    const psa_key_id_t id = (psa_key_id_t)value;
    const char *mode = argv[1];
    if (strcmp(mode, "create") == 0) {
        c4_persistent_key key;
        psa_status_t rc = c4_persistent_key_create(id, true, true, true, &key);
        printf("%ld\n", (long)rc);
        if (rc == PSA_SUCCESS)
            print_hex(key.public_point, sizeof(key.public_point));
        return 0;
    }
    if (strcmp(mode, "cleanup") == 0) {
        psa_status_t rc = psa_crypto_init();
        if (rc == PSA_SUCCESS) rc = psa_destroy_key(id);
        printf("%ld\n", (long)rc);
        return 0;
    }
    if (argc < 4) return 2;
    c4_string device = {argv[3], strlen(argv[3])};
    if (strcmp(mode, "bind") == 0)
        return argc == 6 ? bind_mode(id, device, argv[4], argv[5]) : 2;
    if (strcmp(mode, "embedded_nul") == 0)
        device = (c4_string){"AB\0CD", 5u};
    if (strcmp(mode, "null_device") == 0)
        device = (c4_string){NULL, 1u};
    const bool authorized = strcmp(mode, "no_auth") != 0;
    const bool storage = strcmp(mode, "no_storage") != 0;
    const bool entropy = strcmp(mode, "no_entropy") != 0;
    uint8_t bytes[C4_CSR_MAX_DER_BYTES + 1u];
    memset(bytes, 0xa5, sizeof(bytes));
    size_t written = 999u;
    size_t capacity = C4_CSR_MAX_DER_BYTES;
    if (strcmp(mode, "small") == 0) capacity = 16u;
    if (strcmp(mode, "zero") == 0) capacity = 0u;
    psa_status_t rc = c4_csr_create(id, device, storage, authorized, entropy,
        strcmp(mode, "null_output") == 0 ? NULL : bytes, capacity,
        strcmp(mode, "null_written") == 0 ? NULL : &written);
    if (rc != PSA_SUCCESS) {
        if (strcmp(mode, "null_written") != 0 && written != 0u) return 3;
        for (size_t i = 0; i < sizeof(bytes); ++i)
            if (bytes[i] != 0xa5u) return 3;
    } else {
        if (written == 0 || written > capacity) return 3;
        for (size_t i = written; i < sizeof(bytes); ++i)
            if (bytes[i] != 0xa5u) return 3;
    }
    printf("%ld\n", (long)rc);
    if (rc == PSA_SUCCESS) print_hex(bytes, written);
    return 0;
}
