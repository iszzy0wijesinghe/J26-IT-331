#include "c4_outbox.h"

#include <string.h>

static bool valid_config(c4_outbox_config c)
{
    return c.max_attempts && c.ack_timeout_ms && c.retry_delay_ms && c.max_residence_ms;
}

static bool valid(const c4_outbox *q)
{
    if (!q || !q->initialized || !q->storage || !q->slot_count ||
        q->slot_count > C4_OUTBOX_MAX_SLOTS || !q->slot_capacity ||
        q->slot_capacity > C4_MAX_ENVELOPE_BYTES ||
        q->storage_size / q->slot_capacity < q->slot_count || q->count > q->slot_count ||
        q->head >= q->slot_count || !valid_config(q->config) || !q->next_message_id)
        return false;
    for (size_t i = 0; i < q->count; ++i) {
        const c4_outbox_slot *s = &q->slots[(q->head + i) % q->slot_count];
        if (!s->length || s->length > q->slot_capacity || !s->message_id ||
            s->attempts > q->config.max_attempts ||
            s->enqueued_ms > q->last_now_ms ||
            (s->in_flight && (i != 0u || !s->attempts || s->waiting_retry ||
                              s->attempt_started_ms > q->last_now_ms)) ||
            (s->waiting_retry && (i != 0u || !s->attempts ||
                                  s->retry_since_ms > q->last_now_ms))) return false;
    }
    return true;
}

static bool time_ok(const c4_outbox *q, uint64_t now_ms)
{
    return !q->clock_seen || now_ms >= q->last_now_ms;
}

static void advance_clock(c4_outbox *q, uint64_t now_ms)
{
    q->clock_seen = true;
    q->last_now_ms = now_ms;
}

static uint8_t *slot_bytes(const c4_outbox *q, size_t index)
{
    return q->storage + index * q->slot_capacity;
}

static void remove_head(c4_outbox *q)
{
    c4_outbox_slot *s = &q->slots[q->head];
    memset(slot_bytes(q, q->head), 0, s->length);
    memset(s, 0, sizeof(*s));
    q->head = (q->head + 1u) % q->slot_count;
    --q->count;
}

static c4_outbox_result drop(c4_outbox *q, c4_outbox_action *a,
                             c4_outbox_result result)
{
    a->token.message_id = q->slots[q->head].message_id;
    a->token.attempt_no = q->slots[q->head].attempts;
    remove_head(q);
    return result;
}

c4_outbox_result c4_outbox_init(c4_outbox *q, uint8_t *storage, size_t storage_size,
                               size_t slot_count, size_t slot_capacity,
                               c4_outbox_config config)
{
    if (!q || q->initialized || !storage || !slot_count || slot_count > C4_OUTBOX_MAX_SLOTS ||
        !slot_capacity || slot_capacity > C4_MAX_ENVELOPE_BYTES ||
        storage_size / slot_capacity < slot_count || !valid_config(config))
        return C4_OUTBOX_INVALID;
    memset(q, 0, sizeof(*q));
    q->storage = storage;
    q->storage_size = storage_size;
    q->slot_count = slot_count;
    q->slot_capacity = slot_capacity;
    q->config = config;
    q->next_message_id = UINT64_C(1);
    q->initialized = true;
    return C4_OUTBOX_OK;
}

c4_outbox_result c4_outbox_can_enqueue(const c4_outbox *q, uint64_t now_ms)
{
    if (!valid(q)) return C4_OUTBOX_INVALID;
    if (!time_ok(q, now_ms)) return C4_OUTBOX_CLOCK_REGRESSION;
    if (q->id_exhausted) return C4_OUTBOX_ID_EXHAUSTED;
    if (q->count == q->slot_count && q->slots[q->head].in_flight)
        return C4_OUTBOX_FULL_IN_FLIGHT;
    return C4_OUTBOX_OK;
}

c4_outbox_result c4_outbox_enqueue(c4_outbox *q, const uint8_t *wire, size_t length,
                                  uint64_t now_ms, c4_enqueue_receipt *receipt)
{
    if (!receipt) return C4_OUTBOX_INVALID;
    memset(receipt, 0, sizeof(*receipt));
    if (!wire || !length) return C4_OUTBOX_INVALID;
    const c4_outbox_result preflight = c4_outbox_can_enqueue(q, now_ms);
    if (preflight != C4_OUTBOX_OK) return preflight;
    if (length > q->slot_capacity) return C4_OUTBOX_PACKET_TOO_LARGE;
    advance_clock(q, now_ms);
    if (q->count == q->slot_count) {
        receipt->evicted_message_id = q->slots[q->head].message_id;
        remove_head(q);
    }
    const size_t tail = (q->head + q->count) % q->slot_count;
    c4_outbox_slot *s = &q->slots[tail];
    memset(s, 0, sizeof(*s));
    memcpy(slot_bytes(q, tail), wire, length);
    s->length = length;
    s->message_id = q->next_message_id;
    s->enqueued_ms = now_ms;
    receipt->message_id = s->message_id;
    if (q->next_message_id == UINT64_MAX) q->id_exhausted = true;
    else ++q->next_message_id;
    ++q->count;
    return receipt->evicted_message_id ? C4_OUTBOX_ENQUEUED_EVICTED : C4_OUTBOX_OK;
}

static bool expired(const c4_outbox *q, const c4_outbox_slot *s, uint64_t now_ms)
{
    return now_ms - s->enqueued_ms >= q->config.max_residence_ms;
}

static bool timed_out(const c4_outbox *q, const c4_outbox_slot *s, uint64_t now_ms)
{
    return now_ms - s->attempt_started_ms >= q->config.ack_timeout_ms;
}

static void retry_later(c4_outbox_slot *s, uint64_t now_ms)
{
    s->in_flight = false;
    s->waiting_retry = true;
    s->retry_since_ms = now_ms;
}

c4_outbox_result c4_outbox_next(c4_outbox *q, uint64_t now_ms, uint8_t *tx,
                               size_t tx_capacity, c4_outbox_action *action)
{
    if (!action) return C4_OUTBOX_INVALID;
    memset(action, 0, sizeof(*action));
    if ((!tx && tx_capacity) || !valid(q)) return C4_OUTBOX_INVALID;
    if (!time_ok(q, now_ms)) return C4_OUTBOX_CLOCK_REGRESSION;
    advance_clock(q, now_ms);
    if (!q->count) return C4_OUTBOX_EMPTY;
    c4_outbox_slot *s = &q->slots[q->head];
    if (expired(q, s, now_ms)) return drop(q, action, C4_OUTBOX_DROPPED_EXPIRED);
    if (s->in_flight) {
        if (!timed_out(q, s, now_ms)) return C4_OUTBOX_WAIT_ACK;
        if (s->attempts >= q->config.max_attempts)
            return drop(q, action, C4_OUTBOX_DROPPED_RETRY_LIMIT);
        retry_later(s, now_ms);
        return C4_OUTBOX_WAIT_RETRY;
    }
    if (s->attempts >= q->config.max_attempts)
        return drop(q, action, C4_OUTBOX_DROPPED_RETRY_LIMIT);
    if (s->waiting_retry && now_ms - s->retry_since_ms < q->config.retry_delay_ms)
        return C4_OUTBOX_WAIT_RETRY;
    if (!tx || s->length > tx_capacity) return C4_OUTBOX_OUTPUT_TOO_SMALL;
    memcpy(tx, slot_bytes(q, q->head), s->length);
    ++s->attempts;
    s->in_flight = true;
    s->waiting_retry = false;
    s->attempt_started_ms = now_ms;
    action->token.message_id = s->message_id;
    action->token.attempt_no = s->attempts;
    action->length = s->length;
    return C4_OUTBOX_READY;
}

c4_outbox_result c4_outbox_finish(c4_outbox *q, uint64_t now_ms,
                                 c4_delivery_token token, c4_delivery_result result)
{
    if (!valid(q) || (result != C4_DELIVERY_CONFIRMED &&
                      result != C4_DELIVERY_RETRYABLE_FAILURE &&
                      result != C4_DELIVERY_PERMANENT_FAILURE)) return C4_OUTBOX_INVALID;
    if (!time_ok(q, now_ms)) return C4_OUTBOX_CLOCK_REGRESSION;
    advance_clock(q, now_ms);
    if (!q->count) return C4_OUTBOX_STALE_CONFIRMATION;
    c4_outbox_slot *s = &q->slots[q->head];
    if (!s->in_flight || token.message_id != s->message_id || token.attempt_no != s->attempts ||
        expired(q, s, now_ms) || timed_out(q, s, now_ms))
        return C4_OUTBOX_STALE_CONFIRMATION;
    if (result == C4_DELIVERY_CONFIRMED) {
        remove_head(q);
        return C4_OUTBOX_DELIVERED;
    }
    if (result == C4_DELIVERY_PERMANENT_FAILURE) {
        remove_head(q);
        return C4_OUTBOX_DROPPED_PERMANENT;
    }
    if (s->attempts >= q->config.max_attempts) {
        remove_head(q);
        return C4_OUTBOX_DROPPED_RETRY_LIMIT;
    }
    retry_later(s, now_ms);
    return C4_OUTBOX_WAIT_RETRY;
}
