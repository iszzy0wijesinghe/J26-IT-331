#include "c4_esp_idf_certificate_store.h"

#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>

static const char *mode;
static unsigned get_calls, set_calls, commit_calls;
static const uint8_t data[] = {1, 2, 3};

esp_err_t nvs_get_blob(nvs_handle_t handle, const char *key, void *out, size_t *length)
{
    assert(handle == 42 && strcmp(key, C4_NVS_CERTIFICATE_KEY) == 0 && length);
    ++get_calls;
    if (!out) {
        if (strcmp(mode, "write_existing") == 0) {
            *length = sizeof(data);
            return ESP_OK;
        }
        if (strcmp(mode, "write_query_error") == 0)
            return ESP_ERR_TEST_IO;
        return ESP_ERR_NVS_NOT_FOUND;
    }
    if (strcmp(mode, "read_missing") == 0)
        return ESP_ERR_NVS_NOT_FOUND;
    if (strcmp(mode, "read_length") == 0)
        return ESP_ERR_NVS_INVALID_LENGTH;
    if (strcmp(mode, "read_io") == 0)
        return ESP_ERR_TEST_IO;
    assert(*length >= sizeof(data));
    memcpy(out, data, sizeof(data));
    *length = strcmp(mode, "read_bad_size") == 0 ? *length + 1u : sizeof(data);
    return ESP_OK;
}

esp_err_t nvs_set_blob(nvs_handle_t handle, const char *key, const void *value, size_t length)
{
    assert(handle == 42 && strcmp(key, C4_NVS_CERTIFICATE_KEY) == 0);
    assert(length == sizeof(data) && memcmp(value, data, sizeof(data)) == 0);
    ++set_calls;
    return strcmp(mode, "write_set_error") == 0 ? ESP_ERR_TEST_IO : ESP_OK;
}

esp_err_t nvs_commit(nvs_handle_t handle)
{
    assert(handle == 42);
    ++commit_calls;
    return strcmp(mode, "write_commit_error") == 0 ? ESP_ERR_TEST_IO : ESP_OK;
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    mode = argv[1];
    c4_nvs_certificate_context context;
    c4_certificate_store store;
    if (strcmp(mode, "init_null") == 0) {
        assert(!c4_nvs_certificate_store_init(42, &context, NULL));
        assert(!c4_nvs_certificate_store_init(42, NULL, &store));
        assert(!store.context && !store.read && !store.write_new);
    } else {
        assert(c4_nvs_certificate_store_init(42, &context, &store));
        if (strncmp(mode, "read_", 5) == 0) {
            uint8_t buffer[16];
            size_t n = 99;
            c4_store_result rc = strcmp(mode, "read_invalid") == 0 ?
                store.read(store.context, NULL, sizeof(buffer), &n) :
                store.read(store.context, buffer, sizeof(buffer), &n);
            if (strcmp(mode, "read_ok") == 0) {
                assert(rc == C4_STORE_OK && n == sizeof(data));
                assert(memcmp(buffer, data, n) == 0);
            } else {
                assert(n == 0);
                if (strcmp(mode, "read_missing") == 0) assert(rc == C4_STORE_NOT_FOUND);
                else if (strcmp(mode, "read_length") == 0 ||
                         strcmp(mode, "read_bad_size") == 0) assert(rc == C4_STORE_TOO_LARGE);
                else assert(rc == C4_STORE_IO_ERROR);
            }
            assert(get_calls == (strcmp(mode, "read_invalid") == 0 ? 0u : 1u));
            assert(set_calls == 0 && commit_calls == 0);
        } else {
            c4_store_result rc = store.write_new(store.context, data,
                strcmp(mode, "write_large") == 0 ? C4_MAX_CERTIFICATE_DER_BYTES + 1u :
                sizeof(data));
            if (strcmp(mode, "write_existing") == 0) {
                assert(rc == C4_STORE_ALREADY_EXISTS && get_calls == 1 && !set_calls && !commit_calls);
            } else if (strcmp(mode, "write_query_error") == 0) {
                assert(rc == C4_STORE_IO_ERROR && get_calls == 1 && !set_calls && !commit_calls);
            } else if (strcmp(mode, "write_set_error") == 0) {
                assert(rc == C4_STORE_IO_ERROR && get_calls == 1 && set_calls == 1 && !commit_calls);
            } else if (strcmp(mode, "write_commit_error") == 0) {
                assert(rc == C4_STORE_IO_ERROR && get_calls == 1 && set_calls == 1 && commit_calls == 1);
            } else if (strcmp(mode, "write_large") == 0) {
                assert(rc == C4_STORE_TOO_LARGE && !get_calls && !set_calls && !commit_calls);
            } else if (strcmp(mode, "write_ok") == 0) {
                assert(rc == C4_STORE_OK && get_calls == 1 && set_calls == 1 && commit_calls == 1);
            } else return 2;
        }
    }
    puts("PASS");
    return 0;
}
