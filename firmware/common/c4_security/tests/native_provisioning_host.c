/* Host-only file backend for state-machine tests; not production storage. */
#include "c4_provisioning.h"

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

static uint8_t scratch[C4_MAX_CERTIFICATE_DER_BYTES];
static uint8_t der[C4_MAX_CERTIFICATE_DER_BYTES + 1u];
static uint8_t canonical[C4_MAX_CANONICAL_BYTES];
static char wire[16385];
static c4_provisioned_runtime runtime;

int main(int argc, char **argv)
{
    if (argc < 3) return 2;
    char *end = NULL;
    errno = 0;
    unsigned long value = strtoul(argv[2], &end, 10);
    if (errno || end == argv[2] || *end || value > UINT32_MAX) return 2;
    const psa_key_id_t id = (psa_key_id_t)value;
    const char *mode = argv[1];
    if (strcmp(mode, "cleanup") == 0) {
        psa_status_t rc = psa_crypto_init();
        if (rc == PSA_SUCCESS) rc = psa_destroy_key(id);
        printf("%ld\n", (long)rc);
        return 0;
    }
    /* mode id path pin certificate-path device zone observed-ms */
    if (argc != 9) return 2;
    c4_certificate_policy policy = {
        .key_id = id, .device_id = {argv[6], strlen(argv[6])},
        .zone_id = {argv[7], strlen(argv[7])},
        .storage_ready = strcmp(mode, "not_ready") != 0
    };
    if (!pin_from_hex(argv[4], policy.expected_sha256)) return 2;
    file_context ctx = {argv[3], mode, 0, 0};
    c4_certificate_store store = {&ctx, file_read, file_write};
    const bool auth = strcmp(mode, "no_auth") != 0;
    const bool entropy = strcmp(mode, "no_entropy") != 0;
    c4_provision_result rc;
    if (strcmp(mode, "resume") == 0 || strcmp(argv[5], "csr") == 0) {
        uint8_t csr[C4_CSR_MAX_DER_BYTES];
        memset(csr, 0xa5, sizeof(csr));
        size_t len = 0;
        rc = c4_provision_request(&store, &policy,
            strcmp(mode, "resume") == 0 ? C4_PROVISION_RESUME : C4_PROVISION_NEW,
            auth, entropy, scratch, sizeof(scratch),
            csr, strcmp(mode, "small_csr") == 0 ? 1u : sizeof(csr), &len);
        printf("%d %u %u\n", (int)rc, ctx.reads, ctx.writes);
        if (rc == C4_PROVISION_OK) hex(csr, len);
        else {
            if (len != 0) return 3;
            for (size_t i = 0; i < sizeof(csr); ++i)
                if (csr[i] != 0xa5u) return 3;
        }
        return 0;
    }
    if (strcmp(argv[5], "-") == 0) {
        rc = c4_provision_restore(&store, &policy, entropy,
            scratch, sizeof(scratch), &runtime);
    } else {
        FILE *f = fopen(argv[5], "rb");
        if (!f) return 2;
        const size_t n = fread(der, 1, sizeof(der), f);
        const bool io = ferror(f) != 0;
        fclose(f);
        if (io) return 2;
        rc = c4_provision_finish(&store, &policy, auth, entropy,
            der, n, scratch, sizeof(scratch), &runtime);
    }
    printf("%d %u %u\n", (int)rc, ctx.reads, ctx.writes);
    if (rc != C4_PROVISION_OK) {
        if (runtime.identity.bound || runtime.session.active) return 3;
        return 0;
    }
    if (!runtime.identity.bound || !runtime.session.active ||
        runtime.session.next_sequence != 1u) return 3;
    puts(runtime.session.boot_id);
    puts(runtime.identity.certificate_id);
    const c4_measurement measurement = {
        .sensor_instance_id = C4_LITERAL("S1"), .sensor_type = C4_LITERAL("tilt"),
        .value = {true, 0.25}, .unit = C4_LITERAL("deg")
    };
    const c4_telemetry_sample sample = {
        .clock_synchronized = true, .observed_at_ms = strtoll(argv[8], NULL, 10),
        .measurements = &measurement, .measurement_count = 1
    };
    size_t written = 0;
    if (c4_session_prepare_wire(&runtime.session, &runtime.identity, &sample,
            canonical, sizeof(canonical), wire, sizeof(wire), &written) != C4_SESSION_OK ||
        !written || runtime.session.next_sequence != 2u) return 3;
    puts(wire);
    const unsigned old_reads = ctx.reads, old_writes = ctx.writes;
    if (c4_provision_restore(&store, &policy, true, scratch, sizeof(scratch), &runtime)
            != C4_PROVISION_ALREADY_ACTIVE ||
        c4_provision_finish(&store, &policy, true, true, der, 1u,
            scratch, sizeof(scratch), &runtime) != C4_PROVISION_ALREADY_ACTIVE ||
        !runtime.identity.bound || !runtime.session.active ||
        runtime.session.next_sequence != 2u ||
        ctx.reads != old_reads || ctx.writes != old_writes) return 3;
    if (c4_session_prepare_wire(&runtime.session, &runtime.identity, &sample,
            canonical, sizeof(canonical), wire, sizeof(wire), &written) != C4_SESSION_OK ||
        runtime.session.next_sequence != 3u) return 3;
    puts(wire);
    return 0;
}
