#ifndef GEONEX_C4_OUTBOX_PERSIST_H
#define GEONEX_C4_OUTBOX_PERSIST_H

#include "c4_certificate_store.h"
#include "c4_outbox.h"

/*
 * Durable outbox snapshot/restore (GNXOBX01).
 *
 * The RAM outbox loses all pending packets on reboot. This module adds
 * an opt-in snapshot port so queued signed packets can survive a
 * restart WITHOUT re-signing: restored entries retransmit the exact
 * original wire bytes, preserving packet_id/sequence/signature. The
 * gateway remains authoritative for freshness, replay and routing.
 *
 * Timing model
 * ------------
 * Monotonic clocks reset across boots, so absolute timestamps cannot
 * be persisted. Instead each slot stores ELAPSED times
 * (residence_elapsed, retry_elapsed); on load they are converted back
 * to the new boot's monotonic base. An attempt that was in-flight at
 * snapshot time is restored as retryable: its ACK window is lost with
 * the reboot, attempts are preserved, and the next poll retransmits
 * (bounded by max_attempts). This never fabricates ACKs and never
 * bypasses replay protection — the gateway sees a normal retransmit.
 *
 * Guarantees and limits
 * ---------------------
 * - At-least-once intent: a packet present at save time is restored
 *   unless it was already expired/dropped. There is still no
 *   exactly-once network delivery; backend idempotency handles
 *   duplicate signed packets.
 * - Partial/failed writes: the backend write callback must be atomic
 *   at the record level (write-then-commit, like the certificate
 *   store). A torn write is detected by the trailing SHA-256 and the
 *   snapshot is rejected; the device falls back to an empty outbox
 *   rather than corrupting delivery state.
 * - Capacity: the snapshot must fit the caller scratch and the
 *   backend record limit. Oversized configurations fail explicitly.
 * - Single serialized owner, same as the outbox itself.
 */

#define C4_OUTBOX_SNAPSHOT_MAGIC "GNXOBX01"
#define C4_OUTBOX_SNAPSHOT_MAGIC_LEN 8u
#define C4_OUTBOX_SNAPSHOT_VERSION 1u
#define C4_OUTBOX_SNAPSHOT_MAX_BYTES 140000u

typedef enum {
    C4_OUTBOX_PERSIST_OK = 0,
    C4_OUTBOX_PERSIST_INVALID,
    C4_OUTBOX_PERSIST_NOT_FOUND,
    C4_OUTBOX_PERSIST_STORAGE_ERROR,
    C4_OUTBOX_PERSIST_TOO_LARGE,
    C4_OUTBOX_PERSIST_CORRUPT,
    C4_OUTBOX_PERSIST_MISMATCH,
    C4_OUTBOX_PERSIST_CLOCK_FAILED
} c4_outbox_persist_result;

/* Record-level blob port. write must atomically replace the snapshot
 * record; erase removes it. The caller serializes all operations. */
typedef struct {
    void *context;
    c4_store_result (*read)(void *context, uint8_t *out, size_t capacity,
                            size_t *length);
    c4_store_result (*write)(void *context, const uint8_t *data, size_t length);
    c4_store_result (*erase)(void *context);
} c4_outbox_store;

/*
 * Persist the current queue (FIFO order, head first). In-flight head
 * attempts are snapshotted as retryable with attempts preserved.
 * An empty queue erases the stored snapshot. now_ms is the trusted
 * monotonic clock used to compute elapsed budgets. scratch must hold
 * the complete encoded snapshot (header + slots + payloads + digest);
 * oversized queues return C4_OUTBOX_PERSIST_TOO_LARGE without writing.
 */
c4_outbox_persist_result c4_outbox_save(const c4_outbox *q, uint64_t now_ms,
    const c4_outbox_store *store, uint8_t *scratch, size_t scratch_capacity);

/*
 * Restore a snapshot into an ALREADY INITIALIZED outbox with identical
 * slot_count/slot_capacity AND identical retry/residence config
 * (max_attempts, ack_timeout_ms, retry_delay_ms, max_residence_ms).
 * A config mismatch is rejected as C4_OUTBOX_PERSIST_MISMATCH rather
 * than bricking the queue. Restored entries keep message_id, payload
 * bytes, attempts and elapsed-time budgets; all are non-in-flight.
 * Entries already past max_residence at restore time are kept and will
 * be dropped by the normal poll path (explicit, observable). A missing
 * snapshot leaves the queue empty (C4_OUTBOX_PERSIST_NOT_FOUND).
 * Corrupt, mismatched or unreadable snapshots fail closed: the queue
 * is cleared to empty rather than partially restored.
 */
c4_outbox_persist_result c4_outbox_load(c4_outbox *q, uint64_t now_ms,
    const c4_outbox_store *store, uint8_t *scratch, size_t scratch_capacity);

#endif
