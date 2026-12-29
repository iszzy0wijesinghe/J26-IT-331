#ifndef GEONEX_C4_SENSOR_PIPELINE_H
#define GEONEX_C4_SENSOR_PIPELINE_H

#include "c4_outbox_wire.h"
#include "c4_provisioning.h"

/* Monotonic milliseconds for this boot, not the UTC observation timestamp.
 * Trusted platform callback (ESP-IDF: c4_esp_idf_now_ms). */
typedef bool (*c4_sensor_now_fn)(uint64_t *now_ms);

typedef enum {
    C4_SENSOR_OK = 0,
    C4_SENSOR_QUEUED_EVICTED,
    C4_SENSOR_INVALID,
    C4_SENSOR_NOT_READY,
    C4_SENSOR_CLOCK_FAILED,
    C4_SENSOR_SAMPLE_FAILED,
    C4_SENSOR_QUEUE_FAILED
} c4_sensor_result;

typedef struct {
    c4_outbox_result outbox_status;
    c4_session_result session_status;
    c4_enqueue_receipt receipt;
} c4_sensor_report;

/* All backing storage is caller owned. Buffers, pipeline, runtime and sample
 * inputs must not overlap. Keep the config buffers alive for the whole boot.
 * Smaller deliberate canonical/slot limits can cause preparation failure;
 * never truncate a signed packet. No heap allocation. */
typedef struct {
    uint8_t *queue_storage;
    size_t queue_storage_size;
    size_t slot_count;
    size_t slot_capacity;
    c4_outbox_config outbox_config;
    uint8_t *canonical_scratch;
    size_t canonical_capacity;
    char *wire_scratch;
    size_t wire_capacity; /* contains slot_capacity + 1 including NUL */
    c4_sensor_now_fn now_ms;
} c4_sensor_pipeline_config;

/* Zero-initialize once on genuine boot; do not copy/reset a live pipeline.
 * One serialized owner for this pipeline AND the bound runtime, including
 * transport. The same runtime must not be used by another pipeline/signer.
 * Only read fields outside the API, except for the trusted transport adapter
 * operating on the existing outbox. No samples may bypass this entry point
 * through the raw outbox enqueue API. RAM-only; no recovery across resets. */
typedef struct {
    bool initialized;
    bool transport_attached; /* one serialized transport owner per boot */
    c4_provisioned_runtime *runtime;
    c4_outbox outbox;
    uint8_t *canonical_scratch;
    size_t canonical_capacity;
    char *wire_scratch;
    size_t wire_capacity;
    c4_sensor_now_fn now_ms;
} c4_sensor_pipeline;

/* After successful provisioning/restore. Does not generate a key, start a
 * session, reserve a sequence, send any bytes or reset a live queue. */
c4_sensor_result c4_sensor_pipeline_init(c4_sensor_pipeline *pipeline,
    c4_provisioned_runtime *runtime, const c4_sensor_pipeline_config *config);

/* One NEW sensor sample, not a retransmission. The sample provides UTC
 * capture time, sync status, measurements and health, never packet identity.
 * Returns OK/QUEUED_EVICTED only if the signed packet is queued. On eviction
 * report the exact evicted local message ID. No network send occurs here.
 * Other results are failure, not a partial success. Report reset on entry;
 * detailed session/outbox statuses meaningful when those layers were used.
 * Invalid/preflight samples consume no sequence; later encoding/signing
 * failure may consume a sequence. Never replay or reset the live sequence.
 * The caller must not send wire scratch; only outbox READY permits sending. */
c4_sensor_result c4_sensor_pipeline_submit(c4_sensor_pipeline *pipeline,
    const c4_telemetry_sample *sample, c4_sensor_report *report);

#endif
