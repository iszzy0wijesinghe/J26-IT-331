#include "c4_outbox_wire.h"

#include <string.h>

c4_outbox_result c4_outbox_prepare_sample(
    c4_outbox *q, c4_session *session, const c4_bound_identity *identity,
    const c4_telemetry_sample *sample, uint64_t now_ms,
    uint8_t *canonical_scratch, size_t canonical_capacity,
    char *wire_scratch, size_t wire_capacity,
    c4_enqueue_receipt *receipt, c4_session_result *session_result)
{
    if (receipt) memset(receipt, 0, sizeof(*receipt));
    if (session_result) *session_result = C4_SESSION_INVALID;
    if (wire_scratch && wire_capacity) wire_scratch[0] = '\0';
    if (!receipt || !session || !identity || !sample || !canonical_scratch ||
        !canonical_capacity || !wire_scratch || !wire_capacity) return C4_OUTBOX_INVALID;
    const c4_outbox_result preflight = c4_outbox_can_enqueue(q, now_ms);
    if (preflight != C4_OUTBOX_OK) return preflight;
    const size_t output_capacity = wire_capacity < q->slot_capacity + 1u ?
                                   wire_capacity : q->slot_capacity + 1u;
    size_t written = 0;
    const c4_session_result sign_rc = c4_session_prepare_wire(
        session, identity, sample, canonical_scratch, canonical_capacity,
        wire_scratch, output_capacity, &written);
    if (session_result) *session_result = sign_rc;
    if (sign_rc != C4_SESSION_OK) return C4_OUTBOX_PREPARE_FAILED;
    const c4_outbox_result queue_rc = c4_outbox_enqueue(
        q, (const uint8_t *)wire_scratch, written, now_ms, receipt);
    /* The queue owns the only transport copy; invalidate the scratch string. */
    wire_scratch[0] = '\0';
    return queue_rc;
}
