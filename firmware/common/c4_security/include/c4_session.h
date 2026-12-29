#ifndef GEONEX_C4_SESSION_H
#define GEONEX_C4_SESSION_H

#include "c4_encoder.h"

#define C4_BOOT_RANDOM_BYTES 16u
#define C4_BOOT_ID_LEN 32u
#define C4_PACKET_ID_LEN 52u

typedef enum {
    C4_SESSION_OK = 0,
    C4_SESSION_INVALID,
    C4_SESSION_ALREADY_ACTIVE,
    C4_SESSION_RNG_FAILED,
    C4_SESSION_NOT_STARTED,
    C4_SESSION_EXHAUSTED,
    C4_SESSION_IDENTITY_MISMATCH,
    C4_SESSION_PACKET_FAILED,
    C4_SESSION_CLOCK_UNSYNCED
} c4_session_result;

/* A single owner must serialize all access. Initialize once with {0} on a
 * real device boot or when continuity is genuinely lost. Treat state as
 * read-only outside this module. Never copy/rewind a live session, including
 * from an old RTC/NVS snapshot. No reset function is provided. */
typedef struct {
    bool active;
    bool exhausted;
    uint64_t next_sequence;
    char boot_id[C4_BOOT_ID_LEN + 1u];
    char device_id[C4_MAX_STRING_BYTES + 1u];
    size_t device_id_len;
    char zone_id[C4_MAX_STRING_BYTES + 1u];
    size_t zone_id_len;
} c4_session;

typedef struct {
    uint64_t sequence_no;
    char boot_id[C4_BOOT_ID_LEN + 1u];
    char packet_id[C4_PACKET_ID_LEN + 1u];
} c4_packet_ticket;

/* Platform adapter must fill ALL requested bytes from a CSPRNG and return
 * true only on success. For live device code use c4_session_start_secure()
 * rather than choosing a callback. Tests may inject deterministic bytes.
 * Input identifiers and output state must not overlap. */
typedef bool (*c4_entropy_fn)(void *context, uint8_t *out, size_t len);

c4_session_result c4_session_begin(c4_session *state, c4_string device_id,
                                  c4_string zone_id, c4_entropy_fn entropy,
                                  void *context);

bool c4_session_matches(const c4_session *state, c4_string device_id,
                        c4_string zone_id);

/* Reserve a new ticket. A reservation is consumed immediately and is never
 * rolled back, including if subsequent signing or transmission fails.
 * On error the ticket is zeroed. state and ticket must not overlap. */
c4_session_result c4_session_reserve(c4_session *state, c4_packet_ticket *ticket);

#endif
