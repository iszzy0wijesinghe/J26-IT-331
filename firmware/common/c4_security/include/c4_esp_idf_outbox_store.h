#ifndef GEONEX_C4_ESP_IDF_OUTBOX_STORE_H
#define GEONEX_C4_ESP_IDF_OUTBOX_STORE_H

#include "c4_outbox_persist.h"
#include <nvs.h>

/* Caller opens/initializes a dedicated NVS namespace and retains the
 * handle. This adapter does not initialize, close, erase or reconfigure
 * partitions. The namespace must not be shared with another owner.
 * Serialize access to the complete lifecycle, same as the outbox. */
#define C4_NVS_OUTBOX_SNAPSHOT_KEY "c4_outbox_snap"

typedef struct {
    nvs_handle_t handle;
} c4_nvs_outbox_context;

/* Implements the c4_outbox_store record port over an NVS blob:
 * read -> nvs_get_blob, write -> nvs_set_blob + nvs_commit,
 * erase -> nvs_erase_key + nvs_commit. A committed blob replace is the
 * record-level atomicity the GNXOBX01 format relies on; the trailing
 * SHA-256 still detects any torn or stale record. */
bool c4_nvs_outbox_store_init(nvs_handle_t handle,
    c4_nvs_outbox_context *context, c4_outbox_store *store);

#endif
