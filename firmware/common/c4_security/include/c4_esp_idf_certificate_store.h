#ifndef GEONEX_C4_ESP_IDF_CERTIFICATE_STORE_H
#define GEONEX_C4_ESP_IDF_CERTIFICATE_STORE_H

#include "c4_certificate_store.h"
#include <nvs.h>

/* Caller opens/initializes a dedicated NVS namespace and retains the handle.
 * This adapter does not initialize, close, erase or reconfigure partitions.
 * The namespace must not be shared with another device identity or written
 * by an independent owner. Serialize access to the complete lifecycle.
 */
#define C4_NVS_CERTIFICATE_KEY "c4_cert_der"

typedef struct {
    nvs_handle_t handle;
} c4_nvs_certificate_context;

bool c4_nvs_certificate_store_init(nvs_handle_t handle,
    c4_nvs_certificate_context *context, c4_certificate_store *store);

#endif
