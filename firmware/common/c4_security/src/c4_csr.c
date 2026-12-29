#include "c4_csr.h"

#include <string.h>

/* Minimal bounded DER serialization for a single fixed PKCS#10 profile.
 * All cryptography uses existing PSA and C4 helpers. No ASN.1 parser. */
typedef struct {
    uint8_t *begin;
    uint8_t *p;
} writer;

static bool put(writer *w, const void *data, size_t n)
{
    if (n > (size_t)(w->p - w->begin))
        return false;
    w->p -= n;
    memcpy(w->p, data, n);
    return true;
}

static bool wrap(writer *w, uint8_t tag, const uint8_t *end)
{
    const size_t n = (size_t)(end - w->p);
    uint8_t header[4];
    header[0] = tag;
    size_t len = 2;
    if (n < 128u) {
        header[1] = (uint8_t)n;
    } else if (n <= 255u) {
        header[1] = 0x81u;
        header[2] = (uint8_t)n;
        len = 3;
    } else if (n <= 65535u) {
        header[1] = 0x82u;
        header[2] = (uint8_t)(n >> 8);
        header[3] = (uint8_t)n;
        len = 4;
    } else {
        return false;
    }
    return put(w, header, len);
}

static bool valid_device(c4_string value)
{
    if (!value.data || !value.len || value.len > C4_CSR_MAX_DEVICE_ID_BYTES)
        return false;
    for (size_t i = 0; i < value.len; ++i) {
        const unsigned char c = (unsigned char)value.data[i];
        if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
              (c >= '0' && c <= '9') || c == '-' || c == '_' ||
              c == '.' || c == '~'))
            return false;
    }
    return true;
}

static const uint8_t version_zero[] = {0x02, 0x01, 0x00};
static const uint8_t common_name_oid[] = {0x06, 0x03, 0x55, 0x04, 0x03};
static const uint8_t san_oid[] = {0x06, 0x03, 0x55, 0x1d, 0x11};
static const uint8_t extension_request_oid[] = {
    0x06, 0x09, 0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x09, 0x0e
};
/* DER id-ecPublicKey + named curve prime256v1 + uncompressed point prefix. */
static const uint8_t spki_prefix[] = {
    0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2a, 0x86, 0x48,
    0xce, 0x3d, 0x02, 0x01, 0x06, 0x08, 0x2a, 0x86, 0x48,
    0xce, 0x3d, 0x03, 0x01, 0x07, 0x03, 0x42, 0x00
};
/* ECDSA-with-SHA256 AlgorithmIdentifier, with absent parameters. */
static const uint8_t signature_alg[] = {
    0x30, 0x0a, 0x06, 0x08, 0x2a, 0x86, 0x48, 0xce, 0x3d, 0x04, 0x03, 0x02
};
static const char device_prefix[] = "geonex:device:";

static bool write_attributes(writer *w, c4_string device)
{
    const uint8_t *end = w->p;
    /* [0] IMPLICIT SET OF Attribute:
     * extensionRequest, SET containing Extensions, one noncritical SAN
     * Extension, OCTET STRING containing GeneralNames with one URI [6]. */
    return put(w, device.data, device.len)
        && put(w, device_prefix, sizeof(device_prefix) - 1u)
        && wrap(w, 0x86u, end) /* URI: context-specific primitive [6] */
        && wrap(w, 0x30u, end) /* GeneralNames */
        && wrap(w, 0x04u, end) /* extension extnValue */
        && put(w, san_oid, sizeof(san_oid))
        && wrap(w, 0x30u, end) /* Extension */
        && wrap(w, 0x30u, end) /* Extensions */
        && wrap(w, 0x31u, end) /* Attribute.values SET OF */
        && put(w, extension_request_oid, sizeof(extension_request_oid))
        && wrap(w, 0x30u, end) /* Attribute */
        && wrap(w, 0xa0u, end); /* attributes [0] IMPLICIT */
}

static bool write_subject(writer *w, c4_string device)
{
    const uint8_t *end = w->p;
    return put(w, device.data, device.len)
        && wrap(w, 0x0cu, end) /* UTF8String */
        && put(w, common_name_oid, sizeof(common_name_oid))
        && wrap(w, 0x30u, end) /* AttributeTypeAndValue */
        && wrap(w, 0x31u, end) /* RelativeDistinguishedName */
        && wrap(w, 0x30u, end); /* Name */
}

psa_status_t c4_csr_create(psa_key_id_t id, c4_string device_id,
                           bool storage_ready, bool authorized,
                           bool entropy_ready, uint8_t *out,
                           size_t capacity, size_t *written)
{
    if (!written)
        return PSA_ERROR_INVALID_ARGUMENT;
    *written = 0;
    if (!out || !valid_device(device_id))
        return PSA_ERROR_INVALID_ARGUMENT;
    if (!authorized)
        return PSA_ERROR_NOT_PERMITTED;
    if (!storage_ready || !entropy_ready)
        return PSA_ERROR_BAD_STATE;
    if (!capacity)
        return PSA_ERROR_BUFFER_TOO_SMALL;

    c4_persistent_key key;
    psa_status_t rc = c4_persistent_key_open(id, storage_ready, &key);
    if (rc != PSA_SUCCESS)
        return rc;

    uint8_t tbs[C4_CSR_MAX_DER_BYTES];
    writer info = {tbs, tbs + sizeof(tbs)};
    const uint8_t *tbs_end = info.p;
    if (!write_attributes(&info, device_id) ||
        !put(&info, key.public_point, sizeof(key.public_point)) ||
        !put(&info, spki_prefix, sizeof(spki_prefix)) ||
        !write_subject(&info, device_id) ||
        !put(&info, version_zero, sizeof(version_zero)) ||
        !wrap(&info, 0x30u, tbs_end))
        return PSA_ERROR_BUFFER_TOO_SMALL;
    const size_t tbs_len = (size_t)(tbs_end - info.p);

    uint8_t digest[C4_SHA256_BYTES];
    rc = c4_crypto_sha256(info.p, tbs_len, digest);
    if (rc != PSA_SUCCESS)
        return rc;
    uint8_t raw[C4_P256_RAW_SIGNATURE_BYTES];
    size_t raw_len = 0;
    rc = psa_sign_hash(key.key, PSA_ALG_ECDSA(PSA_ALG_SHA_256), digest,
                       sizeof(digest), raw, sizeof(raw), &raw_len);
    if (rc != PSA_SUCCESS)
        return rc;
    uint8_t signature[C4_P256_DER_SIGNATURE_MAX_BYTES];
    size_t signature_len = 0;
    if (!c4_p256_raw_to_der(raw, raw_len, signature, sizeof(signature), &signature_len))
        return PSA_ERROR_CORRUPTION_DETECTED;

    uint8_t encoded[C4_CSR_MAX_DER_BYTES];
    writer request = {encoded, encoded + sizeof(encoded)};
    const uint8_t *end = request.p;
    const uint8_t unused_bits = 0;
    if (!put(&request, signature, signature_len) ||
        !put(&request, &unused_bits, 1u) ||
        !wrap(&request, 0x03u, end) ||
        !put(&request, signature_alg, sizeof(signature_alg)) ||
        !put(&request, info.p, tbs_len) ||
        !wrap(&request, 0x30u, end))
        return PSA_ERROR_BUFFER_TOO_SMALL;
    const size_t len = (size_t)(end - request.p);
    if (len > capacity)
        return PSA_ERROR_BUFFER_TOO_SMALL;
    memcpy(out, request.p, len);
    *written = len;
    return PSA_SUCCESS;
}
