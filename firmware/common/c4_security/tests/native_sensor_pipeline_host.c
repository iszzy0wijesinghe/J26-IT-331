/* Native lifecycle contract with fake wire preparation (not cryptography).
 * Real sensor pipeline, session, outbox and outbox-wire code is linked. */
#include "c4_sensor_pipeline.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static c4_sensor_pipeline pipeline;
static c4_provisioned_runtime runtime;
static uint8_t storage[128], canonical[128], tx[64];
static char wire[65];
static unsigned clock_calls, sign_calls;
static uint64_t clock_value = 10;
static bool clock_failed, sign_failed;

static bool now_ms(uint64_t *out)
{
    ++clock_calls;
    if (clock_failed) return false;
    *out = clock_value;
    return true;
}
static bool entropy(void *context, uint8_t *out, size_t len)
{
    (void)context;
    memset(out, 0x42, len); /* deterministic test only */
    return true;
}

c4_session_result c4_session_prepare_wire(
    c4_session *session, const c4_bound_identity *identity,
    const c4_telemetry_sample *sample, uint8_t *scratch, size_t scratch_capacity,
    char *out, size_t capacity, size_t *written)
{
    (void)scratch; (void)scratch_capacity;
    ++sign_calls;
    assert(identity->bound && session->active && sample->clock_synchronized);
    c4_packet_ticket ticket;
    assert(c4_session_reserve(session, &ticket) == C4_SESSION_OK);
    *written = 0;
    if (sign_failed || capacity < 3u) return C4_SESSION_PACKET_FAILED;
    out[0] = 'P';
    out[1] = (char)('0' + ticket.sequence_no);
    out[2] = '\0';
    *written = 2u;
    return C4_SESSION_OK;
}

static c4_sensor_pipeline_config config(void)
{
    return (c4_sensor_pipeline_config){
        .queue_storage = storage, .queue_storage_size = sizeof(storage),
        .slot_count = 2, .slot_capacity = 64, .outbox_config = {2, 10, 5, 100},
        .canonical_scratch = canonical, .canonical_capacity = sizeof(canonical),
        .wire_scratch = wire, .wire_capacity = sizeof(wire), .now_ms = now_ms
    };
}

#define IS(name) (strcmp(which, (name)) == 0)
#define NO_OP() assert(!clock_calls && !sign_calls && !pipeline.outbox.count && runtime.session.next_sequence == 1u)

static c4_sensor_report submit(c4_telemetry_sample *sample, c4_sensor_result expected)
{
    c4_sensor_report report;
    memset(&report, 0xa5, sizeof(report));
    assert(c4_sensor_pipeline_submit(&pipeline, sample, &report) == expected);
    if (expected != C4_SENSOR_OK && expected != C4_SENSOR_QUEUED_EVICTED)
        assert(!report.receipt.message_id && !report.receipt.evicted_message_id);
    assert(wire[0] == '\0');
    return report;
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    const char *which = argv[1];
    runtime.identity.bound = true;
    memcpy(runtime.identity.device_id, "DEV", 4);
    runtime.identity.device_id_len = 3;
    memcpy(runtime.identity.zone_id, "Z01", 4);
    runtime.identity.zone_id_len = 3;
    assert(c4_session_begin(&runtime.session, C4_LITERAL("DEV"), C4_LITERAL("Z01"),
                            entropy, NULL) == C4_SESSION_OK);
    c4_sensor_pipeline_config cfg = config();
    c4_measurement m = {.sensor_instance_id = C4_LITERAL("SM1"),
        .sensor_type = C4_LITERAL("soil_moisture"), .value = {true, 0.4},
        .unit = C4_LITERAL("fraction")};
    c4_telemetry_sample sample = {.clock_synchronized = true,
        .observed_at_ms = INT64_C(1797336000000), .measurements = &m, .measurement_count = 1};
    if (IS("unbound") || IS("inactive") || IS("exhausted") || IS("mismatch")) {
        if (IS("unbound")) runtime.identity.bound = false;
        if (IS("inactive")) runtime.session.active = false;
        if (IS("exhausted")) runtime.session.exhausted = true;
        if (IS("mismatch")) runtime.identity.zone_id[0] = 'X';
        assert(c4_sensor_pipeline_init(&pipeline, &runtime, &cfg) == C4_SENSOR_NOT_READY);
        assert(!pipeline.initialized);
        NO_OP();
    } else if (IS("null_clock") || IS("short_wire") || IS("short_storage") ||
               IS("null_canonical") || IS("bad_config") || IS("null_runtime")) {
        if (IS("null_clock")) cfg.now_ms = NULL;
        if (IS("short_wire")) cfg.wire_capacity = 64;
        if (IS("short_storage")) cfg.queue_storage_size = 127;
        if (IS("null_canonical")) cfg.canonical_scratch = NULL;
        if (IS("bad_config")) cfg.outbox_config.max_attempts = 0;
        assert(c4_sensor_pipeline_init(&pipeline, IS("null_runtime") ? NULL : &runtime,
                                       &cfg) == (IS("null_runtime") ? C4_SENSOR_NOT_READY : C4_SENSOR_INVALID));
        assert(!pipeline.initialized);
        NO_OP();
    } else if (IS("before_init")) {
        submit(&sample, C4_SENSOR_NOT_READY);
        NO_OP();
    } else {
        assert(c4_sensor_pipeline_init(&pipeline, &runtime, &cfg) == C4_SENSOR_OK);
        NO_OP();
        if (IS("null_sample")) {
            submit(NULL, C4_SENSOR_INVALID); NO_OP();
        } else if (IS("null_report")) {
            assert(c4_sensor_pipeline_submit(&pipeline, &sample, NULL) == C4_SENSOR_INVALID);
            NO_OP();
        } else if (IS("unsynced")) {
            sample.clock_synchronized = false;
            assert(submit(&sample, C4_SENSOR_SAMPLE_FAILED).session_status == C4_SESSION_CLOCK_UNSYNCED);
            NO_OP();
        } else if (IS("bad_count") || IS("missing_array")) {
            if (IS("bad_count")) sample.measurement_count = C4_MAX_MEASUREMENTS + 1u;
            if (IS("missing_array")) sample.measurements = NULL;
            submit(&sample, C4_SENSOR_INVALID); NO_OP();
        } else if (IS("clock_failed")) {
            clock_failed = true;
            submit(&sample, C4_SENSOR_CLOCK_FAILED);
            assert(clock_calls == 1 && !sign_calls && runtime.session.next_sequence == 1u);
        } else if (IS("cleared_runtime")) {
            runtime.identity.bound = false;
            submit(&sample, C4_SENSOR_NOT_READY); NO_OP();
        } else {
            assert(submit(&sample, C4_SENSOR_OK).receipt.message_id == 1);
            assert(runtime.session.next_sequence == 2 && clock_calls == 1 && sign_calls == 1);
            if (IS("reinit")) {
                assert(c4_sensor_pipeline_init(&pipeline, &runtime, &cfg) == C4_SENSOR_INVALID);
                assert(pipeline.outbox.count == 1 && runtime.session.next_sequence == 2);
            } else if (IS("clock_regression")) {
                clock_value = 9;
                assert(submit(&sample, C4_SENSOR_QUEUE_FAILED).outbox_status == C4_OUTBOX_CLOCK_REGRESSION);
                assert(pipeline.outbox.count == 1 && runtime.session.next_sequence == 2 && sign_calls == 1);
            } else if (IS("sign_failure")) {
                sign_failed = true;
                assert(submit(&sample, C4_SENSOR_SAMPLE_FAILED).session_status == C4_SESSION_PACKET_FAILED);
                assert(pipeline.outbox.count == 1 && runtime.session.next_sequence == 3 && sign_calls == 2);
            } else if (IS("evict") || IS("full_inflight")) {
                assert(submit(&sample, C4_SENSOR_OK).receipt.message_id == 2u);
                if (IS("evict")) {
                    c4_sensor_report r = submit(&sample, C4_SENSOR_QUEUED_EVICTED);
                    assert(r.receipt.message_id == 3u && r.receipt.evicted_message_id == 1u);
                    assert(runtime.session.next_sequence == 4u && pipeline.outbox.count == 2u);
                    c4_outbox_action action;
                    assert(c4_outbox_next(&pipeline.outbox, 10, tx, sizeof(tx), &action) == C4_OUTBOX_READY);
                    assert(action.token.message_id == 2u && action.length == 2u && tx[1] == '2');
                } else {
                    c4_outbox_action action;
                    assert(c4_outbox_next(&pipeline.outbox, 10, tx, sizeof(tx), &action) == C4_OUTBOX_READY);
                    assert(submit(&sample, C4_SENSOR_QUEUE_FAILED).outbox_status == C4_OUTBOX_FULL_IN_FLIGHT);
                    assert(pipeline.outbox.count == 2u && runtime.session.next_sequence == 3u && sign_calls == 2u);
                }
            } else if (IS("queued_copy")) {
                c4_outbox_action action;
                memset(wire, 'X', sizeof(wire));
                assert(c4_outbox_next(&pipeline.outbox, 10, tx, sizeof(tx), &action) == C4_OUTBOX_READY);
                assert(action.length == 2 && !memcmp(tx, "P1", 2));
            } else return 2;
        }
    }
    puts("PASS");
    return 0;
}
