#ifndef GEONEX_C4_SESSION_WIRE_H
#define GEONEX_C4_SESSION_WIRE_H

#include "c4_session.h"
#include "c4_signed_wire.h"

/* This type intentionally has no packet/session identifiers or certificate
 * fields. The sender supplies measurement time and sensors, not identity. */
typedef struct {
    bool clock_synchronized; /* supplied by the trusted platform clock manager */
    int64_t observed_at_ms;
    const c4_measurement *measurements;
    size_t measurement_count;
    c4_device_health device_health;
} c4_telemetry_sample;

/* Start once with PSA CSPRNG. No time, fixed ID or weak RNG fallback.
 * The platform must configure and validate real entropy on target. */
c4_session_result c4_session_start_secure(c4_session *state,
                                         const c4_bound_identity *identity);

/* Prepare one NEW telemetry sample (not a retry). Device and zone must
 * match the session. The current bound certificate is used, so a legitimate
 * certificate renewal for the same device/zone need not reset sequence.
 * A ticket is consumed before signing; any later failure leaves a gap.
 * On success save this exact JSON for transport retransmission. On errors
 * *written is zero and the output is empty if supplied. Buffers and inputs
 * must not overlap. Single-owner access and trusted clock required. */
c4_session_result c4_session_prepare_wire(
    c4_session *state, const c4_bound_identity *identity,
    const c4_telemetry_sample *sample,
    uint8_t *canonical_scratch, size_t canonical_capacity,
    char *output, size_t capacity, size_t *written);

#endif
