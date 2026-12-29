#include "c4_esp_idf_outbox_store.h"

#include <string.h>

static c4_store_result nvs_read(void *context, uint8_t *out,
                                size_t capacity, size_t *length)
{
    if (!length)
        return C4_STORE_IO_ERROR;
    *length = 0;
    if (!context || !out || capacity == 0u)
        return C4_STORE_IO_ERROR;
    const c4_nvs_outbox_context *ctx = context;
    size_t n = capacity;
    esp_err_t rc = nvs_get_blob(ctx->handle, C4_NVS_OUTBOX_SNAPSHOT_KEY,
                                out, &n);
    if (rc == ESP_ERR_NVS_NOT_FOUND)
        return C4_STORE_NOT_FOUND;
    if (rc == ESP_ERR_NVS_INVALID_LENGTH)
        return C4_STORE_TOO_LARGE;
    if (rc != ESP_OK)
        return C4_STORE_IO_ERROR;
    if (n > capacity || n > C4_OUTBOX_SNAPSHOT_MAX_BYTES)
        return C4_STORE_TOO_LARGE;
    *length = n;
    return C4_STORE_OK;
}

static c4_store_result nvs_write(void *context, const uint8_t *data,
                                 size_t length)
{
    if (!context || !data || length == 0u ||
        length > C4_OUTBOX_SNAPSHOT_MAX_BYTES)
        return C4_STORE_IO_ERROR;
    const c4_nvs_outbox_context *ctx = context;
    esp_err_t rc = nvs_set_blob(ctx->handle, C4_NVS_OUTBOX_SNAPSHOT_KEY,
                                data, length);
    if (rc != ESP_OK)
        return C4_STORE_IO_ERROR;
    return nvs_commit(ctx->handle) == ESP_OK ? C4_STORE_OK
                                             : C4_STORE_IO_ERROR;
}

static c4_store_result nvs_erase(void *context)
{
    if (!context)
        return C4_STORE_IO_ERROR;
    const c4_nvs_outbox_context *ctx = context;
    esp_err_t rc = nvs_erase_key(ctx->handle, C4_NVS_OUTBOX_SNAPSHOT_KEY);
    if (rc != ESP_OK && rc != ESP_ERR_NVS_NOT_FOUND)
        return C4_STORE_IO_ERROR;
    return nvs_commit(ctx->handle) == ESP_OK ? C4_STORE_OK
                                             : C4_STORE_IO_ERROR;
}

bool c4_nvs_outbox_store_init(nvs_handle_t handle,
    c4_nvs_outbox_context *context, c4_outbox_store *store)
{
    if (!store)
        return false;
    memset(store, 0, sizeof(*store));
    if (!context)
        return false;
    context->handle = handle;
    store->context = context;
    store->read = nvs_read;
    store->write = nvs_write;
    store->erase = nvs_erase;
    return true;
}
