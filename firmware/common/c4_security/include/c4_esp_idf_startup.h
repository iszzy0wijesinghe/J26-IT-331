#ifndef GEONEX_C4_ESP_IDF_STARTUP_H
#define GEONEX_C4_ESP_IDF_STARTUP_H

#include "c4_provisioning.h"

/* Platform-owned, independently authenticated configuration. NVS contains
 * only public DER. PSA key persistence is a SEPARATE prerequisite.
 * Labels are NUL-terminated, 1..15 ASCII letters/digits/underscore/hyphen.
 * Caller initializes the dedicated partition, PSA storage and entropy,
 * confirms policy provenance, and serializes all lifecycle operations.
 * Flags are assertions by the platform, not security attestation. */
typedef struct {
    const char *partition_label;
    const char *namespace_name;
    bool nvs_ready;
    bool policy_authenticated;
    bool entropy_ready;
    c4_certificate_policy policy;
} c4_esp_idf_startup_config;

/* Boot restore never opens read/write or creates a namespace/key.
 * Missing namespace/certificate is NOT_PROVISIONED, not authorization
 * for automatic enrollment. Any other storage failure remains a failure.
 * Same fresh/exhausted runtime rules as c4_provision_restore. */
c4_provision_result c4_esp_idf_boot_restore(
    const c4_esp_idf_startup_config *config,
    uint8_t *scratch, size_t scratch_capacity, c4_provisioned_runtime *runtime);

/* Explicit enrollment only. NVS is read-only; absent namespace is treated
 * as an absent certificate. The coordinator controls NEW vs RESUME.
 * A CSR is public and does not activate telemetry. */
c4_provision_result c4_esp_idf_enroll_request(
    const c4_esp_idf_startup_config *config, c4_provision_mode mode,
    bool authorized, uint8_t *scratch, size_t scratch_capacity,
    uint8_t *csr, size_t csr_capacity, size_t *written);

/* Explicit completion only. A read/write namespace is opened lazily, after
 * the coordinator validates the candidate; it may create an empty namespace.
 * Certificate writes use the existing verify/commit/readback guards.
 * Handles never escape these calls; every successful open is closed.
 * No partition initialization, erase, formatting or automatic recovery. */
c4_provision_result c4_esp_idf_enroll_finish(
    const c4_esp_idf_startup_config *config, bool authorized,
    const uint8_t *der, size_t der_length, uint8_t *scratch,
    size_t scratch_capacity, c4_provisioned_runtime *runtime);

#endif
