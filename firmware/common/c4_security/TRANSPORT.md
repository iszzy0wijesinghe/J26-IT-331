# C4 transport adapter — portable, protocol boundary only

The sensor pipeline creates a signed JSON envelope and copies it to the
bounded RAM outbox. The transport adapter polls that queue and passes one
complete signed envelope, its attempt token and its full-wire SHA-256
digest to a trusted local link port. It does not sign again or allocate
another sequence number. The outbox owns retry limits, timeout, backoff,
expiry and eviction. An exhausted identity may drain already signed data.

## Integration contract

- Initialize a zeroed `c4_transport` once after successful provisioning,
  session startup and sensor pipeline initialization. Keep buffers and
  objects alive, separate and nonoverlapping. The TX buffer must hold
  an entire queue slot. The caller specifies a bounded receipt size.
- One serialized owner calls submit, poll and receive. No callback
  reentry, raw outbox delivery calls, concurrent mutation, or pointer
  retention. Treat the runtime, queue and adapter state as read-only.
- `send` returns true only after consuming or copying the entire packet
  and attempt metadata. This means **local send only**; it does not
  establish gateway delivery. False schedules bounded retry.
- `verify_receipt` must parse and cryptographically authenticate incoming
  raw receipt bytes with an authorized gateway identity, bind the exact
  sender, recipient/device, boot/session, protocol domain, attempt token
  and full-wire digest, and establish that the gateway recorded a durable
  terminal disposition. Populate output from authenticated message data,
  never from local expectations. Reject malformed, unauthenticated,
  unauthorized, cross-session and nonterminal receipts.
- The adapter checks matching message ID, attempt number and full-wire
  SHA-256. It re-reads the monotonic clock before finishing the outbox
  attempt. Ignore late, duplicate, mismatched and unauthenticated messages.
  A successful radio ACK is never a gateway receipt.
- ACCEPT, QUARANTINE and REJECT can all be terminal gateway dispositions.
  DELIVERED means the exact envelope was processed and durably classified,
  not necessarily trusted, accepted or ingested by C1.
- Inspect report.outbox_status for retry, timeout, drop and queue diagnostics.
  Local/hash failures do not imply gateway rejection. An expired or
  retry-exhausted packet can be dropped by existing outbox policy.
- A reboot discards volatile queue contents and invalidates old receipt
  callbacks unless the GNXOBX01 snapshot store is used (see OUTBOX.md).
  Restored queued entries keep their attempt counts and may be adopted by
  a new adapter; an in-flight head attempt still cannot be taken over.

## Still required with Core/IoT

Framing, MTU fragmentation and message correlation are now defined in
software: see LORA.md (GNXLR01). `c4_lora` fragments the opaque signed
envelope (uplink) and GNXRCPT1 receipt (downlink) into CRC-protected
frames and reassembles them; the ESP32 example binds the fragmenter into
`node_link_send` and a downlink reassembler into the receive path. Still
required: a real radio driver implementing `c4_lora_radio`, gateway
credential provisioning, airtime/rate budgeting, and over-the-air
interoperability evidence. Ensure the link is rate/airtime bounded and
authenticates receipt context. The cryptographic receipt format itself
is defined: see RECEIPT.md (GNXRCPT1) and `c4_receipt_auth_verify`.
Implement the real trusted ports on both ends and verify protocol
interoperability. No hardware radio driver or physical measurement is
supplied here. Do not implement a production verifier by copying the
test callbacks.

## Validation

The native mock harness tests queue and adapter state transitions including
unready state, bounded retry/drop, exact-byte reuse, receipt mismatch and
unauthenticated receipt refusal. The signed harness uses actual C signing
and SHA-256 with disposable development credentials; Python verifies signed
envelopes. Its receipt authenticator is intentionally a test double.
ESP-IDF smoke checks only unprovisioned refusal and symbol linkage.
Physical testing and real gateway authenticated receipts remain pending.
