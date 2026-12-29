/* Development-only harness for c4_outbox_save / c4_outbox_load.
 *
 * argv[1] = case: roundtrip | corrupt | empty | mismatch | toolarge
 *
 * Uses an in-memory blob store to simulate NVS/flash. Verifies that
 * queued signed bytes, attempt counts and retry budgets survive a
 * simulated reboot (fresh queue + reset monotonic clock) without
 * re-signing, and that corrupt/missing/mismatched snapshots fail
 * closed.
 */
#include "c4_outbox_persist.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

#define BLOB_CAP 8192u
#define SLOT_CAP 512u

static uint8_t blob[BLOB_CAP];
static size_t blob_len;
static bool blob_present;
static bool fail_next_write;

static c4_store_result store_read(void *ctx, uint8_t *out, size_t cap,
                                  size_t *len)
{
    (void)ctx;
    if (!blob_present) return C4_STORE_NOT_FOUND;
    if (cap < blob_len) return C4_STORE_TOO_LARGE;
    memcpy(out, blob, blob_len);
    *len = blob_len;
    return C4_STORE_OK;
}

static c4_store_result store_write(void *ctx, const uint8_t *data,
                                   size_t len)
{
    (void)ctx;
    if (fail_next_write || len > BLOB_CAP) return C4_STORE_IO_ERROR;
    memcpy(blob, data, len);
    blob_len = len;
    blob_present = true;
    return C4_STORE_OK;
}

static c4_store_result store_erase(void *ctx)
{
    (void)ctx;
    blob_present = false;
    blob_len = 0;
    return C4_STORE_OK;
}

static const c4_outbox_store store = {
    NULL, store_read, store_write, store_erase
};

static uint8_t storage[2u * SLOT_CAP];
static uint8_t tx[SLOT_CAP];
static uint8_t scratch[C4_OUTBOX_SNAPSHOT_MAX_BYTES];

static const uint8_t packet_a[] = "GNXPKT1-signed-envelope-A";
static const uint8_t packet_b[] = "GNXPKT1-signed-envelope-B-longer";

static void make_queue(c4_outbox *q, size_t slots)
{
    memset(q, 0, sizeof(*q));
    c4_outbox_config config = {6u, 1000u, 100u, 60000u};
    assert(c4_outbox_init(q, storage, sizeof(storage), slots, SLOT_CAP,
                          config) == C4_OUTBOX_OK);
}

static void enqueue_both(c4_outbox *q)
{
    c4_enqueue_receipt enq;
    assert(c4_outbox_enqueue(q, packet_a, sizeof(packet_a) - 1u, 1000u,
                             &enq) == C4_OUTBOX_OK);
    assert(c4_outbox_enqueue(q, packet_b, sizeof(packet_b) - 1u, 1200u,
                             &enq) == C4_OUTBOX_OK);
}

int main(int argc, char **argv)
{
    if (argc != 2) return 1;
    const char *mode = argv[1];

    if (strcmp(mode, "empty") == 0) {
        c4_outbox q = {0};
        make_queue(&q, 2);
        assert(c4_outbox_save(&q, 1000u, &store, scratch, sizeof(scratch))
               == C4_OUTBOX_PERSIST_OK);
        assert(!blob_present); /* empty queue erases the record */
        c4_outbox fresh = {0};
        make_queue(&fresh, 2);
        assert(c4_outbox_load(&fresh, 5000u, &store, scratch,
                              sizeof(scratch)) == C4_OUTBOX_PERSIST_NOT_FOUND);
        assert(fresh.count == 0);
        puts("PASS");
        return 0;
    }

    if (strcmp(mode, "toolarge") == 0) {
        c4_outbox q = {0};
        make_queue(&q, 2);
        enqueue_both(&q);
        uint8_t tiny[64];
        assert(c4_outbox_save(&q, 1000u, &store, tiny, sizeof(tiny))
               == C4_OUTBOX_PERSIST_TOO_LARGE);
        assert(!blob_present);
        puts("PASS");
        return 0;
    }

    if (strcmp(mode, "corrupt") == 0) {
        c4_outbox q = {0};
        make_queue(&q, 2);
        enqueue_both(&q);
        assert(c4_outbox_save(&q, 1250u, &store, scratch, sizeof(scratch))
               == C4_OUTBOX_PERSIST_OK);
        blob[40] ^= 0xFF; /* inside the signed region */
        c4_outbox fresh = {0};
        make_queue(&fresh, 2);
        assert(c4_outbox_load(&fresh, 5000u, &store, scratch,
                              sizeof(scratch)) == C4_OUTBOX_PERSIST_CORRUPT);
        assert(fresh.count == 0); /* fail closed, no partial restore */
        puts("PASS");
        return 0;
    }

    if (strcmp(mode, "mismatch") == 0) {
        c4_outbox q = {0};
        make_queue(&q, 2);
        enqueue_both(&q);
        assert(c4_outbox_save(&q, 1250u, &store, scratch, sizeof(scratch))
               == C4_OUTBOX_PERSIST_OK);
        c4_outbox fresh = {0};
        make_queue(&fresh, 1); /* different geometry */
        assert(c4_outbox_load(&fresh, 5000u, &store, scratch,
                              sizeof(scratch)) == C4_OUTBOX_PERSIST_MISMATCH);
        puts("PASS");
        return 0;
    }

    if (strcmp(mode, "configmismatch") == 0) {
        c4_outbox q = {0};
        c4_outbox_action action;
        make_queue(&q, 2);
        enqueue_both(&q);
        assert(c4_outbox_next(&q, 1300u, tx, sizeof(tx), &action)
               == C4_OUTBOX_READY);
        assert(c4_outbox_finish(&q, 1350u, action.token,
                                C4_DELIVERY_RETRYABLE_FAILURE)
               == C4_OUTBOX_WAIT_RETRY);
        assert(c4_outbox_next(&q, 1500u, tx, sizeof(tx), &action)
               == C4_OUTBOX_READY); /* attempt 2 in flight */
        /* Snapshot holds attempts=2; a queue configured with
         * max_attempts=1 cannot accept it -> MISMATCH, not a bricked
         * INVALID queue. */
        assert(c4_outbox_save(&q, 1600u, &store, scratch, sizeof(scratch))
               == C4_OUTBOX_PERSIST_OK);
        c4_outbox fresh = {0};
        memset(&fresh, 0, sizeof(fresh));
        c4_outbox_config tight = {1u, 1000u, 100u, 60000u};
        assert(c4_outbox_init(&fresh, storage, sizeof(storage), 2u, SLOT_CAP,
                              tight) == C4_OUTBOX_OK);
        assert(c4_outbox_load(&fresh, 5000u, &store, scratch,
                              sizeof(scratch)) == C4_OUTBOX_PERSIST_MISMATCH);
        assert(c4_outbox_next(&fresh, 5001u, tx, sizeof(tx), &action)
               == C4_OUTBOX_EMPTY); /* still usable, just empty */
        puts("PASS");
        return 0;
    }

    if (strcmp(mode, "roundtrip") == 0) {
        c4_outbox q = {0};
        make_queue(&q, 2);
        enqueue_both(&q);
        /* Attempt 1 of A goes in-flight, then fails retryable so A is
         * waiting_retry at snapshot time. */
        c4_outbox_action action;
        assert(c4_outbox_next(&q, 1300u, tx, sizeof(tx), &action)
               == C4_OUTBOX_READY);
        assert(action.token.message_id == 1u && action.token.attempt_no == 1u);
        assert(c4_outbox_finish(&q, 1400u, action.token,
                                C4_DELIVERY_RETRYABLE_FAILURE)
               == C4_OUTBOX_WAIT_RETRY);
        /* Save at t=1500 on the OLD clock. */
        assert(c4_outbox_save(&q, 1500u, &store, scratch, sizeof(scratch))
               == C4_OUTBOX_PERSIST_OK);

        /* Simulated reboot: fresh queue, monotonic clock restarted. */
        c4_outbox fresh = {0};
        make_queue(&fresh, 2);
        memset(storage, 0, sizeof(storage)); /* storage is shared: re-zero */
        /* NOTE: fresh.outbox uses the same static storage; make_queue
         * re-inits it. Payloads must come from the snapshot. */
        assert(c4_outbox_load(&fresh, 5000u, &store, scratch,
                              sizeof(scratch)) == C4_OUTBOX_PERSIST_OK);
        assert(fresh.count == 2);

        /* A was waiting_retry with retry_since=1400, elapsed 100ms at
         * save (t=1500). Rebased: retry_since = 5000-100 = 4900.
         * Poll at 5000 -> retry delay (100ms) satisfied -> attempt 2. */
        assert(c4_outbox_next(&fresh, 5000u, tx, sizeof(tx), &action)
               == C4_OUTBOX_READY);
        assert(action.token.message_id == 1u && action.token.attempt_no == 2u);
        assert(action.length == sizeof(packet_a) - 1u);
        assert(memcmp(tx, packet_a, action.length) == 0);

        /* Confirm A, then B (untouched, attempts=0) is next. */
        assert(c4_outbox_finish(&fresh, 5000u, action.token,
                                C4_DELIVERY_CONFIRMED) == C4_OUTBOX_DELIVERED);
        assert(c4_outbox_next(&fresh, 5001u, tx, sizeof(tx), &action)
               == C4_OUTBOX_READY);
        assert(action.token.message_id == 2u && action.token.attempt_no == 1u);
        assert(action.length == sizeof(packet_b) - 1u);
        assert(memcmp(tx, packet_b, action.length) == 0);
        puts("PASS");
        return 0;
    }

    return 2;
}
