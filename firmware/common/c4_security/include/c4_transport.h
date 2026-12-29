#ifndef GEONEX_C4_TRANSPORT_H
#define GEONEX_C4_TRANSPORT_H

#include "c4_sensor_pipeline.h"

/* A terminal gateway receipt confirms processing/durable disposition, NOT
 * necessarily ACCEPT or delivery to C1. No disposition for a radio ACK. */
typedef enum {
    C4_GATEWAY_NO_DISPOSITION = 0,
    C4_GATEWAY_ACCEPT,
    C4_GATEWAY_QUARANTINE,
    C4_GATEWAY_REJECT
} c4_gateway_disposition;

typedef struct {
    c4_delivery_token token;
    uint8_t wire_sha256[C4_SHA256_BYTES]; /* full transmitted JSON, not payload hash */
    c4_gateway_disposition disposition;
} c4_authenticated_receipt;

/* Trusted transport port: true means the complete bytes have been consumed
 * or copied by the local link driver. It is NOT a terminal acknowledgement.
 * Include token and SHA-256 binding in the approved transport protocol.
 * Never retain any supplied pointer. False schedules a bounded retry. */
typedef bool (*c4_link_send_fn)(void *context, const uint8_t *bytes, size_t length,
                                c4_delivery_token token,
                                const uint8_t wire_sha256[C4_SHA256_BYTES]);

/* Trusted receipt authenticator: parse raw incoming bytes, independently
 * authenticate the authorized gateway and exact receipt contents, check the
 * protocol context/audience and establish a terminal durable disposition.
 * Return true ONLY if all these requirements are satisfied. Fill out from
 * authenticated fields, NEVER from local expected values or raw ACK flags.
 * This port must be implemented under an approved Core/IoT protocol
 * (no cryptographic ACK wire format is defined by this module).
 * An unauthenticated radio ACK, send status or receive success is not proof.
 * Do not retain pointers or re-enter pipeline/transport APIs. */
typedef bool (*c4_receipt_verify_fn)(void *context, const uint8_t *bytes,
                                     size_t length, c4_authenticated_receipt *out);

typedef enum {
    C4_TRANSPORT_OK = 0, /* initialized */
    C4_TRANSPORT_INVALID,
    C4_TRANSPORT_NOT_READY,
    C4_TRANSPORT_CLOCK_FAILED,
    C4_TRANSPORT_QUEUE_ERROR,
    C4_TRANSPORT_EMPTY,
    C4_TRANSPORT_SENT,
    C4_TRANSPORT_WAIT_ACK,
    C4_TRANSPORT_WAIT_RETRY,
    C4_TRANSPORT_DROPPED,
    C4_TRANSPORT_HASH_FAILED,
    C4_TRANSPORT_LOCAL_SEND_FAILED,
    C4_TRANSPORT_RECEIPT_IGNORED,
    C4_TRANSPORT_DELIVERED
} c4_transport_result;

typedef struct {
    c4_outbox_result outbox_status;
    c4_delivery_token token;
    size_t sent_length; /* nonzero only on SENT */
    c4_gateway_disposition disposition; /* valid only on DELIVERED */
} c4_transport_report;

typedef struct {
    uint8_t *tx_buffer;
    size_t tx_capacity; /* must hold an entire outbox slot */
    size_t receipt_max_bytes; /* explicit nonzero bound, <= C4_MAX_ENVELOPE_BYTES */
    c4_link_send_fn send;
    c4_receipt_verify_fn verify_receipt;
    void *context; /* opaque trusted driver/authenticator context */
} c4_transport_config;

/* Caller-owned, zero-initialize on genuine boot; no reset, no heap. All
 * objects, buffers and callback inputs are independent and nonoverlapping.
 * Keep them alive for the boot. Single serialized owner for pipeline/runtime,
 * queue and adapter. Do not use the raw outbox transport APIs once attached.
 * Restored queued entries (non-in-flight, preserved attempt counts) may be
 * adopted; an in-flight head attempt cannot. Treat state read-only.
 * TX/callback pointers are borrowed only during call.
 * No raw receipt bytes are stored. Never copy live transport state. */
typedef struct {
    bool initialized;
    bool pending;
    c4_sensor_pipeline *pipeline;
    c4_transport_config config;
    char boot_id[C4_BOOT_ID_LEN + 1u];
    c4_delivery_token pending_token;
    uint8_t pending_sha256[C4_SHA256_BYTES];
} c4_transport;

c4_transport_result c4_transport_init(c4_transport *transport,
    c4_sensor_pipeline *pipeline, const c4_transport_config *config);

/* Poll once using the pipeline's trusted monotonic clock. MAY send at most
 * one complete existing signed packet; retries use the outbox's exact bytes.
 * The queue owns attempt counts, timeouts, backoff, expiry and drop policy.
 * Report reset on entry. No re-signing, no sequence reservation. */
c4_transport_result c4_transport_poll(c4_transport *transport, c4_transport_report *report);

/* Pass raw received receipt bytes through the trusted authenticator.
 * Only an authenticated, correlated terminal receipt can remove a packet.
 * Compare the exact current token AND full wire SHA-256, then re-read the
 * clock and let the outbox enforce timeout/expiry. No unauthenticated
 * failure can force removal. Late, duplicate, mismatched, nonterminal or
 * unverified messages are ignored. A delivered REJECT/QUARANTINE is not
 * ACCEPT. Receipts/callbacks from a previous boot must be discarded. */
c4_transport_result c4_transport_receive(c4_transport *transport,
    const uint8_t *bytes, size_t length, c4_transport_report *report);

#endif
