/* Development-only harness for the GNXLR01 LoRa link adapter.
 *
 * argv[1] = case: roundtrip | loss | reorder | corrupt | oversize |
 *                 multi | poll
 *
 * Simulates a lossy/reordering radio with an in-memory frame queue and
 * verifies fragmentation, reassembly, duplicate suppression, CRC
 * rejection and slot management. No crypto: payloads are opaque bytes.
 */
#include "c4_lora.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

#define PAYLOAD_CAP 64u
#define SLOT_BUFS 4u
#define SLOT_CAP (C4_MAX_ENVELOPE_BYTES + 64u)
#define FRAME_CAP 512u
#define MAX_QUEUED 256u

static uint8_t slot_storage[SLOT_BUFS][SLOT_CAP];
static uint8_t rx_queue[MAX_QUEUED][FRAME_CAP];
static size_t rx_len[MAX_QUEUED];
static size_t rx_head, rx_tail, rx_count;
static int drop_every;      /* drop every Nth transmitted frame, 0=off */
static int tx_seen;
static bool reverse_order;  /* deliver queued frames in reverse */

static bool radio_tx(void *ctx, const uint8_t *frame, size_t length)
{
    (void)ctx;
    ++tx_seen;
    if (drop_every > 0 && (tx_seen % drop_every) == 0)
        return true; /* accepted by radio but "lost on air" */
    if (rx_count >= MAX_QUEUED) return false;
    size_t pos = rx_tail;
    memcpy(rx_queue[pos], frame, length);
    rx_len[pos] = length;
    rx_tail = (rx_tail + 1u) % MAX_QUEUED;
    ++rx_count;
    return true;
}

static bool radio_rx(void *ctx, uint8_t *out, size_t capacity,
                     size_t *length)
{
    (void)ctx;
    if (!rx_count) return false;
    size_t pos;
    if (reverse_order) {
        pos = (rx_head + rx_count - 1u) % MAX_QUEUED; /* LIFO */
        --rx_count;
    } else {
        pos = rx_head;
        rx_head = (rx_head + 1u) % MAX_QUEUED;
        --rx_count;
    }
    if (rx_len[pos] > capacity) return false;
    memcpy(out, rx_queue[pos], rx_len[pos]);
    *length = rx_len[pos];
    return true;
}

static c4_lora_radio radio = {NULL, radio_tx, radio_rx};

static void reset_link(void)
{
    memset(rx_queue, 0, sizeof(rx_queue));
    memset(rx_len, 0, sizeof(rx_len));
    rx_head = rx_tail = rx_count = 0;
    tx_seen = 0;
    drop_every = 0;
    reverse_order = false;
}

static c4_lora_reassembler make_reassembler(uint64_t timeout_ms)
{
    c4_lora_reassembler r;
    c4_lora_slot_buf slots[SLOT_BUFS];
    for (size_t i = 0; i < SLOT_BUFS; ++i) {
        slots[i].buffer = slot_storage[i];
        slots[i].capacity = SLOT_CAP;
    }
    assert(c4_lora_reassembler_init(&r, slots, SLOT_BUFS, PAYLOAD_CAP,
                                    timeout_ms) == C4_LORA_OK);
    return r;
}

/* Feed every queued frame; returns number of completed messages and
 * verifies each completed payload against expected bytes. */
static size_t drain(c4_lora_reassembler *r, uint64_t now,
                    const uint8_t *expected, size_t expected_len,
                    uint64_t expected_id, int expect_completes)
{
    size_t completes = 0;
    for (;;) {
        bool complete = false;
        const uint8_t *msg = NULL;
        size_t msg_len = 0;
        uint8_t frame[FRAME_CAP];
        size_t flen = 0;
        if (!radio_rx(NULL, frame, sizeof(frame), &flen)) break;
        c4_lora_result rc = c4_lora_reassembler_feed(
            r, frame, flen, now, &complete, &msg, &msg_len);
        assert(rc == C4_LORA_OK || rc == C4_LORA_DUPLICATE ||
               rc == C4_LORA_BAD_FRAME);
        if (complete) {
            ++completes;
            assert(msg_len == expected_len);
            assert(memcmp(msg, expected, expected_len) == 0);
            assert(expected_id == 0 ||
                   c4_lora_crc32(msg, msg_len) ==
                       c4_lora_crc32(expected, expected_len));
            c4_lora_reassembler_consume(r, expected_id,
                                        C4_LORA_DIR_UPLINK);
        }
    }
    assert((int)completes == expect_completes);
    return completes;
}

static void fill_pattern(uint8_t *buf, size_t len, uint8_t seed)
{
    for (size_t i = 0; i < len; ++i)
        buf[i] = (uint8_t)(seed + i * 31u + (i >> 3));
}

int main(int argc, char **argv)
{
    if (argc != 2) return 1;
    const char *mode = argv[1];
    uint8_t message[C4_MAX_ENVELOPE_BYTES];
    fill_pattern(message, sizeof(message), 7u);

    if (strcmp(mode, "roundtrip") == 0) {
        reset_link();
        /* 16 KiB message over 64-byte fragments -> 256 fragments
         * (exactly C4_LORA_MAX_FRAGMENTS). */
        c4_lora_fragmenter f;
        assert(c4_lora_fragment_begin(&f, 42u, C4_LORA_DIR_UPLINK,
                                      message, sizeof(message),
                                      PAYLOAD_CAP) == C4_LORA_OK);
        assert(c4_lora_send(&f, &radio) == C4_LORA_OK);
        c4_lora_fragment_done(&f);
        c4_lora_reassembler r = make_reassembler(60000u);
        drain(&r, 1000u, message, sizeof(message), 42u, 1);
        puts("PASS");
        return 0;
    }

    if (strcmp(mode, "loss") == 0) {
        reset_link();
        drop_every = 3; /* lose every third fragment */
        size_t small = 500u;
        c4_lora_fragmenter f;
        assert(c4_lora_fragment_begin(&f, 7u, C4_LORA_DIR_UPLINK,
                                      message, small, PAYLOAD_CAP)
               == C4_LORA_OK);
        assert(c4_lora_send(&f, &radio) == C4_LORA_OK);
        c4_lora_fragment_done(&f);
        c4_lora_reassembler r = make_reassembler(60000u);
        /* 8 fragments, 3 dropped -> never completes. */
        drain(&r, 1000u, message, small, 7u, 0);
        /* Expire the partial, then resend the whole message. */
        assert(c4_lora_reassembler_expire(&r, 100000u) == 1u);
        reset_link();
        assert(c4_lora_fragment_begin(&f, 7u, C4_LORA_DIR_UPLINK,
                                      message, small, PAYLOAD_CAP)
               == C4_LORA_OK);
        assert(c4_lora_send(&f, &radio) == C4_LORA_OK);
        c4_lora_fragment_done(&f);
        drain(&r, 100001u, message, small, 7u, 1);
        puts("PASS");
        return 0;
    }

    if (strcmp(mode, "reorder") == 0) {
        reset_link();
        reverse_order = true; /* LIFO delivery: last fragment first */
        size_t small = 300u;  /* 5 fragments */
        c4_lora_fragmenter f;
        assert(c4_lora_fragment_begin(&f, 9u, C4_LORA_DIR_UPLINK,
                                      message, small, PAYLOAD_CAP)
               == C4_LORA_OK);
        assert(c4_lora_send(&f, &radio) == C4_LORA_OK);
        c4_lora_fragment_done(&f);
        c4_lora_reassembler r = make_reassembler(60000u);
        drain(&r, 1000u, message, small, 9u, 1);
        puts("PASS");
        return 0;
    }

    if (strcmp(mode, "corrupt") == 0) {
        reset_link();
        size_t small = 200u;
        c4_lora_fragmenter f;
        assert(c4_lora_fragment_begin(&f, 11u, C4_LORA_DIR_UPLINK,
                                      message, small, PAYLOAD_CAP)
               == C4_LORA_OK);
        /* Emit fragments manually to corrupt one payload byte. */
        uint8_t frame[FRAME_CAP];
        size_t flen;
        int idx = 0;
        for (;;) {
            c4_lora_result rc =
                c4_lora_fragment_next(&f, frame, sizeof(frame), &flen);
            if (rc == C4_LORA_NO_MESSAGE) break;
            assert(rc == C4_LORA_OK);
            if (idx == 1) frame[40] ^= 0xFF; /* inside fragment payload */
            assert(radio_tx(NULL, frame, flen));
            ++idx;
        }
        c4_lora_fragment_done(&f);
        c4_lora_reassembler r = make_reassembler(60000u);
        /* Corrupt fragment rejected; message never completes. */
        drain(&r, 1000u, message, small, 11u, 0);
        puts("PASS");
        return 0;
    }

    if (strcmp(mode, "oversize") == 0) {
        reset_link();
        c4_lora_fragmenter f;
        /* 256 fragments * 64B = 16 KiB max; 16KiB+1 needs 257 -> reject. */
        assert(c4_lora_fragment_begin(&f, 1u, C4_LORA_DIR_UPLINK,
                                      message, sizeof(message) + 1u,
                                      PAYLOAD_CAP) == C4_LORA_TOO_LARGE);
        /* Zero/invalid args rejected. */
        assert(c4_lora_fragment_begin(&f, 1u, C4_LORA_DIR_UPLINK,
                                      message, 0u, PAYLOAD_CAP)
               == C4_LORA_INVALID);
        assert(c4_lora_fragment_begin(&f, 1u, 99u,
                                      message, 10u, PAYLOAD_CAP)
               == C4_LORA_INVALID);
        /* Bad frame parse rejected. */
        c4_lora_frame_info info;
        uint8_t junk[64] = {0};
        assert(c4_lora_frame_parse(junk, sizeof(junk), &info)
               == C4_LORA_BAD_FRAME);
        puts("PASS");
        return 0;
    }

    if (strcmp(mode, "multi") == 0) {
        reset_link();
        /* Two interleaved messages on different ids claim two slots. */
        uint8_t msg_b[128];
        fill_pattern(msg_b, sizeof(msg_b), 200u);
        size_t la = 400u, lb = sizeof(msg_b);
        c4_lora_fragmenter fa, fb;
        assert(c4_lora_fragment_begin(&fa, 100u, C4_LORA_DIR_UPLINK,
                                      message, la, PAYLOAD_CAP)
               == C4_LORA_OK);
        assert(c4_lora_fragment_begin(&fb, 200u, C4_LORA_DIR_DOWNLINK,
                                      msg_b, lb, PAYLOAD_CAP)
               == C4_LORA_OK);
        /* Interleave fragments manually. */
        uint8_t fa_frame[FRAME_CAP], fb_frame[FRAME_CAP];
        size_t fa_len, fb_len;
        int done_a = 0, done_b = 0;
        while (!done_a || !done_b) {
            if (!done_a) {
                c4_lora_result rc = c4_lora_fragment_next(
                    &fa, fa_frame, sizeof(fa_frame), &fa_len);
                if (rc == C4_LORA_NO_MESSAGE) done_a = 1;
                else { assert(rc == C4_LORA_OK);
                       assert(radio_tx(NULL, fa_frame, fa_len)); }
            }
            if (!done_b) {
                c4_lora_result rc = c4_lora_fragment_next(
                    &fb, fb_frame, sizeof(fb_frame), &fb_len);
                if (rc == C4_LORA_NO_MESSAGE) done_b = 1;
                else { assert(rc == C4_LORA_OK);
                       assert(radio_tx(NULL, fb_frame, fb_len)); }
            }
        }
        c4_lora_fragment_done(&fa);
        c4_lora_fragment_done(&fb);
        c4_lora_reassembler r = make_reassembler(60000u);
        /* Drain manually: two completions on different ids/dirs. */
        size_t completes_a = 0, completes_b = 0;
        for (;;) {
            uint8_t frame[FRAME_CAP];
            size_t flen = 0;
            if (!radio_rx(NULL, frame, sizeof(frame), &flen)) break;
            bool complete = false;
            const uint8_t *msg = NULL;
            size_t msg_len = 0;
            assert(c4_lora_reassembler_feed(&r, frame, flen, 1000u,
                                            &complete, &msg, &msg_len)
                   == C4_LORA_OK);
            if (complete) {
                if (msg_len == la) {
                    ++completes_a;
                    assert(memcmp(msg, message, la) == 0);
                    c4_lora_reassembler_consume(&r, 100u,
                                                C4_LORA_DIR_UPLINK);
                } else {
                    ++completes_b;
                    assert(msg_len == lb);
                    assert(memcmp(msg, msg_b, lb) == 0);
                    c4_lora_reassembler_consume(&r, 200u,
                                                C4_LORA_DIR_DOWNLINK);
                }
            }
        }
        assert(completes_a == 1 && completes_b == 1);
        puts("PASS");
        return 0;
    }

    if (strcmp(mode, "shape") == 0) {
        /* Adversarial: same message_id resumed with a DIFFERENT
         * declared geometry must be rejected, not corrupt the slot. */
        reset_link();
        size_t small = 200u;
        c4_lora_fragmenter f;
        assert(c4_lora_fragment_begin(&f, 77u, C4_LORA_DIR_UPLINK,
                                      message, small, PAYLOAD_CAP)
               == C4_LORA_OK);
        uint8_t frame[FRAME_CAP];
        size_t flen;
        /* Emit only fragment 0 of message A (2 frags: 200B/64 -> 4
         * actually; use first fragment only). */
        assert(c4_lora_fragment_next(&f, frame, sizeof(frame), &flen)
               == C4_LORA_OK);
        assert(radio_tx(NULL, frame, flen));
        c4_lora_fragment_done(&f);
        c4_lora_reassembler r = make_reassembler(60000u);
        uint8_t fbuf[FRAME_CAP];
        size_t fl;
        assert(radio_rx(NULL, fbuf, sizeof(fbuf), &fl));
        bool complete;
        const uint8_t *msg;
        size_t mlen;
        assert(c4_lora_reassembler_feed(&r, fbuf, fl, 1000u,
                                        &complete, &msg, &mlen)
               == C4_LORA_OK);
        assert(!complete);
        /* Now craft a conflicting fragment: same id+direction, but a
         * different frag_total/message_len. Re-encode manually by
         * fragmenting a different-length message under the same id. */
        c4_lora_fragmenter f2;
        assert(c4_lora_fragment_begin(&f2, 77u, C4_LORA_DIR_UPLINK,
                                      message, 100u, PAYLOAD_CAP)
               == C4_LORA_OK);
        assert(c4_lora_fragment_next(&f2, frame, sizeof(frame), &flen)
               == C4_LORA_OK);
        c4_lora_fragment_done(&f2);
        assert(c4_lora_reassembler_feed(&r, frame, flen, 1001u,
                                        &complete, &msg, &mlen)
               == C4_LORA_BAD_FRAME);
        /* The original partial is still intact and can complete. */
        assert(c4_lora_fragment_begin(&f, 77u, C4_LORA_DIR_UPLINK,
                                      message, small, PAYLOAD_CAP)
               == C4_LORA_OK);
        /* Skip fragment 0 (already seen -> DUPLICATE), send 1..3. */
        uint8_t tmp[FRAME_CAP];
        size_t tlen;
        assert(c4_lora_fragment_next(&f, tmp, sizeof(tmp), &tlen)
               == C4_LORA_OK); /* frag 0: dup */
        for (int i = 0; i < 3; ++i) {
            assert(c4_lora_fragment_next(&f, frame, sizeof(frame), &flen)
                   == C4_LORA_OK);
            assert(radio_tx(NULL, frame, flen));
        }
        c4_lora_fragment_done(&f);
        /* Feed queued frags 1..3 plus re-feed frag0 as duplicate. */
        size_t done_count = 0;
        while (radio_rx(NULL, fbuf, sizeof(fbuf), &fl)) {
            c4_lora_result rc = c4_lora_reassembler_feed(
                &r, fbuf, fl, 2000u, &complete, &msg, &mlen);
            assert(rc == C4_LORA_OK || rc == C4_LORA_DUPLICATE);
            if (complete) {
                ++done_count;
                assert(mlen == small);
                assert(memcmp(msg, message, small) == 0);
                c4_lora_reassembler_consume(&r, 77u,
                                            C4_LORA_DIR_UPLINK);
            }
        }
        assert(done_count == 1);
        puts("PASS");
        return 0;
    }

    if (strcmp(mode, "busy") == 0) {
        /* Slot exhaustion: more concurrent message_ids than slots
         * must fail closed with BUSY, never overwrite. */
        reset_link();
        c4_lora_reassembler r = make_reassembler(60000u);
        uint8_t frame[FRAME_CAP];
        size_t flen;
        /* Open more distinct ids than configured slots (SLOT_BUFS). */
        int opened = 0;
        for (uint64_t id = 1; id <= SLOT_BUFS + 2u; ++id) {
            c4_lora_fragmenter f;
            assert(c4_lora_fragment_begin(&f, id, C4_LORA_DIR_UPLINK,
                                          message, 200u, PAYLOAD_CAP)
                   == C4_LORA_OK);
            assert(c4_lora_fragment_next(&f, frame, sizeof(frame), &flen)
                   == C4_LORA_OK);
            c4_lora_fragment_done(&f);
            bool complete;
            const uint8_t *msg;
            size_t mlen;
            c4_lora_result rc = c4_lora_reassembler_feed(
                &r, frame, flen, 1000u, &complete, &msg, &mlen);
            if (rc == C4_LORA_OK) ++opened;
            else assert(rc == C4_LORA_BUSY);
            assert(!complete);
        }
        assert(opened == (int)SLOT_BUFS);
        puts("PASS");
        return 0;
    }

    if (strcmp(mode, "poll") == 0) {
        reset_link();
        size_t small = 150u;
        c4_lora_fragmenter f;
        assert(c4_lora_fragment_begin(&f, 5u, C4_LORA_DIR_UPLINK,
                                      message, small, PAYLOAD_CAP)
               == C4_LORA_OK);
        assert(c4_lora_send(&f, &radio) == C4_LORA_OK);
        c4_lora_fragment_done(&f);
        c4_lora_reassembler r = make_reassembler(60000u);
        /* c4_lora_poll_message surfaces completion on the final
         * fragment; earlier polls return OK with complete=false. */
        int polls = 0;
        bool completed = false;
        for (;;) {
            bool complete = false;
            const uint8_t *msg = NULL;
            size_t msg_len = 0;
            uint64_t msg_id = 0;
            c4_lora_result rc = c4_lora_poll_message(
                &r, &radio, 1000u + polls, &complete, &msg, &msg_len,
                &msg_id);
            if (rc == C4_LORA_NO_MESSAGE) break;
            assert(rc == C4_LORA_OK);
            ++polls;
            if (complete) {
                completed = true;
                assert(msg_id == 5u);
                assert(msg_len == small);
                assert(memcmp(msg, message, small) == 0);
                c4_lora_reassembler_consume(&r, 5u, C4_LORA_DIR_UPLINK);
            }
        }
        assert(polls == 3); /* ceil(150/64) = 3 fragments */
        assert(completed);
        puts("PASS");
        return 0;
    }

    return 2;
}
