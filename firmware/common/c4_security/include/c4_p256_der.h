#ifndef GEONEX_C4_P256_DER_H
#define GEONEX_C4_P256_DER_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define C4_P256_RAW_SIGNATURE_BYTES 64u
#define C4_P256_DER_SIGNATURE_MAX_BYTES 72u

/*
 * Convert a PSA P-256 signature (32-byte r || 32-byte s) to DER.
 * Format conversion only; it is not signature verification.
 * Input and output must not overlap. On failure *written is zero.
 */
bool c4_p256_raw_to_der(const uint8_t *raw, size_t raw_len,
                        uint8_t *der, size_t capacity, size_t *written);

#endif
