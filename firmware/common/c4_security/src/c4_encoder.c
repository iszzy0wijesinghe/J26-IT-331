#include "c4_encoder.h"

#include <float.h>
#include <limits.h>
#include <math.h>
#include <string.h>

_Static_assert(CHAR_BIT == 8, "8-bit bytes required");
_Static_assert(sizeof(double) == 8 && FLT_RADIX == 2 &&
               DBL_MANT_DIG == 53 && DBL_MAX_EXP == 1024,
               "IEEE-754 binary64 required");

typedef struct {
    uint8_t *out;
    size_t cap;
    size_t used;
    c4_encode_result result;
} writer;

static void invalidate(writer *w)
{
    if (w->result == C4_ENCODE_OK)
        w->result = C4_ENCODE_INVALID;
}

static void append(writer *w, const void *data, size_t n)
{
    if (w->result != C4_ENCODE_OK)
        return;
    if (n > w->cap - w->used) {
        w->result = C4_ENCODE_NO_SPACE;
        return;
    }
    if (n)
        memcpy(w->out + w->used, data, n);
    w->used += n;
}

/* All integer fields are written in network byte order. */
static void integer(writer *w, uint64_t value, unsigned bytes)
{
    uint8_t buf[8];
    for (unsigned i = 0; i < bytes; ++i) {
        buf[bytes - 1u - i] = (uint8_t)(value & UINT64_C(255));
        value >>= 8;
    }
    append(w, buf, bytes);
}

static void flag(writer *w, bool present)
{
    integer(w, present ? 1u : 0u, 1u);
}

/* Strict UTF-8: reject overlong encodings, surrogates and > U+10FFFF. */
static bool valid_utf8(c4_string s)
{
    const unsigned char *p = (const unsigned char *)s.data;
    size_t i = 0;
    while (i < s.len) {
        unsigned c = p[i++];
        if (c < 0x80u)
            continue;
        unsigned tail;
        unsigned lo = 0x80u, hi = 0xbfu;
        if (c >= 0xc2u && c <= 0xdfu) {
            tail = 1;
        } else if (c >= 0xe0u && c <= 0xefu) {
            tail = 2;
            if (c == 0xe0u) lo = 0xa0u;
            if (c == 0xedu) hi = 0x9fu;
        } else if (c >= 0xf0u && c <= 0xf4u) {
            tail = 3;
            if (c == 0xf0u) lo = 0x90u;
            if (c == 0xf4u) hi = 0x8fu;
        } else {
            return false;
        }
        if (tail > s.len - i || p[i] < lo || p[i] > hi)
            return false;
        ++i;
        for (unsigned j = 1; j < tail; ++j) {
            if (p[i] < 0x80u || p[i] > 0xbfu)
                return false;
            ++i;
        }
    }
    return true;
}

static void string(writer *w, c4_string s, bool required)
{
    if (w->result != C4_ENCODE_OK)
        return;
    if (!s.data || (required && !s.len) ||
        s.len > C4_MAX_STRING_BYTES || !valid_utf8(s)) {
        invalidate(w);
        return;
    }
    integer(w, s.len, 2);
    append(w, s.data, s.len);
}

static void optional_string(writer *w, c4_string s)
{
    if (!s.data && s.len != 0) {
        invalidate(w);
        return;
    }
    flag(w, s.data != NULL);
    if (s.data)
        string(w, s, false);
}

/* Normalize ASCII uppercase hex, as the Python reference does. */
static void certificate(writer *w, c4_string s)
{
    char normalized[71];
    if (!s.data || s.len != sizeof(normalized) ||
        memcmp(s.data, "sha256:", 7) != 0) {
        invalidate(w);
        return;
    }
    memcpy(normalized, s.data, 7);
    for (size_t i = 7; i < sizeof(normalized); ++i) {
        unsigned char c = (unsigned char)s.data[i];
        if (c >= 'A' && c <= 'F')
            c = (unsigned char)(c + ('a' - 'A'));
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) {
            invalidate(w);
            return;
        }
        normalized[i] = (char)c;
    }
    string(w, (c4_string){normalized, sizeof(normalized)}, true);
}

static void optional_f64(writer *w, c4_optional_f64 v)
{
    flag(w, v.present);
    if (!v.present)
        return;
    if (!isfinite(v.value)) {
        invalidate(w);
        return;
    }
    uint64_t bits;
    memcpy(&bits, &v.value, sizeof(bits));
    integer(w, bits, 8);
}

static void measurement(writer *w, const c4_measurement *m)
{
    if (!m->raw_value.present && !m->value.present) {
        invalidate(w);
        return;
    }
    string(w, m->sensor_instance_id, true);
    string(w, m->sensor_type, true);
    optional_string(w, m->channel);
    optional_f64(w, m->raw_value);
    optional_f64(w, m->value);
    optional_string(w, m->unit);
    optional_string(w, m->calibration_version);
}

c4_encode_result c4_encode_signed_fields(
    const c4_signed_fields *f, uint8_t *out, size_t capacity, size_t *out_len)
{
    if (!out_len)
        return C4_ENCODE_INVALID;
    *out_len = 0;
    if (!f || !out || f->measurement_count > C4_MAX_MEASUREMENTS ||
        (f->measurement_count && !f->measurements) ||
        f->observed_at_ms < INT64_C(946684800000) ||
        f->observed_at_ms > INT64_C(4102444800000))
        return C4_ENCODE_INVALID;

    writer w = {out, capacity < C4_MAX_CANONICAL_BYTES ?
                       capacity : C4_MAX_CANONICAL_BYTES, 0, C4_ENCODE_OK};

    append(&w, "GNXPKT1", 7);
    string(&w, C4_LITERAL("c4pkt/1"), true);
    string(&w, f->packet_id, true);
    string(&w, f->device_id, true);
    string(&w, f->zone_id, true);
    integer(&w, (uint64_t)f->observed_at_ms, 8);
    string(&w, f->boot_id, true);
    integer(&w, f->sequence_no, 8);
    certificate(&w, f->certificate_id);
    string(&w, C4_LITERAL("ECDSA-P256-SHA256"), true);
    string(&w, C4_LITERAL("TELEMETRY"), true);
    integer(&w, f->measurement_count, 4);
    for (size_t i = 0; i < f->measurement_count && w.result == C4_ENCODE_OK; ++i)
        measurement(&w, &f->measurements[i]);

    const c4_device_health *h = &f->device_health;
    optional_f64(&w, h->battery_voltage);
    optional_f64(&w, h->supply_current);
    flag(&w, h->restart_count.present);
    if (h->restart_count.present)
        integer(&w, h->restart_count.value, 8);
    flag(&w, h->sensor_read_error.present);
    if (h->sensor_read_error.present)
        flag(&w, h->sensor_read_error.value);
    optional_string(&w, h->sd_status);

    if (w.result == C4_ENCODE_OK)
        *out_len = w.used;
    return w.result;
}
