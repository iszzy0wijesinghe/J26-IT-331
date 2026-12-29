/* Development-only harness: disposable test private scalar via stdin. */
#include "c4_outbox_wire.h"

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int nibble(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}

static bool unhex(const char *s, uint8_t *out, size_t cap, size_t *len)
{
    const size_t n = strlen(s);
    if (n % 2u || n / 2u > cap) return false;
    for (size_t i = 0; i < n / 2u; ++i) {
        const int hi = nibble(s[2u * i]), lo = nibble(s[2u * i + 1u]);
        if (hi < 0 || lo < 0) return false;
        out[i] = (uint8_t)((hi << 4) | lo);
    }
    *len = n / 2u;
    return true;
}

static c4_string as_text(const char *s) { return (c4_string){s, strlen(s)}; }

static uint8_t canonical[C4_MAX_CANONICAL_BYTES];
static char wire_scratch[C4_MAX_ENVELOPE_BYTES + 1u];
static uint8_t storage[2u * C4_MAX_ENVELOPE_BYTES];
static uint8_t tx[C4_MAX_ENVELOPE_BYTES];

static c4_enqueue_receipt prepare(c4_outbox *box, c4_session *session,
                                  const c4_bound_identity *identity,
                                  const c4_telemetry_sample *sample, uint64_t now,
                                  c4_outbox_result expected, c4_session_result expected_session)
{
    c4_enqueue_receipt receipt = {999u, 999u};
    c4_session_result session_status = C4_SESSION_OK;
    c4_outbox_result status = c4_outbox_prepare_sample(
        box, session, identity, sample, now, canonical, sizeof(canonical),
        wire_scratch, sizeof(wire_scratch), &receipt, &session_status);
    assert(status == expected);
    assert(session_status == expected_session);
    assert(wire_scratch[0] == '\0');
    if (expected == C4_OUTBOX_OK || expected == C4_OUTBOX_ENQUEUED_EVICTED)
        assert(receipt.message_id);
    else assert(!receipt.message_id && !receipt.evicted_message_id);
    return receipt;
}

static c4_outbox_action send_packet(c4_outbox *box, uint64_t now)
{
    c4_outbox_action action;
    assert(c4_outbox_next(box, now, tx, sizeof(tx), &action) == C4_OUTBOX_READY);
    assert(action.length && action.length <= sizeof(tx));
    /* Encode the actual transport bytes for Python verification. No secrets. */
    for (size_t i = 0; i < action.length; ++i) printf("%02x", (unsigned)tx[i]);
    putchar('\n');
    memset(tx, 0xde, sizeof(tx)); /* ensure retries cannot depend on TX memory */
    return action;
}

static void confirmed(c4_outbox *box, uint64_t now, c4_outbox_action action)
{
    assert(c4_outbox_finish(box, now, action.token, C4_DELIVERY_CONFIRMED) == C4_OUTBOX_DELIVERED);
}

int main(int argc, char **argv)
{
    if (argc != 7) return 1;
    const char *mode = argv[1];
    uint8_t cert[C4_MAX_CERTIFICATE_DER_BYTES], pin[C4_SHA256_BYTES], scalar[32];
    size_t cert_len = 0, pin_len = 0, scalar_len = 0;
    char line[68];
    if (!unhex(argv[2], cert, sizeof(cert), &cert_len) ||
        !unhex(argv[3], pin, sizeof(pin), &pin_len) || pin_len != sizeof(pin) ||
        !fgets(line, sizeof(line), stdin)) return 2;
    line[strcspn(line, "\r\n")] = '\0';
    if (!unhex(line, scalar, sizeof(scalar), &scalar_len) || scalar_len != sizeof(scalar)) return 2;
    assert(psa_crypto_init() == PSA_SUCCESS);
    psa_key_attributes_t attrs = PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_type(&attrs, PSA_KEY_TYPE_ECC_KEY_PAIR(PSA_ECC_FAMILY_SECP_R1));
    psa_set_key_bits(&attrs, 256u);
    psa_set_key_algorithm(&attrs, PSA_ALG_ECDSA(PSA_ALG_SHA_256));
    psa_set_key_usage_flags(&attrs, PSA_KEY_USAGE_SIGN_HASH);
    psa_key_id_t key = 0;
    psa_status_t crypto_status = psa_import_key(&attrs, scalar, scalar_len, &key);
    psa_reset_key_attributes(&attrs);
    memset(scalar, 0, sizeof(scalar)); memset(line, 0, sizeof(line));
    assert(crypto_status == PSA_SUCCESS);
    c4_bound_identity identity;
    assert(c4_identity_bind(key, as_text(argv[4]), as_text(argv[5]), cert, cert_len,
                            pin, &identity) == C4_IDENTITY_OK);
    c4_session session = {0};
    assert(c4_session_start_secure(&session, &identity) == C4_SESSION_OK);
    c4_measurement m = {.sensor_instance_id = C4_LITERAL("S1"),
                        .sensor_type = C4_LITERAL("tilt"), .value = {true, 0.25},
                        .unit = C4_LITERAL("deg")};
    c4_telemetry_sample sample = {.clock_synchronized = true,
                                .observed_at_ms = (int64_t)strtoll(argv[6], NULL, 10),
                                .measurements = &m, .measurement_count = 1};
    c4_outbox box = {0};
    const size_t slot_capacity = strcmp(mode, "small_slot") == 0 ? 64u : C4_MAX_ENVELOPE_BYTES;
    assert(c4_outbox_init(&box, storage, sizeof(storage), 2, slot_capacity,
                          (c4_outbox_config){2, 10, 5, 100}) == C4_OUTBOX_OK);
    if (!strcmp(mode, "small_slot")) {
        prepare(&box, &session, &identity, &sample, 0, C4_OUTBOX_PREPARE_FAILED,
                C4_SESSION_PACKET_FAILED);
        assert(!box.count && session.next_sequence == 2u && box.next_message_id == 1u);
    } else if (!strcmp(mode, "clock_regression") || !strcmp(mode, "bad_clock")) {
        prepare(&box, &session, &identity, &sample, 10, C4_OUTBOX_OK, C4_SESSION_OK);
        if (!strcmp(mode, "bad_clock")) {
            sample.clock_synchronized = false;
            prepare(&box, &session, &identity, &sample, 10, C4_OUTBOX_PREPARE_FAILED,
                    C4_SESSION_CLOCK_UNSYNCED);
        } else prepare(&box, &session, &identity, &sample, 9, C4_OUTBOX_CLOCK_REGRESSION,
                       C4_SESSION_INVALID);
        assert(box.count == 1u && session.next_sequence == 2u);
        confirmed(&box, 10, send_packet(&box, 10));
    } else if (!strcmp(mode, "expired")) {
        prepare(&box, &session, &identity, &sample, 0, C4_OUTBOX_OK, C4_SESSION_OK);
        c4_outbox_action drop;
        assert(c4_outbox_next(&box, 100, tx, sizeof(tx), &drop) == C4_OUTBOX_DROPPED_EXPIRED);
        assert(!drop.length && drop.token.message_id == 1u && !box.count);
        assert(session.next_sequence == 2u);
    } else {
        assert(prepare(&box, &session, &identity, &sample, 0, C4_OUTBOX_OK,
                       C4_SESSION_OK).message_id == 1u);
        m.value.value = 0.5;
        assert(prepare(&box, &session, &identity, &sample, 0, C4_OUTBOX_OK,
                       C4_SESSION_OK).message_id == 2u);
        if (!strcmp(mode, "retry")) {
            c4_outbox_action first = send_packet(&box, 0);
            assert(c4_outbox_finish(&box, 1, first.token, C4_DELIVERY_RETRYABLE_FAILURE)
                   == C4_OUTBOX_WAIT_RETRY);
            c4_outbox_action retry = send_packet(&box, 6);
            assert(retry.token.message_id == first.token.message_id && retry.token.attempt_no == 2u);
            confirmed(&box, 7, retry);
            confirmed(&box, 7, send_packet(&box, 7));
            assert(session.next_sequence == 3u);
        } else if (!strcmp(mode, "full_inflight")) {
            c4_outbox_action first = send_packet(&box, 0);
            m.value.value = 0.75;
            prepare(&box, &session, &identity, &sample, 1, C4_OUTBOX_FULL_IN_FLIGHT,
                    C4_SESSION_INVALID);
            assert(session.next_sequence == 3u && box.count == 2u);
            confirmed(&box, 1, first);
            prepare(&box, &session, &identity, &sample, 1, C4_OUTBOX_OK, C4_SESSION_OK);
            confirmed(&box, 1, send_packet(&box, 1));
            confirmed(&box, 1, send_packet(&box, 1));
            assert(session.next_sequence == 4u);
        } else if (!strcmp(mode, "evict")) {
            m.value.value = 0.75;
            c4_enqueue_receipt r = prepare(&box, &session, &identity, &sample, 1,
                                           C4_OUTBOX_ENQUEUED_EVICTED, C4_SESSION_OK);
            assert(r.message_id == 3u && r.evicted_message_id == 1u);
            confirmed(&box, 1, send_packet(&box, 1));
            confirmed(&box, 1, send_packet(&box, 1));
            assert(session.next_sequence == 4u);
        } else if (!strcmp(mode, "bad_sample")) {
            m.value.present = false;
            prepare(&box, &session, &identity, &sample, 1, C4_OUTBOX_PREPARE_FAILED,
                    C4_SESSION_PACKET_FAILED);
            assert(box.count == 2u && box.next_message_id == 3u && session.next_sequence == 4u);
            confirmed(&box, 1, send_packet(&box, 1));
            m.value.present = true; m.value.value = 1.0;
            prepare(&box, &session, &identity, &sample, 1, C4_OUTBOX_OK, C4_SESSION_OK);
            confirmed(&box, 1, send_packet(&box, 1));
            confirmed(&box, 1, send_packet(&box, 1));
            assert(session.next_sequence == 5u);
        } else return 3;
    }
    assert(!box.count);
    c4_identity_clear(&identity);
    assert(psa_destroy_key(key) == PSA_SUCCESS);
    puts("PASS");
    return 0;
}
