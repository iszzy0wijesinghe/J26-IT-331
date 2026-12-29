#ifndef GEONEX_C4_OUTBOX_WIRE_H
#define GEONEX_C4_OUTBOX_WIRE_H

#include "c4_outbox.h"
#include "c4_session_wire.h"

/* Prepare a NEW sample once, then copy the exact signed JSON into the queue.
 * Preflight failure consumes no session sequence. A later signing/encoding
 * failure may consume a sequence but cannot evict an existing packet.
 * Use independent canonical and wire scratch buffers; output scratch capacity
 * includes NUL. All input/output/storage/state objects must not overlap.
 * Only the outbox READY action is a transport send instruction. Do not send
 * the scratch buffer or invoke this API for a retry. session_result is optional
 * and meaningful on PREPARE_FAILED (and OK/ENQUEUED_EVICTED). */
c4_outbox_result c4_outbox_prepare_sample(
    c4_outbox *q, c4_session *session, const c4_bound_identity *identity,
    const c4_telemetry_sample *sample, uint64_t now_ms,
    uint8_t *canonical_scratch, size_t canonical_capacity,
    char *wire_scratch, size_t wire_capacity,
    c4_enqueue_receipt *receipt, c4_session_result *session_result);

#endif
