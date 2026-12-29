#include "c4_receipt.h"

#include "c4_crypto.h"

#include <string.h>

#define C4_RECEIPT_DISP_ACCEPT 1u
#define C4_RECEIPT_DISP_QUARANTINE 2u
#define C4_RECEIPT_DISP_REJECT 3u

typedef struct {
    const uint8_t *p;
    const uint8_t *end;
} c4_cursor;

static bool cursor_take(c4_cursor *c, size_t n, const uint8_t **out)
{
    if ((size_t)(c->end - c->p) < n)
        return false;
    *out = c->p;
    c->p += n;
    return true;
}

static bool cursor_string(c4_cursor *c, c4_string *out)
{
    const uint8_t *len_raw, *data;
    if (!cursor_take(c, 2u, &len_raw))
        return false;
    const size_t len = ((size_t)len_raw[0] << 8) | len_raw[1];
    if (!len || len > C4_RECEIPT_MAX_STRING || !cursor_take(c, len, &data))
        return false;
    /* Printable ASCII only: receipt identifiers are protocol tokens,
     * never free text; this also rejects embedded NUL/control bytes. */
    for (size_t i = 0; i < len; ++i) {
        if (data[i] < 0x21u || data[i] > 0x7eu)
            return false;
    }
    out->data = (const char *)data;
    out->len = len;
    return true;
}

static bool str_eq(c4_string a, c4_string b)
{
    return a.len == b.len && (a.len == 0u || memcmp(a.data, b.data, a.len) == 0);
}

static bool valid_string(c4_string s)
{
    if (!s.data || !s.len || s.len > C4_RECEIPT_MAX_STRING)
        return false;
    for (size_t i = 0; i < s.len; ++i) {
        const uint8_t c = (uint8_t)s.data[i];
        if (c < 0x21u || c > 0x7eu)
            return false;
    }
    return true;
}

static c4_gateway_disposition to_disposition(uint8_t code)
{
    switch (code) {
        case C4_RECEIPT_DISP_ACCEPT: return C4_GATEWAY_ACCEPT;
        case C4_RECEIPT_DISP_QUARANTINE: return C4_GATEWAY_QUARANTINE;
        case C4_RECEIPT_DISP_REJECT: return C4_GATEWAY_REJECT;
        default: return C4_GATEWAY_NO_DISPOSITION;
    }
}

static void clear_out(c4_authenticated_receipt *out)
{
    if (out)
        memset(out, 0, sizeof(*out));
}

c4_transport_result c4_receipt_auth_init(c4_receipt_auth *auth,
    const uint8_t gateway_public_raw[][65], const c4_string *key_ids,
    size_t key_count, c4_string issuer_id, c4_string device_id,
    const c4_outbox *outbox)
{
    if (!auth || auth->initialized || !gateway_public_raw || !key_ids ||
        !key_count || key_count > C4_RECEIPT_MAX_TRUSTED_KEYS ||
        !outbox || !outbox->initialized || !valid_string(issuer_id) ||
        !valid_string(device_id))
        return C4_TRANSPORT_INVALID;
    /* All key ids must be valid and pairwise distinct. */
    for (size_t i = 0; i < key_count; ++i) {
        if (!valid_string(key_ids[i]))
            return C4_TRANSPORT_INVALID;
        for (size_t j = 0; j < i; ++j) {
            if (str_eq(key_ids[i], key_ids[j]))
                return C4_TRANSPORT_INVALID;
        }
    }
    memset(auth, 0, sizeof(*auth));
    for (size_t i = 0; i < key_count; ++i) {
        psa_status_t rc = c4_crypto_import_p256_public(gateway_public_raw[i],
                                                     &auth->verify_keys[i]);
        if (rc != PSA_SUCCESS) {
            c4_receipt_auth_clear(auth);
            return C4_TRANSPORT_INVALID;
        }
        auth->key_ids[i] = key_ids[i];
    }
    auth->key_count = key_count;
    auth->issuer_id = issuer_id;
    auth->device_id = device_id;
    auth->outbox = outbox;
    auth->initialized = true;
    return C4_TRANSPORT_OK;
}

void c4_receipt_auth_clear(c4_receipt_auth *auth)
{
    if (!auth)
        return;
    for (size_t i = 0; i < auth->key_count; ++i) {
        if (auth->verify_keys[i])
            (void)psa_destroy_key(auth->verify_keys[i]);
        auth->verify_keys[i] = 0;
    }
    memset(auth, 0, sizeof(*auth));
}

bool c4_receipt_auth_verify(void *context, const uint8_t *bytes,
                            size_t length, c4_authenticated_receipt *out)
{
    clear_out(out);
    c4_receipt_auth *auth = (c4_receipt_auth *)context;
    if (!auth || !auth->initialized || !bytes || !out)
        return false;
    if (!length || length > C4_RECEIPT_MAX_BYTES ||
        length < C4_RECEIPT_MAGIC_LEN + 7u * 3u + 32u + 1u + 8u +
                 C4_RECEIPT_SIG_BYTES)
        return false;

    c4_cursor c = {bytes, bytes + length};
    const uint8_t *magic;
    if (!cursor_take(&c, C4_RECEIPT_MAGIC_LEN, &magic) ||
        memcmp(magic, C4_RECEIPT_MAGIC, C4_RECEIPT_MAGIC_LEN) != 0)
        return false;

    c4_string version, type, issuer, key, device, packet, receipt_id;
    if (!cursor_string(&c, &version) || !cursor_string(&c, &type) ||
        !cursor_string(&c, &issuer) || !cursor_string(&c, &key) ||
        !cursor_string(&c, &device) || !cursor_string(&c, &packet) ||
        !cursor_string(&c, &receipt_id))
        return false;
    if (!str_eq(version, C4_LITERAL("gnxrcpt/1")) ||
        !str_eq(type, C4_LITERAL("telemetry_disposition")) ||
        !str_eq(issuer, auth->issuer_id) || !str_eq(device, auth->device_id))
        return false;
    /* Select the trusted key matching the receipt's key_id. Unknown
     * key identifiers are rejected before any signature work. */
    psa_key_id_t verify_key = 0;
    for (size_t i = 0; i < auth->key_count; ++i) {
        if (str_eq(key, auth->key_ids[i])) {
            verify_key = auth->verify_keys[i];
            break;
        }
    }
    if (!verify_key)
        return false;

    const uint8_t *wire_sha256, *tail;
    if (!cursor_take(&c, C4_SHA256_BYTES, &wire_sha256) ||
        !cursor_take(&c, 9u, &tail))
        return false;
    const uint8_t disposition_code = tail[0];
    const c4_gateway_disposition disposition = to_disposition(disposition_code);
    if (disposition == C4_GATEWAY_NO_DISPOSITION)
        return false;

    const uint8_t *signature;
    if (!cursor_take(&c, C4_RECEIPT_SIG_BYTES, &signature) || c.p != c.end)
        return false;

    /* Signed region: every byte before the trailing 64-byte signature. */
    const size_t signed_len = length - C4_RECEIPT_SIG_BYTES;
    uint8_t digest[C4_SHA256_BYTES];
    if (c4_crypto_sha256(bytes, signed_len, digest) != PSA_SUCCESS)
        return false;
    if (c4_crypto_verify_hash(verify_key, digest, signature) != PSA_SUCCESS)
        return false;

    /* Correlate to the exact in-flight outbox attempt. The receipt's
     * wire_sha256 must equal SHA-256 of the queued transmitted bytes;
     * the returned token is derived locally, never trusted from the
     * receipt. A receipt for other bytes cannot complete this attempt. */
    const c4_outbox *q = auth->outbox;
    if (!q->count || q->head >= q->slot_count)
        return false;
    const c4_outbox_slot *s = &q->slots[q->head];
    if (!s->in_flight || !s->length || s->length > q->slot_capacity ||
        !s->message_id || !s->attempts)
        return false;
    const uint8_t *slot_bytes = q->storage + q->head * q->slot_capacity;
    uint8_t actual[C4_SHA256_BYTES];
    if (c4_crypto_sha256(slot_bytes, s->length, actual) != PSA_SUCCESS ||
        memcmp(actual, wire_sha256, C4_SHA256_BYTES) != 0)
        return false;

    out->token.message_id = s->message_id;
    out->token.attempt_no = s->attempts;
    memcpy(out->wire_sha256, wire_sha256, C4_SHA256_BYTES);
    out->disposition = disposition;
    return true;
}
