#include "c4_provisioning.h"

static bool valid_device(c4_string value)
{
    if (!value.data || !value.len || value.len > C4_CSR_MAX_DEVICE_ID_BYTES)
        return false;
    for (size_t i = 0; i < value.len; ++i) {
        unsigned char c = (unsigned char)value.data[i];
        if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
              (c >= '0' && c <= '9') || c == '-' || c == '_' ||
              c == '.' || c == '~'))
            return false;
    }
    return true;
}

static bool valid_zone(c4_string value)
{
    if (!value.data || !value.len || value.len > C4_MAX_STRING_BYTES)
        return false;
    for (size_t i = 0; i < value.len; ++i) {
        unsigned char c = (unsigned char)value.data[i];
        if (c < 0x21u || c > 0x7eu) return false;
    }
    return true;
}

static bool valid_config(const c4_certificate_store *store,
    const c4_certificate_policy *policy, const uint8_t *scratch, size_t capacity)
{
    return store && store->read && policy &&
        policy->key_id >= PSA_KEY_ID_USER_MIN && policy->key_id <= PSA_KEY_ID_USER_MAX &&
        valid_device(policy->device_id) && valid_zone(policy->zone_id) &&
        scratch && capacity >= C4_MAX_CERTIFICATE_DER_BYTES;
}

c4_provision_result c4_provision_request(
    const c4_certificate_store *store, const c4_certificate_policy *policy,
    c4_provision_mode mode, bool authorized, bool entropy_ready,
    uint8_t *scratch, size_t scratch_capacity,
    uint8_t *csr, size_t csr_capacity, size_t *written)
{
    if (!written) return C4_PROVISION_INVALID;
    *written = 0;
    if (!valid_config(store, policy, scratch, scratch_capacity) ||
        !csr || csr_capacity < C4_CSR_MAX_DER_BYTES ||
        (mode != C4_PROVISION_NEW && mode != C4_PROVISION_RESUME))
        return C4_PROVISION_INVALID;
    if (!authorized) return C4_PROVISION_NOT_AUTHORIZED;
    if (!policy->storage_ready || !entropy_ready) return C4_PROVISION_NOT_READY;
    size_t len = 0;
    const c4_store_result status = store->read(
        store->context, scratch, C4_MAX_CERTIFICATE_DER_BYTES, &len);
    if (status == C4_STORE_OK) return C4_PROVISION_CERT_PRESENT;
    if (status != C4_STORE_NOT_FOUND) return C4_PROVISION_STORE_FAILED;

    c4_persistent_key key;
    const psa_status_t rc = mode == C4_PROVISION_NEW
        ? c4_persistent_key_create(policy->key_id, true, true, true, &key)
        : c4_persistent_key_open(policy->key_id, true, &key);
    if (rc != PSA_SUCCESS) return C4_PROVISION_KEY_FAILED;
    if (c4_csr_create(policy->key_id, policy->device_id, true, true, true,
                      csr, csr_capacity, written) != PSA_SUCCESS)
        return C4_PROVISION_CSR_FAILED;
    return C4_PROVISION_OK;
}

static c4_provision_result preflight(const c4_certificate_store *store,
    const c4_certificate_policy *policy, bool entropy_ready,
    uint8_t *scratch, size_t cap, c4_provisioned_runtime *runtime)
{
    if (!runtime) return C4_PROVISION_INVALID;
    if (runtime->session.active || runtime->session.exhausted)
        return C4_PROVISION_ALREADY_ACTIVE;
    c4_identity_clear(&runtime->identity);
    if (!valid_config(store, policy, scratch, cap))
        return C4_PROVISION_INVALID;
    if (!policy->storage_ready || !entropy_ready)
        return C4_PROVISION_NOT_READY;
    return C4_PROVISION_OK;
}

static c4_provision_result activate(c4_certificate_result cert,
    c4_provisioned_runtime *runtime)
{
    if (cert != C4_CERT_STORE_OK) {
        c4_identity_clear(&runtime->identity);
        if (cert == C4_CERT_STORE_NOT_PROVISIONED) return C4_PROVISION_NOT_PROVISIONED;
        if (cert == C4_CERT_STORE_KEY_UNAVAILABLE) return C4_PROVISION_KEY_FAILED;
        if (cert == C4_CERT_STORE_STORAGE_ERROR || cert == C4_CERT_STORE_READBACK_FAILED)
            return C4_PROVISION_STORE_FAILED;
        return C4_PROVISION_CERT_FAILED;
    }
    if (c4_session_start_secure(&runtime->session, &runtime->identity) != C4_SESSION_OK) {
        c4_identity_clear(&runtime->identity);
        return C4_PROVISION_SESSION_FAILED;
    }
    return C4_PROVISION_OK;
}

c4_provision_result c4_provision_finish(
    const c4_certificate_store *store, const c4_certificate_policy *policy,
    bool authorized, bool entropy_ready,
    const uint8_t *certificate_der, size_t certificate_len,
    uint8_t *scratch, size_t scratch_capacity, c4_provisioned_runtime *runtime)
{
    c4_provision_result rc = preflight(store, policy, entropy_ready, scratch,
                                      scratch_capacity, runtime);
    if (rc != C4_PROVISION_OK) return rc;
    if (!authorized) return C4_PROVISION_NOT_AUTHORIZED;
    if (!store->write_new || !certificate_der || !certificate_len ||
        certificate_len > C4_MAX_CERTIFICATE_DER_BYTES) return C4_PROVISION_INVALID;
    return activate(c4_certificate_install(store, policy, authorized,
        certificate_der, certificate_len, scratch, scratch_capacity, &runtime->identity),
        runtime);
}

c4_provision_result c4_provision_restore(
    const c4_certificate_store *store, const c4_certificate_policy *policy,
    bool entropy_ready, uint8_t *scratch, size_t scratch_capacity,
    c4_provisioned_runtime *runtime)
{
    c4_provision_result rc = preflight(store, policy, entropy_ready, scratch,
                                      scratch_capacity, runtime);
    if (rc != C4_PROVISION_OK) return rc;
    return activate(c4_certificate_restore(store, policy, scratch,
        scratch_capacity, &runtime->identity), runtime);
}
