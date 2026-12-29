#include "c4_sensor_pipeline.h"

#include <string.h>

static bool runtime_ready(const c4_provisioned_runtime *runtime)
{
    return runtime && runtime->identity.bound && runtime->session.active &&
        !runtime->session.exhausted &&
        c4_session_matches(&runtime->session,
            (c4_string){runtime->identity.device_id, runtime->identity.device_id_len},
            (c4_string){runtime->identity.zone_id, runtime->identity.zone_id_len});
}

c4_sensor_result c4_sensor_pipeline_init(c4_sensor_pipeline *pipeline,
    c4_provisioned_runtime *runtime, const c4_sensor_pipeline_config *config)
{
    if (!pipeline || !config || pipeline->initialized || pipeline->outbox.initialized)
        return C4_SENSOR_INVALID;
    if (!runtime_ready(runtime)) return C4_SENSOR_NOT_READY;
    if (!config->canonical_scratch || !config->canonical_capacity ||
        !config->wire_scratch || !config->slot_capacity ||
        config->slot_capacity > C4_MAX_ENVELOPE_BYTES ||
        config->wire_capacity <= config->slot_capacity || !config->now_ms)
        return C4_SENSOR_INVALID;
    if (c4_outbox_init(&pipeline->outbox, config->queue_storage,
                       config->queue_storage_size, config->slot_count,
                       config->slot_capacity, config->outbox_config) != C4_OUTBOX_OK)
        return C4_SENSOR_INVALID;
    pipeline->runtime = runtime;
    pipeline->canonical_scratch = config->canonical_scratch;
    pipeline->canonical_capacity = config->canonical_capacity;
    pipeline->wire_scratch = config->wire_scratch;
    pipeline->wire_capacity = config->wire_capacity;
    pipeline->wire_scratch[0] = '\0';
    pipeline->now_ms = config->now_ms;
    pipeline->initialized = true;
    return C4_SENSOR_OK;
}

c4_sensor_result c4_sensor_pipeline_submit(c4_sensor_pipeline *pipeline,
    const c4_telemetry_sample *sample, c4_sensor_report *report)
{
    if (!report) return C4_SENSOR_INVALID;
    memset(report, 0, sizeof(*report));
    report->outbox_status = C4_OUTBOX_INVALID;
    report->session_status = C4_SESSION_INVALID;
    if (!pipeline || !sample) return C4_SENSOR_INVALID;
    if (!pipeline->initialized || !runtime_ready(pipeline->runtime))
        return C4_SENSOR_NOT_READY;
    pipeline->wire_scratch[0] = '\0';
    if (sample->measurement_count > C4_MAX_MEASUREMENTS ||
        (sample->measurement_count && !sample->measurements))
        return C4_SENSOR_INVALID;
    if (!sample->clock_synchronized) {
        report->session_status = C4_SESSION_CLOCK_UNSYNCED;
        return C4_SENSOR_SAMPLE_FAILED;
    }
    uint64_t now = 0;
    if (!pipeline->now_ms(&now)) return C4_SENSOR_CLOCK_FAILED;
    report->outbox_status = c4_outbox_prepare_sample(
        &pipeline->outbox, &pipeline->runtime->session, &pipeline->runtime->identity,
        sample, now, pipeline->canonical_scratch, pipeline->canonical_capacity,
        pipeline->wire_scratch, pipeline->wire_capacity,
        &report->receipt, &report->session_status);
    if (report->outbox_status == C4_OUTBOX_OK) return C4_SENSOR_OK;
    if (report->outbox_status == C4_OUTBOX_ENQUEUED_EVICTED)
        return C4_SENSOR_QUEUED_EVICTED;
    if (report->outbox_status == C4_OUTBOX_PREPARE_FAILED)
        return C4_SENSOR_SAMPLE_FAILED;
    return C4_SENSOR_QUEUE_FAILED;
}
