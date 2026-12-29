/* Host-only file backend for state-machine tests; not production storage. */
#include "c4_certificate_store.h"
#include "c4_csr.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    const char *path;
    const char *mode;
    unsigned reads, writes;
} file_context;

static c4_store_result file_read(void *context, uint8_t *out, size_t cap, size_t *len)
{
    file_context *ctx = context;
    ++ctx->reads;
    *len = 0;
    if (strcmp(ctx->mode, "read_error") == 0)
        return C4_STORE_IO_ERROR;
    FILE *f = fopen(ctx->path, "rb");
    if (!f)
        return errno == ENOENT ? C4_STORE_NOT_FOUND : C4_STORE_IO_ERROR;
    size_t n = fread(out, 1, cap, f);
    int extra = fgetc(f);
    const bool io = ferror(f) != 0;
    fclose(f);
    if (io) return C4_STORE_IO_ERROR;
    if (extra != EOF) return C4_STORE_TOO_LARGE;
    if (strcmp(ctx->mode, "readback_bad") == 0 && ctx->writes && n)
        out[0] ^= 1u;
    *len = n;
    return C4_STORE_OK;
}

static c4_store_result file_write(void *context, const uint8_t *der, size_t len)
{
    file_context *ctx = context;
    ++ctx->writes;
    if (strcmp(ctx->mode, "write_error") == 0)
        return C4_STORE_IO_ERROR;
    if (strcmp(ctx->mode, "race") == 0)
        return C4_STORE_ALREADY_EXISTS;
    FILE *f = fopen(ctx->path, "wbx");
    if (!f)
        return errno == EEXIST ? C4_STORE_ALREADY_EXISTS : C4_STORE_IO_ERROR;
    const size_t n = fwrite(der, 1, len, f);
    const int closed = fclose(f);
    if (n != len || closed != 0 || strcmp(ctx->mode, "commit_error") == 0)
        return C4_STORE_IO_ERROR;
    return C4_STORE_OK;
}

static void hex(const uint8_t *data, size_t len)
{
    for (size_t i = 0; i < len; ++i)
        printf("%02x", (unsigned)data[i]);
    puts("");
}
static int digit(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}
static bool pin_from_hex(const char *s, uint8_t *pin)
{
    if (strlen(s) != 2u * C4_SHA256_BYTES) return false;
    for (size_t i = 0; i < C4_SHA256_BYTES; ++i) {
        int a = digit(s[2u * i]), b = digit(s[2u * i + 1u]);
        if (a < 0 || b < 0) return false;
        pin[i] = (uint8_t)((a << 4) | b);
    }
    return true;
}

int main(int argc, char **argv)
{
    if (argc < 3) return 2;
    char *end = NULL;
    errno = 0;
    unsigned long value = strtoul(argv[2], &end, 10);
    if (errno || end == argv[2] || *end || value > UINT32_MAX) return 2;
    psa_key_id_t id = (psa_key_id_t)value;
    const char *mode = argv[1];
    if (strcmp(mode, "create") == 0) {
        c4_persistent_key key;
        psa_status_t rc = c4_persistent_key_create(id, true, true, true, &key);
        printf("%ld\n", (long)rc);
        if (rc != PSA_SUCCESS) return 0;
        uint8_t csr[C4_CSR_MAX_DER_BYTES];
        size_t n;
        rc = c4_csr_create(id, C4_LITERAL("Z01-STORE-01"), true, true, true,
                           csr, sizeof(csr), &n);
        if (rc != PSA_SUCCESS) return 3;
        hex(csr, n);
        hex(key.public_point, sizeof(key.public_point));
        return 0;
    }
    if (strcmp(mode, "cleanup") == 0) {
        psa_status_t rc = psa_crypto_init();
        if (rc == PSA_SUCCESS) rc = psa_destroy_key(id);
        printf("%ld\n", (long)rc);
        return 0;
    }
    if (argc != 7) return 2;
    /* mode id storage-path expected-pin candidate-path device-id */
    c4_certificate_policy policy = {
        .key_id = id, .device_id = {argv[6], strlen(argv[6])},
        .zone_id = C4_LITERAL("Z01"), .storage_ready = strcmp(mode, "not_ready") != 0
    };
    if (!pin_from_hex(argv[4], policy.expected_sha256)) return 2;
    file_context ctx = {argv[3], mode, 0, 0};
    c4_certificate_store store = {&ctx, file_read, file_write};
    uint8_t scratch[C4_MAX_CERTIFICATE_DER_BYTES];
    uint8_t der[C4_MAX_CERTIFICATE_DER_BYTES + 1u];
    c4_bound_identity identity;
    memset(&identity, 0xa5, sizeof(identity));
    c4_certificate_result rc;
    if (strcmp(argv[5], "-") == 0) {
        rc = c4_certificate_restore(&store, &policy, scratch,
            strcmp(mode, "small_scratch") == 0 ? 1u : sizeof(scratch), &identity);
    } else {
        FILE *f = fopen(argv[5], "rb");
        if (!f) return 2;
        size_t n = fread(der, 1, sizeof(der), f);
        const bool io = ferror(f) != 0;
        fclose(f);
        if (io) return 2;
        rc = c4_certificate_install(&store, &policy, strcmp(mode, "no_auth") != 0,
            der, n, scratch, strcmp(mode, "small_scratch") == 0 ? 1u : sizeof(scratch),
            &identity);
    }
    printf("%d %u %u\n", (int)rc, ctx.reads, ctx.writes);
    if (rc == C4_CERT_STORE_OK) {
        if (!identity.bound || identity.key != id) return 3;
        hex(identity.public_point, sizeof(identity.public_point));
        puts(identity.certificate_id);
    } else {
        const unsigned char *p = (const unsigned char *)&identity;
        for (size_t i = 0; i < sizeof(identity); ++i)
            if (p[i] != 0u) return 3;
    }
    return 0;
}
