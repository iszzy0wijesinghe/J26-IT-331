# C4 authenticated gateway receipt (GNXRCPT1)

Status: host software implementation with Python–C interoperability
proven. Gateway delivery path and physical radio validation pending.

## Purpose

A GNXRCPT1 receipt is the backend's cryptographically authenticated,
authoritative security disposition for one exact transmitted packet.
It replaces the test-double receipt authenticator used during transport
development. It is NOT a radio ACK: only a receipt that verifies
end-to-end can complete an outbox attempt.

## Wire format

Single binary document, all integers big-endian, strings are
u16-length-prefixed UTF-8 (1–256 bytes, printable ASCII 0x21–0x7E, no
spaces — protocol tokens only):

| Field            | Type   | Value |
|------------------|--------|-------|
| magic            | 8 B    | `GNXRCPT1` |
| receipt_version  | str    | `gnxrcpt/1` |
| receipt_type     | str    | `telemetry_disposition` |
| issuer_id        | str    | e.g. `c4-backend` |
| key_id           | str    | e.g. `sha256:<SPKI fingerprint>` |
| device_id        | str    | bound device identity |
| packet_id        | str    | `c4-<boot>-<seq>` from the packet |
| receipt_id       | str    | unique per decision (inbox staging_id) |
| wire_sha256      | 32 B   | SHA-256 of the exact transmitted envelope bytes |
| disposition      | u8     | 1=ACCEPT 2=QUARANTINE 3=REJECT |
| issued_at_ms     | i64    | Unix epoch ms UTC |
| signature        | 64 B   | raw r‖s ECDSA P-256/SHA-256 over SHA-256 of all preceding bytes |

Maximum size 2048 bytes. The signature covers every byte before the
trailing 64-byte signature field, including the magic. There is no
length prefix on the signature.

## Security semantics

- A receipt asserts a **durable terminal decision**: the exact packet
  bytes (wire_sha256) for device_id/packet_id were processed and
  classified ACCEPT, QUARANTINE or REJECT. All three dispositions are
  terminal — the packet was durably handled — so all three complete
  the firmware outbox attempt. The disposition is informational for
  the device; it is not a trust upgrade.
- Transport ACK vs authoritative decision: a radio/link ACK proves
  only local handoff. Only this signed receipt proves backend
  processing. An unauthenticated acknowledgement is never proof.
- Attempt correlation is device-side: the authenticator hashes the
  in-flight outbox head's exact bytes and requires equality with
  wire_sha256, then adopts that slot's local delivery token
  (message_id, attempt_no). Retransmissions are byte-identical, so one
  durable decision legitimately completes whichever attempt is pending.
  Stale, wrong-packet, wrong-device, wrong-key and bad-signature
  receipts are all rejected and remove nothing.
- Receipt keys are gateway/backend signing keys, independent of device
  telemetry keys. Devices hold only the verify-only public key.

## Components

- `components/c4_trust/gateway_receipt.py` — GNXRCPT1 encode/parse/
  sign/verify, `GatewayReceiptIssuer`, `ReceiptStore` protocol,
  `InMemoryReceiptStore`.
- `components/c4_trust/postgres_receipt.py` — PostgreSQL store
  (`c4_gateway_receipts` table; DDL documented in module docstring,
  migration requires Core approval).
- `components/c4_trust/inbox_worker.py` — issues + persists a receipt
  only AFTER the inbox decision is durably committed (ACCEPT,
  QUARANTINE, REJECT, and adapter-level REJECT binding failures).
  FAILED pre-assessment rows get no receipt (no packet identity).
  Receipt issuance failure never affects the authoritative decision.
- `components/c4_trust/ingest_api.py` — `GET /api/v1/telemetry/ingest/
  {staging_id}` includes a `receipt` object (format, issuer_id, key_id,
  disposition, packet_id, issued_at_ms, data_hex) for terminal
  dispositions when a receipt store is configured.
- `src/c4_crypto.c` — `c4_crypto_import_p256_public`,
  `c4_crypto_verify_hash` (PSA verify-only helpers).
- `src/c4_receipt.c` / `include/c4_receipt.h` — GNXRCPT1 parser,
  signature verification and outbox correlation;
  `c4_receipt_auth_verify` implements `c4_receipt_verify_fn`.

## Integration

```c
uint8_t pubs[N][65];          /* trusted gateway public points */
c4_string key_ids[N];         /* matching key identifiers */
c4_receipt_auth auth = {0};
c4_receipt_auth_init(&auth, (const uint8_t (*)[65])pubs, key_ids, N,
                     issuer_id, device_id, &pipeline.outbox);
c4_transport_config cfg = {
    .verify_receipt = c4_receipt_auth_verify,
    .context = &auth,
    /* ... */
};
```

Up to `C4_RECEIPT_MAX_TRUSTED_KEYS` (4) keys may be trusted
concurrently for rotation overlap; see KEY_LIFECYCLE.md for the
rotation/revocation procedures and `ReceiptTrustStore` for the
backend-side trust anchor.

## Validation

- `tests/unit/test_c4_gateway_receipt.py` — 32 backend tests:
  encode/parse/verify, tamper/unknown-key/unknown-issuer rejection,
  worker issuance on every terminal disposition, no receipt for
  malformed packets, store failure isolation.
- `tests/unit/test_c4_receipt_interop.py` — 15 Python→C tests: real
  ECDSA verification in firmware for all dispositions, wrong-packet/
  wrong-device/forged-key/tampered/truncated rejection, and the full
  transport path delivering on an authenticated receipt while
  duplicates are ignored.

## Known limitations

- The receipt is issued asynchronously by the inbox worker; the
  gateway obtains it via the authenticated status endpoint (or a
  future push channel — Steps 25/26).
- `issued_at_ms` is authenticated but not freshness-enforced; replay
  safety comes from packet-hash correlation, not receipt timestamps.
- Key rotation/revocation lifecycle is Step 22; only a single static
  trusted key is supported per `c4_receipt_auth` instance.
- No ESP32 hardware or radio validation is claimed.
