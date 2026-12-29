# GNXLR01 — LoRa link framing and fragmentation (software adapter)

Status: **software only, host-tested**. No radio driver, SX127x/SX126x
hardware, antenna, gateway appliance or over-the-air measurement exists
yet. This module defines the wire format and the fragmentation/
reassembly state machines both ends of the link share.

## Why it exists

The signed `GNXPKT1` envelope can reach `C4_MAX_ENVELOPE_BYTES` (16 KiB);
a LoRa frame cannot. GNXLR01 splits one logical message into
fixed-stride fragments and reassembles it on the peer, in both
directions:

- **Uplink** `C4_LORA_DIR_UPLINK` (1): device -> gateway. Payload is the
  complete signed GNXPKT1 envelope produced by `c4_transport`. Fragment
  `message_id` is the outbox `message_id`, so an outbox retry resumes the
  same reassembly instead of forking state.
- **Downlink** `C4_LORA_DIR_DOWNLINK` (2): gateway -> device. Payload is
  the complete GNXRCPT1 receipt; the device reassembler feeds
  `c4_node_receive` only after all fragments arrive.

## Frame format

All integers big-endian. Header is 27 bytes:

| Offset | Field        | Size |
|--------|--------------|------|
| 0      | magic        | 7    | `"GNXLR01"` |
| 7      | direction    | 1    | 1 uplink, 2 downlink |
| 8      | version      | 1    | 1 |
| 9      | message_id   | 8    | sender-chosen u64 |
| 17     | frag_index   | 2    | 0-based |
| 19     | frag_total   | 2    | 1..256 |
| 21     | payload_len  | 2    | bytes in this frame |
| 23     | message_len  | 4    | total reassembled bytes |
| 27     | payload      | n    | `payload_len` bytes |
| end-4   | crc32        | 4    | IEEE CRC-32 of bytes 7..end-5 |

Geometry rule enforced on receive: every non-final fragment carries
exactly `payload_capacity` bytes; the final fragment carries the tail
(`message_len - (frag_total-1)*payload_capacity`). `message_len` must be
`> (frag_total-1)*payload_capacity` and `<= frag_total*payload_capacity`.

## Integrity model

GNXLR01 is a **carrier, not a trust boundary**:

- Per-fragment CRC-32 detects radio-bit corruption; a bad frame is
  dropped (`C4_LORA_BAD_FRAME`), never partially stored.
- Duplicate `frag_index` values are suppressed (`C4_LORA_DUPLICATE`).
- Out-of-order fragments are accepted; completion requires all
  `frag_total` distinct indexes.
- Authenticity comes from the payload's own end-to-end protection:
  GNXPKT1 signatures for uplink, GNXRCPT1 gateway signatures for
  downlink. Reassembly alone authenticates nothing — a gateway MUST
  forward opaque bytes and MUST NOT parse or trust fragment content.
- There is no link-layer ACK and no fragment retransmission. Loss is
  handled above: outbox retransmission for uplink, receipt re-poll for
  downlink. This keeps the radio driver trivial and the trust model in
  the signed layers.

## API surface (`include/c4_lora.h`, `src/c4_lora.c`)

- `c4_lora_fragment_begin/next/done` + `c4_lora_send`: encode and push
  all fragments through a caller-supplied `c4_lora_radio` port.
- `c4_lora_reassembler_init/feed/consume/expire` +
  `c4_lora_poll_message`: ingest frames into caller-owned slot buffers.
- `c4_lora_frame_parse`, `c4_lora_crc32`.

`payload_capacity` must match on both ends (default 200 bytes -> ~231
byte frames, inside common LoRa MTUs). Reassembly needs
`frag_total * payload_capacity` bytes of caller buffer per slot;
`C4_LORA_MAX_PARTIALS` bounds concurrent partial messages.

## Radio port

```c
typedef struct {
    void *context;
    bool (*tx)(void *, const uint8_t *frame, size_t length);
    bool (*rx_poll)(void *, uint8_t *out, size_t capacity, size_t *len);
} c4_lora_radio;
```

`tx` returns true when the bytes were handed to the radio driver (NOT a
delivery acknowledgement). `rx_poll` is nonblocking. Both are serialized
by the caller. The ESP32 example binds stubs that return false: the
fragmenter runs, `node_link_send` reports failure, and the outbox
schedules bounded retries — nothing is silently dropped.

## Validation

`tests/unit/test_c4_firmware_lora.py` compiles `native_lora_host.c`
with GCC and exercises: 16 KiB roundtrip (256 fragments), fragment loss
+ resend, reversed-order delivery, CRC corruption rejection,
oversize/invalid rejection, two interleaved messages on different
ids/directions, and `c4_lora_poll_message` completion reporting.

## Still pending (hardware)

- SX127x/SX126x (or chosen radio) driver implementing `c4_lora_radio`.
- Gateway appliance: uplink reassembler -> authenticated backend forward
  -> downlink fragmenter (Step 26 defines the backend path).
- Airtime/rate budgeting, CAD/LBT policy, regional duty-cycle limits.
- Over-the-air interoperability evidence between two physical radios.
