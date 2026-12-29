# C4 operations runbook — deployment and readiness

Status: **software-verified procedures; no production deployment has
occurred**. This document defines the operational contract for bringing
the C4 trust pipeline up, promoting models, provisioning gateways and
recovering from failures. Anything marked PENDING requires hardware or a
Core-owned deployment decision.

## 1. Service topology

```
ESP32 node --GNXLR01--> gateway --HTTPS--> Core API
   c4_node app          c4_lora reassembly   /api/v1/telemetry/ingest
   GNXPKT1 out          GatewayForwarder     -> c4_ingest_inbox
                                             -> InboxWorker/PostgresInboxWorker
                                                -> C4TrustService (gate+model)
                                                -> c4_accepted_telemetry
                                                -> PostgresC1HandoffWorker -> C1
                                             -> GNXRCPT1 receipt (ReceiptStore)
   <-GNXLR01 downlink-- receipt bytes <- GET status receipt.data_hex
```

Components and their owners:

| Piece | Location | Owner |
|---|---|---|
| Packet parse/sign/verify | `packet_envelope.py`, `packet_signer.py`, `signature_verifier.py` | C4 |
| Mandatory gate | `cryptographic_gate.py` (+ freshness, replay, registry) | C4 |
| Behavioral model | `behavior_model.py`, `model_registry.py`, `runtime_model.py` | C4 |
| Staged ingest API | `ingest_api.py` (mounted by Core with `authorize`) | Core mounts, C4 implements |
| Inbox worker | `inbox_worker.py`, `postgres_worker.py` | C4 |
| Receipt issuer/store | `gateway_receipt.py`, `postgres_receipt.py` | C4 |
| Gateway forwarder | `gateway_forwarder.py` | C4 (runs on gateway host) |
| LoRa link format | `firmware/common/c4_security/{include,src}/c4_lora.*` | C4/IoT |
| Node app | `firmware/common/c4_security/examples/idf_node` | C4/IoT |
| Gateway appliance | `firmware/main_gateway` | PENDING |
| C1 consumer | `c1_handoff.py` contract; C1 implementation absent | C1 (future) |

## 2. Startup order

1. **Postgres**: apply C4 migrations (`c4_ingest_inbox`,
   `c4_accepted_telemetry`, receipt store tables, registry, replay,
   behavioral stores). Verify schema before starting workers.
2. **Core API**: mount `build_c4_ingest_router` with the production
   `authorize` binding resolver, `rate_limiter`, `capacity_guard` and
   `receipt_store` (Postgres-backed). The router is inert until mounted.
3. **Receipt issuer**: construct `GatewayReceiptIssuer` from the
   provisioned receipt signing key (see §4) and pass it plus the
   `ReceiptStore` to `InboxWorker`. Without them packets still process;
   devices simply receive no receipts (documented degraded mode).
4. **Inbox worker**: start `InboxWorker`/`PostgresInboxWorker` with the
   `C4TrustService`. If a promoted model exists, use
   `build_operational_worker` (§3); otherwise the service runs with
   `model=None` and every mandatory-pass packet quarantines as
   `MODEL_UNAVAILABLE` — fail closed by design.
5. **Gateway**: start radio + `GatewayForwarder` with backend
   credentials. Forwarder is safe to start before devices exist.
6. **Devices**: flash, provision (§5), boot. Nodes without valid
   provisioning idle safely (`c4_node_boot` fails closed).

## 3. Model promotion procedure

Promotion is triple-gated (`runtime_model.load_operational_runtime_model`):

1. Train via `components/c4_trust/train.py` on an audited dataset;
   review `dataset_audit` output (issues must be empty).
2. Run holdout evaluation; record results in the champion metadata.
3. Operator sets `production_approved: true` in `model_metadata.json`
   and re-computes `model_bundle_sha256(directory)` — the fingerprint
   MUST be re-pinned wherever it is enrolled (worker config, secrets).
4. Configure `allowed_origins` to exactly the SourceOrigin values the
   deployment accepts AND the audit proves the model saw. A model
   trained on SIMULATED data cannot be promoted for PHYSICAL_DEMO.
5. Start the worker via `build_operational_worker(...)`. Any mismatch
   aborts startup — there is no partial-trust mode.

Rollback: revert the enrolled fingerprint to the previous champion
directory; the old bundle remains verifiable as long as its files are
retained. Do not edit artifacts in place — always promote a new
fingerprint.

## 4. Receipt signing key lifecycle

- `GatewayReceiptIssuer` signs GNXRCPT1 with a dedicated P-256 key,
  separate from device keys. Private key material comes from the
  deployment secret store — never Git, never logs.
- Trusted-key distribution to devices is the `key_id -> public raw
  key` set in `c4_node_config` (compile-time today; PENDING secure
  provisioning channel).
- Rotation: see `KEY_LIFECYCLE.md` — overlap windows, `not_before`/
  `not_after`, revocation via `ReceiptTrustStore`. Firmware supports up
  to `C4_RECEIPT_MAX_TRUSTED_KEYS` concurrent keys.

## 5. Device provisioning (ESP32)

Follow `STARTUP.md` + `PROVISIONING.md` + `NODE.md`:

1. Choose NVS partition/namespace names (1–15 chars) with Core's flash
   layout; initialize NVS before first boot.
2. Confirm PSA persistent-key backend on target (file-based ITS needs a
   mounted, protected storage backend).
3. Enroll via `c4_esp_idf_enroll_request`/`enroll_finish` over the
   trusted provisioning channel; record the certificate SHA-256 pin.
4. Set `NODE_CERT_PIN_HEX`, `NODE_DEVICE_ID`, `NODE_ZONE_ID`,
   `NODE_KEY_ID`, and the trusted receipt public-key set in `node_main.c`
   (or the equivalent config for the real product firmware).
5. SNTP must synchronize before `clock_synchronized` samples are
   signed; unsigned-time samples are not produced.

## 6. Gateway operation

- `GatewayForwarder` dedups byte-identical envelopes per radio address;
  `pending_ttl_s` (default 900 s) bounds unresolved stagings;
  `max_pending` (default 256) bounds memory.
- Backend 429/503 responses surface as REJECTED forwards; the device
  outbox retries — no data is lost gateway-side.
- Radio driver must implement `c4_lora_radio` (tx/rx_poll) and own
  airtime/duty-cycle policy (PENDING — see `run_link_budget.py`).

## 7. Monitoring hooks

- `c4_ingest_inbox` status/attempts/error_code per staging_id.
- `c4_accepted_telemetry` + `PostgresC1HandoffWorker` receipts.
- `c4_security_event` evidence rows via `assess_and_publish`.
- Worker `process_next` returns assessments; `MODEL_UNAVAILABLE`
  processing_status flags degraded behavioral coverage.
- Forwarder exposes `pending_count`; alert on sustained growth.

## 8. Failure modes and recovery

| Failure | Behavior | Recovery |
|---|---|---|
| Postgres down | ingest 503, worker stalls | retry; records stay PENDING with lease expiry |
| Model artifact corrupt | worker refuses to start | restore previous pinned bundle |
| Receipt store down | decisions durable, no receipts | re-issue on recovery; devices keep retrying |
| Gateway offline | devices queue in outbox (max 6 attempts, 1 h residence) | packets drop per policy after bounds — by design |
| Device reboot | GNXOBX01 snapshot restores queue+attempts | automatic; corrupt snapshot -> empty queue (fail closed) |
| Receipt key revoked | device rejects receipts under that key_id | provision overlap keys before revocation |

## 9. Explicit non-goals for this runbook

- No production deployment has been performed or verified.
- Physical provisioning channel, radio driver, gateway appliance and
  C1 consumer are PENDING hardware/owner work.
- `production_approved` champions do not exist yet: all current
  datasets are SIMULATED/SYNTHETIC (see `dataset_audit`).
