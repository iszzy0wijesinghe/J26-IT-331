#include "c4_session.h"

#include <string.h>

static const char hex[] = "0123456789abcdef";

static bool valid_id(c4_string s)
{
    if (!s.data || !s.len || s.len > C4_MAX_STRING_BYTES) return false;
    for (size_t i = 0; i < s.len; ++i) {
        unsigned char c = (unsigned char)s.data[i];
        if (c < 0x21u || c > 0x7eu) return false;
    }
    return true;
}

static bool valid_boot(const char boot[C4_BOOT_ID_LEN + 1u])
{
    bool nonzero = false;
    for (size_t i = 0; i < C4_BOOT_ID_LEN; ++i) {
        char c = boot[i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
        if (c != '0') nonzero = true;
    }
    return nonzero && boot[C4_BOOT_ID_LEN] == '\0';
}

c4_session_result c4_session_begin(c4_session *state, c4_string device_id,
                                  c4_string zone_id, c4_entropy_fn entropy,
                                  void *context)
{
    if (!state) return C4_SESSION_INVALID;
    if (state->active || state->exhausted) return C4_SESSION_ALREADY_ACTIVE;
    if (!entropy || !valid_id(device_id) || !valid_id(zone_id)) return C4_SESSION_INVALID;
    uint8_t random[C4_BOOT_RANDOM_BYTES] = {0};
    if (!entropy(context, random, sizeof(random))) return C4_SESSION_RNG_FAILED;
    bool nonzero = false;
    for (size_t i = 0; i < sizeof(random); ++i)
        if (random[i]) nonzero = true;
    /* Reject an all-zero value as a basic fault check, not an entropy test. */
    if (!nonzero) return C4_SESSION_RNG_FAILED;
    memset(state, 0, sizeof(*state));
    for (size_t i = 0; i < sizeof(random); ++i) {
        state->boot_id[2u * i] = hex[random[i] >> 4];
        state->boot_id[2u * i + 1u] = hex[random[i] & 15u];
    }
    memcpy(state->device_id, device_id.data, device_id.len);
    state->device_id_len = device_id.len;
    memcpy(state->zone_id, zone_id.data, zone_id.len);
    state->zone_id_len = zone_id.len;
    state->next_sequence = UINT64_C(1);
    state->active = true;
    return C4_SESSION_OK;
}

bool c4_session_matches(const c4_session *state, c4_string device_id,
                        c4_string zone_id)
{
    return state && state->active && valid_boot(state->boot_id) &&
        valid_id(device_id) && valid_id(zone_id) &&
        device_id.len == state->device_id_len && zone_id.len == state->zone_id_len &&
        memcmp(device_id.data, state->device_id, device_id.len) == 0 &&
        memcmp(zone_id.data, state->zone_id, zone_id.len) == 0;
}

c4_session_result c4_session_reserve(c4_session *state, c4_packet_ticket *ticket)
{
    if (!ticket) return C4_SESSION_INVALID;
    memset(ticket, 0, sizeof(*ticket));
    if (!state) return C4_SESSION_INVALID;
    if (!state->active) return C4_SESSION_NOT_STARTED;
    if (state->exhausted) return C4_SESSION_EXHAUSTED;
    if (!state->next_sequence || !valid_boot(state->boot_id) ||
        !valid_id((c4_string){state->device_id, state->device_id_len}) ||
        !valid_id((c4_string){state->zone_id, state->zone_id_len})) return C4_SESSION_INVALID;
    const uint64_t seq = state->next_sequence;
    if (seq == UINT64_MAX) state->exhausted = true;
    else state->next_sequence = seq + UINT64_C(1);
    ticket->sequence_no = seq;
    memcpy(ticket->boot_id, state->boot_id, sizeof(ticket->boot_id));
    /* c4-<32 lowercase hex boot ID>-<16 lowercase hex sequence>. The
     * 128-bit random boot ID makes packet IDs independent of device length.
     * No clocks, truncation, modulo reduction or implicit wraparound. */
    memcpy(ticket->packet_id, "c4-", 3u);
    memcpy(ticket->packet_id + 3u, ticket->boot_id, C4_BOOT_ID_LEN);
    ticket->packet_id[35u] = '-';
    for (size_t i = 0; i < 16u; ++i)
        ticket->packet_id[36u + i] = hex[(seq >> (4u * (15u - i))) & 15u];
    return C4_SESSION_OK;
}
