#include "c4_identity.h"

#include <mbedtls/asn1.h>
#include <mbedtls/pk.h>
#include <mbedtls/x509_crt.h>
#include <string.h>

static const char san_prefix[] = "geonex:device:";

/* DER SubjectPublicKeyInfo for id-ecPublicKey + prime256v1, followed by a
 * 65-byte uncompressed SEC1 point. It is a public serialization constant.
 */
static const uint8_t p256_spki_prefix[] = {
    0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2a, 0x86, 0x48,
    0xce, 0x3d, 0x02, 0x01, 0x06, 0x08, 0x2a, 0x86, 0x48,
    0xce, 0x3d, 0x03, 0x01, 0x07, 0x03, 0x42, 0x00
};

void c4_identity_clear(c4_bound_identity *identity)
{
    if (identity)
        memset(identity, 0, sizeof(*identity));
}

/* Provisioning identifiers for this iteration are printable ASCII tokens. */
static bool valid_id(c4_string s)
{
    if (!s.data || !s.len || s.len > C4_MAX_STRING_BYTES)
        return false;
    for (size_t i = 0; i < s.len; ++i) {
        const unsigned char c = (unsigned char)s.data[i];
        if (c < 0x21u || c > 0x7eu)
            return false;
    }
    return true;
}

static bool exact(c4_string s, const char *value, size_t n)
{
    return s.data && s.len == n && memcmp(s.data, value, n) == 0;
}

static c4_identity_result read_key_point(psa_key_id_t key,
                                         uint8_t point[C4_P256_PUBLIC_POINT_LEN])
{
    psa_status_t rc = psa_crypto_init();
    if (rc != PSA_SUCCESS)
        return C4_IDENTITY_CRYPTO_ERROR;
    psa_key_attributes_t attrs = PSA_KEY_ATTRIBUTES_INIT;
    rc = psa_get_key_attributes(key, &attrs);
    if (rc != PSA_SUCCESS) {
        psa_reset_key_attributes(&attrs);
        return C4_IDENTITY_KEY_MISMATCH;
    }
    const psa_key_usage_t usage = psa_get_key_usage_flags(&attrs);
    const bool compatible =
        psa_get_key_type(&attrs) == PSA_KEY_TYPE_ECC_KEY_PAIR(PSA_ECC_FAMILY_SECP_R1)
        && psa_get_key_bits(&attrs) == 256u
        && (usage & PSA_KEY_USAGE_SIGN_HASH) != 0u
        && (usage & PSA_KEY_USAGE_EXPORT) == 0u
        && psa_get_key_algorithm(&attrs) == PSA_ALG_ECDSA(PSA_ALG_SHA_256);
    psa_reset_key_attributes(&attrs);
    if (!compatible)
        return C4_IDENTITY_KEY_MISMATCH;
    size_t size = 0;
    rc = psa_export_public_key(key, point, C4_P256_PUBLIC_POINT_LEN, &size);
    if (rc != PSA_SUCCESS || size != C4_P256_PUBLIC_POINT_LEN || point[0] != 4u)
        return C4_IDENTITY_KEY_MISMATCH;
    return C4_IDENTITY_OK;
}

static bool san_matches(const mbedtls_x509_crt *cert, c4_string device_id)
{
    const size_t prefix_len = sizeof(san_prefix) - 1u;
    size_t found = 0u;
    for (const mbedtls_x509_sequence *p = &cert->subject_alt_names;
         p && p->buf.p; p = p->next) {
        if (p->buf.tag != (MBEDTLS_ASN1_CONTEXT_SPECIFIC |
                           MBEDTLS_X509_SAN_UNIFORM_RESOURCE_IDENTIFIER))
            continue;
        if (p->buf.len < prefix_len ||
            memcmp(p->buf.p, san_prefix, prefix_len) != 0)
            continue;
        ++found;
        if (p->buf.len != prefix_len + device_id.len ||
            memcmp(p->buf.p + prefix_len, device_id.data, device_id.len) != 0)
            return false;
    }
    return found == 1u;
}

static bool cert_key_matches(const mbedtls_x509_crt *cert,
                             const uint8_t point[C4_P256_PUBLIC_POINT_LEN])
{
    uint8_t spki[128];
    const size_t expected = sizeof(p256_spki_prefix) + C4_P256_PUBLIC_POINT_LEN;
    const int n = mbedtls_pk_write_pubkey_der(&cert->pk, spki, sizeof(spki));
    if (n < 0 || (size_t)n != expected)
        return false;
    const uint8_t *data = spki + sizeof(spki) - expected;
    return memcmp(data, p256_spki_prefix, sizeof(p256_spki_prefix)) == 0
        && memcmp(data + sizeof(p256_spki_prefix), point, C4_P256_PUBLIC_POINT_LEN) == 0;
}

static void make_certificate_id(const uint8_t sha[C4_SHA256_BYTES], char *out)
{
    static const char hex[] = "0123456789abcdef";
    memcpy(out, "sha256:", 7u);
    for (size_t i = 0; i < C4_SHA256_BYTES; ++i) {
        out[7u + i * 2u] = hex[sha[i] >> 4];
        out[8u + i * 2u] = hex[sha[i] & 15u];
    }
    out[C4_CERTIFICATE_ID_LEN] = '\0';
}

c4_identity_result c4_identity_bind(
    psa_key_id_t key, c4_string device_id, c4_string zone_id,
    const uint8_t *certificate_der, size_t certificate_len,
    const uint8_t expected_sha256[C4_SHA256_BYTES], c4_bound_identity *out)
{
    if (!out)
        return C4_IDENTITY_INVALID_ARGUMENT;
    c4_identity_clear(out);
    if (!valid_id(device_id) || !valid_id(zone_id) || !certificate_der ||
        !certificate_len || certificate_len > C4_MAX_CERTIFICATE_DER_BYTES ||
        !expected_sha256)
        return C4_IDENTITY_INVALID_ARGUMENT;

    uint8_t sha[C4_SHA256_BYTES];
    if (c4_crypto_sha256(certificate_der, certificate_len, sha) != PSA_SUCCESS)
        return C4_IDENTITY_CRYPTO_ERROR;
    if (memcmp(sha, expected_sha256, sizeof(sha)) != 0)
        return C4_IDENTITY_PIN_MISMATCH;

    uint8_t point[C4_P256_PUBLIC_POINT_LEN];
    c4_identity_result status = read_key_point(key, point);
    if (status != C4_IDENTITY_OK)
        return status;

    mbedtls_x509_crt cert;
    mbedtls_x509_crt_init(&cert);
    const int rc = mbedtls_x509_crt_parse_der(&cert, certificate_der, certificate_len);
    if (rc != 0 || cert.raw.len != certificate_len || cert.next != NULL)
        status = C4_IDENTITY_CERTIFICATE_INVALID;
    else if (!san_matches(&cert, device_id))
        status = C4_IDENTITY_SAN_MISMATCH;
    else if (!cert_key_matches(&cert, point))
        status = C4_IDENTITY_KEY_MISMATCH;
    mbedtls_x509_crt_free(&cert);
    if (status != C4_IDENTITY_OK)
        return status;

    memcpy(out->device_id, device_id.data, device_id.len);
    out->device_id_len = device_id.len;
    memcpy(out->zone_id, zone_id.data, zone_id.len);
    out->zone_id_len = zone_id.len;
    make_certificate_id(sha, out->certificate_id);
    memcpy(out->public_point, point, sizeof(point));
    out->key = key;
    out->bound = true;
    return C4_IDENTITY_OK;
}

c4_identity_result c4_identity_check_fields(
    const c4_bound_identity *identity, const c4_signed_fields *fields)
{
    if (!identity || !fields)
        return C4_IDENTITY_INVALID_ARGUMENT;
    if (!identity->bound)
        return C4_IDENTITY_NOT_BOUND;
    if (!identity->device_id_len || identity->device_id_len > C4_MAX_STRING_BYTES ||
        !identity->zone_id_len || identity->zone_id_len > C4_MAX_STRING_BYTES)
        return C4_IDENTITY_NOT_BOUND;
    if (!exact(fields->device_id, identity->device_id, identity->device_id_len) ||
        !exact(fields->zone_id, identity->zone_id, identity->zone_id_len) ||
        !exact(fields->certificate_id, identity->certificate_id, C4_CERTIFICATE_ID_LEN))
        return C4_IDENTITY_PACKET_MISMATCH;
    uint8_t point[C4_P256_PUBLIC_POINT_LEN];
    const c4_identity_result rc = read_key_point(identity->key, point);
    if (rc != C4_IDENTITY_OK)
        return rc;
    if (memcmp(point, identity->public_point, sizeof(point)) != 0)
        return C4_IDENTITY_KEY_MISMATCH;
    return C4_IDENTITY_OK;
}
