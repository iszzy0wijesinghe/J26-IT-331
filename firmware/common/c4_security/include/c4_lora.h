#ifndef GEONEX_C4_LORA_H
#define GEONEX_C4_LORA_H

#include "c4_wire.h"

/*
 * GNXLR01 LoRa link framing and fragmentation (software adapter).
 *
 * The signed GNXPKT1 envelope can reach C4_MAX_ENVELOPE_BYTES (16 KiB),
 * far above a LoRa MTU. This module splits one logical message into
 * fixed-stride fragments and reassembles them on the peer. It carries
 * OPAQUE payload bytes: it does not parse, sign, verify or trust them.
 * Integrity comes from (a) per-fragment CRC-32 and (b) the payload's own
 * end-to-end protection — the signed envelope for uplink, the GNXRCPT1
 * signature for downlink. A corrupt or incomplete reassembly is never
 * delivered.
 *
 * Frame layout (all integers big-endian):
 *
 *   "GNXLR01" magic            7 bytes   offset 0
 *   direction    u8           1=UPLINK(device->gateway) 2=DOWNLINK  offset 7
 *   version      u8           1                                      offset 8
 *   message_id   u64          sender-chosen correlation id            offset 9
 *   frag_index   u16          0-based                                offset 17
 *   frag_total   u16          >=1                                    offset 19
 *   payload_len  u16          <= fragment_payload_capacity           offset 21
 *   message_len  u32          total reassembled message bytes        offset 23
 *   payload      bytes                                             offset 27
 *   crc32        u32          IEEE CRC-32 of every byte after the magic
 *                             through the end of payload             last 4
 *
 * Header size is 27 bytes. message_len must satisfy
 * (frag_total-1)*payload_capacity < message_len <= frag_total*payload_capacity.
 * The peer must be configured with the same fragment_payload_capacity.
 *
 * Radio port: the caller supplies tx/rx functions for the actual radio
 * driver (SX127x/SX126x, UART bridge, test loopback, ...). This module
 * never touches SPI/radio registers. Delivery is at-most-once per
 * fragment with no link-layer ACK: loss is handled by upper-layer
 * retransmission (outbox for uplink) and receipt re-poll for downlink.
 */

#define C4_LORA_MAGIC "GNXLR01"
#define C4_LORA_MAGIC_LEN 7u
#define C4_LORA_HEADER_BYTES 27u
#define C4_LORA_VERSION 1u
#define C4_LORA_DIR_UPLINK 1u
#define C4_LORA_DIR_DOWNLINK 2u
#define C4_LORA_MAX_FRAGMENTS 256u
#define C4_LORA_MAX_PARTIALS 8u
/* Default LoRa-friendly payload per fragment; caller may configure
 * 1..C4_MAX_ENVELOPE_BYTES as long as header+payload fits the radio MTU. */
#define C4_LORA_DEFAULT_PAYLOAD 200u
#define C4_LORA_FRAME_MAX_BYTES (C4_LORA_HEADER_BYTES + 256u + 4u)

typedef enum {
    C4_LORA_OK = 0,
    C4_LORA_INVALID,
    C4_LORA_TOO_LARGE,
    C4_LORA_BAD_FRAME,
    C4_LORA_DUPLICATE,
    C4_LORA_NO_MESSAGE,
    C4_LORA_BUSY,
    C4_LORA_EXPIRED,
    C4_LORA_RADIO_FAILED
} c4_lora_result;

/* Radio driver port. tx must consume/copy the complete frame and return
 * true only when the bytes were handed to the radio (NOT a delivery
 * acknowledgement). rx_poll returns true with one complete received
 * frame in out/len, false when nothing is pending. Both are nonblocking;
 * the caller serializes all link operations. */
typedef struct {
    void *context;
    bool (*tx)(void *context, const uint8_t *frame, size_t length);
    bool (*rx_poll)(void *context, uint8_t *out, size_t capacity,
                    size_t *length);
} c4_lora_radio;

/* ---- Fragmentation (send side) ---- */

typedef struct {
    uint64_t message_id;
    uint16_t frag_total;
    uint16_t frag_index;
    uint8_t direction;
    size_t payload_capacity; /* per-fragment payload bytes */
    size_t message_length;
    const uint8_t *message;  /* borrowed during send */
    bool active;
} c4_lora_fragmenter;

/* Initialize a fragmentation session for one message. message must
 * remain valid until c4_lora_fragment_done. Returns INVALID on bad
 * arguments/oversize. */
c4_lora_result c4_lora_fragment_begin(c4_lora_fragmenter *f,
    uint64_t message_id, uint8_t direction, const uint8_t *message,
    size_t length, size_t payload_capacity);

/* Encode the next fragment into frame (capacity >= C4_LORA_HEADER_BYTES
 * + payload_capacity + 4). Returns OK while fragments remain; after the
 * last fragment returns C4_LORA_NO_MESSAGE and clears active. */
c4_lora_result c4_lora_fragment_next(c4_lora_fragmenter *f,
    uint8_t *frame, size_t frame_capacity, size_t *frame_length);

void c4_lora_fragment_done(c4_lora_fragmenter *f);

/* Transmit all fragments of message through radio->tx in order.
 * Returns OK only if every frame was accepted by the radio port;
 * RADIO_FAILED on the first rejected frame (earlier frames may already
 * be on air — upper layers own retransmission). */
c4_lora_result c4_lora_send(c4_lora_fragmenter *f, c4_lora_radio *radio);

/* ---- Reassembly (receive side) ---- */

typedef struct {
    uint64_t message_id;
    uint8_t direction;
    uint16_t frag_total;
    uint16_t received;      /* distinct fragments received */
    uint64_t message_length;/* declared total message bytes */
    uint64_t last_seen_ms;  /* last fragment timestamp */
    uint8_t seen[C4_LORA_MAX_FRAGMENTS / 8u]; /* distinct-index bitmap */
    bool active;
} c4_lora_partial;

/* One reassembly slot: a caller-owned buffer that receives the
 * reassembled message bytes at frag_index*payload_capacity offsets.
 * capacity must be >= message_length for any message the slot accepts
 * (enforced per message at first fragment). */
typedef struct {
    uint8_t *buffer;
    size_t capacity;
} c4_lora_slot_buf;

/* Caller-owned reassembly context. payload_capacity must match the
 * sender's per-fragment payload size so fragment offsets line up.
 * partial_timeout_ms expires stale partial messages (0 disables).
 * Each slot tracks at most one partial message; a new message_id may
 * claim a FREE slot, an existing (message_id, direction) resumes its
 * own slot. A COMPLETED message keeps its slot until the caller
 * consumes it via c4_lora_reassembler_consume or it expires — the
 * caller MUST verify message authenticity before trusting content;
 * reassembly alone is not authentication. */
typedef struct {
    c4_lora_slot_buf slots[C4_LORA_MAX_PARTIALS];
    size_t slot_count;
    size_t payload_capacity;
    uint64_t partial_timeout_ms;
    c4_lora_partial partials[C4_LORA_MAX_PARTIALS];
} c4_lora_reassembler;

c4_lora_result c4_lora_reassembler_init(c4_lora_reassembler *r,
    const c4_lora_slot_buf *slots, size_t slot_count,
    size_t payload_capacity, uint64_t partial_timeout_ms);

/* Parsed frame header fields (payload not exposed). */
typedef struct {
    uint64_t message_id;
    uint16_t frag_index;
    uint16_t frag_total;
    uint32_t message_length;
    uint8_t direction;
    uint16_t payload_length;
} c4_lora_frame_info;

c4_lora_result c4_lora_frame_parse(const uint8_t *frame, size_t length,
    c4_lora_frame_info *info);

/* Feed one raw received frame into the reassembler. Internally parses,
 * validates CRC and stores the fragment at frag_index*payload_capacity.
 * Duplicate fragment indexes return C4_LORA_DUPLICATE without storing.
 * When the final distinct fragment arrives: *complete=true, *message
 * points into the slot buffer, *message_length is the declared total.
 * The message remains valid until c4_lora_reassembler_consume for that
 * (message_id, direction), expiry, or slot eviction by timeout. */
c4_lora_result c4_lora_reassembler_feed(c4_lora_reassembler *r,
    const uint8_t *frame, size_t length, uint64_t now_ms,
    bool *complete, const uint8_t **message, size_t *message_length);

/* Release a completed (or partial) message's slot. Call after copying
 * the completed message out. Unknown ids are ignored. */
void c4_lora_reassembler_consume(c4_lora_reassembler *r,
    uint64_t message_id, uint8_t direction);

/* Expire partial messages whose last_seen_ms is older than
 * partial_timeout_ms. Returns the number expired. */
size_t c4_lora_reassembler_expire(c4_lora_reassembler *r, uint64_t now_ms);

/* Poll the radio once: consume at most one pending frame and feed it.
 * Returns OK on frame consumed, C4_LORA_NO_MESSAGE when the radio has
 * nothing, or the feed result for a consumed frame. */
c4_lora_result c4_lora_poll(c4_lora_reassembler *r, c4_lora_radio *radio,
    uint64_t now_ms);

/* Poll variant that reports completion: same consumption semantics as
 * c4_lora_poll but surfaces the complete flag, message pointer,
 * message length and message id when the fed frame finished a message.
 * message_id may be NULL. The complete flag is reset to false on entry. */
c4_lora_result c4_lora_poll_message(c4_lora_reassembler *r,
    c4_lora_radio *radio, uint64_t now_ms, bool *complete,
    const uint8_t **message, size_t *message_length,
    uint64_t *message_id);

/* ---- CRC-32 (IEEE 802.3) ---- */
uint32_t c4_lora_crc32(const uint8_t *data, size_t length);

#endif
