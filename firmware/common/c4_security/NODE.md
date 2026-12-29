# C4 device node runtime (c4_node) and ESP-IDF node application

Status: portable composition module + ESP-IDF integration skeleton.
Host-verified end-to-end with real ECDSA signatures and backend-issued
GNXRCPT1 receipts; no physical ESP32, radio or sensor validation claimed.

## What c4_node connects

`include/c4_node.h` / `src/c4_node.c` is a thin, allocation-free
orchestration layer that sequences the existing security modules into one
serialized device boot:

1. `c4_provision_restore` — certificate store read, pin check, persistent
   key open, identity bind, secure boot session. Enrollment is never
   attempted here; an unprovisioned device fails closed.
2. `c4_sensor_pipeline_init` — signed GNXPKT1 outbox.
3. `c4_outbox_load` — optional GNXOBX01 durable snapshot restore (see
   OUTBOX.md). NOT_FOUND is a fresh queue; CORRUPT/MISMATCH/etc. leave an
   empty usable queue and are reported, never partially restored.
4. `c4_receipt_auth_init` + `c4_transport_init` — only when
   `transport_requested` and a trusted gateway key set is configured.
   Any failure degrades to queue-only operation (packets expire per
   outbox policy) and is reported in `c4_node_report.transport`.

All buffers, the certificate store, the snapshot store, the link send
port and the receipt trust set are caller-owned and must outlive the
node for the whole boot. The module sends nothing by itself; only
`c4_node_poll` may emit at most one queued packet per call through the
caller's `c4_link_send_fn`, and only `c4_node_receive` can complete a
delivery — always via the authenticated GNXRCPT1 receipt path.

## Persistence policy

The node auto-persists the snapshot on queue-membership changes:
submit success/eviction, retry scheduling, drops and terminal delivery.
In-flight attempt increments are deliberately not persisted — a reboot
restores them as retryable, which costs at most one bounded
retransmission the gateway already tolerates via idempotency. Call
`c4_node_persist` for an explicit checkpoint (e.g. before deep sleep).

## examples/idf_node

ESP-IDF application binding the node to real ports:

- NVS namespaces `c4cert` (read-only certificate DER) and `c4snap`
  (read-write GNXOBX01 snapshot blob) via
  `c4_esp_idf_certificate_store` / `c4_esp_idf_outbox_store`.
- Monotonic clock `c4_esp_idf_now_ms`; UTC via SNTP — samples are only
  submitted when `time()` is plausibly synchronized, because signing
  requires `clock_synchronized`.
- `node_link_send` is a stub returning false (no radio yet, Step 25);
  packets queue/retry/drop honestly.
- Device policy and gateway trust keys are compile-time placeholders.
  With placeholders, boot restore fails closed and the app idles —
  nothing is signed, queued or sent. The authenticated provisioning
  channel that supplies real values is Step 26 scope.

## Verified on host (tests/unit/test_c4_firmware_node.py)

- `deliver`: provisioned boot -> submit -> sign -> queue -> snapshot ->
  transport send -> real backend GNXRCPT1 receipt -> DELIVERED.
- `reboot`: send without receipt, simulated reboot with reset monotonic
  clock -> snapshot restore -> byte-identical retransmission -> receipt
  -> DELIVERED. Proves durable recovery preserves packet_id/sequence/
  signature without re-signing.
- `corrupt`: damaged snapshot -> boot reports CORRUPT, queue stays
  empty, nothing is sent (fail closed).

## Remaining work

Real provisioning channel for policy/trust set (Step 26), LoRa link and
radio RX path (Step 25), real sensor drivers, ESP32 on-target run,
wear-leveling review for snapshot write frequency, and field validation.
