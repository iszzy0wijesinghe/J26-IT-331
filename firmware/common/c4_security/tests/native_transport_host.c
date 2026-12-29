/* Test doubles for signer, SHA and trusted receipt authenticator. Not a
 * cryptographic or radio protocol demonstration. Real queue/session/API. */
#include "c4_transport.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static c4_sensor_pipeline pipeline;
static c4_provisioned_runtime runtime;
static c4_transport transport;
static uint8_t storage[128], canonical[128], tx[64];
static char wire[65];
static unsigned clock_calls, send_calls, verify_calls, hash_calls, sign_calls;
static uint64_t clock_value = 10;
static bool clock_failed, hash_failed, send_failed, verify_failed;
static int hash_clock_shift, send_clock_shift, verify_clock_shift;
static c4_authenticated_receipt received;
static uint8_t sent_bytes[64];
static size_t sent_length;

static bool now_ms(uint64_t *out)
{
    ++clock_calls;
    if (clock_failed) return false;
    *out = clock_value;
    return true;
}
static bool entropy(void *ctx, uint8_t *out, size_t len)
{
    (void)ctx;
    memset(out, 0x42, len);
    return true;
}
static void shift(int amount)
{
    if (amount >= 0) clock_value += (uint64_t)amount;
    else clock_value -= (uint64_t)(-amount);
}

c4_session_result c4_session_prepare_wire(
    c4_session *session, const c4_bound_identity *identity,
    const c4_telemetry_sample *sample, uint8_t *scratch, size_t scratch_capacity,
    char *out, size_t capacity, size_t *written)
{
    (void)scratch; (void)scratch_capacity;
    ++sign_calls;
    assert(identity->bound && sample->clock_synchronized && capacity >= 3u);
    c4_packet_ticket ticket;
    assert(c4_session_reserve(session, &ticket) == C4_SESSION_OK);
    out[0] = 'P'; out[1] = (char)('0' + ticket.sequence_no); out[2] = '\0';
    *written = 2;
    return C4_SESSION_OK;
}

static void fake_digest(const uint8_t *bytes, size_t length, uint8_t *digest)
{
    memset(digest, (int)length, C4_SHA256_BYTES);
    for (size_t i = 0; i < length; ++i) digest[i % C4_SHA256_BYTES] ^= bytes[i];
}

psa_status_t c4_crypto_sha256(const uint8_t *bytes, size_t length,
                             uint8_t digest[C4_SHA256_BYTES])
{
    ++hash_calls;
    shift(hash_clock_shift);
    if (hash_failed) return PSA_ERROR_BAD_STATE;
    fake_digest(bytes, length, digest);
    return PSA_SUCCESS;
}

static bool send_bytes(void *ctx, const uint8_t *bytes, size_t length,
                       c4_delivery_token token, const uint8_t digest[C4_SHA256_BYTES])
{
    assert(ctx == &transport && length == 2 && bytes[0] == 'P');
    ++send_calls;
    uint8_t expected[C4_SHA256_BYTES];
    fake_digest(bytes, length, expected);
    assert(memcmp(expected, digest, sizeof(expected)) == 0);
    memcpy(sent_bytes, bytes, length);
    sent_length = length;
    received.token = token;
    memcpy(received.wire_sha256, digest, sizeof(received.wire_sha256));
    received.disposition = C4_GATEWAY_ACCEPT;
    shift(send_clock_shift);
    return !send_failed;
}

static bool verify_bytes(void *ctx, const uint8_t *bytes, size_t length,
                         c4_authenticated_receipt *out)
{
    assert(ctx == &transport && bytes && length);
    ++verify_calls;
    shift(verify_clock_shift);
    /* Fake receipt authenticator for isolated tests; "V" is not a real ACK. */
    *out = received;
    return !verify_failed && length == 1 && bytes[0] == 'V';
}

static c4_transport_config transport_config(void)
{
    return (c4_transport_config){tx, sizeof(tx), 8, send_bytes, verify_bytes, &transport};
}

static void init_pipeline(unsigned attempts, uint64_t residence)
{
    runtime.identity.bound = true;
    memcpy(runtime.identity.device_id, "DEV", 4);
    runtime.identity.device_id_len = 3;
    memcpy(runtime.identity.zone_id, "Z01", 4);
    runtime.identity.zone_id_len = 3;
    assert(c4_session_begin(&runtime.session, C4_LITERAL("DEV"), C4_LITERAL("Z01"),
                            entropy, NULL) == C4_SESSION_OK);
    const c4_sensor_pipeline_config cfg = {
        .queue_storage = storage, .queue_storage_size = sizeof(storage),
        .slot_count = 2, .slot_capacity = 64,
        .outbox_config = {attempts, 10, 5, residence},
        .canonical_scratch = canonical, .canonical_capacity = sizeof(canonical),
        .wire_scratch = wire, .wire_capacity = sizeof(wire), .now_ms = now_ms
    };
    assert(c4_sensor_pipeline_init(&pipeline, &runtime, &cfg) == C4_SENSOR_OK);
}
static void enqueue(void)
{
    const c4_telemetry_sample sample = {
        .clock_synchronized = true, .observed_at_ms = INT64_C(1797336000000)
    };
    c4_sensor_report r;
    assert(c4_sensor_pipeline_submit(&pipeline, &sample, &r) == C4_SENSOR_OK);
}
static c4_transport_report poll(c4_transport_result expected)
{
    c4_transport_report r;
    memset(&r, 0xa5, sizeof(r));
    assert(c4_transport_poll(&transport, &r) == expected);
    assert(r.disposition == C4_GATEWAY_NO_DISPOSITION);
    assert((r.sent_length != 0) == (expected == C4_TRANSPORT_SENT));
    return r;
}
static c4_transport_report ack(const char *s, size_t len, c4_transport_result expected)
{
    c4_transport_report r;
    memset(&r, 0xa5, sizeof(r));
    assert(c4_transport_receive(&transport, (const uint8_t *)s, len, &r) == expected);
    assert(!r.sent_length);
    assert((r.disposition != C4_GATEWAY_NO_DISPOSITION) == (expected == C4_TRANSPORT_DELIVERED));
    return r;
}
#define IS(s) (!strcmp(which, (s)))

int main(int argc, char **argv)
{
    assert(argc == 2);
    const char *which = argv[1];
    c4_transport_config cfg = transport_config();
    if (IS("unready")) {
        assert(c4_transport_init(&transport, &pipeline, &cfg) == C4_TRANSPORT_NOT_READY);
        poll(C4_TRANSPORT_NOT_READY);
        ack("V", 1, C4_TRANSPORT_NOT_READY);
        assert(!clock_calls && !send_calls && !verify_calls);
        puts("PASS");
        return 0;
    }
    init_pipeline(IS("retry_limit") || IS("hash_limit") ? 1u : 2u,
                  IS("expires") ? 4u : 100u);
    if (IS("null_init") || IS("missing_send") || IS("missing_verify") ||
        IS("small_tx") || IS("null_tx") || IS("zero_receipt") || IS("large_receipt")) {
        if (IS("missing_send")) cfg.send = NULL;
        if (IS("missing_verify")) cfg.verify_receipt = NULL;
        if (IS("small_tx")) cfg.tx_capacity = 63;
        if (IS("null_tx")) cfg.tx_buffer = NULL;
        if (IS("zero_receipt")) cfg.receipt_max_bytes = 0;
        if (IS("large_receipt")) cfg.receipt_max_bytes = C4_MAX_ENVELOPE_BYTES + 1u;
        assert(c4_transport_init(&transport, &pipeline, IS("null_init") ? NULL : &cfg)
               == C4_TRANSPORT_INVALID);
        assert(!pipeline.transport_attached && !transport.initialized && !send_calls && !verify_calls);
    } else if (IS("existing_attempt")) {
        enqueue();
        c4_outbox_action action;
        assert(c4_outbox_next(&pipeline.outbox, 10, tx, sizeof(tx), &action) == C4_OUTBOX_READY);
        assert(c4_transport_init(&transport, &pipeline, &cfg) == C4_TRANSPORT_INVALID);
        assert(!pipeline.transport_attached && !send_calls);
    } else {
        assert(c4_transport_init(&transport, &pipeline, &cfg) == C4_TRANSPORT_OK);
        if (IS("second_adapter")) {
            c4_transport other = {0};
            assert(c4_transport_init(&other, &pipeline, &cfg) == C4_TRANSPORT_INVALID);
            assert(c4_transport_init(&transport, &pipeline, &cfg) == C4_TRANSPORT_INVALID);
            assert(!other.initialized && transport.initialized);
        } else if (IS("empty")) {
            assert(poll(C4_TRANSPORT_EMPTY).outbox_status == C4_OUTBOX_EMPTY);
            ack("V", 1, C4_TRANSPORT_RECEIPT_IGNORED);
            assert(!send_calls && !verify_calls && !hash_calls);
        } else {
            enqueue();
            if (IS("invalid_report")) {
                assert(c4_transport_poll(&transport, NULL) == C4_TRANSPORT_INVALID);
                assert(c4_transport_receive(&transport, (const uint8_t *)"V", 1, NULL)
                       == C4_TRANSPORT_INVALID);
                assert(!send_calls && !verify_calls && !hash_calls && pipeline.outbox.count == 1);
            } else if (IS("clock_fail") || IS("clock_regression") ||
                       IS("cleared_identity") || IS("changed_boot") || IS("inactive")) {
                if (IS("clock_fail")) clock_failed = true;
                else if (IS("clock_regression")) clock_value = 9;
                else if (IS("cleared_identity")) runtime.identity.bound = false;
                else if (IS("changed_boot")) runtime.session.boot_id[0] = 'f';
                else runtime.session.active = false;
                poll(IS("clock_fail") ? C4_TRANSPORT_CLOCK_FAILED :
                    IS("clock_regression") ? C4_TRANSPORT_QUEUE_ERROR : C4_TRANSPORT_NOT_READY);
                assert(!send_calls && !verify_calls && !hash_calls && pipeline.outbox.count == 1);
            } else if (IS("hash_failure") || IS("hash_limit")) {
                hash_failed = true;
                c4_transport_report r = poll(C4_TRANSPORT_HASH_FAILED);
                assert(!send_calls && !transport.pending && hash_calls == 1);
                assert(r.outbox_status == (IS("hash_limit") ? C4_OUTBOX_DROPPED_RETRY_LIMIT :
                                           C4_OUTBOX_WAIT_RETRY));
                assert(pipeline.outbox.count == (IS("hash_limit") ? 0u : 1u));
            } else if (IS("hash_late") || IS("hash_regression")) {
                hash_clock_shift = IS("hash_late") ? 10 : -1;
                poll(IS("hash_late") ? C4_TRANSPORT_LOCAL_SEND_FAILED : C4_TRANSPORT_QUEUE_ERROR);
                assert(!send_calls && !transport.pending && pipeline.outbox.count == 1);
            } else if (IS("send_failure") || IS("send_failure_late")) {
                send_failed = true;
                send_clock_shift = IS("send_failure_late") ? 10 : 0;
                c4_transport_report r = poll(C4_TRANSPORT_LOCAL_SEND_FAILED);
                assert(r.outbox_status == (IS("send_failure_late") ? C4_OUTBOX_STALE_CONFIRMATION :
                                           C4_OUTBOX_WAIT_RETRY));
                assert(!transport.pending && send_calls == 1 && pipeline.outbox.count == 1);
                ack("V", 1, C4_TRANSPORT_RECEIPT_IGNORED);
                assert(!verify_calls);
                if (IS("send_failure")) {
                    send_failed = false;
                    clock_value = 15;
                    assert(poll(C4_TRANSPORT_SENT).token.attempt_no == 2);
                    assert(ack("V", 1, C4_TRANSPORT_DELIVERED).disposition == C4_GATEWAY_ACCEPT);
                }
            } else {
                if (IS("exhausted")) runtime.session.exhausted = true;
                if (IS("next_packet") || IS("wrong_digest")) enqueue();
                assert(poll(C4_TRANSPORT_SENT).token.attempt_no == 1);
                assert(transport.pending && sent_length == 2 && !memcmp(sent_bytes, "P1", 2));
                const c4_authenticated_receipt first = received;
                const uint64_t sequence = runtime.session.next_sequence;
                if (IS("accept") || IS("quarantine") || IS("reject") || IS("exhausted")) {
                    if (IS("quarantine")) received.disposition = C4_GATEWAY_QUARANTINE;
                    if (IS("reject")) received.disposition = C4_GATEWAY_REJECT;
                    assert(ack("V", 1, C4_TRANSPORT_DELIVERED).disposition == received.disposition);
                    assert(!pipeline.outbox.count && !transport.pending && send_calls == 1);
                } else if (IS("radio_ack") || IS("bad_auth") || IS("wrong_message") ||
                           IS("wrong_attempt") || IS("wrong_digest") || IS("nonterminal") ||
                           IS("unknown_disposition") || IS("oversize_receipt") || IS("null_receipt") ||
                           IS("empty_receipt")) {
                    const char *raw = "V"; size_t len = 1;
                    if (IS("radio_ack")) raw = "R";
                    if (IS("bad_auth")) verify_failed = true;
                    if (IS("wrong_message")) ++received.token.message_id;
                    if (IS("wrong_attempt")) ++received.token.attempt_no;
                    if (IS("wrong_digest")) received.wire_sha256[0] ^= 1;
                    if (IS("nonterminal")) received.disposition = C4_GATEWAY_NO_DISPOSITION;
                    if (IS("unknown_disposition")) received.disposition = (c4_gateway_disposition)99;
                    if (IS("oversize_receipt")) {raw = "123456789"; len = 9;}
                    if (IS("null_receipt")) raw = NULL;
                    if (IS("empty_receipt")) len = 0;
                    ack(raw, len, C4_TRANSPORT_RECEIPT_IGNORED);
                    assert(pipeline.outbox.count == (IS("wrong_digest") ? 2u : 1u));
                    assert(transport.pending && send_calls == 1);
                    if (IS("oversize_receipt") || IS("null_receipt") || IS("empty_receipt"))
                        assert(!verify_calls);
                    received = first; verify_failed = false;
                    ack("V", 1, C4_TRANSPORT_DELIVERED);
                } else if (IS("duplicate") || IS("next_packet")) {
                    ack("V", 1, C4_TRANSPORT_DELIVERED);
                    if (IS("next_packet")) {
                        assert(poll(C4_TRANSPORT_SENT).token.message_id == 2);
                        assert(!memcmp(sent_bytes, "P2", 2));
                        const c4_authenticated_receipt second = received;
                        received = first;
                        ack("V", 1, C4_TRANSPORT_RECEIPT_IGNORED);
                        assert(pipeline.outbox.count == 1);
                        received = second;
                        ack("V", 1, C4_TRANSPORT_DELIVERED);
                    } else {
                        ack("V", 1, C4_TRANSPORT_RECEIPT_IGNORED);
                        assert(verify_calls == 1);
                    }
                } else if (IS("retry_timeout") || IS("late_receipt") || IS("retry_limit") ||
                           IS("expires") || IS("slow_verify")) {
                    assert(poll(C4_TRANSPORT_WAIT_ACK).outbox_status == C4_OUTBOX_WAIT_ACK);
                    if (IS("slow_verify")) verify_clock_shift = 10;
                    else clock_value = IS("expires") ? 14 : 20;
                    ack("V", 1, C4_TRANSPORT_RECEIPT_IGNORED);
                    assert(pipeline.outbox.count == 1 && transport.pending);
                    verify_clock_shift = 0;
                    if (IS("retry_limit") || IS("expires")) {
                        c4_transport_report r = poll(C4_TRANSPORT_DROPPED);
                        assert(r.outbox_status == (IS("expires") ? C4_OUTBOX_DROPPED_EXPIRED :
                                                   C4_OUTBOX_DROPPED_RETRY_LIMIT));
                        assert(!pipeline.outbox.count && !transport.pending);
                    } else {
                        poll(C4_TRANSPORT_WAIT_RETRY);
                        clock_value = 24; poll(C4_TRANSPORT_WAIT_RETRY);
                        clock_value = 25;
                        assert(poll(C4_TRANSPORT_SENT).token.attempt_no == 2 && send_calls == 2);
                        assert(!memcmp(sent_bytes, "P1", 2));
                        const c4_authenticated_receipt retry = received;
                        received = first;
                        ack("V", 1, C4_TRANSPORT_RECEIPT_IGNORED);
                        received = retry;
                        ack("V", 1, C4_TRANSPORT_DELIVERED);
                    }
                } else if (IS("ack_clock_failure") || IS("ack_clock_regression")) {
                    clock_failed = IS("ack_clock_failure");
                    if (IS("ack_clock_regression")) clock_value = 9;
                    ack("V", 1, IS("ack_clock_failure") ? C4_TRANSPORT_CLOCK_FAILED :
                        C4_TRANSPORT_QUEUE_ERROR);
                    assert(pipeline.outbox.count == 1 && transport.pending);
                    clock_failed = false; clock_value = 11;
                    ack("V", 1, C4_TRANSPORT_DELIVERED);
                } else return 2;
                assert(runtime.session.next_sequence == sequence);
            }
        }
    }
    puts("PASS");
    return 0;
}
