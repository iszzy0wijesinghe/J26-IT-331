#include "c4_node.h"

#include <string.h>

static void reset_report(c4_node_report *r)
{
    if (!r) return;
    memset(r, 0, sizeof(*r));
    r->result = C4_NODE_INVALID;
    r->provision = C4_PROVISION_INVALID;
    r->snapshot = C4_OUTBOX_PERSIST_INVALID;
    r->transport = C4_TRANSPORT_INVALID;
}

static c4_outbox_persist_result persist_if_enabled(c4_node *node)
{
    if (!node || !node->snapshot_enabled)
        return C4_OUTBOX_PERSIST_OK;
    uint64_t now;
    if (!node->pipeline.now_ms(&now))
        return C4_OUTBOX_PERSIST_CLOCK_FAILED;
    node->last_persist = c4_outbox_save(&node->pipeline.outbox, now,
        node->snapshot_store, node->snapshot_scratch,
        node->snapshot_capacity);
    return node->last_persist;
}

c4_node_result c4_node_boot(c4_node *node, const c4_node_config *config,
                            c4_node_report *report)
{
    reset_report(report);
    if (!node || !config || node->booted || !config->now_ms ||
        !config->cert_store || !config->cert_store->read ||
        !config->policy || !config->cert_scratch ||
        !config->queue_storage || !config->queue_storage_size ||
        !config->canonical_scratch || !config->canonical_capacity ||
        !config->wire_scratch || !config->wire_capacity)
        return C4_NODE_INVALID;

    /* 1. Restore provisioned identity + start the secure boot session. */
    c4_provision_result provision = c4_provision_restore(config->cert_store,
        config->policy, config->entropy_ready, config->cert_scratch,
        config->cert_scratch_capacity, &node->runtime);
    report->provision = provision;
    if (provision != C4_PROVISION_OK)
        return C4_NODE_NOT_READY;

    /* 2. Initialize the signed-packet outbox pipeline. */
    const c4_sensor_pipeline_config pipeline_config = {
        .queue_storage = config->queue_storage,
        .queue_storage_size = config->queue_storage_size,
        .slot_count = config->slot_count,
        .slot_capacity = config->slot_capacity,
        .outbox_config = config->outbox_config,
        .canonical_scratch = config->canonical_scratch,
        .canonical_capacity = config->canonical_capacity,
        .wire_scratch = config->wire_scratch,
        .wire_capacity = config->wire_capacity,
        .now_ms = config->now_ms
    };
    if (c4_sensor_pipeline_init(&node->pipeline, &node->runtime,
                                &pipeline_config) != C4_SENSOR_OK)
        return C4_NODE_NOT_READY;

    /* 3. Optional durable snapshot restore. NOT_FOUND is a fresh queue;
     * every other failure leaves the (already empty) queue usable. */
    node->snapshot_enabled = config->snapshot_store &&
        config->snapshot_store->read && config->snapshot_store->write &&
        config->snapshot_store->erase && config->snapshot_scratch &&
        config->snapshot_capacity;
    node->snapshot_store = config->snapshot_store;
    node->snapshot_scratch = config->snapshot_scratch;
    node->snapshot_capacity = config->snapshot_capacity;
    if (node->snapshot_enabled) {
        uint64_t now;
        if (!config->now_ms(&now))
            return C4_NODE_CLOCK_FAILED;
        report->snapshot = c4_outbox_load(&node->pipeline.outbox, now,
            config->snapshot_store, config->snapshot_scratch,
            config->snapshot_capacity);
        node->last_persist = report->snapshot;
    } else {
        report->snapshot = C4_OUTBOX_PERSIST_NOT_FOUND;
    }

    /* 4. Optional transport: receipt trust + link ports. Any failure
     * leaves the node queue-only; report->transport explains why. */
    if (config->transport_requested) {
        c4_string device_id = {
            node->runtime.identity.device_id,
            node->runtime.identity.device_id_len
        };
        report->transport = c4_receipt_auth_init(&node->receipt_auth,
            config->gateway_public_raw, config->receipt_key_ids,
            config->receipt_key_count, config->receipt_issuer_id,
            device_id, &node->pipeline.outbox);
        if (report->transport == C4_TRANSPORT_OK) {
            const c4_transport_config link = {
                .tx_buffer = config->tx_buffer,
                .tx_capacity = config->tx_capacity,
                .receipt_max_bytes = config->receipt_max_bytes,
                .send = config->send,
                .verify_receipt = c4_receipt_auth_verify,
                .context = &node->receipt_auth
            };
            report->transport = c4_transport_init(&node->transport,
                &node->pipeline, &link);
        }
        node->transport_attached = report->transport == C4_TRANSPORT_OK;
        node->pipeline.transport_attached = node->transport_attached;
    } else {
        report->transport = C4_TRANSPORT_OK;
    }

    node->booted = true;
    report->transport_attached = node->transport_attached;
    report->result = C4_NODE_OK;
    return C4_NODE_OK;
}

c4_sensor_result c4_node_submit(c4_node *node, const c4_telemetry_sample *sample,
                                c4_sensor_report *report)
{
    if (!node || !node->booted || !report)
        return C4_SENSOR_INVALID;
    memset(report, 0, sizeof(*report));
    c4_sensor_result result =
        c4_sensor_pipeline_submit(&node->pipeline, sample, report);
    if (result == C4_SENSOR_OK || result == C4_SENSOR_QUEUED_EVICTED)
        persist_if_enabled(node);
    return result;
}

c4_transport_result c4_node_poll(c4_node *node, c4_transport_report *report)
{
    if (!node || !node->booted || !report)
        return C4_TRANSPORT_INVALID;
    memset(report, 0, sizeof(*report));
    if (!node->transport_attached)
        return C4_TRANSPORT_NOT_READY;
    c4_transport_result result = c4_transport_poll(&node->transport, report);
    if (result == C4_TRANSPORT_WAIT_RETRY || result == C4_TRANSPORT_DROPPED)
        persist_if_enabled(node);
    return result;
}

c4_transport_result c4_node_receive(c4_node *node, const uint8_t *bytes,
                                   size_t length, c4_transport_report *report)
{
    if (!node || !node->booted || !report)
        return C4_TRANSPORT_INVALID;
    memset(report, 0, sizeof(*report));
    if (!node->transport_attached)
        return C4_TRANSPORT_NOT_READY;
    c4_transport_result result =
        c4_transport_receive(&node->transport, bytes, length, report);
    if (result == C4_TRANSPORT_DELIVERED)
        persist_if_enabled(node);
    return result;
}

c4_outbox_persist_result c4_node_persist(c4_node *node)
{
    if (!node || !node->booted)
        return C4_OUTBOX_PERSIST_INVALID;
    return persist_if_enabled(node);
}

void c4_node_shutdown(c4_node *node)
{
    if (!node)
        return;
    if (node->receipt_auth.initialized)
        c4_receipt_auth_clear(&node->receipt_auth);
    memset(&node->transport, 0, sizeof(node->transport));
    node->booted = false;
    node->transport_attached = false;
    node->snapshot_enabled = false;
    node->last_persist = C4_OUTBOX_PERSIST_INVALID;
    /* runtime/pipeline left intact for the explicit provisioning
     * lifecycle; the PSA device key is never touched here. */
}
