# C4 gateway receipt key lifecycle

Status: software implementation complete for the approved scope;
physical provisioning procedures pending hardware availability.

## Trust model

- Devices verify receipts with **verify-only P-256 public keys**
  provisioned in `c4_receipt_auth` (up to 4 concurrent keys).
- The backend/gateway signs receipts with dedicated **receipt signing
  keys**, independent of every device telemetry key and independent of
  the device certificate CA key.
- `key_id` identifies the signing key (default: `sha256:` fingerprint
  of the public key SPKI DER). `issuer_id` identifies the receipt
  authority (default `c4-backend`). Both are signature-covered fields.

## Backend trusted-key store

`ReceiptTrustStore` (`components/c4_trust/gateway_receipt.py`) is the
backend trust anchor for receipt verification (gateway-side checks,
forensics, tests):

- `add_issuer(issuer, not_before_ms=, not_after_ms=)` — trust a key,
  optionally inside a validity window.
- `add_key(key_id, public_key, issuer_id=)` — trust an arbitrary key,
  optionally pinned to one issuer.
- `revoke(key_id)` — key stays known but every receipt fails with
  `revoked_key` (fast kill switch).
- `remove(key_id)` — retire a key entirely; receipts fail with
  `unknown_key_id`.
- `active_key_ids(at_time_ms)` — operational view of usable keys.

`ReceiptTrustStore.verify()` enforces, in order: format → version →
type → expected issuer → known key_id → not revoked → issuer pin →
validity window → ECDSA signature.

## Rotation procedure

1. Generate the new receipt key (`GatewayReceiptIssuer.generate` or
   `from_private_key_pem` with externally provisioned PEM).
2. `add_issuer(new)` on the backend — receipts may now be signed by
   either key during the overlap window (sign with the new key).
3. Provision devices with BOTH public keys (`c4_receipt_auth_init`
   accepts up to `C4_RECEIPT_MAX_TRUSTED_KEYS = 4`). Receipts signed by
   either key verify.
4. After all devices confirm the new key, `remove(old_key_id)` on the
   backend and re-provision devices with only the new key.
5. `revoke` is for compromise: it takes effect immediately on the
   backend; devices still holding the revoked public key will accept
   receipts signed by it until re-provisioned — see offline behavior.

## Expiry, revocation, compromise

- Backend expiry is enforced by `not_before_ms`/`not_after_ms`.
- Device-side receipts carry `issued_at_ms` but devices have no
  trusted UTC clock, so expiry is NOT enforced on-device; freshness is
  provided by packet-hash correlation instead. Documented limitation.
- A compromised signing key: revoke on backend immediately; devices
  must be re-provisioned (or the receipt channel re-keyed) because an
  attacker with the key can forge ACCEPT receipts for packets the
  device actually sent — the wire_sha256 binding limits forgery to
  real transmitted packets but cannot prevent false dispositions.
- Compromised *device* keys are handled by the existing device
  certificate lifecycle (registry revocation/supersession, validator
  enforcement) — unchanged by this step.

## Offline-device behavior during rotation

A device that misses the re-provisioning window keeps its old trust
set: it will keep accepting receipts from keys it trusts. Because the
backend stops signing with retired keys, old-key receipts simply stop
arriving; the device is not harmed. If the old key is later revoked
for cause, offline devices remain vulnerable until they next sync —
this is the documented residual risk of store-and-forward receipt
verification, mitigated by the short receipt relevance window (the
device only accepts a receipt bound to its current in-flight packet).

## Development vs production keys

- All keys generated in tests/harnesses are **development keys**
  delivered over stdin or generated in-memory; none are committed.
- Production deployments MUST provision real keys outside source
  control (env/secret store/HSM) and SHOULD use a distinct
  `issuer_id` (e.g. `c4-backend-prod`) so development receipts can
  never be mistaken for production ones. `key_id` fingerprints make
  cross-environment confusion detectable.
- Never commit private keys, PEM files, or real device credentials.

## ESP32 platform capabilities (evaluated, not claimed)

- ESP-IDF/MBEDTLS PSA provides the crypto used here; secure boot,
  flash encryption and NVS-based key storage are available on ESP32
  but are NOT enabled or validated by this implementation. The
  verify-only public keys are currently provisioned as constants at
  `c4_receipt_auth_init` time; a production port should source them
  from authenticated NVS provisioning (Step 24/31 scope).
