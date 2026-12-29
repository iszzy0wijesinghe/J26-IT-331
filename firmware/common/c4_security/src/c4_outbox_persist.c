#include "c4_outbox_persist.h"

#include "c4_crypto.h"

#include <string.h>

#define PERSIST_STATE_QUEUED 0u
#define PERSIST_STATE_WAITING_RETRY 1u

typedef struct {
    uint8_t *p;
    uint8_t *end;
} c4_persist_cursor;

static bool put(c4_persist_cursor *c, const void *data, size_t n)
{
    if ((size_t)(c->end - c->p) < n)
        return false;
    memcpy(c->p, data, n);
    c->p += n;
    return true;
}

static bool put_u8(c4_persist_cursor *c, uint8_t v) { return put(c, &v, 1u); }

static bool put_u16(c4_persist_cursor *c, uint16_t v)
{
    uint8_t b[2] = {(uint8_t)(v >> 8), (uint8_t)v};
    return put(c, b, 2u);
}

static bool put_u32(c4_persist_cursor *c, uint32_t v)
{
    uint8_t b[4] = {(uint8_t)(v >> 24), (uint8_t)(v >> 16),
                    (uint8_t)(v >> 8), (uint8_t)v};
    return put(c, b, 4u);
}

static bool put_u64(c4_persist_cursor *c, uint64_t v)
{
    uint8_t b[8];
    for (size_t i = 0; i < 8u; ++i)
        b[7u - i] = (uint8_t)(v >> (8u * i));
    return put(c, b, 8u);
}

typedef struct {
    const uint8_t *p;
    const uint8_t *end;
} c4_persist_reader;

static bool get(c4_persist_reader *r, const uint8_t **out, size_t n)
{
    if ((size_t)(r->end - r->p) < n)
        return false;
    *out = r->p;
    r->p += n;
    return true;
}

static bool get_u8(c4_persist_reader *r, uint8_t *v)
{
    const uint8_t *b;
    if (!get(r, &b, 1u)) return false;
    *v = b[0];
    return true;
}

static bool get_u16(c4_persist_reader *r, uint16_t *v)
{
    const uint8_t *b;
    if (!get(r, &b, 2u)) return false;
    *v = (uint16_t)(((uint16_t)b[0] << 8) | b[1]);
    return true;
}

static bool get_u32(c4_persist_reader *r, uint32_t *v)
{
    const uint8_t *b;
    if (!get(r, &b, 4u)) return false;
    *v = ((uint32_t)b[0] << 24) | ((uint32_t)b[1] << 16) |
         ((uint32_t)b[2] << 8) | b[3];
    return true;
}

static bool get_u64(c4_persist_reader *r, uint64_t *v)
{
    const uint8_t *b;
    if (!get(r, &b, 8u)) return false;
    uint64_t x = 0;
    for (size_t i = 0; i < 8u; ++i)
        x = (x << 8) | b[i];
    *v = x;
    return true;
}

static uint64_t elapsed(uint64_t now, uint64_t since)
{
    return now > since ? now - since : 0u;
}

static uint64_t remaining_base(uint64_t now, uint64_t elapsed_ms)
{
    /* Rebase an elapsed budget onto the new boot's monotonic clock.
     * elapsed >= now means the budget is effectively exhausted; base 0
     * keeps the entry valid() and lets normal expiry/drop handle it. */
    return elapsed_ms < now ? now - elapsed_ms : 0u;
}

static uint8_t *slot_bytes(const c4_outbox *q, size_t index)
{
    return q->storage + index * q->slot_capacity;
}

static bool outbox_shape_ok(const c4_outbox *q)
{
    return q && q->initialized && q->storage && q->slot_count &&
        q->slot_count <= C4_OUTBOX_MAX_SLOTS && q->slot_capacity &&
        q->storage_size / q->slot_capacity >= q->slot_count;
}

static c4_outbox_persist_result store_call_read(const c4_outbox_store *store,
    uint8_t *scratch, size_t scratch_capacity, size_t *length)
{
    c4_store_result rc = store->read(store->context, scratch,
                                     scratch_capacity, length);
    if (rc == C4_STORE_NOT_FOUND)
        return C4_OUTBOX_PERSIST_NOT_FOUND;
    if (rc == C4_STORE_TOO_LARGE)
        return C4_OUTBOX_PERSIST_TOO_LARGE;
    if (rc != C4_STORE_OK)
        return C4_OUTBOX_PERSIST_STORAGE_ERROR;
    return C4_OUTBOX_PERSIST_OK;
}

c4_outbox_persist_result c4_outbox_save(const c4_outbox *q, uint64_t now_ms,
    const c4_outbox_store *store, uint8_t *scratch, size_t scratch_capacity)
{
    if (!outbox_shape_ok(q) || !store || !store->read || !store->write ||
        !store->erase || !scratch)
        return C4_OUTBOX_PERSIST_INVALID;
    if (!q->count) {
        c4_store_result rc = store->erase(store->context);
        return rc == C4_STORE_OK ? C4_OUTBOX_PERSIST_OK
                                 : C4_OUTBOX_PERSIST_STORAGE_ERROR;
    }

    c4_persist_cursor w = {scratch, scratch + scratch_capacity};
    const uint8_t magic[C4_OUTBOX_SNAPSHOT_MAGIC_LEN] = {
        'G', 'N', 'X', 'O', 'B', 'X', '0', '1'};
    if (!put(&w, magic, sizeof(magic)) ||
        !put_u8(&w, C4_OUTBOX_SNAPSHOT_VERSION) ||
        !put_u8(&w, (uint8_t)q->slot_count) ||
        !put_u32(&w, (uint32_t)q->slot_capacity) ||
        !put_u64(&w, q->next_message_id) ||
        !put_u8(&w, q->id_exhausted ? 1u : 0u) ||
        !put_u16(&w, (uint16_t)q->count) ||
        !put_u16(&w, 0u))
        return C4_OUTBOX_PERSIST_TOO_LARGE;

    for (size_t i = 0; i < q->count; ++i) {
        const size_t index = (q->head + i) % q->slot_count;
        const c4_outbox_slot *s = &q->slots[index];
        const uint8_t state = s->waiting_retry ? PERSIST_STATE_WAITING_RETRY
                                                : PERSIST_STATE_QUEUED;
        const uint64_t residence = elapsed(now_ms, s->enqueued_ms);
        const uint64_t retry_wait =
            state == PERSIST_STATE_WAITING_RETRY
                ? elapsed(now_ms, s->retry_since_ms) : 0u;
        if (!put_u64(&w, s->message_id) || !put_u32(&w, (uint32_t)s->length) ||
            !put_u32(&w, s->attempts) || !put_u8(&w, state) ||
            !put_u64(&w, residence) || !put_u64(&w, retry_wait) ||
            !put(&w, slot_bytes(q, index), s->length))
            return C4_OUTBOX_PERSIST_TOO_LARGE;
    }

    uint8_t digest[C4_SHA256_BYTES];
    if (c4_crypto_sha256(scratch, (size_t)(w.p - scratch), digest) != PSA_SUCCESS)
        return C4_OUTBOX_PERSIST_STORAGE_ERROR;
    if (!put(&w, digest, sizeof(digest)))
        return C4_OUTBOX_PERSIST_TOO_LARGE;

    c4_store_result rc = store->write(store->context, scratch,
                                    (size_t)(w.p - scratch));
    return rc == C4_STORE_OK ? C4_OUTBOX_PERSIST_OK
                             : C4_OUTBOX_PERSIST_STORAGE_ERROR;
}

c4_outbox_persist_result c4_outbox_load(c4_outbox *q, uint64_t now_ms,
    const c4_outbox_store *store, uint8_t *scratch, size_t scratch_capacity)
{
    if (!outbox_shape_ok(q) || !store || !store->read || !scratch)
        return C4_OUTBOX_PERSIST_INVALID;
    size_t length = 0;
    c4_outbox_persist_result rc =
        store_call_read(store, scratch, scratch_capacity, &length);
    if (rc != C4_OUTBOX_PERSIST_OK)
        return rc;
    if (length > C4_OUTBOX_SNAPSHOT_MAX_BYTES ||
        length < C4_OUTBOX_SNAPSHOT_MAGIC_LEN + 1u + 1u + 4u + 8u + 1u +
                 2u + 2u + C4_SHA256_BYTES)
        return C4_OUTBOX_PERSIST_CORRUPT;

    /* Verify the trailing digest over everything before it. */
    uint8_t expected[C4_SHA256_BYTES];
    if (c4_crypto_sha256(scratch, length - C4_SHA256_BYTES, expected)
            != PSA_SUCCESS)
        return C4_OUTBOX_PERSIST_STORAGE_ERROR;
    if (memcmp(expected, scratch + length - C4_SHA256_BYTES,
               C4_SHA256_BYTES) != 0)
        return C4_OUTBOX_PERSIST_CORRUPT;

    c4_persist_reader r = {scratch, scratch + length - C4_SHA256_BYTES};
    const uint8_t *magic;
    uint8_t version, slot_count8, id_exhausted, state;
    uint16_t count, reserved;
    uint32_t slot_capacity;
    uint64_t next_message_id;
    if (!get(&r, &magic, C4_OUTBOX_SNAPSHOT_MAGIC_LEN) ||
        memcmp(magic, C4_OUTBOX_SNAPSHOT_MAGIC, C4_OUTBOX_SNAPSHOT_MAGIC_LEN) != 0 ||
        !get_u8(&r, &version) || version != C4_OUTBOX_SNAPSHOT_VERSION ||
        !get_u8(&r, &slot_count8) || !get_u32(&r, &slot_capacity) ||
        !get_u64(&r, &next_message_id) || !get_u8(&r, &id_exhausted) ||
        !get_u16(&r, &count) || !get_u16(&r, &reserved) || reserved != 0u)
        return C4_OUTBOX_PERSIST_CORRUPT;
    if (slot_count8 != q->slot_count || slot_capacity != q->slot_capacity ||
        count > q->slot_count || count > C4_OUTBOX_MAX_SLOTS ||
        !next_message_id)
        return C4_OUTBOX_PERSIST_MISMATCH;

    /* Parse into a temporary slot table first; commit only on success. */
    typedef struct {
        uint64_t message_id;
        uint32_t length;
        uint32_t attempts;
        uint8_t state;
        uint64_t residence;
        uint64_t retry_wait;
        size_t payload_offset;
    } pending_slot;
    pending_slot pending[C4_OUTBOX_MAX_SLOTS];
    memset(pending, 0, sizeof(pending));
    for (size_t i = 0; i < count; ++i) {
        const uint8_t *payload;
        pending_slot *ps = &pending[i];
        if (!get_u64(&r, &ps->message_id) || !get_u32(&r, &ps->length) ||
            !get_u32(&r, &ps->attempts) || !get_u8(&r, &state) ||
            !get_u64(&r, &ps->residence) || !get_u64(&r, &ps->retry_wait) ||
            state > PERSIST_STATE_WAITING_RETRY ||
            !ps->length || ps->length > q->slot_capacity ||
            !get(&r, &payload, ps->length))
            return C4_OUTBOX_PERSIST_CORRUPT;
        if (ps->attempts > q->config.max_attempts)
            return C4_OUTBOX_PERSIST_MISMATCH;
        ps->state = state;
        ps->payload_offset = (size_t)(payload - scratch);
    }
    if (r.p != r.end)
        return C4_OUTBOX_PERSIST_CORRUPT;

    /* Commit: rebuild the ring with head=0, all attempts non-in-flight. */
    memset(q->storage, 0, q->slot_count * q->slot_capacity);
    memset(q->slots, 0, sizeof(q->slots));
    q->head = 0;
    q->count = count;
    q->next_message_id = next_message_id;
    q->id_exhausted = id_exhausted != 0u;
    q->clock_seen = true;
    q->last_now_ms = now_ms;
    for (size_t i = 0; i < count; ++i) {
        const pending_slot *ps = &pending[i];
        c4_outbox_slot *s = &q->slots[i];
        memcpy(slot_bytes(q, i), scratch + ps->payload_offset, ps->length);
        s->length = ps->length;
        s->message_id = ps->message_id;
        s->attempts = ps->attempts;
        s->enqueued_ms = remaining_base(now_ms, ps->residence);
        s->in_flight = false;
        s->waiting_retry = ps->state == PERSIST_STATE_WAITING_RETRY;
        s->retry_since_ms = s->waiting_retry
            ? remaining_base(now_ms, ps->retry_wait) : 0u;
        s->attempt_started_ms = 0u;
    }
    return C4_OUTBOX_PERSIST_OK;
}
