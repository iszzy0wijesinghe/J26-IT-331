#ifndef GEONEX_C4_WIRE_H
#define GEONEX_C4_WIRE_H

#include "c4_encoder.h"
#include "c4_p256_der.h"

#define C4_MAX_ENVELOPE_BYTES 16384u

typedef enum {
    C4_WIRE_OK = 0,
    C4_WIRE_INVALID,
    C4_WIRE_NO_SPACE,
    C4_WIRE_NUMBER_FORMAT
} c4_wire_result;

/* Format GNXPKT1 bytes produced by the validated encoder with the matching
 * DER signature. No cryptography is performed here. Only the sign-and-wire
 * API is intended for device send paths. No gateway metadata is emitted.
 * `capacity` includes the terminating NUL; *written excludes it. Output
 * length is limited to C4_MAX_ENVELOPE_BYTES. Inputs/output must not overlap.
 * On failure *written=0 and output[0]='\0' when supplied with nonzero capacity.
 * Use default round-to-nearest floating-point mode and C numeric locale;
 * callers must serialize changes to locale/rounding configuration.
 */
c4_wire_result c4_wire_from_canonical(
    const uint8_t *canonical, size_t canonical_len,
    const uint8_t *signature_der, size_t signature_len,
    char *output, size_t capacity, size_t *written);

#endif
