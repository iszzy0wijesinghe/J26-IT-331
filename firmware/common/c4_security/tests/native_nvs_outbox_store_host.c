/* Native test double for the ESP-IDF NVS blob API, plus contract tests
 * for c4_nvs_outbox_store_init (c4_outbox_store over NVS). In-memory
 * blob only; not the ESP-IDF SDK. */
#include "c4_esp_idf_outbox_store.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

#define BLOB_CAP 8192u
static uint8_t blob[BLOB_CAP];
static size_t blob_len;
static bool blob_present;
static const char *mode;
static unsigned get_calls, set_calls, erase_calls, commit_calls;

esp_err_t nvs_open_from_partition(const char *part, const char *ns,
                                  nvs_open_mode_t m, nvs_handle_t *out)
{
    (void)part; (void)ns; (void)m;
    *out = 42;
    return ESP_OK;
}
void nvs_close(nvs_handle_t handle) { (void)handle; }

esp_err_t nvs_get_blob(nvs_handle_t handle, const char *key, void *out,
                       size_t *length)
{
    assert(handle == 42 && strcmp(key, C4_NVS_OUTBOX_SNAPSHOT_KEY) == 0 &&
           length);
    ++get_calls;
    if (!out) {
        if (!blob_present) return ESP_ERR_NVS_NOT_FOUND;
        *length = blob_len;
        return ESP_OK;
    }
    if (strcmp(mode, "read_io") == 0) return ESP_ERR_TEST_IO;
    if (!blob_present) return ESP_ERR_NVS_NOT_FOUND;
    if (*length < blob_len) return ESP_ERR_NVS_INVALID_LENGTH;
    memcpy(out, blob, blob_len);
    *length = blob_len;
    return ESP_OK;
}

esp_err_t nvs_set_blob(nvs_handle_t handle, const char *key,
                       const void *value, size_t length)
{
    assert(handle == 42 && strcmp(key, C4_NVS_OUTBOX_SNAPSHOT_KEY) == 0);
    ++set_calls;
    if (strcmp(mode, "write_set_error") == 0) return ESP_ERR_TEST_IO;
    if (length > BLOB_CAP) return ESP_ERR_TEST_IO;
    memcpy(blob, value, length);
    blob_len = length;
    blob_present = true;
    return ESP_OK;
}

esp_err_t nvs_erase_key(nvs_handle_t handle, const char *key)
{
    assert(handle == 42 && strcmp(key, C4_NVS_OUTBOX_SNAPSHOT_KEY) == 0);
    ++erase_calls;
    if (strcmp(mode, "erase_error") == 0) return ESP_ERR_TEST_IO;
    blob_present = false;
    blob_len = 0;
    return ESP_OK;
}

esp_err_t nvs_commit(nvs_handle_t handle)
{
    assert(handle == 42);
    ++commit_calls;
    return strcmp(mode, "commit_error") == 0 ? ESP_ERR_TEST_IO : ESP_OK;
}

static uint8_t storage[2u * 256u];
static uint8_t snap_scratch[C4_OUTBOX_SNAPSHOT_MAX_BYTES];

static void make_queue(c4_outbox *q)
{
    memset(q, 0, sizeof(*q));
    c4_outbox_config cfg = {4, 1000, 100, 60000};
    assert(c4_outbox_init(q, storage, sizeof(storage), 2u, 256u, cfg)
           == C4_OUTBOX_OK);
}

static void reset_counts(void)
{
    get_calls = set_calls = erase_calls = commit_calls = 0;
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    mode = argv[1];
    c4_nvs_outbox_context context;
    c4_outbox_store store;

    if (strcmp(mode, "init_null") == 0) {
        assert(!c4_nvs_outbox_store_init(42, &context, NULL));
        assert(!c4_nvs_outbox_store_init(42, NULL, &store));
        assert(!store.read && !store.write && !store.erase);
        puts("PASS");
        return 0;
    }
    assert(c4_nvs_outbox_store_init(42, &context, &store));

    if (strcmp(mode, "roundtrip") == 0) {
        /* Real GNXOBX01 save/load through the NVS port. */
        c4_outbox q = {0};
        make_queue(&q);
        c4_enqueue_receipt enq;
        const uint8_t packet[] = "signed-wire-bytes";
        assert(c4_outbox_enqueue(&q, packet, sizeof(packet) - 1u, 100u,
                                 &enq) == C4_OUTBOX_OK);
        assert(c4_outbox_save(&q, 200u, &store, snap_scratch,
                              sizeof(snap_scratch)) == C4_OUTBOX_PERSIST_OK);
        assert(set_calls == 1 && commit_calls == 1);
        /* "Reboot": fresh queue + smaller monotonic clock. */
        c4_outbox fresh = {0};
        make_queue(&fresh);
        memset(storage, 0, sizeof(storage));
        assert(c4_outbox_load(&fresh, 50u, &store, snap_scratch,
                              sizeof(snap_scratch)) == C4_OUTBOX_PERSIST_OK);
        assert(fresh.count == 1);
        uint8_t tx[256];
        c4_outbox_action action;
        assert(c4_outbox_next(&fresh, 60u, tx, sizeof(tx), &action)
               == C4_OUTBOX_READY);
        assert(action.length == sizeof(packet) - 1u &&
               memcmp(tx, packet, action.length) == 0);
        /* Empty queue erases the record. */
        assert(c4_outbox_finish(&fresh, 60u, action.token,
                                C4_DELIVERY_CONFIRMED) == C4_OUTBOX_DELIVERED);
        assert(c4_outbox_save(&fresh, 70u, &store, snap_scratch,
                              sizeof(snap_scratch)) == C4_OUTBOX_PERSIST_OK);
        assert(erase_calls == 1 && commit_calls == 2 && !blob_present);
        puts("PASS");
        return 0;
    }

    /* Direct port-contract cases. */
    uint8_t buf[128];
    size_t n = 0;
    c4_store_result rc;

    reset_counts();
    rc = store.read(store.context, buf, sizeof(buf), &n);
    assert(rc == C4_STORE_NOT_FOUND && n == 0 && get_calls == 1);

    blob_present = true;
    blob_len = 64;
    memset(blob, 0xAB, blob_len);
    reset_counts();
    n = 0;
    rc = store.read(store.context, buf, 32u, &n);
    assert(rc == C4_STORE_TOO_LARGE && n == 0);
    n = 0;
    rc = store.read(store.context, buf, sizeof(buf), &n);
    assert(rc == C4_STORE_OK && n == 64u && buf[0] == 0xAB);

    reset_counts();
    const uint8_t data[] = {1, 2, 3, 4};
    if (strcmp(mode, "write_ok") == 0) {
        rc = store.write(store.context, data, sizeof(data));
        assert(rc == C4_STORE_OK && set_calls == 1 && commit_calls == 1);
    } else if (strcmp(mode, "write_set_error") == 0) {
        rc = store.write(store.context, data, sizeof(data));
        assert(rc == C4_STORE_IO_ERROR && set_calls == 1 && !commit_calls);
    } else if (strcmp(mode, "commit_error") == 0) {
        rc = store.write(store.context, data, sizeof(data));
        assert(rc == C4_STORE_IO_ERROR && set_calls == 1 && commit_calls == 1);
    } else if (strcmp(mode, "write_too_large") == 0) {
        rc = store.write(store.context, blob,
                         C4_OUTBOX_SNAPSHOT_MAX_BYTES + 1u);
        assert(rc == C4_STORE_IO_ERROR && !set_calls && !commit_calls);
    } else if (strcmp(mode, "erase_ok") == 0) {
        rc = store.erase(store.context);
        assert(rc == C4_STORE_OK && erase_calls == 1 && commit_calls == 1);
    } else if (strcmp(mode, "erase_error") == 0) {
        rc = store.erase(store.context);
        assert(rc == C4_STORE_IO_ERROR && erase_calls == 1 && !commit_calls);
    } else {
        return 2;
    }
    puts("PASS");
    return 0;
}
