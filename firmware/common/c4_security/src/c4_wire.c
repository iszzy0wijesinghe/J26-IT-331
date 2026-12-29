#include "c4_wire.h"

#include <float.h>
#include <inttypes.h>
#include <limits.h>
#include <locale.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

_Static_assert(CHAR_BIT == 8 && sizeof(double) == 8 && FLT_RADIX == 2 &&
               DBL_MANT_DIG == 53 && DBL_MAX_EXP == 1024,
               "IEEE-754 binary64 and 8-bit bytes required");

typedef struct {
    const uint8_t *data;
    size_t left;
    bool valid;
} reader;

typedef struct {
    char *data;
    size_t cap;
    size_t used;
    c4_wire_result status;
} writer;

static const uint8_t *take(reader *r, size_t n)
{
    if (!r->valid || n > r->left) {
        r->valid = false;
        return NULL;
    }
    const uint8_t *p = r->data;
    r->data += n;
    r->left -= n;
    return p;
}

static uint64_t integer(reader *r, size_t n)
{
    const uint8_t *p = take(r, n);
    uint64_t v = 0;
    if (p)
        for (size_t i = 0; i < n; ++i)
            v = (v << 8) | p[i];
    return v;
}

static bool flag(reader *r)
{
    const uint64_t v = integer(r, 1);
    if (v > 1u)
        r->valid = false;
    return v == 1u;
}

static bool valid_utf8(c4_string s)
{
    const unsigned char *p = (const unsigned char *)s.data;
    size_t i = 0;
    while (i < s.len) {
        unsigned c = p[i++];
        if (c < 0x80u) continue;
        unsigned tail, lo = 0x80u, hi = 0xbfu;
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
        } else return false;
        if (tail > s.len - i || p[i] < lo || p[i] > hi) return false;
        ++i;
        for (unsigned j = 1; j < tail; ++j, ++i)
            if (p[i] < 0x80u || p[i] > 0xbfu) return false;
    }
    return true;
}

static c4_string string(reader *r, bool required)
{
    const size_t n = (size_t)integer(r, 2);
    if (n > C4_MAX_STRING_BYTES || (required && !n)) {
        r->valid = false;
        return (c4_string){NULL, 0};
    }
    const uint8_t *p = take(r, n);
    c4_string s = {(const char *)p, p ? n : 0u};
    if (!p || !valid_utf8(s)) r->valid = false;
    return s;
}

static c4_string opt_string(reader *r)
{
    return flag(r) ? string(r, false) : (c4_string){NULL, 0};
}

static bool equal(c4_string a, c4_string b)
{
    return a.data && b.data && a.len == b.len && !memcmp(a.data, b.data, a.len);
}

static bool cert_id_ok(c4_string s)
{
    if (!s.data || s.len != 71u || memcmp(s.data, "sha256:", 7u)) return false;
    for (size_t i = 7; i < s.len; ++i) {
        char c = s.data[i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
    }
    return true;
}

static void append(writer *w, const char *p, size_t n)
{
    if (w->status != C4_WIRE_OK) return;
    if (n > w->cap - w->used) {
        w->status = C4_WIRE_NO_SPACE;
        return;
    }
    if (n) memcpy(w->data + w->used, p, n);
    w->used += n;
}

#define LIT(w, s) append((w), (s), sizeof(s) - 1u)

static void json_string(writer *w, c4_string s)
{
    static const char hex[] = "0123456789abcdef";
    if (!s.data) { LIT(w, "null"); return; }
    LIT(w, "\"");
    for (size_t i = 0; i < s.len && w->status == C4_WIRE_OK; ++i) {
        const unsigned char c = (unsigned char)s.data[i];
        if (c == '"' || c == '\\') {
            const char escaped[2] = {'\\', (char)c};
            append(w, escaped, sizeof(escaped));
        } else if (c < 0x20u) {
            const char escaped[6] = {'\\', 'u', '0', '0', hex[c >> 4], hex[c & 15u]};
            append(w, escaped, sizeof(escaped));
        } else {
            append(w, s.data + i, 1u);
        }
    }
    LIT(w, "\"");
}

static void json_uint(writer *w, uint64_t n)
{
    char buf[32];
    int count = snprintf(buf, sizeof(buf), "%" PRIu64, n);
    if (count < 1 || (size_t)count >= sizeof(buf)) {
        if (w->status == C4_WIRE_OK) w->status = C4_WIRE_NUMBER_FORMAT;
        return;
    }
    append(w, buf, (size_t)count);
}

static bool json_opt_float(reader *r, writer *w)
{
    if (!flag(r)) { LIT(w, "null"); return false; }
    const uint64_t bits = integer(r, 8);
    double value;
    memcpy(&value, &bits, sizeof(value));
    if (!isfinite(value)) { r->valid = false; return true; }
    /* A JSON integer -0 parses as +0 in Python. Emit a floating -0.0. */
    if (value == 0.0 && signbit(value)) { LIT(w, "-0.0"); return true; }
    char buf[48];
    int count = snprintf(buf, sizeof(buf), "%.17g", value);
    if (count < 1 || (size_t)count >= sizeof(buf)) {
        if (w->status == C4_WIRE_OK) w->status = C4_WIRE_NUMBER_FORMAT;
        return true;
    }
    append(w, buf, (size_t)count);
    return true;
}

static void base64(writer *w, const uint8_t *p, size_t n)
{
    static const char alphabet[] =
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    LIT(w, "\"");
    for (size_t i = 0; i < n; i += 3u) {
        const size_t rem = n - i;
        uint32_t v = (uint32_t)p[i] << 16;
        if (rem > 1u) v |= (uint32_t)p[i + 1u] << 8;
        if (rem > 2u) v |= p[i + 2u];
        const char out[4] = {
            alphabet[(v >> 18) & 63u], alphabet[(v >> 12) & 63u],
            rem > 1u ? alphabet[(v >> 6) & 63u] : '=',
            rem > 2u ? alphabet[v & 63u] : '='
        };
        append(w, out, sizeof(out));
    }
    LIT(w, "\"");
}

static void measurement(reader *r, writer *w)
{
    LIT(w, "{\"sensor_instance_id\":"); json_string(w, string(r, true));
    LIT(w, ",\"sensor_type\":"); json_string(w, string(r, true));
    LIT(w, ",\"channel\":"); json_string(w, opt_string(r));
    LIT(w, ",\"raw_value\":"); bool raw = json_opt_float(r, w);
    LIT(w, ",\"value\":"); bool value = json_opt_float(r, w);
    if (!(raw || value)) r->valid = false;
    LIT(w, ",\"unit\":"); json_string(w, opt_string(r));
    LIT(w, ",\"calibration_version\":"); json_string(w, opt_string(r));
    LIT(w, "}");
}

static void device_health(reader *r, writer *w)
{
    LIT(w, "{\"battery_voltage\":"); (void)json_opt_float(r, w);
    LIT(w, ",\"supply_current\":"); (void)json_opt_float(r, w);
    LIT(w, ",\"restart_count\":");
    if (flag(r)) json_uint(w, integer(r, 8)); else LIT(w, "null");
    LIT(w, ",\"sensor_read_error\":");
    if (flag(r)) {
        if (flag(r)) LIT(w, "true"); else LIT(w, "false");
    } else LIT(w, "null");
    LIT(w, ",\"sd_status\":"); json_string(w, opt_string(r));
    LIT(w, "}");
}

c4_wire_result c4_wire_from_canonical(
    const uint8_t *canonical, size_t canonical_len,
    const uint8_t *signature_der, size_t signature_len,
    char *output, size_t capacity, size_t *written)
{
    if (output && capacity) output[0] = '\0';
    if (!written) return C4_WIRE_INVALID;
    *written = 0;
    if (!canonical || canonical_len < 7u || canonical_len > C4_MAX_CANONICAL_BYTES ||
        memcmp(canonical, "GNXPKT1", 7u) || !signature_der || signature_len < 8u ||
        signature_len > C4_P256_DER_SIGNATURE_MAX_BYTES || !output)
        return C4_WIRE_INVALID;
    if (!capacity) return C4_WIRE_NO_SPACE;
    const struct lconv *locale = localeconv();
    if (!locale || !locale->decimal_point || strcmp(locale->decimal_point, "."))
        return C4_WIRE_NUMBER_FORMAT;
    reader r = {canonical + 7u, canonical_len - 7u, true};
    writer w = {output, capacity - 1u < C4_MAX_ENVELOPE_BYTES ?
                          capacity - 1u : C4_MAX_ENVELOPE_BYTES, 0, C4_WIRE_OK};
    const c4_string protocol = string(&r, true);
    const c4_string packet = string(&r, true);
    const c4_string device = string(&r, true);
    const c4_string zone = string(&r, true);
    const uint64_t observed = integer(&r, 8);
    const c4_string boot = string(&r, true);
    const uint64_t seq = integer(&r, 8);
    const c4_string cert = string(&r, true);
    const c4_string alg = string(&r, true);
    const c4_string type = string(&r, true);
    const uint64_t count = integer(&r, 4);
    if (!r.valid || !equal(protocol, C4_LITERAL("c4pkt/1")) ||
        !equal(alg, C4_LITERAL("ECDSA-P256-SHA256")) ||
        !equal(type, C4_LITERAL("TELEMETRY")) || !cert_id_ok(cert) ||
        observed < UINT64_C(946684800000) || observed > UINT64_C(4102444800000) ||
        count > C4_MAX_MEASUREMENTS)
        return C4_WIRE_INVALID;

    LIT(&w, "{\"envelope_version\":\"c4pkt/1\",\"signature_algorithm\":"); json_string(&w, alg);
    LIT(&w, ",\"certificate_id\":"); json_string(&w, cert);
    LIT(&w, ",\"signature\":"); base64(&w, signature_der, signature_len);
    LIT(&w, ",\"signed_fields\":{\"protocol_version\":"); json_string(&w, protocol);
    LIT(&w, ",\"packet_id\":"); json_string(&w, packet);
    LIT(&w, ",\"device_id\":"); json_string(&w, device);
    LIT(&w, ",\"zone_id\":"); json_string(&w, zone);
    LIT(&w, ",\"observed_at_ms\":"); json_uint(&w, observed);
    LIT(&w, ",\"boot_id\":"); json_string(&w, boot);
    LIT(&w, ",\"sequence_no\":"); json_uint(&w, seq);
    LIT(&w, ",\"certificate_id\":"); json_string(&w, cert);
    LIT(&w, ",\"signature_algorithm\":"); json_string(&w, alg);
    LIT(&w, ",\"message_type\":"); json_string(&w, type);
    LIT(&w, ",\"measurements\":[");
    for (uint64_t i = 0; i < count && r.valid; ++i) {
        if (i) LIT(&w, ",");
        measurement(&r, &w);
    }
    LIT(&w, "],\"device_health\":"); device_health(&r, &w);
    LIT(&w, "}}");
    if (!r.valid || r.left) w.status = C4_WIRE_INVALID;
    if (w.status == C4_WIRE_OK) {
        output[w.used] = '\0';
        *written = w.used;
    } else output[0] = '\0';
    return w.status;
}
