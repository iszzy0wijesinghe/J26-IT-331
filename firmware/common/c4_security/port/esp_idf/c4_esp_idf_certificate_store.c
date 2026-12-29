#include "c4_esp_idf_certificate_store.h"

#include <string.h>

static c4_store_result nvs_read(void *context, uint8_t *out,
                                size_t capacity, size_t *length)
{
    if (!length)
        return C4_STORE_IO_ERROR;
    *length = 0;
    if (!context || !out || capacity == 0u)
        return C4_STORE_IO_ERROR;
    const c4_nvs_certificate_context *ctx = context;
    size_t n = capacity;
    esp_err_t rc = nvs_get_blob(ctx->handle, C4_NVS_CERTIFICATE_KEY, out, &n);
    if (rc == ESP_ERR_NVS_NOT_FOUND)
        return C4_STORE_NOT_FOUND;
    if (rc == ESP_ERR_NVS_INVALID_LENGTH)
        return C4_STORE_TOO_LARGE;
    if (rc != ESP_OK)
        return C4_STORE_IO_ERROR;
    if (n > capacity || n > C4_MAX_CERTIFICATE_DER_BYTES)
        return C4_STORE_TOO_LARGE;
    *length = n;
    return C4_STORE_OK;
}

static c4_store_result nvs_write_new(void *context, const uint8_t *der, size_t length)
{
    if (!context || !der || length == 0u)
        return C4_STORE_IO_ERROR;
    if (length > C4_MAX_CERTIFICATE_DER_BYTES)
        return C4_STORE_TOO_LARGE;
    const c4_nvs_certificate_context *ctx = context;
    size_t existing = 0;
    esp_err_t rc = nvs_get_blob(ctx->handle, C4_NVS_CERTIFICATE_KEY, NULL, &existing);
    if (rc == ESP_OK)
        return C4_STORE_ALREADY_EXISTS;
    /* A type mismatch, invalid handle or other failure is not absence. */
    if (rc != ESP_ERR_NVS_NOT_FOUND)
        return C4_STORE_IO_ERROR;
    rc = nvs_set_blob(ctx->handle, C4_NVS_CERTIFICATE_KEY, der, length);
    if (rc != ESP_OK)
        return C4_STORE_IO_ERROR;
    return nvs_commit(ctx->handle) == ESP_OK ? C4_STORE_OK : C4_STORE_IO_ERROR;
}

bool c4_nvs_certificate_store_init(nvs_handle_t handle,
    c4_nvs_certificate_context *context, c4_certificate_store *store)
{
    if (!store)
        return false;
    memset(store, 0, sizeof(*store));
    if (!context)
        return false;
    context->handle = handle;
    store->context = context;
    store->read = nvs_read;
    store->write_new = nvs_write_new;
    return true;
}
