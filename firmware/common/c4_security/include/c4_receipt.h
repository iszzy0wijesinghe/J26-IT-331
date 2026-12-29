#ifndef GEONEX_C4_RECEIPT_H
#define GEONEX_C4_RECEIPT_H

#include "c4_crypto.h"
#include "c4_outbox.h"
#include "c4_transport.h"

/*
 * GNXRCPT1 authenticated gateway receipt verifier.
 *
 * Wire format (all integers big-endian; strings are u16-length-prefixed
 * UTF-8, max 256 bytes):
 *
 *   "GNXRCPT1" magic (8 bytes)
 *   receipt_version  str  "gnxrcpt/1"
 *   receipt_type     str  "telemetry_disposition"
 *   issuer_id        str
 *   key_id           str
 *   device_id        str
 *   packet_id        str
 *   receipt_id       str  (unique per backend decision)
 *   wire_sha256      32 raw bytes (SHA-256 of exact transmitted envelope)
 *   disposition      u8   1=ACCEPT 2=QUARANTINE 3=REJECT
 *   issued_at_ms     i64
 *   signature        64 raw bytes r||s ECDSA P-256/SHA-256 over SHA-256
 *                    of every preceding byte
 *
 * This module implements the c4_receipt_verify_fn trusted port for
 * c4_transport. It authenticates the receipt AND correlates it to the
 * single in-flight outbox attempt by hashing the exact queued packet
 * bytes: the receipt's wire_sha256 must equal SHA-256 of the head
 * slot's transmitted bytes, and the returned delivery token is derived
 * from that slot (message_id + attempts), never from receipt claims.
 * A receipt for different bytes, a different device, an unknown key or
 * a bad signature is rejected; nothing is removed from the outbox.
 *
 * Single serialized owner, same threading model as the transport.
 * The verify key is a provisioned VERIFY-ONLY P-256 public key,
 * independent of the device signing key. Key lifecycle/rotation is a
 * separate provisioning concern (see RECEIPT.md).
 */

#define C4_RECEIPT_MAGIC "GNXRCPT1"
#define C4_RECEIPT_MAGIC_LEN 8u
#define C4_RECEIPT_MAX_STRING 256u
#define C4_RECEIPT_SIG_BYTES 64u
/* 8 magic + 7*(2+256) strings + 32 hash + 1 disposition + 8 issued + 64 sig */
#define C4_RECEIPT_MAX_BYTES 2048u

#define C4_RECEIPT_MAX_TRUSTED_KEYS 4u

typedef struct {
    psa_key_id_t verify_keys[C4_RECEIPT_MAX_TRUSTED_KEYS];
    c4_string key_ids[C4_RECEIPT_MAX_TRUSTED_KEYS];
    size_t key_count;
    c4_string issuer_id;          /* expected receipt issuer */
    c4_string device_id;          /* this device's identity */
    const c4_outbox *outbox;      /* correlation source (read-only) */
    bool initialized;
} c4_receipt_auth;

/*
 * Import up to C4_RECEIPT_MAX_TRUSTED_KEYS trusted gateway public keys
 * (65-byte uncompressed SEC1 points) and bind the expected issuer,
 * device identity and the live outbox used for attempt correlation.
 * Multiple keys enable rotation overlap: during a key change both the
 * retiring and the new key_id may verify until the device is
 * re-provisioned with the retired key removed. key_ids[i] corresponds
 * to gateway_public_raw[i]; all must be non-empty, distinct,
 * <= C4_RECEIPT_MAX_STRING bytes and valid for the boot. Caller keeps
 * key material private; this module never exports or logs key bytes.
 * Zero-initialize the struct first. */
c4_transport_result c4_receipt_auth_init(c4_receipt_auth *auth,
    const uint8_t gateway_public_raw[][65], const c4_string *key_ids,
    size_t key_count, c4_string issuer_id, c4_string device_id,
    const c4_outbox *outbox);

/* Destroy all imported verification keys and clear the authenticator.
 * Call on decommissioning or before re-initialization with a new trust
 * set. */
void c4_receipt_auth_clear(c4_receipt_auth *auth);

/*
 * c4_receipt_verify_fn implementation. Returns true ONLY when the
 * receipt is well-formed, signed by the configured trusted key for the
 * configured issuer/key_id, addressed to this device, terminal, AND its
 * wire_sha256 matches the exact bytes of the current in-flight outbox
 * head. On success *out receives the derived delivery token (local
 * message_id + attempt number), the authenticated wire digest and the
 * terminal disposition. On any failure *out is zeroed and false is
 * returned; the outbox is never mutated here. */
bool c4_receipt_auth_verify(void *context, const uint8_t *bytes,
                            size_t length, c4_authenticated_receipt *out);

#endif
