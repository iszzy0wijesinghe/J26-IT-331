#include "c4_session_wire.h"

static bool secure_entropy(void *context, uint8_t *out, size_t len)
{
    (void)context;
    return psa_crypto_init() == PSA_SUCCESS && psa_generate_random(out, len) == PSA_SUCCESS;
}

c4_session_result c4_session_start_secure(c4_session *state,
                                         const c4_bound_identity *identity)
{
    if (!state || !identity) return C4_SESSION_INVALID;
    if (state->active || state->exhausted) return C4_SESSION_ALREADY_ACTIVE;
    if (!identity->bound) return C4_SESSION_IDENTITY_MISMATCH;
    const c4_signed_fields check = {
        .device_id = {identity->device_id, identity->device_id_len},
        .zone_id = {identity->zone_id, identity->zone_id_len},
        .certificate_id = {identity->certificate_id, C4_CERTIFICATE_ID_LEN}
    };
    /* Ensure the bound signing key is still live before creating a session. */
    if (c4_identity_check_fields(identity, &check) != C4_IDENTITY_OK)
        return C4_SESSION_IDENTITY_MISMATCH;
    return c4_session_begin(state, check.device_id, check.zone_id, secure_entropy, NULL);
}

c4_session_result c4_session_prepare_wire(
    c4_session *state, const c4_bound_identity *identity,
    const c4_telemetry_sample *sample,
    uint8_t *canonical_scratch, size_t canonical_capacity,
    char *output, size_t capacity, size_t *written)
{
    if (output && capacity) output[0] = '\0';
    if (!written) return C4_SESSION_INVALID;
    *written = 0;
    if (!state || !identity || !sample || !canonical_scratch || !canonical_capacity ||
        !output || !capacity) return C4_SESSION_INVALID;
    if (!state->active) return C4_SESSION_NOT_STARTED;
    if (state->exhausted) return C4_SESSION_EXHAUSTED;
    if (!identity->bound || !c4_session_matches(state,
            (c4_string){identity->device_id, identity->device_id_len},
            (c4_string){identity->zone_id, identity->zone_id_len}))
        return C4_SESSION_IDENTITY_MISMATCH;
    if (!sample->clock_synchronized || sample->observed_at_ms < INT64_C(946684800000) ||
        sample->observed_at_ms > INT64_C(4102444800000)) return C4_SESSION_CLOCK_UNSYNCED;
    c4_packet_ticket ticket;
    c4_session_result rc = c4_session_reserve(state, &ticket);
    if (rc != C4_SESSION_OK) return rc;
    const c4_signed_fields fields = {
        .packet_id = {ticket.packet_id, C4_PACKET_ID_LEN},
        .device_id = {identity->device_id, identity->device_id_len},
        .zone_id = {identity->zone_id, identity->zone_id_len},
        .observed_at_ms = sample->observed_at_ms,
        .boot_id = {ticket.boot_id, C4_BOOT_ID_LEN},
        .sequence_no = ticket.sequence_no,
        .certificate_id = {identity->certificate_id, C4_CERTIFICATE_ID_LEN},
        .measurements = sample->measurements,
        .measurement_count = sample->measurement_count,
        .device_health = sample->device_health
    };
    if (c4_prepare_signed_wire(identity, &fields, canonical_scratch, canonical_capacity,
                               output, capacity, written) != C4_SEND_OK)
        return C4_SESSION_PACKET_FAILED;
    return C4_SESSION_OK;
}
