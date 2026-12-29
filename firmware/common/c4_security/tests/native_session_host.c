/* Deterministic unit test harness. The callback below is NOT a live RNG. */
#include "c4_session.h"

#include <inttypes.h>
#include <stdio.h>
#include <string.h>

typedef struct { uint8_t seed; bool fail; bool zero; unsigned calls; } fixture_rng;

static bool fixture_entropy(void *ctx, uint8_t *out, size_t len)
{
    fixture_rng *rng = ctx;
    ++rng->calls;
    for (size_t i = 0; i < len; ++i)
        out[i] = rng->zero ? 0u : (uint8_t)(rng->seed + i);
    return !rng->fail;
}

static void print_ticket(c4_session *state)
{
    c4_packet_ticket ticket;
    memset(&ticket, 0xa5, sizeof(ticket));
    const c4_session_result rc = c4_session_reserve(state, &ticket);
    printf("%d\n", (int)rc);
    if (rc == C4_SESSION_OK) {
        printf("%s %s %" PRIu64 "\n", ticket.boot_id, ticket.packet_id, ticket.sequence_no);
    } else {
        for (size_t i = 0; i < sizeof(ticket); ++i)
            if (((const unsigned char *)&ticket)[i] != 0u) {
                puts("NONZERO FAILED TICKET");
                return;
            }
    }
}

int main(int argc, char **argv)
{
    if (argc != 2) return 1;
    const char *mode = argv[1];
    fixture_rng rng = {1u, false, false, 0u};
    c4_session state = {0};
    c4_string device = C4_LITERAL("Z01-PIPE-A-01"), zone = C4_LITERAL("Z01");
    char long_id[257];
    memset(long_id, 'a', sizeof(long_id));
    if (!strcmp(mode, "unstarted")) { print_ticket(&state); return 0; }
    if (!strcmp(mode, "empty_device")) device = C4_LITERAL("");
    if (!strcmp(mode, "empty_zone")) zone = C4_LITERAL("");
    if (!strcmp(mode, "bad_device")) device = C4_LITERAL("a b");
    if (!strcmp(mode, "oversize_device")) device = (c4_string){long_id, 257u};
    if (!strcmp(mode, "max_device")) device = (c4_string){long_id, 256u};
    if (!strcmp(mode, "rng_failed")) rng.fail = true;
    if (!strcmp(mode, "rng_zero")) rng.zero = true;
    c4_entropy_fn entropy = !strcmp(mode, "null_rng") ? NULL : fixture_entropy;
    const c4_session_result rc = c4_session_begin(&state, device, zone, entropy, &rng);
    printf("%d %u\n", (int)rc, rng.calls);
    if (rc != C4_SESSION_OK) {
        printf("%u %" PRIu64 "\n", (unsigned)state.active, state.next_sequence);
        print_ticket(&state);
        if (!strcmp(mode, "rng_failed") || !strcmp(mode, "rng_zero")) {
            rng.fail = false; rng.zero = false;
            printf("%d\n", (int)c4_session_begin(&state, device, zone, fixture_entropy, &rng));
            print_ticket(&state);
        }
        return 0;
    }
    if (!strcmp(mode, "reinit")) {
        print_ticket(&state);
        rng.seed = 99u;
        const c4_session_result second = c4_session_begin(&state, device, zone, fixture_entropy, &rng);
        printf("%d %u\n", (int)second, rng.calls);
        print_ticket(&state);
    } else if (!strcmp(mode, "exhaustion")) {
        state.next_sequence = UINT64_MAX - 1u; /* deliberate test-only boundary injection */
        print_ticket(&state);
        print_ticket(&state);
        print_ticket(&state);
        printf("%d\n", (int)c4_session_begin(&state, device, zone, fixture_entropy, &rng));
        print_ticket(&state);
    } else if (!strcmp(mode, "new_boot")) {
        print_ticket(&state);
        c4_session second = {0};
        rng.seed = 99u;
        const c4_session_result start = c4_session_begin(&second, device, zone, fixture_entropy, &rng);
        printf("%d %u\n", (int)start, rng.calls);
        print_ticket(&second);
    } else if (!strcmp(mode, "match")) {
        printf("%d %d %d %d\n", (int)c4_session_matches(&state, device, zone),
               (int)c4_session_matches(&state, C4_LITERAL("other"), zone),
               (int)c4_session_matches(&state, device, C4_LITERAL("other")),
               (int)c4_session_matches(NULL, device, zone));
    } else if (!strcmp(mode, "invalid_counter")) {
        state.next_sequence = 0u;
        print_ticket(&state);
    } else if (!strcmp(mode, "invalid_boot")) {
        state.boot_id[0] = 'X';
        print_ticket(&state);
    } else {
        if (!strcmp(mode, "null_ticket"))
            printf("%d\n", (int)c4_session_reserve(&state, NULL));
        print_ticket(&state);
        print_ticket(&state);
        print_ticket(&state);
    }
    return 0;
}
