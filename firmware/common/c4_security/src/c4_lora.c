#include "c4_lora.h"

#include <string.h>

/* CRC-32 IEEE 802.3, bitwise (no table dependency). */
uint32_t c4_lora_crc32(const uint8_t *data, size_t length)
{
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < length; ++i) {
        crc ^= data[i];
        for (unsigned b = 0; b < 8u; ++b)
            crc = (crc >> 1) ^ (0xEDB88320u & (uint32_t)-(int32_t)(crc & 1u));
    }
    return ~crc;
}

static void put_u16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)v;
}
static void put_u32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);  p[3] = (uint8_t)v;
}
static void put_u64(uint8_t *p, uint64_t v)
{
    for (size_t i = 0; i < 8u; ++i) p[7u - i] = (uint8_t)(v >> (8u * i));
}
static uint16_t get_u16(const uint8_t *p)
{
    return (uint16_t)(((uint16_t)p[0] << 8) | p[1]);
}
static uint32_t get_u32(const uint8_t *p)
{
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
           ((uint32_t)p[2] << 8) | p[3];
}
static uint64_t get_u64(const uint8_t *p)
{
    uint64_t v = 0;
    for (size_t i = 0; i < 8u; ++i) v = (v << 8) | p[i];
    return v;
}

/* Internal parse: validates everything and returns the payload span.
 * The CRC covers bytes [7, length-4) i.e. header fields + payload. */
static c4_lora_result parse_full(const uint8_t *frame, size_t length,
    c4_lora_frame_info *info, const uint8_t **payload)
{
    if (!frame || !info || length < C4_LORA_HEADER_BYTES + 4u)
        return C4_LORA_BAD_FRAME;
    if (memcmp(frame, C4_LORA_MAGIC, C4_LORA_MAGIC_LEN) != 0)
        return C4_LORA_BAD_FRAME;
    const uint8_t direction = frame[C4_LORA_MAGIC_LEN];
    if (frame[C4_LORA_MAGIC_LEN + 1u] != C4_LORA_VERSION ||
        (direction != C4_LORA_DIR_UPLINK &&
         direction != C4_LORA_DIR_DOWNLINK))
        return C4_LORA_BAD_FRAME;
    const uint16_t frag_index = get_u16(frame + 17u);
    const uint16_t frag_total = get_u16(frame + 19u);
    const uint16_t payload_len = get_u16(frame + 21u);
    const uint32_t message_len = get_u32(frame + 23u);
    if (!frag_total || frag_total > C4_LORA_MAX_FRAGMENTS ||
        frag_index >= frag_total ||
        length != (size_t)C4_LORA_HEADER_BYTES + payload_len + 4u)
        return C4_LORA_BAD_FRAME;
    /* message_len geometry vs the configured payload_capacity is
     * validated by the reassembler (parse does not know it). */
    if (!message_len)
        return C4_LORA_BAD_FRAME;
    const uint32_t expected = get_u32(frame + length - 4u);
    if (c4_lora_crc32(frame + C4_LORA_MAGIC_LEN,
                      length - C4_LORA_MAGIC_LEN - 4u) != expected)
        return C4_LORA_BAD_FRAME;
    info->message_id = get_u64(frame + 9u);
    info->frag_index = frag_index;
    info->frag_total = frag_total;
    info->message_length = message_len;
    info->direction = direction;
    info->payload_length = payload_len;
    if (payload) *payload = frame + C4_LORA_HEADER_BYTES;
    return C4_LORA_OK;
}

c4_lora_result c4_lora_frame_parse(const uint8_t *frame, size_t length,
    c4_lora_frame_info *info)
{
    return parse_full(frame, length, info, NULL);
}

/* ---------------- fragmentation ---------------- */

c4_lora_result c4_lora_fragment_begin(c4_lora_fragmenter *f,
    uint64_t message_id, uint8_t direction, const uint8_t *message,
    size_t length, size_t payload_capacity)
{
    if (!f || !message || !length || !payload_capacity ||
        payload_capacity > C4_MAX_ENVELOPE_BYTES ||
        (direction != C4_LORA_DIR_UPLINK && direction != C4_LORA_DIR_DOWNLINK))
        return C4_LORA_INVALID;
    const size_t frags = (length + payload_capacity - 1u) / payload_capacity;
    if (!frags || frags > C4_LORA_MAX_FRAGMENTS)
        return C4_LORA_TOO_LARGE;
    f->message_id = message_id;
    f->frag_total = (uint16_t)frags;
    f->frag_index = 0;
    f->direction = direction;
    f->payload_capacity = payload_capacity;
    f->message_length = length;
    f->message = message;
    f->active = true;
    return C4_LORA_OK;
}

c4_lora_result c4_lora_fragment_next(c4_lora_fragmenter *f,
    uint8_t *frame, size_t frame_capacity, size_t *frame_length)
{
    if (!f || !f->active || !frame || !frame_length)
        return C4_LORA_INVALID;
    if (f->frag_index >= f->frag_total) {
        f->active = false;
        return C4_LORA_NO_MESSAGE;
    }
    const size_t offset = (size_t)f->frag_index * f->payload_capacity;
    const size_t remaining = f->message_length - offset;
    const size_t chunk = remaining < f->payload_capacity
        ? remaining : f->payload_capacity;
    if (chunk > UINT16_MAX ||
        frame_capacity < C4_LORA_HEADER_BYTES + chunk + 4u)
        return C4_LORA_TOO_LARGE;

    uint8_t *p = frame;
    memcpy(p, C4_LORA_MAGIC, C4_LORA_MAGIC_LEN);
    p += C4_LORA_MAGIC_LEN;
    *p++ = f->direction;
    *p++ = C4_LORA_VERSION;
    put_u64(p, f->message_id); p += 8;
    put_u16(p, f->frag_index); p += 2;
    put_u16(p, f->frag_total); p += 2;
    put_u16(p, (uint16_t)chunk); p += 2;
    put_u32(p, (uint32_t)f->message_length); p += 4;
    memcpy(p, f->message + offset, chunk);
    p += chunk;
    const uint32_t crc = c4_lora_crc32(frame + C4_LORA_MAGIC_LEN,
        (size_t)(p - frame) - C4_LORA_MAGIC_LEN);
    put_u32(p, crc); p += 4;
    *frame_length = (size_t)(p - frame);
    ++f->frag_index;
    return C4_LORA_OK;
}

void c4_lora_fragment_done(c4_lora_fragmenter *f)
{
    if (f) memset(f, 0, sizeof(*f));
}

c4_lora_result c4_lora_send(c4_lora_fragmenter *f, c4_lora_radio *radio)
{
    if (!f || !radio || !radio->tx)
        return C4_LORA_INVALID;
    uint8_t frame[C4_LORA_FRAME_MAX_BYTES];
    size_t frame_length = 0;
    for (;;) {
        c4_lora_result rc =
            c4_lora_fragment_next(f, frame, sizeof(frame), &frame_length);
        if (rc == C4_LORA_NO_MESSAGE)
            return C4_LORA_OK;
        if (rc != C4_LORA_OK)
            return rc;
        if (!radio->tx(radio->context, frame, frame_length))
            return C4_LORA_RADIO_FAILED;
    }
}

/* ---------------- reassembly ---------------- */

c4_lora_result c4_lora_reassembler_init(c4_lora_reassembler *r,
    const c4_lora_slot_buf *slots, size_t slot_count,
    size_t payload_capacity, uint64_t partial_timeout_ms)
{
    if (!r || !slots || !slot_count || slot_count > C4_LORA_MAX_PARTIALS ||
        !payload_capacity || payload_capacity > C4_MAX_ENVELOPE_BYTES)
        return C4_LORA_INVALID;
    memset(r, 0, sizeof(*r));
    for (size_t i = 0; i < slot_count; ++i) {
        if (!slots[i].buffer || !slots[i].capacity)
            return C4_LORA_INVALID;
        r->slots[i] = slots[i];
    }
    r->slot_count = slot_count;
    r->payload_capacity = payload_capacity;
    r->partial_timeout_ms = partial_timeout_ms;
    return C4_LORA_OK;
}

static c4_lora_partial *find_partial(c4_lora_reassembler *r,
    uint64_t message_id, uint8_t direction)
{
    for (size_t i = 0; i < r->slot_count; ++i) {
        c4_lora_partial *p = &r->partials[i];
        if (p->active && p->message_id == message_id &&
            p->direction == direction)
            return p;
    }
    return NULL;
}

static void clear_partial(c4_lora_partial *p)
{
    memset(p, 0, sizeof(*p));
}

static bool geometry_ok(const c4_lora_reassembler *r,
    const c4_lora_frame_info *info)
{
    /* message_len bytes spread over frag_total fixed-stride fragments
     * of payload_capacity each: the last fragment carries the tail. */
    const uint64_t stride_total =
        (uint64_t)info->frag_total * r->payload_capacity;
    const uint64_t min_total =
        (uint64_t)(info->frag_total - 1u) * r->payload_capacity + 1u;
    if (info->message_length > stride_total ||
        info->message_length < min_total)
        return false;
    /* Every non-final fragment must be full-size; the final fragment's
     * payload_len must equal the tail. Enforce per-fragment below. */
    return true;
}

c4_lora_result c4_lora_reassembler_feed(c4_lora_reassembler *r,
    const uint8_t *frame, size_t length, uint64_t now_ms,
    bool *complete, const uint8_t **message, size_t *message_length)
{
    if (!r || !frame || !complete || !message || !message_length)
        return C4_LORA_INVALID;
    *complete = false;
    *message = NULL;
    *message_length = 0;

    c4_lora_frame_info info;
    const uint8_t *payload = NULL;
    c4_lora_result rc = parse_full(frame, length, &info, &payload);
    if (rc != C4_LORA_OK)
        return rc;
    if (!geometry_ok(r, &info))
        return C4_LORA_BAD_FRAME;

    /* Per-fragment payload-length rule: non-final fragments are full,
     * the final fragment carries the tail. */
    const size_t tail =
        (size_t)(info.message_length -
                 (uint64_t)(info.frag_total - 1u) * r->payload_capacity);
    const size_t expected_len =
        info.frag_index + 1u == info.frag_total
            ? tail : r->payload_capacity;
    if (info.payload_length != expected_len)
        return C4_LORA_BAD_FRAME;

    /* Locate or claim a slot. */
    size_t slot_index = r->slot_count;
    c4_lora_partial *p = find_partial(r, info.message_id, info.direction);
    if (p)
        slot_index = (size_t)(p - r->partials);
    if (!p) {
        for (size_t i = 0; i < r->slot_count; ++i) {
            if (!r->partials[i].active) { slot_index = i; break; }
        }
        if (slot_index == r->slot_count)
            return C4_LORA_BUSY;
        const uint64_t needed =
            (uint64_t)info.frag_total * r->payload_capacity;
        if (needed > r->slots[slot_index].capacity)
            return C4_LORA_TOO_LARGE;
        p = &r->partials[slot_index];
        clear_partial(p);
        p->active = true;
        p->message_id = info.message_id;
        p->direction = info.direction;
        p->frag_total = info.frag_total;
        p->message_length = info.message_length;
        memset(p->seen, 0, sizeof(p->seen));
    }

    /* A resumed message must match its declared shape exactly. */
    if (p->frag_total != info.frag_total ||
        p->message_length != info.message_length)
        return C4_LORA_BAD_FRAME;

    const uint8_t bit = (uint8_t)(1u << (info.frag_index & 7u));
    uint8_t *seen_byte = &p->seen[info.frag_index >> 3];
    if (*seen_byte & bit)
        return C4_LORA_DUPLICATE;
    *seen_byte |= bit;
    ++p->received;
    p->last_seen_ms = now_ms;

    const size_t offset = (size_t)info.frag_index * r->payload_capacity;
    if (offset + info.payload_length > r->slots[slot_index].capacity)
        return C4_LORA_BAD_FRAME;
    memcpy(r->slots[slot_index].buffer + offset, payload,
           info.payload_length);

    if (p->received == p->frag_total) {
        *complete = true;
        *message = r->slots[slot_index].buffer;
        *message_length = (size_t)p->message_length;
    }
    return C4_LORA_OK;
}

void c4_lora_reassembler_consume(c4_lora_reassembler *r,
    uint64_t message_id, uint8_t direction)
{
    if (!r) return;
    c4_lora_partial *p = find_partial(r, message_id, direction);
    if (p) clear_partial(p);
}

size_t c4_lora_reassembler_expire(c4_lora_reassembler *r, uint64_t now_ms)
{
    if (!r) return 0;
    size_t expired = 0;
    for (size_t i = 0; i < r->slot_count; ++i) {
        c4_lora_partial *p = &r->partials[i];
        if (p->active && r->partial_timeout_ms &&
            now_ms - p->last_seen_ms >= r->partial_timeout_ms) {
            clear_partial(p);
            ++expired;
        }
    }
    return expired;
}

c4_lora_result c4_lora_poll(c4_lora_reassembler *r, c4_lora_radio *radio,
    uint64_t now_ms)
{
    bool complete;
    const uint8_t *message;
    size_t message_length;
    return c4_lora_poll_message(r, radio, now_ms, &complete, &message,
                                &message_length, NULL);
}

c4_lora_result c4_lora_poll_message(c4_lora_reassembler *r,
    c4_lora_radio *radio, uint64_t now_ms, bool *complete,
    const uint8_t **message, size_t *message_length, uint64_t *message_id)
{
    if (!r || !radio || !radio->rx_poll || !complete || !message ||
        !message_length)
        return C4_LORA_INVALID;
    *complete = false;
    *message = NULL;
    *message_length = 0;
    if (message_id) *message_id = 0;
    uint8_t frame[C4_LORA_FRAME_MAX_BYTES];
    size_t length = 0;
    if (!radio->rx_poll(radio->context, frame, sizeof(frame), &length))
        return C4_LORA_NO_MESSAGE;
    c4_lora_result rc = c4_lora_reassembler_feed(
        r, frame, length, now_ms, complete, message, message_length);
    if (rc == C4_LORA_OK && *complete && message_id) {
        c4_lora_frame_info info;
        if (c4_lora_frame_parse(frame, length, &info) == C4_LORA_OK)
            *message_id = info.message_id;
    }
    return rc;
}
