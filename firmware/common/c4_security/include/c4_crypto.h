#ifndef GEONEX_C4_CRYPTO_H
#define GEONEX_C4_CRYPTO_H

#include <psa/crypto.h>
#include <stddef.h>
#include <stdint.h>

#include "c4_p256_der.h"

#define C4_SHA256_BYTES 32u

typedef struct {
    uint8_t payload_sha256[C4_SHA256_BYTES];
    uint8_t signature_der[C4_P256_DER_SIGNATURE_MAX_BYTES];
    size_t signature_der_len;
} c4_crypto_signature;

/*
 * Hash the supplied bytes with PSA SHA-256. NULL input is valid only for
 * length zero. Caller provides 32 writable non-overlapping output bytes.
 * Digest is zeroed on failure.
 */
psa_status_t c4_crypto_sha256(const uint8_t *input, size_t length,
                              uint8_t digest[C4_SHA256_BYTES]);

/*
 * Hash canonical bytes once and sign the digest with an existing P-256
 * key pair handle. The key must authorize SIGN_HASH with ECDSA(SHA-256).
 * Caller owns the handle and must bind it to the provisioned certificate
 * and identity before use. This function does not parse or validate a
 * complete GNXPKT1 schema. Pass bytes from c4_encode_signed_fields().
 * No private key bytes are accepted or exported by this API.
 * Input and output must not overlap. Output is zeroed on failure.
 */
psa_status_t c4_crypto_sign_canonical(psa_key_id_t key,
                                      const uint8_t *canonical,
                                      size_t canonical_len,
                                      c4_crypto_signature *out);

/*
 * Import a P-256 public key from a 65-byte uncompressed SEC1 point
 * (0x04 || X || Y) for verification-only use (e.g. a trusted gateway
 * receipt key). The returned handle authorizes VERIFY_HASH with
 * ECDSA(SHA-256) only. The point must be a valid curve point; PSA
 * performs on-curve validation at import/verify time. */
psa_status_t c4_crypto_import_p256_public(const uint8_t raw_point[65],
                                         psa_key_id_t *key_id);

/*
 * Verify a 64-byte raw r||s ECDSA P-256/SHA-256 signature over an
 * already-computed 32-byte SHA-256 digest. Returns PSA_SUCCESS only on
 * a valid signature; every failure is non-accepting. */
psa_status_t c4_crypto_verify_hash(psa_key_id_t key,
                                   const uint8_t hash[C4_SHA256_BYTES],
                                   const uint8_t signature_raw[C4_P256_RAW_SIGNATURE_BYTES]);

#endif
