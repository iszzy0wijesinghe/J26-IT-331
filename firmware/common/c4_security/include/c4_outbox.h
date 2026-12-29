#ifndef GEONEX_C4_OUTBOX_H
#define GEONEX_C4_OUTBOX_H

#include "c4_wire.h"

#define C4_OUTBOX_MAX_SLOTS 8u

typedef enum {
    C4_OUTBOX_OK = 0,
    C4_OUTBOX_INVALID,
    C4_OUTBOX_CLOCK_REGRESSION,
    C4_OUTBOX_FULL_IN_FLIGHT,
    C4_OUTBOX_ID_EXHAUSTED,
    C4_OUTBOX_PACKET_TOO_LARGE,
    C4_OUTBOX_ENQUEUED_EVICTED,
    C4_OUTBOX_EMPTY,
    C4_OUTBOX_WAIT_ACK,
    C4_OUTBOX_WAIT_RETRY,
    C4_OUTBOX_READY,
    C4_OUTBOX_OUTPUT_TOO_SMALL,
    C4_OUTBOX_DROPPED_EXPIRED,
    C4_OUTBOX_DROPPED_RETRY_LIMIT,
    C4_OUTBOX_DROPPED_PERMANENT,
    C4_OUTBOX_DELIVERED,
    C4_OUTBOX_STALE_CONFIRMATION,
    C4_OUTBOX_PREPARE_FAILED
} c4_outbox_result;

typedef enum {
    C4_DELIVERY_CONFIRMED = 0, /* authenticated, correlated terminal receipt */
    C4_DELIVERY_RETRYABLE_FAILURE,
    C4_DELIVERY_PERMANENT_FAILURE
} c4_delivery_result;

typedef struct {
    uint32_t max_attempts; /* includes initial transmission */
    uint64_t ack_timeout_ms;
    uint64_t retry_delay_ms;
    uint64_t max_residence_ms;
} c4_outbox_config;

typedef struct {
    uint64_t message_id;
    uint32_t attempt_no;
} c4_delivery_token;

typedef struct {
    uint64_t message_id;
    uint64_t evicted_message_id; /* 0 if no eviction */
} c4_enqueue_receipt;

typedef struct {
    c4_delivery_token token;
    size_t length; /* nonzero only with READY */
} c4_outbox_action;

typedef struct {
    size_t length;
    uint64_t message_id;
    uint64_t enqueued_ms;
    uint64_t attempt_started_ms;
    uint64_t retry_since_ms;
    uint32_t attempts;
    bool in_flight;
    bool waiting_retry;
} c4_outbox_slot;

/* Caller owns this object and the independent payload storage for its entire
 * lifetime. Initialize with {0} once on startup, single owner / serialized.
 * Treat fields as read-only. Never copy/rewind a live queue. This is a RAM
 * buffer, not persistent storage, and is not a cryptographic boundary. */
typedef struct {
    bool initialized;
    bool id_exhausted;
    bool clock_seen;
    uint64_t next_message_id;
    uint64_t last_now_ms;
    uint8_t *storage;
    size_t storage_size;
    size_t slot_count;
    size_t slot_capacity;
    size_t count;
    size_t head;
    c4_outbox_config config;
    c4_outbox_slot slots[C4_OUTBOX_MAX_SLOTS];
} c4_outbox;

/* Slot capacity is JSON bytes (no NUL), 1..C4_MAX_ENVELOPE_BYTES. Caller
 * storage must hold slot_count * slot_capacity bytes; no heap allocated. */
c4_outbox_result c4_outbox_init(c4_outbox *q, uint8_t *storage, size_t storage_size,
                               size_t slot_count, size_t slot_capacity,
                               c4_outbox_config config);

/* Non-mutating admission check, including monotonic clock and ID exhaustion.
 * A full queue may evict its oldest non-in-flight head ONLY after successful
 * preparation. If the head is in flight, reject the incoming sample. */
c4_outbox_result c4_outbox_can_enqueue(const c4_outbox *q, uint64_t now_ms);

/* Copy an already signed, immutable wire packet; no signing/parsing/auth
 * occurs here. Live callers should use c4_outbox_prepare_sample(). The
 * caller's input buffer and receipt must not overlap any queue storage.
 * On errors, receipt is zero and no packet is evicted. */
c4_outbox_result c4_outbox_enqueue(c4_outbox *q, const uint8_t *wire, size_t length,
                                  uint64_t now_ms, c4_enqueue_receipt *receipt);

/* Poll using platform monotonic milliseconds, never UTC. At most one action
 * per call. READY copies bytes into independent caller TX storage and issues
 * an attempt token; only READY returns a nonzero length. Drop actions return
 * the affected message/attempt in token and length zero. Do not send other
 * results. No borrowing queue memory, no retransmission while awaiting ACK.
 * NULL TX is permitted only with zero capacity (cannot return READY). */
c4_outbox_result c4_outbox_next(c4_outbox *q, uint64_t now_ms, uint8_t *tx,
                               size_t tx_capacity, c4_outbox_action *action);

/* Complete the exact current attempt, before its timeout/residence deadline.
 * The transport adapter must authenticate and correlate the actual terminal
 * receipt to the signed packet BEFORE passing CONFIRMED. A raw radio ACK is
 * not confirmation. Local token is not a wire/authentication credential.
 * After queue loss/reboot discard outstanding callbacks and use a new queue.
 * Stale/mismatched attempts cannot remove a different packet. */
c4_outbox_result c4_outbox_finish(c4_outbox *q, uint64_t now_ms,
                                 c4_delivery_token token, c4_delivery_result result);

#endif
