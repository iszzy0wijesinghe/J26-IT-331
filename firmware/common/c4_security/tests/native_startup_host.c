/* Host test doubles for NVS + crypto primitives, not ESP32 hardware.
 * Real startup, provisioning and certificate-store code is linked. */
#include "c4_esp_idf_startup.h"
#include "c4_esp_idf_certificate_store.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

static unsigned opens, closes, reads, writes, commits, key_creates, key_opens;
static unsigned csrs, sessions;
static bool namespace_exists = true, has_record, handle_open, key_exists = true;
static bool read_error, write_error, commit_error, session_error, bad_readback;
static esp_err_t forced_open = ESP_OK;
static nvs_open_mode_t last_mode;
static uint8_t record;
static const nvs_handle_t handle_value = 42;
static const uint8_t candidate[] = {0x42};
static uint8_t scratch[C4_MAX_CERTIFICATE_DER_BYTES];
static uint8_t csr[C4_CSR_MAX_DER_BYTES];
static c4_provisioned_runtime runtime;

esp_err_t nvs_open_from_partition(const char *part, const char *ns,
                                   nvs_open_mode_t mode, nvs_handle_t *handle)
{
    assert(strcmp(part, "c4_cert") == 0 && strcmp(ns, "identity") == 0);
    assert(!handle_open);
    ++opens;
    last_mode = mode;
    if (forced_open != ESP_OK) return forced_open;
    if (!namespace_exists && mode == NVS_READONLY) return ESP_ERR_NVS_NOT_FOUND;
    namespace_exists = true;
    *handle = handle_value;
    handle_open = true;
    return ESP_OK;
}
void nvs_close(nvs_handle_t handle)
{
    assert(handle == handle_value && handle_open);
    handle_open = false;
    ++closes;
}
esp_err_t nvs_get_blob(nvs_handle_t handle, const char *key, void *out, size_t *len)
{
    assert(handle == handle_value && handle_open && strcmp(key, C4_NVS_CERTIFICATE_KEY) == 0);
    ++reads;
    if (read_error) return ESP_ERR_TEST_IO;
    if (!has_record) return ESP_ERR_NVS_NOT_FOUND;
    if (out && *len < 1u) return ESP_ERR_NVS_INVALID_LENGTH;
    if (out) *(uint8_t *)out = bad_readback && writes ? 0xff : record;
    *len = 1u;
    return ESP_OK;
}
esp_err_t nvs_set_blob(nvs_handle_t handle, const char *key, const void *data, size_t len)
{
    assert(handle == handle_value && handle_open && last_mode == NVS_READWRITE);
    assert(strcmp(key, C4_NVS_CERTIFICATE_KEY) == 0 && len == 1u && !has_record);
    ++writes;
    if (write_error) return ESP_ERR_TEST_IO;
    record = *(const uint8_t *)data;
    has_record = true;
    return ESP_OK;
}
esp_err_t nvs_commit(nvs_handle_t handle)
{
    assert(handle == handle_value && handle_open && last_mode == NVS_READWRITE);
    ++commits;
    return commit_error ? ESP_ERR_TEST_IO : ESP_OK;
}

psa_status_t c4_persistent_key_open(psa_key_id_t id, bool ready, c4_persistent_key *out)
{
    assert(ready);
    ++key_opens;
    if (!key_exists) return PSA_ERROR_BAD_STATE;
    memset(out, 0, sizeof(*out));
    out->key = id;
    return PSA_SUCCESS;
}
psa_status_t c4_persistent_key_create(psa_key_id_t id, bool ready, bool authorized,
                                      bool entropy, c4_persistent_key *out)
{
    assert(ready && authorized && entropy);
    ++key_creates;
    if (key_exists) return PSA_ERROR_BAD_STATE;
    key_exists = true;
    memset(out, 0, sizeof(*out));
    out->key = id;
    return PSA_SUCCESS;
}
psa_status_t c4_csr_create(psa_key_id_t id, c4_string device, bool ready,
                           bool authorized, bool entropy, uint8_t *out,
                           size_t capacity, size_t *written)
{
    (void)id; (void)device;
    assert(ready && authorized && entropy && capacity >= C4_CSR_MAX_DER_BYTES);
    ++csrs;
    out[0] = 0x30;
    *written = 1u;
    return PSA_SUCCESS;
}
void c4_identity_clear(c4_bound_identity *identity)
{
    if (identity) memset(identity, 0, sizeof(*identity));
}
c4_identity_result c4_identity_bind(psa_key_id_t id, c4_string device, c4_string zone,
    const uint8_t *der, size_t len, const uint8_t pin[C4_SHA256_BYTES],
    c4_bound_identity *out)
{
    (void)device; (void)zone;
    c4_identity_clear(out);
    /* Fake marker only; actual cryptography is tested in native identity/
     * provisioning suites. Reject wrong pin/cert before NVS receives a write. */
    if (len != 1u || der[0] != 0x42 || pin[0] != 0x42)
        return C4_IDENTITY_PIN_MISMATCH;
    out->bound = true;
    out->key = id;
    return C4_IDENTITY_OK;
}
c4_session_result c4_session_start_secure(c4_session *state, const c4_bound_identity *identity)
{
    assert(identity->bound && !state->active);
    ++sessions;
    if (session_error) return C4_SESSION_RNG_FAILED;
    state->active = true;
    state->next_sequence = 1u;
    return C4_SESSION_OK;
}

#define IS(name) (strcmp(which, (name)) == 0)
#define CHECK_NO_IO() assert(opens == 0 && closes == 0 && reads == 0 && writes == 0 && commits == 0)
#define CHECK_INACTIVE() assert(!runtime.identity.bound && !runtime.session.active)
#define CHECK_CLOSED() assert(!handle_open && opens == 1 && closes == 1)

int main(int argc, char **argv)
{
    assert(argc == 2);
    const char *which = argv[1];
    c4_esp_idf_startup_config cfg = {
        .partition_label = "c4_cert", .namespace_name = "identity",
        .nvs_ready = true, .policy_authenticated = true, .entropy_ready = true,
        .policy = {.key_id = 1, .device_id = C4_LITERAL("DEV-01"),
                   .zone_id = C4_LITERAL("Z01"), .storage_ready = true,
                   .expected_sha256 = {0x42}}
    };
    size_t written = 99;
    c4_provision_result rc;
    if (IS("null_config") || IS("bad_partition") || IS("bad_namespace") ||
        IS("no_policy") || IS("nvs_unready") || IS("psa_unready") ||
        IS("entropy_unready") || IS("bad_device") || IS("bad_scratch")) {
        const c4_esp_idf_startup_config *ptr = &cfg;
        c4_provision_result expected = C4_PROVISION_INVALID;
        size_t cap = sizeof(scratch);
        if (IS("null_config")) ptr = NULL;
        if (IS("bad_partition")) cfg.partition_label = "bad/part";
        if (IS("bad_namespace")) cfg.namespace_name = "0123456789abcdef";
        if (IS("no_policy")) {
            cfg.policy_authenticated = false;
            expected = C4_PROVISION_NOT_AUTHORIZED;
        }
        if (IS("nvs_unready") || IS("psa_unready") || IS("entropy_unready")) {
            if (IS("nvs_unready")) cfg.nvs_ready = false;
            if (IS("psa_unready")) cfg.policy.storage_ready = false;
            if (IS("entropy_unready")) cfg.entropy_ready = false;
            expected = C4_PROVISION_NOT_READY;
        }
        if (IS("bad_device")) cfg.policy.device_id = C4_LITERAL("bad device");
        if (IS("bad_scratch")) cap = 0;
        runtime.identity.bound = true; /* stale, inactive identity must clear */
        rc = c4_esp_idf_boot_restore(ptr, scratch, cap, &runtime);
        assert(rc == expected);
        CHECK_NO_IO(); CHECK_INACTIVE();
        assert(key_opens == 0 && key_creates == 0 && sessions == 0);
    } else if (IS("active") || IS("exhausted")) {
        runtime.identity.bound = true;
        runtime.session.active = IS("active");
        runtime.session.exhausted = IS("exhausted");
        runtime.session.next_sequence = 17;
        assert(c4_esp_idf_boot_restore(NULL, NULL, 0, &runtime) == C4_PROVISION_ALREADY_ACTIVE);
        assert(c4_esp_idf_enroll_finish(NULL, false, NULL, 0, NULL, 0, &runtime)
               == C4_PROVISION_ALREADY_ACTIVE);
        assert(runtime.identity.bound && runtime.session.next_sequence == 17);
        assert(runtime.session.active == IS("active"));
        assert(runtime.session.exhausted == IS("exhausted"));
        CHECK_NO_IO();
    } else if (IS("request_unauthorized") || IS("request_small_csr")) {
        rc = c4_esp_idf_enroll_request(&cfg, C4_PROVISION_NEW,
            !IS("request_unauthorized"), scratch, sizeof(scratch),
            csr, IS("request_small_csr") ? 1u : sizeof(csr), &written);
        assert(rc == (IS("request_unauthorized") ?
            C4_PROVISION_NOT_AUTHORIZED : C4_PROVISION_INVALID));
        assert(!written && !key_creates && !csrs);
        CHECK_NO_IO();
    } else if (IS("request_new") || IS("request_resume") ||
               IS("request_missing_namespace") || IS("request_existing") ||
               IS("request_open_error") || IS("request_read_error")) {
        key_exists = IS("request_resume");
        namespace_exists = !IS("request_missing_namespace");
        has_record = IS("request_existing");
        if (IS("request_open_error")) forced_open = ESP_ERR_TEST_IO;
        read_error = IS("request_read_error");
        rc = c4_esp_idf_enroll_request(&cfg,
            IS("request_resume") ? C4_PROVISION_RESUME : C4_PROVISION_NEW,
            true, scratch, sizeof(scratch), csr, sizeof(csr), &written);
        assert(opens == 1 && last_mode == NVS_READONLY && !handle_open);
        assert(writes == 0 && commits == 0 && sessions == 0);
        if (IS("request_existing") || IS("request_open_error") || IS("request_read_error")) {
            assert(rc == (IS("request_existing") ?
                C4_PROVISION_CERT_PRESENT : C4_PROVISION_STORE_FAILED));
            assert(!written && !key_creates && !csrs);
        } else {
            assert(rc == C4_PROVISION_OK && written == 1 && csrs == 1);
            assert(key_creates == (IS("request_resume") ? 0u : 1u));
            assert(key_opens == (IS("request_resume") ? 1u : 0u));
        }
        assert(closes == (IS("request_missing_namespace") || IS("request_open_error") ? 0u : 1u));
        if (IS("request_missing_namespace")) assert(!namespace_exists);
    } else if (IS("restore_missing_namespace") || IS("restore_missing_record") ||
               IS("restore_open_error") || IS("restore_bad_record") ||
               IS("restore_ok") || IS("restore_read_error") || IS("restore_no_key")) {
        namespace_exists = !IS("restore_missing_namespace");
        has_record = IS("restore_ok") || IS("restore_bad_record") || IS("restore_no_key");
        record = IS("restore_bad_record") ? 0xff : 0x42;
        key_exists = !IS("restore_no_key");
        if (IS("restore_open_error")) forced_open = ESP_ERR_TEST_IO;
        read_error = IS("restore_read_error");
        rc = c4_esp_idf_boot_restore(&cfg, scratch, sizeof(scratch), &runtime);
        c4_provision_result expected = C4_PROVISION_NOT_PROVISIONED;
        if (IS("restore_open_error") || IS("restore_read_error")) expected = C4_PROVISION_STORE_FAILED;
        if (IS("restore_bad_record")) expected = C4_PROVISION_CERT_FAILED;
        if (IS("restore_no_key")) expected = C4_PROVISION_KEY_FAILED;
        if (IS("restore_ok")) expected = C4_PROVISION_OK;
        assert(rc == expected && opens == 1 && last_mode == NVS_READONLY && !handle_open);
        assert(!writes && !commits && !key_creates);
        assert(closes == (IS("restore_missing_namespace") || IS("restore_open_error") ? 0u : 1u));
        if (expected == C4_PROVISION_OK) assert(runtime.identity.bound && runtime.session.active);
        else { CHECK_INACTIVE(); assert(!sessions); }
    } else if (IS("finish_unauthorized") || IS("finish_wrong_pin")) {
        if (IS("finish_wrong_pin")) cfg.policy.expected_sha256[0] = 0xff;
        rc = c4_esp_idf_enroll_finish(&cfg, !IS("finish_unauthorized"), candidate,
            sizeof(candidate), scratch, sizeof(scratch), &runtime);
        assert(rc == (IS("finish_wrong_pin") ? C4_PROVISION_CERT_FAILED : C4_PROVISION_NOT_AUTHORIZED));
        CHECK_NO_IO(); CHECK_INACTIVE();
    } else if (IS("finish_ok") || IS("finish_existing") || IS("finish_conflict") ||
               IS("finish_commit_error") || IS("finish_write_error") ||
               IS("finish_open_error") || IS("finish_readback_error") || IS("finish_session_error")) {
        namespace_exists = IS("finish_existing") || IS("finish_conflict");
        has_record = namespace_exists;
        record = IS("finish_conflict") ? 0xff : 0x42;
        write_error = IS("finish_write_error");
        commit_error = IS("finish_commit_error");
        session_error = IS("finish_session_error");
        bad_readback = IS("finish_readback_error");
        if (IS("finish_open_error")) forced_open = ESP_ERR_TEST_IO;
        rc = c4_esp_idf_enroll_finish(&cfg, true, candidate, sizeof(candidate),
                                     scratch, sizeof(scratch), &runtime);
        assert(last_mode == NVS_READWRITE && !key_creates);
        if (IS("finish_open_error")) {
            assert(opens == 1 && !closes && !writes && rc == C4_PROVISION_STORE_FAILED);
        } else { CHECK_CLOSED(); }
        if (IS("finish_ok") || IS("finish_existing")) {
            assert(rc == C4_PROVISION_OK && runtime.identity.bound && runtime.session.active);
            assert(sessions == 1 && has_record && record == 0x42);
            assert(writes == (IS("finish_existing") ? 0u : 1u));
            assert(commits == writes);
        } else {
            CHECK_INACTIVE();
            if (IS("finish_conflict")) {
                assert(rc == C4_PROVISION_CERT_FAILED && !writes && record == 0xff);
            } else if (IS("finish_session_error")) {
                assert(rc == C4_PROVISION_SESSION_FAILED && has_record && writes == 1 && commits == 1);
            } else {
                assert(rc == C4_PROVISION_STORE_FAILED && !sessions);
            }
        }
    } else return 2;
    puts("PASS");
    return 0;
}
