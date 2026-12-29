#ifndef GEONEX_C4_SIGNED_WIRE_H
#define GEONEX_C4_SIGNED_WIRE_H

#include "c4_signer.h"
#include "c4_wire.h"

typedef enum {
    C4_SEND_OK = 0,
    C4_SEND_INVALID,
    C4_SEND_SIGN_FAILED,
    C4_SEND_WIRE_FAILED
} c4_send_result;

/* The device-facing send preparation API. Sign first, then format those
 * exact canonical bytes. Caller owns and serializes identity/key/fields.
 * Supply distinct canonical scratch and JSON output buffers. Neither
 * scratch nor partial output may be sent on failure. On success, keep
 * these exact JSON bytes and length for retry; do not re-sign a retry.
 * No transport, key provisioning, or session state is implemented here. */
c4_send_result c4_prepare_signed_wire(
    const c4_bound_identity *identity, const c4_signed_fields *fields,
    uint8_t *canonical_scratch, size_t canonical_capacity,
    char *output, size_t capacity, size_t *written);

#endif
