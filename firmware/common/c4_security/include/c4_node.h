#ifndef GEONEX_C4_NODE_H
#define GEONEX_C4_NODE_H

#include "c4_outbox_persist.h"
#include "c4_provisioning.h"
#include "c4_receipt.h"
#include "c4_sensor_pipeline.h"
#include "c4_transport.h"

/*
 * C4 device node runtime: connects the existing security modules into
 * one serialized boot/tick orchestration:
 *
 *   trusted certificate store + policy
 *     -> c4_provision_restore (identity + secure boot session)
 *     -> c4_sensor_pipeline_init (signed outbox)
 *     -> c4_outbox_load        (optional GNXOBX01 durable snapshot)
 *     -> c4_receipt_auth_init  (trusted gateway receipt keys)
 *     -> c4_transport_init     (link send + receipt verify ports)
 *
 * This module owns NO buffers, keys or storage: every byte of state is
 * caller-provided and must outlive the node for the whole boot. It is a
 * portable composition layer — the ESP-IDF example binds NVS/ESP ports,
 * host tests bind in-memory ports; neither path weakens the modules.
 *
 * Degraded modes are explicit, never silent:
 * - No snapshot store: volatile queue only (previous behaviour).
 * - Snapshot read/parse failure: boot continues with an EMPTY queue;
 *   the failure is reported in c4_node_report.snapshot. Corrupt state
 *   is never partially restored.
 * - transport_requested without usable receipt trust/link: the node
 *   still queues signed packets (they expire per outbox policy) and
 *   report.transport explains why no adapter attached. Nothing is sent
 *   without an attached, receipt-verifying transport.
 *
 * Single serialized owner for the whole node, same as its members.
 */

typedef struct {
    /* Boot restore */
    c4_sensor_now_fn now_ms;
    const c4_certificate_store *cert_store;
    const c4_certificate_policy *policy;
    bool entropy_ready;
    uint8_t *cert_scratch;
    size_t cert_scratch_capacity;

    /* Sensor pipeline (mirrors c4_sensor_pipeline_config) */
    uint8_t *queue_storage;
    size_t queue_storage_size;
    size_t slot_count;
    size_t slot_capacity;
    c4_outbox_config outbox_config;
    uint8_t *canonical_scratch;
    size_t canonical_capacity;
    char *wire_scratch;
    size_t wire_capacity;

    /* Durable outbox snapshot; NULL store disables persistence. */
    const c4_outbox_store *snapshot_store;
    uint8_t *snapshot_scratch;
    size_t snapshot_capacity;

    /* Transport attachment. send/verify come from the caller's trusted
     * ports; receipt trust keys are the provisioned gateway verify set. */
    bool transport_requested;
    uint8_t *tx_buffer;
    size_t tx_capacity;
    size_t receipt_max_bytes;
    c4_link_send_fn send;
    void *link_context;
    const uint8_t (*gateway_public_raw)[65];
    const c4_string *receipt_key_ids;
    size_t receipt_key_count;
    c4_string receipt_issuer_id;
} c4_node_config;

typedef enum {
    C4_NODE_OK = 0,
    C4_NODE_INVALID,
    C4_NODE_NOT_READY,
    C4_NODE_CLOCK_FAILED
} c4_node_result;

typedef struct {
    c4_node_result result;
    c4_provision_result provision;   /* meaningful on NOT_READY */
    c4_outbox_persist_result snapshot; /* NOT_FOUND == fresh/empty queue */
    c4_transport_result transport;   /* meaningful only if requested */
    bool transport_attached;
} c4_node_report;

/* Zero-initialize once on genuine boot; do not copy/reset a live node.
 * All config pointers/buffers must stay valid for the boot. */
typedef struct {
    bool booted;
    bool transport_attached;
    bool snapshot_enabled;
    const c4_outbox_store *snapshot_store;
    uint8_t *snapshot_scratch;
    size_t snapshot_capacity;
    c4_provisioned_runtime runtime;
    c4_sensor_pipeline pipeline;
    c4_receipt_auth receipt_auth;
    c4_transport transport;
    c4_outbox_persist_result last_persist;
} c4_node;

/* Full boot sequence described above. Never generates keys, never
 * enrolls, never sends bytes. Snapshot/transport problems degrade
 * safely and are reported; only provisioning/pipeline/clock failures
 * abort the boot. */
c4_node_result c4_node_boot(c4_node *node, const c4_node_config *config,
                            c4_node_report *report);

/* Submit one NEW sensor sample through the secure pipeline, then persist
 * the queue membership change when a snapshot store is configured.
 * Same contract as c4_sensor_pipeline_submit. */
c4_sensor_result c4_node_submit(c4_node *node, const c4_telemetry_sample *sample,
                                c4_sensor_report *report);

/* Poll the attached transport once (send at most one queued packet).
 * Persists queue-state changes (retry scheduling, drops). */
c4_transport_result c4_node_poll(c4_node *node, c4_transport_report *report);

/* Deliver raw receipt bytes to the attached transport. Persists on
 * terminal delivery. */
c4_transport_result c4_node_receive(c4_node *node, const uint8_t *bytes,
                                   size_t length, c4_transport_report *report);

/* Explicit snapshot of the current queue. Returns INVALID when no
 * snapshot store was configured at boot. */
c4_outbox_persist_result c4_node_persist(c4_node *node);

/* Destroy receipt trust keys and clear the node. The runtime identity/
 * session are NOT cleared here; use the provisioning lifecycle for that. */
void c4_node_shutdown(c4_node *node);

#endif
