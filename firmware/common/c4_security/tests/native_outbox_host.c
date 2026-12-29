/* Portable state-machine tests. Dummy payloads are not claimed to be signed. */
#include "c4_outbox.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

#define CAP 16u
static uint8_t memory[2u * CAP + 2u];
static const uint8_t a[] = {'a', 0, 'z'}, b[] = {'b', 'y'}, c[] = {'c'};
static const c4_outbox_config config = {2u, 10u, 5u, 100u};

static c4_outbox make_queue(size_t slots)
{
    c4_outbox q = {0};
    memset(memory, 0xa5, sizeof(memory));
    assert(c4_outbox_init(&q, memory + 1u, slots * CAP, slots, CAP, config) == C4_OUTBOX_OK);
    return q; /* return new state only, before any queue operation */
}

static c4_enqueue_receipt add(c4_outbox *q, const uint8_t *data, size_t n, uint64_t now,
                              c4_outbox_result expected)
{
    c4_enqueue_receipt r = {999u, 999u};
    assert(c4_outbox_enqueue(q, data, n, now, &r) == expected);
    if (expected == C4_OUTBOX_OK || expected == C4_OUTBOX_ENQUEUED_EVICTED)
        assert(r.message_id != 0u);
    else assert(!r.message_id && !r.evicted_message_id);
    return r;
}

static c4_outbox_action poll(c4_outbox *q, uint64_t now, size_t cap,
                             c4_outbox_result expected, const uint8_t *data, size_t len)
{
    uint8_t tx[CAP + 2u];
    assert(cap <= CAP);
    memset(tx, 0xa5, sizeof(tx));
    c4_outbox_action out;
    memset(&out, 0xa5, sizeof(out));
    assert(c4_outbox_next(q, now, tx + 1u, cap, &out) == expected);
    assert(tx[0] == 0xa5u);
    if (expected == C4_OUTBOX_READY) {
        assert(out.length == len && out.length <= cap && out.token.message_id && out.token.attempt_no);
        assert(!memcmp(tx + 1u, data, len));
    } else assert(out.length == 0u);
    for (size_t i = out.length + 1u; i < sizeof(tx); ++i) assert(tx[i] == 0xa5u);
    return out;
}

static c4_outbox_action ready(c4_outbox *q, uint64_t now, const uint8_t *data, size_t len)
{
    return poll(q, now, CAP, C4_OUTBOX_READY, data, len);
}

static c4_outbox_action wait_for(c4_outbox *q, uint64_t now, c4_outbox_result expected)
{
    return poll(q, now, CAP, expected, NULL, 0);
}

static void finish(c4_outbox *q, uint64_t now, c4_delivery_token token,
                   c4_delivery_result result, c4_outbox_result expected)
{
    assert(c4_outbox_finish(q, now, token, result) == expected);
}

int main(int argc, char **argv)
{
    if (argc != 2) return 1;
    const char *mode = argv[1];
    c4_outbox q = make_queue(2u);
    if (!strcmp(mode, "invalid_init")) {
        c4_outbox invalid = {0};
        c4_outbox_config cfg = config;
        assert(c4_outbox_init(NULL, memory, CAP, 1, CAP, cfg) == C4_OUTBOX_INVALID);
        assert(c4_outbox_init(&invalid, NULL, CAP, 1, CAP, cfg) == C4_OUTBOX_INVALID);
        assert(c4_outbox_init(&invalid, memory, CAP, 0, CAP, cfg) == C4_OUTBOX_INVALID);
        assert(c4_outbox_init(&invalid, memory, CAP, 9, CAP, cfg) == C4_OUTBOX_INVALID);
        assert(c4_outbox_init(&invalid, memory, CAP, 1, 0, cfg) == C4_OUTBOX_INVALID);
        assert(c4_outbox_init(&invalid, memory, CAP, 1, 16385, cfg) == C4_OUTBOX_INVALID);
        assert(c4_outbox_init(&invalid, memory, CAP, 2, CAP, cfg) == C4_OUTBOX_INVALID);
        cfg.max_attempts = 0;
        assert(c4_outbox_init(&invalid, memory, CAP, 1, CAP, cfg) == C4_OUTBOX_INVALID);
        cfg = config; cfg.ack_timeout_ms = 0;
        assert(c4_outbox_init(&invalid, memory, CAP, 1, CAP, cfg) == C4_OUTBOX_INVALID);
        cfg = config; cfg.retry_delay_ms = 0;
        assert(c4_outbox_init(&invalid, memory, CAP, 1, CAP, cfg) == C4_OUTBOX_INVALID);
        cfg = config; cfg.max_residence_ms = 0;
        assert(c4_outbox_init(&invalid, memory, CAP, 1, CAP, cfg) == C4_OUTBOX_INVALID);
        assert(!invalid.initialized);
    } else if (!strcmp(mode, "reinit")) {
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        assert(c4_outbox_init(&q, memory + 1, CAP, 1, CAP, config) == C4_OUTBOX_INVALID);
        assert(q.count == 1u);
        ready(&q, 0, a, sizeof(a));
    } else if (!strcmp(mode, "fifo_copy")) {
        uint8_t input[sizeof(a)]; memcpy(input, a, sizeof(a));
        c4_enqueue_receipt r1 = add(&q, input, sizeof(input), 0, C4_OUTBOX_OK);
        memset(input, 0xff, sizeof(input));
        c4_enqueue_receipt r2 = add(&q, b, sizeof(b), 1, C4_OUTBOX_OK);
        c4_outbox_action one = ready(&q, 1, a, sizeof(a));
        assert(one.token.message_id == r1.message_id && one.token.attempt_no == 1u);
        finish(&q, 2, one.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_DELIVERED);
        assert(!memcmp(memory + 1u, (uint8_t[sizeof(a)]){0}, sizeof(a)));
        c4_outbox_action two = ready(&q, 2, b, sizeof(b));
        assert(two.token.message_id == r2.message_id);
        finish(&q, 3, two.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_DELIVERED);
        wait_for(&q, 3, C4_OUTBOX_EMPTY);
    } else if (!strcmp(mode, "retry_copy")) {
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        add(&q, b, sizeof(b), 0, C4_OUTBOX_OK);
        c4_outbox_action one = ready(&q, 0, a, sizeof(a));
        wait_for(&q, 1, C4_OUTBOX_WAIT_ACK);
        finish(&q, 2, one.token, C4_DELIVERY_RETRYABLE_FAILURE, C4_OUTBOX_WAIT_RETRY);
        wait_for(&q, 6, C4_OUTBOX_WAIT_RETRY);
        c4_outbox_action two = ready(&q, 7, a, sizeof(a));
        assert(two.token.attempt_no == 2u && two.token.message_id == one.token.message_id);
        finish(&q, 8, one.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_STALE_CONFIRMATION);
        finish(&q, 8, two.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_DELIVERED);
        ready(&q, 8, b, sizeof(b));
    } else if (!strcmp(mode, "timeout_backoff")) {
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        c4_outbox_action first = ready(&q, 0, a, sizeof(a));
        wait_for(&q, 9, C4_OUTBOX_WAIT_ACK);
        wait_for(&q, 10, C4_OUTBOX_WAIT_RETRY);
        wait_for(&q, 14, C4_OUTBOX_WAIT_RETRY);
        c4_outbox_action second = ready(&q, 15, a, sizeof(a));
        assert(first.token.message_id == second.token.message_id && second.token.attempt_no == 2);
    } else if (!strcmp(mode, "wrong_confirmation")) {
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        finish(&q, 0, (c4_delivery_token){1, 1}, C4_DELIVERY_CONFIRMED, C4_OUTBOX_STALE_CONFIRMATION);
        c4_outbox_action first = ready(&q, 0, a, sizeof(a));
        finish(&q, 1, (c4_delivery_token){2, 1}, C4_DELIVERY_CONFIRMED, C4_OUTBOX_STALE_CONFIRMATION);
        finish(&q, 1, (c4_delivery_token){1, 2}, C4_DELIVERY_CONFIRMED, C4_OUTBOX_STALE_CONFIRMATION);
        assert(q.count == 1);
        finish(&q, 1, first.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_DELIVERED);
        finish(&q, 1, first.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_STALE_CONFIRMATION);
    } else if (!strcmp(mode, "late_ack")) {
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        c4_outbox_action first = ready(&q, 0, a, sizeof(a));
        finish(&q, 10, first.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_STALE_CONFIRMATION);
        assert(q.count == 1);
        wait_for(&q, 10, C4_OUTBOX_WAIT_RETRY);
        ready(&q, 15, a, sizeof(a));
    } else if (!strcmp(mode, "retry_limit_failure")) {
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        c4_outbox_action one = ready(&q, 0, a, sizeof(a));
        finish(&q, 1, one.token, C4_DELIVERY_RETRYABLE_FAILURE, C4_OUTBOX_WAIT_RETRY);
        c4_outbox_action two = ready(&q, 6, a, sizeof(a));
        finish(&q, 7, two.token, C4_DELIVERY_RETRYABLE_FAILURE, C4_OUTBOX_DROPPED_RETRY_LIMIT);
        wait_for(&q, 7, C4_OUTBOX_EMPTY);
    } else if (!strcmp(mode, "retry_limit_timeout")) {
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        ready(&q, 0, a, sizeof(a));
        wait_for(&q, 10, C4_OUTBOX_WAIT_RETRY);
        ready(&q, 15, a, sizeof(a));
        c4_outbox_action dropped = wait_for(&q, 25, C4_OUTBOX_DROPPED_RETRY_LIMIT);
        assert(dropped.token.message_id == 1u && dropped.token.attempt_no == 2u);
        wait_for(&q, 25, C4_OUTBOX_EMPTY);
    } else if (!strcmp(mode, "expires_pending")) {
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        c4_outbox_action dropped = wait_for(&q, 100, C4_OUTBOX_DROPPED_EXPIRED);
        assert(dropped.token.message_id == 1u && dropped.token.attempt_no == 0u);
        wait_for(&q, 100, C4_OUTBOX_EMPTY);
    } else if (!strcmp(mode, "expires_inflight")) {
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        c4_outbox_action one = ready(&q, 99, a, sizeof(a));
        finish(&q, 100, one.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_STALE_CONFIRMATION);
        wait_for(&q, 100, C4_OUTBOX_DROPPED_EXPIRED);
        finish(&q, 100, one.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_STALE_CONFIRMATION);
    } else if (!strcmp(mode, "expires_retry")) {
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        c4_outbox_action one = ready(&q, 95, a, sizeof(a));
        finish(&q, 96, one.token, C4_DELIVERY_RETRYABLE_FAILURE, C4_OUTBOX_WAIT_RETRY);
        wait_for(&q, 100, C4_OUTBOX_DROPPED_EXPIRED);
    } else if (!strcmp(mode, "evicts_oldest")) {
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        add(&q, b, sizeof(b), 1, C4_OUTBOX_OK);
        c4_enqueue_receipt r = add(&q, c, sizeof(c), 2, C4_OUTBOX_ENQUEUED_EVICTED);
        assert(r.message_id == 3 && r.evicted_message_id == 1);
        c4_outbox_action first = ready(&q, 2, b, sizeof(b));
        finish(&q, 3, first.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_DELIVERED);
        ready(&q, 3, c, sizeof(c));
    } else if (!strcmp(mode, "full_inflight")) {
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        add(&q, b, sizeof(b), 0, C4_OUTBOX_OK);
        c4_outbox_action first = ready(&q, 0, a, sizeof(a));
        assert(c4_outbox_can_enqueue(&q, 1) == C4_OUTBOX_FULL_IN_FLIGHT);
        add(&q, c, sizeof(c), 1, C4_OUTBOX_FULL_IN_FLIGHT);
        assert(q.count == 2 && q.next_message_id == 3);
        finish(&q, 1, first.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_DELIVERED);
        assert(add(&q, c, sizeof(c), 1, C4_OUTBOX_OK).message_id == 3);
        ready(&q, 1, b, sizeof(b));
    } else if (!strcmp(mode, "invalid_no_evict")) {
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        add(&q, b, sizeof(b), 0, C4_OUTBOX_OK);
        uint8_t big[CAP + 1u] = {0};
        add(&q, big, sizeof(big), 1, C4_OUTBOX_PACKET_TOO_LARGE);
        add(&q, NULL, 1, 1, C4_OUTBOX_INVALID);
        add(&q, c, 0, 1, C4_OUTBOX_INVALID);
        assert(q.count == 2 && q.next_message_id == 3);
        ready(&q, 1, a, sizeof(a));
    } else if (!strcmp(mode, "short_tx")) {
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        poll(&q, 0, sizeof(a) - 1u, C4_OUTBOX_OUTPUT_TOO_SMALL, NULL, 0);
        c4_outbox_action action;
        assert(c4_outbox_next(&q, 0, NULL, 0, &action) == C4_OUTBOX_OUTPUT_TOO_SMALL);
        assert(!action.length && !q.slots[q.head].attempts);
        assert(ready(&q, 0, a, sizeof(a)).token.attempt_no == 1);
    } else if (!strcmp(mode, "ring_wrap")) {
        for (uint64_t i = 0; i < 10u; ++i) {
            c4_enqueue_receipt r = add(&q, a, sizeof(a), i, C4_OUTBOX_OK);
            assert(r.message_id == i + 1u);
            c4_outbox_action action = ready(&q, i, a, sizeof(a));
            finish(&q, i, action.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_DELIVERED);
        }
        assert(q.count == 0);
    } else if (!strcmp(mode, "clock_regression")) {
        add(&q, a, sizeof(a), 10, C4_OUTBOX_OK);
        add(&q, b, sizeof(b), 9, C4_OUTBOX_CLOCK_REGRESSION);
        wait_for(&q, 9, C4_OUTBOX_CLOCK_REGRESSION);
        c4_outbox_action action = ready(&q, 10, a, sizeof(a));
        finish(&q, 9, action.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_CLOCK_REGRESSION);
        assert(q.count == 1 && q.last_now_ms == 10);
        finish(&q, 11, action.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_DELIVERED);
    } else if (!strcmp(mode, "clock_max")) {
        add(&q, a, sizeof(a), UINT64_MAX - 15u, C4_OUTBOX_OK);
        ready(&q, UINT64_MAX - 15u, a, sizeof(a));
        wait_for(&q, UINT64_MAX - 5u, C4_OUTBOX_WAIT_RETRY);
        c4_outbox_action action = ready(&q, UINT64_MAX, a, sizeof(a));
        finish(&q, UINT64_MAX, action.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_DELIVERED);
        wait_for(&q, 0, C4_OUTBOX_CLOCK_REGRESSION);
    } else if (!strcmp(mode, "id_exhaustion")) {
        q.next_message_id = UINT64_MAX; /* test-only boundary injection */
        assert(add(&q, a, sizeof(a), 0, C4_OUTBOX_OK).message_id == UINT64_MAX);
        add(&q, b, sizeof(b), 0, C4_OUTBOX_ID_EXHAUSTED);
        c4_outbox_action action = ready(&q, 0, a, sizeof(a));
        finish(&q, 1, action.token, C4_DELIVERY_CONFIRMED, C4_OUTBOX_DELIVERED);
        assert(c4_outbox_can_enqueue(&q, 1) == C4_OUTBOX_ID_EXHAUSTED);
    } else if (!strcmp(mode, "permanent_failure")) {
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        c4_outbox_action action = ready(&q, 0, a, sizeof(a));
        finish(&q, 1, action.token, C4_DELIVERY_PERMANENT_FAILURE, C4_OUTBOX_DROPPED_PERMANENT);
        wait_for(&q, 1, C4_OUTBOX_EMPTY);
    } else if (!strcmp(mode, "empty_and_invalid")) {
        wait_for(&q, 0, C4_OUTBOX_EMPTY);
        finish(&q, 0, (c4_delivery_token){1, 1}, C4_DELIVERY_CONFIRMED, C4_OUTBOX_STALE_CONFIRMATION);
        assert(c4_outbox_enqueue(&q, a, sizeof(a), 0, NULL) == C4_OUTBOX_INVALID);
        assert(c4_outbox_next(&q, 0, NULL, 0, NULL) == C4_OUTBOX_INVALID);
        assert(c4_outbox_finish(&q, 0, (c4_delivery_token){1, 1}, (c4_delivery_result)99) == C4_OUTBOX_INVALID);
        assert(!q.count && q.next_message_id == 1u);
    } else if (!strcmp(mode, "max_payload")) {
        static uint8_t store[C4_MAX_ENVELOPE_BYTES + 2u];
        static uint8_t payload[C4_MAX_ENVELOPE_BYTES + 1u];
        static uint8_t tx[C4_MAX_ENVELOPE_BYTES + 2u];
        c4_outbox big = {0};
        memset(store, 0xa5, sizeof(store)); memset(payload, 0x6a, sizeof(payload));
        memset(tx, 0xa5, sizeof(tx));
        assert(c4_outbox_init(&big, store + 1u, C4_MAX_ENVELOPE_BYTES, 1,
                              C4_MAX_ENVELOPE_BYTES, config) == C4_OUTBOX_OK);
        add(&big, payload, C4_MAX_ENVELOPE_BYTES, 0, C4_OUTBOX_OK);
        add(&big, payload, sizeof(payload), 0, C4_OUTBOX_PACKET_TOO_LARGE);
        c4_outbox_action action;
        assert(c4_outbox_next(&big, 0, tx + 1, C4_MAX_ENVELOPE_BYTES, &action) == C4_OUTBOX_READY);
        assert(action.length == C4_MAX_ENVELOPE_BYTES && !memcmp(tx + 1, payload, action.length));
        assert(store[0] == 0xa5 && store[sizeof(store) - 1] == 0xa5);
        assert(tx[0] == 0xa5 && tx[sizeof(tx) - 1] == 0xa5);
    } else if (!strcmp(mode, "one_attempt")) {
        q.config.max_attempts = 1u; /* test-only configuration */
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        c4_outbox_action action = ready(&q, 0, a, sizeof(a));
        finish(&q, 1, action.token, C4_DELIVERY_RETRYABLE_FAILURE, C4_OUTBOX_DROPPED_RETRY_LIMIT);
        wait_for(&q, 1, C4_OUTBOX_EMPTY);
    } else if (!strcmp(mode, "attempt_max")) {
        q.config.max_attempts = UINT32_MAX;
        add(&q, a, sizeof(a), 0, C4_OUTBOX_OK);
        q.slots[q.head].attempts = UINT32_MAX - 1u; /* test-only boundary */
        c4_outbox_action action = ready(&q, 0, a, sizeof(a));
        assert(action.token.attempt_no == UINT32_MAX);
        finish(&q, 1, action.token, C4_DELIVERY_RETRYABLE_FAILURE, C4_OUTBOX_DROPPED_RETRY_LIMIT);
        wait_for(&q, 1, C4_OUTBOX_EMPTY);
    } else return 2;
    assert(memory[0] == 0xa5 && memory[sizeof(memory) - 1] == 0xa5);
    puts("PASS");
    return 0;
}
