#include "c4_esp_idf_startup.h"
#include "c4_esp_idf_certificate_store.h"

typedef struct {
    const c4_esp_idf_startup_config *config;
    nvs_open_mode_t mode;
    bool attempted;
    bool opened;
    c4_store_result open_result;
    nvs_handle_t handle;
    c4_nvs_certificate_context adapter_context;
    c4_certificate_store adapter;
} lazy_store;

static bool valid_label(const char *label)
{
    if (!label) return false;
    for (size_t i = 0; i <= 15u; ++i) {
        const unsigned char c = (unsigned char)label[i];
        if (!c) return i != 0;
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
              (c >= '0' && c <= '9') || c == '_' || c == '-'))
            return false;
    }
    return false;
}

static c4_provision_result preflight(const c4_esp_idf_startup_config *cfg,
                                     bool authorized)
{
    if (!cfg || !valid_label(cfg->partition_label) || !valid_label(cfg->namespace_name))
        return C4_PROVISION_INVALID;
    if (!authorized || !cfg->policy_authenticated)
        return C4_PROVISION_NOT_AUTHORIZED;
    if (!cfg->nvs_ready || !cfg->policy.storage_ready || !cfg->entropy_ready)
        return C4_PROVISION_NOT_READY;
    return C4_PROVISION_OK;
}

static c4_provision_result runtime_preflight(c4_provisioned_runtime *runtime)
{
    if (!runtime) return C4_PROVISION_INVALID;
    if (runtime->session.active || runtime->session.exhausted)
        return C4_PROVISION_ALREADY_ACTIVE;
    c4_identity_clear(&runtime->identity);
    return C4_PROVISION_OK;
}

static c4_store_result open_once(lazy_store *ctx)
{
    if (ctx->attempted) return ctx->open_result;
    ctx->attempted = true;
    ctx->open_result = C4_STORE_IO_ERROR;
    const esp_err_t rc = nvs_open_from_partition(
        ctx->config->partition_label, ctx->config->namespace_name,
        ctx->mode, &ctx->handle);
    /* Only the documented missing namespace in read-only mode is absence. */
    if (rc == ESP_ERR_NVS_NOT_FOUND && ctx->mode == NVS_READONLY)
        ctx->open_result = C4_STORE_NOT_FOUND;
    if (rc != ESP_OK) return ctx->open_result;
    ctx->opened = true;
    if (c4_nvs_certificate_store_init(ctx->handle, &ctx->adapter_context, &ctx->adapter))
        ctx->open_result = C4_STORE_OK;
    return ctx->open_result;
}

static c4_store_result read_lazy(void *context, uint8_t *out,
                                 size_t cap, size_t *len)
{
    if (!context || !out || !cap || !len) return C4_STORE_IO_ERROR;
    *len = 0;
    lazy_store *ctx = context;
    const c4_store_result rc = open_once(ctx);
    if (rc != C4_STORE_OK) return rc;
    return ctx->adapter.read(ctx->adapter.context, out, cap, len);
}

static c4_store_result write_lazy(void *context, const uint8_t *der, size_t len)
{
    if (!context || !der || !len) return C4_STORE_IO_ERROR;
    lazy_store *ctx = context;
    if (ctx->mode != NVS_READWRITE) return C4_STORE_IO_ERROR;
    const c4_store_result rc = open_once(ctx);
    if (rc != C4_STORE_OK) return rc;
    return ctx->adapter.write_new(ctx->adapter.context, der, len);
}

static void close_store(lazy_store *ctx)
{
    if (ctx->opened) nvs_close(ctx->handle);
}

c4_provision_result c4_esp_idf_boot_restore(
    const c4_esp_idf_startup_config *config,
    uint8_t *scratch, size_t scratch_capacity, c4_provisioned_runtime *runtime)
{
    c4_provision_result rc = runtime_preflight(runtime);
    if (rc != C4_PROVISION_OK) return rc;
    rc = preflight(config, true);
    if (rc != C4_PROVISION_OK) return rc;
    lazy_store ctx = {.config = config, .mode = NVS_READONLY};
    const c4_certificate_store store = {&ctx, read_lazy, NULL};
    rc = c4_provision_restore(&store, &config->policy, config->entropy_ready,
                              scratch, scratch_capacity, runtime);
    close_store(&ctx);
    return rc;
}

c4_provision_result c4_esp_idf_enroll_request(
    const c4_esp_idf_startup_config *config, c4_provision_mode mode,
    bool authorized, uint8_t *scratch, size_t scratch_capacity,
    uint8_t *csr, size_t csr_capacity, size_t *written)
{
    if (!written) return C4_PROVISION_INVALID;
    *written = 0;
    c4_provision_result rc = preflight(config, authorized);
    if (rc != C4_PROVISION_OK) return rc;
    lazy_store ctx = {.config = config, .mode = NVS_READONLY};
    const c4_certificate_store store = {&ctx, read_lazy, NULL};
    rc = c4_provision_request(&store, &config->policy, mode, authorized,
        config->entropy_ready, scratch, scratch_capacity, csr, csr_capacity, written);
    close_store(&ctx);
    return rc;
}

c4_provision_result c4_esp_idf_enroll_finish(
    const c4_esp_idf_startup_config *config, bool authorized,
    const uint8_t *der, size_t der_length, uint8_t *scratch,
    size_t scratch_capacity, c4_provisioned_runtime *runtime)
{
    c4_provision_result rc = runtime_preflight(runtime);
    if (rc != C4_PROVISION_OK) return rc;
    rc = preflight(config, authorized);
    if (rc != C4_PROVISION_OK) return rc;
    lazy_store ctx = {.config = config, .mode = NVS_READWRITE};
    const c4_certificate_store store = {&ctx, read_lazy, write_lazy};
    rc = c4_provision_finish(&store, &config->policy, authorized,
        config->entropy_ready, der, der_length, scratch, scratch_capacity, runtime);
    close_store(&ctx);
    return rc;
}
