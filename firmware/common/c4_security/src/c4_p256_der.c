#include "c4_p256_der.h"

#include <string.h>

typedef struct {
    const uint8_t *bytes;
    size_t len;
    bool pad;
} der_integer;

static bool describe_integer(const uint8_t *bytes, der_integer *out)
{
    size_t n = 32u;
    while (n > 1u && *bytes == 0u) {
        ++bytes;
        --n;
    }
    if (n == 1u && *bytes == 0u)
        return false; /* zero is not a valid ECDSA scalar */
    out->bytes = bytes;
    out->len = n;
    out->pad = (bytes[0] & 0x80u) != 0u;
    return true;
}

static size_t integer_length(const der_integer *value)
{
    return 2u + value->len + (value->pad ? 1u : 0u);
}

static size_t write_integer(uint8_t *out, const der_integer *value)
{
    size_t pos = 0;
    out[pos++] = 0x02u;
    out[pos++] = (uint8_t)(value->len + (value->pad ? 1u : 0u));
    if (value->pad)
        out[pos++] = 0u;
    memcpy(out + pos, value->bytes, value->len);
    return pos + value->len;
}

bool c4_p256_raw_to_der(const uint8_t *raw, size_t raw_len,
                        uint8_t *der, size_t capacity, size_t *written)
{
    if (!written)
        return false;
    *written = 0;
    if (!raw || !der || raw_len != C4_P256_RAW_SIGNATURE_BYTES)
        return false;
    der_integer r, s;
    if (!describe_integer(raw, &r) || !describe_integer(raw + 32u, &s))
        return false;

    const size_t content = integer_length(&r) + integer_length(&s);
    const size_t total = 2u + content;
    if (total > capacity || total > C4_P256_DER_SIGNATURE_MAX_BYTES)
        return false;
    /* The largest sequence content is 70 bytes, so short-form lengths suffice. */
    der[0] = 0x30u;
    der[1] = (uint8_t)content;
    size_t pos = 2u;
    pos += write_integer(der + pos, &r);
    pos += write_integer(der + pos, &s);
    *written = pos;
    return true;
}
