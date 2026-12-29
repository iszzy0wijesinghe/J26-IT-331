#include "c4_certificate_store.h"

#include <string.h>

static bool valid_arguments(const c4_certificate_store *store,
                            const c4_certificate_policy *policy,
                            const uint8_t *scratch, size_t cap)
{
    return store && store->read && policy && policy->device_id.data &&
        policy->device_id.len && policy->device_id.len <= C4_MAX_STRING_BYTES &&
        policy->zone_id.data && policy->zone_id.len &&
        policy->zone_id.len <= C4_MAX_STRING_BYTES &&
        scratch && cap >= C4_MAX_CERTIFICATE_DER_BYTES;
}

static c4_certificate_result bind(const c4_certificate_policy *policy,
    const uint8_t *data, size_t length, c4_bound_identity *identity)
{
    c4_persistent_key key;
    if (c4_persistent_key_open(policy->key_id, policy->storage_ready, &key) != PSA_SUCCESS)
        return C4_CERT_STORE_KEY_UNAVAILABLE;
    if (c4_identity_bind(key.key, policy->device_id, policy->zone_id,
                         data, length, policy->expected_sha256,
                         identity) != C4_IDENTITY_OK)
        return C4_CERT_STORE_BIND_FAILED;
    return C4_CERT_STORE_OK;
}

static c4_certificate_result read_certificate(const c4_certificate_store *store,
    uint8_t *scratch, size_t *length)
{
    *length = 0;
    const c4_store_result status = store->read(store->context, scratch,
                                               C4_MAX_CERTIFICATE_DER_BYTES, length);
    if (status == C4_STORE_NOT_FOUND)
        return C4_CERT_STORE_NOT_PROVISIONED;
    if (status == C4_STORE_TOO_LARGE)
        return C4_CERT_STORE_OVERSIZED;
    if (status != C4_STORE_OK)
        return C4_CERT_STORE_STORAGE_ERROR;
    if (*length > C4_MAX_CERTIFICATE_DER_BYTES)
        return C4_CERT_STORE_OVERSIZED;
    if (*length == 0u)
        return C4_CERT_STORE_BIND_FAILED;
    return C4_CERT_STORE_OK;
}

c4_certificate_result c4_certificate_restore(
    const c4_certificate_store *store, const c4_certificate_policy *policy,
    uint8_t *scratch, size_t scratch_capacity, c4_bound_identity *out)
{
    if (!out)
        return C4_CERT_STORE_INVALID_ARGUMENT;
    c4_identity_clear(out);
    if (!valid_arguments(store, policy, scratch, scratch_capacity))
        return C4_CERT_STORE_INVALID_ARGUMENT;
    if (!policy->storage_ready)
        return C4_CERT_STORE_STORAGE_ERROR;
    size_t length;
    c4_certificate_result rc = read_certificate(store, scratch, &length);
    if (rc == C4_CERT_STORE_OK)
        rc = bind(policy, scratch, length, out);
    if (rc != C4_CERT_STORE_OK)
        c4_identity_clear(out);
    return rc;
}

c4_certificate_result c4_certificate_install(
    const c4_certificate_store *store, const c4_certificate_policy *policy,
    bool authorized, const uint8_t *certificate_der, size_t certificate_len,
    uint8_t *scratch, size_t scratch_capacity, c4_bound_identity *out)
{
    if (!out)
        return C4_CERT_STORE_INVALID_ARGUMENT;
    c4_identity_clear(out);
    if (!valid_arguments(store, policy, scratch, scratch_capacity) ||
        !store->write_new || !certificate_der || certificate_len == 0u)
        return C4_CERT_STORE_INVALID_ARGUMENT;
    if (certificate_len > C4_MAX_CERTIFICATE_DER_BYTES)
        return C4_CERT_STORE_OVERSIZED;
    if (!authorized)
        return C4_CERT_STORE_NOT_AUTHORIZED;
    if (!policy->storage_ready)
        return C4_CERT_STORE_STORAGE_ERROR;

    /* Validate candidate using the independently authenticated pin and key
     * before touching storage; do not expose that temporary bound identity. */
    c4_bound_identity candidate;
    c4_identity_clear(&candidate);
    const c4_certificate_result checked = bind(policy, certificate_der,
                                               certificate_len, &candidate);
    c4_identity_clear(&candidate);
    if (checked != C4_CERT_STORE_OK)
        return checked;

    size_t existing;
    c4_certificate_result rc = read_certificate(store, scratch, &existing);
    if (rc == C4_CERT_STORE_OK) {
        if (existing != certificate_len || memcmp(scratch, certificate_der, existing) != 0)
            return C4_CERT_STORE_CONFLICT;
        /* Same public certificate, already durable as far as backend knows. */
    } else if (rc == C4_CERT_STORE_NOT_PROVISIONED) {
        const c4_store_result written = store->write_new(store->context,
                                                       certificate_der, certificate_len);
        if (written == C4_STORE_ALREADY_EXISTS)
            return C4_CERT_STORE_CONFLICT;
        if (written != C4_STORE_OK)
            return C4_CERT_STORE_STORAGE_ERROR;
        rc = read_certificate(store, scratch, &existing);
        if (rc != C4_CERT_STORE_OK || existing != certificate_len ||
            memcmp(scratch, certificate_der, certificate_len) != 0)
            return C4_CERT_STORE_READBACK_FAILED;
    } else {
        return rc;
    }
    rc = bind(policy, scratch, existing, out);
    if (rc != C4_CERT_STORE_OK)
        c4_identity_clear(out);
    return rc;
}
