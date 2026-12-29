# C4 gateway — LoRa link to backend bridge

Status: **software complete, hardware pending**. The gateway is an
opaque relay: it moves bytes between the LoRa link and the Core ingest
API and never parses, validates or trusts envelope content.

## Data path

```
device --GNXLR01 uplink fragments--> gateway radio
  -> c4_lora_reassembler (GNXLR01, firmware/common/c4_security/LORA.md)
  -> complete GNXPKT1 envelope bytes (opaque)
  -> GatewayForwarder.forward(radio_address, envelope)
       POST /api/v1/telemetry/ingest        -> staging_id (202)
  -> GatewayForwarder.poll_due()
       GET  /api/v1/telemetry/ingest/{id}   -> receipt.data_hex
  -> GNXRCPT1 bytes -> c4_lora_fragmenter --GNXLR01 downlink--> device
  -> device c4_receipt_auth_verify -> outbox DELIVERED
```

## Components

- `components/c4_trust/gateway_forwarder.py` — `GatewayForwarder`
  with injectable `BackendTransport` (`HttpxBackendTransport` for
  production). Deduplicates byte-identical envelopes per radio address
  while pending (outbox retransmissions do not duplicate inbox rows),
  polls staging status, returns raw GNXRCPT1 bytes for downlink, drops
  terminal-without-receipt and expired pendings.
- `firmware/common/c4_security/src/c4_lora.c` — GNXLR01
  fragmenter/reassembler used on both radio ends.
- `firmware/main_gateway/` — ESP-IDF gateway appliance: **planned,
  not implemented**. It will host the radio driver, run the reassembler,
  and either embed a forwarder client or bridge to a host running
  `GatewayForwarder`.

## Trust boundary

- Uplink authenticity: device ECDSA signature inside GNXPKT1, verified
  backend-side by the inbox worker. The gateway adds no trust and must
  not inspect content.
- Downlink authenticity: GNXRCPT1 signature verified on-device against
  provisioned gateway keys (`RECEIPT.md`, `KEY_LIFECYCLE.md`).
- Gateway backend credential: authorizes the Core ingest *binding*
  (device/zone/origin); it does not impersonate devices. Credential
  provisioning for gateways is operational work tracked under Step 31.

## Validation

- `tests/unit/test_c4_gateway_forwarder.py` — staging, dedup, verified
  receipt round-trip (real `GatewayReceiptIssuer`/`verify_receipt`),
  terminal-without-receipt drop, oversize/rate-limit/refusal handling,
  pending expiry and transient-error retention.
- `tests/unit/test_c4_receipt_pipeline.py` — inter-component seam:
  device-signed envelope -> `InboxWorker` -> durable disposition ->
  GNXRCPT1 issuance -> status-endpoint-shaped JSON ->
  `GatewayForwarder` -> device-verifiable receipt bytes, for ACCEPT,
  QUARANTINE and REJECT outcomes.
- C1 consumption uses the existing `PostgresC1HandoffWorker` contract
  (`c1_handoff.py`); C1 itself is not yet implemented in this repo.

Pending: radio driver, gateway appliance firmware, live Postgres
end-to-end run, airtime budgeting and over-the-air evidence.
