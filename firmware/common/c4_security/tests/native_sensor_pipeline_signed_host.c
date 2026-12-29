/* Development-only harness: disposable test private scalar via stdin. */
#include "c4_sensor_pipeline.h"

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

static uint64_t monotonic;
static bool now_ms(uint64_t *out) { *out = monotonic; return true; }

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
    c4_provisioned_runtime runtime = {0};
    assert(c4_identity_bind(key, as_text(argv[4]), as_text(argv[5]), cert, cert_len,
                            pin, &runtime.identity) == C4_IDENTITY_OK);
    assert(c4_session_start_secure(&runtime.session, &runtime.identity) == C4_SESSION_OK);
    c4_measurement measures[] = {
        {.sensor_instance_id = C4_LITERAL("TILT-01"), .sensor_type = C4_LITERAL("tilt"),
         .value = {true, 0.25}, .unit = C4_LITERAL("deg")},
        {.sensor_instance_id = C4_LITERAL("SM-01"), .sensor_type = C4_LITERAL("soil_moisture"),
         .raw_value = {true, 1200.0}, .value = {true, 0.4}, .unit = C4_LITERAL("fraction"),
         .calibration_version = C4_LITERAL("bench-v1")}
    };
    c4_telemetry_sample sample = {.clock_synchronized = true,
        .observed_at_ms = (int64_t)strtoll(argv[6], NULL, 10),
        .measurements = measures, .measurement_count = 2,
        .device_health = {.battery_voltage = {true, 4.05}, .restart_count = {true, 3}}};
    const size_t slot_capacity = strcmp(mode, "small_slot") == 0 ? 64u : C4_MAX_ENVELOPE_BYTES;
    const c4_sensor_pipeline_config config = {
        .queue_storage = storage, .queue_storage_size = sizeof(storage),
        .slot_count = 2, .slot_capacity = slot_capacity,
        .outbox_config = {2, 10, 5, 100},
        .canonical_scratch = canonical, .canonical_capacity = sizeof(canonical),
        .wire_scratch = wire_scratch, .wire_capacity = sizeof(wire_scratch),
        .now_ms = now_ms
    };
    c4_sensor_pipeline pipeline = {0};
    assert(c4_sensor_pipeline_init(&pipeline, &runtime, &config) == C4_SENSOR_OK);
    c4_sensor_report report;
    monotonic = 0;
    if (!strcmp(mode, "small_slot")) {
        assert(c4_sensor_pipeline_submit(&pipeline, &sample, &report) == C4_SENSOR_SAMPLE_FAILED);
        assert(report.session_status == C4_SESSION_PACKET_FAILED);
        assert(!report.receipt.message_id && !pipeline.outbox.count && wire_scratch[0] == '\0');
    } else if (!strcmp(mode, "mixed")) {
        assert(c4_sensor_pipeline_submit(&pipeline, &sample, &report) == C4_SENSOR_OK);
        assert(report.receipt.message_id == 1u && runtime.session.next_sequence == 2u);
        measures[0].value.value = 0.5; /* source buffer changed after enqueue */
        assert(c4_sensor_pipeline_submit(&pipeline, &sample, &report) == C4_SENSOR_OK);
        assert(report.receipt.message_id == 2u && runtime.session.next_sequence == 3u);
        assert(wire_scratch[0] == '\0');
        c4_outbox_action first = send_packet(&pipeline.outbox, 0);
        assert(c4_outbox_finish(&pipeline.outbox, 1, first.token, C4_DELIVERY_RETRYABLE_FAILURE)
               == C4_OUTBOX_WAIT_RETRY);
        c4_outbox_action retry = send_packet(&pipeline.outbox, 6);
        assert(retry.token.message_id == first.token.message_id && retry.token.attempt_no == 2u);
        confirmed(&pipeline.outbox, 7, retry);
        confirmed(&pipeline.outbox, 7, send_packet(&pipeline.outbox, 7));
        assert(runtime.session.next_sequence == 3u);
    } else if (!strcmp(mode, "bad_sample")) {
        assert(c4_sensor_pipeline_submit(&pipeline, &sample, &report) == C4_SENSOR_OK);
        assert(report.receipt.message_id == 1u);
        measures[1].value.present = false;
        measures[1].raw_value.present = false;
        assert(c4_sensor_pipeline_submit(&pipeline, &sample, &report) == C4_SENSOR_SAMPLE_FAILED);
        assert(report.session_status == C4_SESSION_PACKET_FAILED && !report.receipt.message_id);
        assert(pipeline.outbox.count == 1u && runtime.session.next_sequence == 3u);
        confirmed(&pipeline.outbox, 1, send_packet(&pipeline.outbox, 1));
    } else return 3;
    assert(!pipeline.outbox.count);
    c4_identity_clear(&runtime.identity);
    assert(psa_destroy_key(key) == PSA_SUCCESS);
    puts("PASS");
    return 0;
}
