# C4 portable outbound queue and retransmission

Status: host-side development module; no ESP32, LoRa or field validation claimed.

## Purpose

Store a bounded number of complete signed GNXPKT1 JSON envelopes in RAM.
Each new sample is prepared through the existing bound-identity/session
signer once. A retransmission sends the original immutable wire bytes
(including packet ID, sequence, observation time, certificate ID and
signature), rather than signing a new packet. The gateway still decides
freshness, replay, mandatory security and behavioral routing.

## Integration sequence

1. Zero-initialize a queue and call c4_outbox_init with caller-owned storage,
   number of slots, bytes per slot, and a configuration. Use one serialized
   owner; never copy or rewind live state.
2. Call c4_outbox_prepare_sample only for a new observation. Check its result
   and record any evicted message ID. Failed admission consumes no sequence;
   a subsequent preparation failure may leave a sequence gap. The wire
   scratch is not a transport output.
3. Poll c4_outbox_next with monotonic milliseconds and an independent TX
   buffer. Send exactly action.length bytes only on C4_OUTBOX_READY. Keep
   the attempt token for delivery correlation. Do not send on wait/drop/error
   results; log affected local message IDs and continue polling as appropriate.
4. The transport adapter calls c4_outbox_finish for the exact active attempt
   with a confirmed, retryable or permanent result. CONFIRMED requires an
   authenticated, correlated terminal gateway receipt for this exact packet.
   A radio link ACK alone is insufficient, and delivery is not ACCEPT or
   any other trust classification.
5. When retry is due, poll again. The queue copies the same bytes to TX.
   Stale, wrong and late callbacks cannot remove another message.
6. Record retry-limit, expiration, permanent-failure and overflow losses.
   Do not manufacture timestamps or new signatures to revive expired data.

## Configuration and memory

- 1–8 slots; each slot is 1–16384 JSON bytes, excluding NUL.
- Caller storage must hold slot_count * slot_capacity bytes, plus separate
  queue metadata, canonical / wire scratch and TX buffers. For example,
  two 2048-byte slots need 4096 bytes for payloads alone; the maximum slot
  configuration uses 131072 bytes for payloads alone, NOT a recommended
  ESP32 allocation. Select values after measuring actual target memory.
- max_attempts includes the original send. A zero retry_delay_ms permits
  immediate retry on the next poll. ACK timeout and queue residence must be
  positive. Choose policies from actual link and freshness testing; short
  synthetic test durations are not production thresholds.
- Use monotonic platform time for intervals. Queue residence is not the
  observation freshness check. Gateway UTC freshness remains authoritative.
- All buffers must be independent and non-overlapping. Preserve TX storage
  until the lower-layer send completes.

## Admission and retry policy

FIFO with one active head. If full, the oldest non-in-flight entry may be
evicted only after successful preparation of the new sample. If the head
is in flight, reject the incoming sample instead of evicting a packet
with an outstanding delivery callback. This is an explicit development
policy choice to review with the IoT team. Capture losses for diagnostics.

The queue itself is volatile RAM. Optional durable snapshots are provided
by `c4_outbox_persist` (GNXOBX01, see the persistence section below); without
a configured snapshot store it still neither persists packets nor guarantees
exactly-once delivery. Discard outstanding callbacks on reset; local IDs can
restart and are not credentials. Gateway idempotency handles identical
retransmitted packets. An application restart, power loss or long outage can
lose samples that were never snapshotted.

## Durable snapshot / restore (GNXOBX01)

`c4_outbox_save` / `c4_outbox_load` (`include/c4_outbox_persist.h`,
`src/c4_outbox_persist.c`) add an opt-in record-level persistence port so
queued signed envelopes survive a reboot WITHOUT re-signing: restored
entries retransmit the exact original wire bytes, preserving packet ID,
sequence and signature. The gateway remains authoritative for freshness,
replay and routing.

- Timing: monotonic clocks reset across boots, so the snapshot stores
  ELAPSED budgets (residence, retry wait) per slot, not absolute times.
  An attempt in-flight at save time is restored as retryable with its
  attempt count preserved; the lost ACK window simply causes one bounded
  retransmission the gateway already tolerates.
- Integrity: the record ends with a SHA-256 over all preceding bytes.
  Torn/partial/corrupt writes, geometry mismatches (slot count/capacity)
  and config mismatches (attempts exceeding max_attempts) fail closed —
  the queue stays empty and usable rather than partially restored.
- Storage contract: the backend `write` must atomically replace the whole
  record (write-then-commit, same discipline as the certificate store).
  An empty queue erases the record. Snapshot size is bounded by
  C4_OUTBOX_SNAPSHOT_MAX_BYTES and caller scratch; oversized queues return
  C4_OUTBOX_PERSIST_TOO_LARGE without writing.
- Delivery semantics are unchanged: at-least-once intent, never
  exactly-once; backend idempotency deduplicates identical signed packets.

## Verification and remaining work

Host tests exercise FIFO, immutable retry bytes, timeout/backoff, exhaustion,
expiry, full buffers, mismatched confirmation, sequence gaps, snapshot
round-trip across a simulated reboot with a reset clock, corrupt/torn
snapshot rejection, missing-record and geometry/config mismatch handling,
and Python gateway interoperability. The transport adapter, authenticated
receipt protocol, fragmentation/reassembly, a real NVS/SD binding for the
snapshot store, ESP-IDF target build, RAM/airtime measurements and real
radio tests are NOT implemented by this module. Do not claim production or
hardware approval.
