#include "c4_transport.h"

#include <string.h>

static bool pipeline_ready(const c4_sensor_pipeline *p)
{
    return p && p->initialized && p->outbox.initialized && p->now_ms &&
        p->runtime && p->runtime->identity.bound && p->runtime->session.active &&
        c4_session_matches(&p->runtime->session,
            (c4_string){p->runtime->identity.device_id, p->runtime->identity.device_id_len},
            (c4_string){p->runtime->identity.zone_id, p->runtime->identity.zone_id_len});
    /* An exhausted session may drain packets already signed before exhaustion. */
}

static bool ready(const c4_transport *t)
{
    return t && t->initialized && pipeline_ready(t->pipeline) &&
        t->pipeline->transport_attached &&
        memcmp(t->boot_id, t->pipeline->runtime->session.boot_id, sizeof(t->boot_id)) == 0;
}

static void clear_pending(c4_transport *t)
{
    t->pending = false;
    memset(&t->pending_token, 0, sizeof(t->pending_token));
    memset(t->pending_sha256, 0, sizeof(t->pending_sha256));
}

static void reset_report(c4_transport_report *r)
{
    memset(r, 0, sizeof(*r));
    r->outbox_status = C4_OUTBOX_INVALID;
}

static bool same_token(c4_delivery_token a, c4_delivery_token b)
{
    return a.message_id == b.message_id && a.attempt_no == b.attempt_no;
}

static bool terminal(c4_gateway_disposition d)
{
    return d == C4_GATEWAY_ACCEPT || d == C4_GATEWAY_QUARANTINE || d == C4_GATEWAY_REJECT;
}

c4_transport_result c4_transport_init(c4_transport *t,
    c4_sensor_pipeline *p, const c4_transport_config *cfg)
{
    if (!t || !cfg || t->initialized || (p && p->transport_attached))
        return C4_TRANSPORT_INVALID;
    if (!pipeline_ready(p)) return C4_TRANSPORT_NOT_READY;
    if (!cfg->tx_buffer || !p->outbox.slot_capacity ||
        cfg->tx_capacity < p->outbox.slot_capacity || !cfg->receipt_max_bytes ||
        cfg->receipt_max_bytes > C4_MAX_ENVELOPE_BYTES || !cfg->send || !cfg->verify_receipt)
        return C4_TRANSPORT_INVALID;
    /* No in-flight attempt may be taken over by a new adapter. Queued
     * entries with preserved attempt counts (e.g. restored from a durable
     * snapshot after reboot) are safe to adopt: they have no pending
     * callback, and receipt correlation still requires a fresh SENT. */
    if (p->outbox.count && p->outbox.head < p->outbox.slot_count &&
        p->outbox.slots[p->outbox.head].in_flight)
        return C4_TRANSPORT_INVALID;
    t->pipeline = p;
    t->config = *cfg;
    memcpy(t->boot_id, p->runtime->session.boot_id, sizeof(t->boot_id));
    clear_pending(t);
    p->transport_attached = true;
    t->initialized = true;
    return C4_TRANSPORT_OK;
}

static c4_transport_result retry_local(c4_transport *t,
    c4_transport_report *r, c4_transport_result reason)
{
    uint64_t now;
    clear_pending(t);
    /* The driver/hash operation may take time. Do not use the old timestamp.
     * If the clock fails, leave the attempt to the outbox timeout machinery. */
    if (!t->pipeline->now_ms(&now)) return C4_TRANSPORT_CLOCK_FAILED;
    r->outbox_status = c4_outbox_finish(&t->pipeline->outbox, now, r->token,
                                        C4_DELIVERY_RETRYABLE_FAILURE);
    if (r->outbox_status == C4_OUTBOX_WAIT_RETRY ||
        r->outbox_status == C4_OUTBOX_DROPPED_RETRY_LIMIT ||
        r->outbox_status == C4_OUTBOX_STALE_CONFIRMATION)
        return reason; /* inspect outbox_status for retry/drop/late result */
    return C4_TRANSPORT_QUEUE_ERROR;
}

c4_transport_result c4_transport_poll(c4_transport *t, c4_transport_report *r)
{
    if (!r) return C4_TRANSPORT_INVALID;
    reset_report(r);
    if (!ready(t)) return C4_TRANSPORT_NOT_READY;
    uint64_t now;
    if (!t->pipeline->now_ms(&now)) return C4_TRANSPORT_CLOCK_FAILED;
    c4_outbox_action action;
    r->outbox_status = c4_outbox_next(&t->pipeline->outbox, now, t->config.tx_buffer,
                                     t->config.tx_capacity, &action);
    r->token = action.token;
    switch (r->outbox_status) {
        case C4_OUTBOX_EMPTY:
            clear_pending(t);
            return C4_TRANSPORT_EMPTY;
        case C4_OUTBOX_WAIT_ACK:
            return C4_TRANSPORT_WAIT_ACK;
        case C4_OUTBOX_WAIT_RETRY:
            clear_pending(t);
            return C4_TRANSPORT_WAIT_RETRY;
        case C4_OUTBOX_DROPPED_EXPIRED:
        case C4_OUTBOX_DROPPED_RETRY_LIMIT:
            clear_pending(t);
            return C4_TRANSPORT_DROPPED;
        case C4_OUTBOX_READY:
            break;
        default:
            return C4_TRANSPORT_QUEUE_ERROR;
    }
    clear_pending(t);
    uint8_t digest[C4_SHA256_BYTES];
    if (c4_crypto_sha256(t->config.tx_buffer, action.length, digest) != PSA_SUCCESS)
        return retry_local(t, r, C4_TRANSPORT_HASH_FAILED);
    /* Avoid beginning a send after the attempt became stale while hashing.
     * No raw outbox completion here: polling handles expiry/backoff. */
    if (!t->pipeline->now_ms(&now)) return C4_TRANSPORT_CLOCK_FAILED;
    const c4_outbox *q = &t->pipeline->outbox;
    const c4_outbox_slot *s = &q->slots[q->head];
    if (now < q->last_now_ms) {
        r->outbox_status = C4_OUTBOX_CLOCK_REGRESSION;
        return C4_TRANSPORT_QUEUE_ERROR;
    }
    if (now - s->attempt_started_ms >= q->config.ack_timeout_ms ||
        now - s->enqueued_ms >= q->config.max_residence_ms) {
        r->outbox_status = C4_OUTBOX_STALE_CONFIRMATION;
        return C4_TRANSPORT_LOCAL_SEND_FAILED;
    }
    if (!t->config.send(t->config.context, t->config.tx_buffer, action.length,
                        action.token, digest))
        return retry_local(t, r, C4_TRANSPORT_LOCAL_SEND_FAILED);
    t->pending_token = action.token;
    memcpy(t->pending_sha256, digest, sizeof(digest));
    t->pending = true;
    r->sent_length = action.length;
    return C4_TRANSPORT_SENT;
}

c4_transport_result c4_transport_receive(c4_transport *t, const uint8_t *bytes,
    size_t length, c4_transport_report *r)
{
    if (!r) return C4_TRANSPORT_INVALID;
    reset_report(r);
    if (!ready(t)) return C4_TRANSPORT_NOT_READY;
    if (!bytes || !length || length > t->config.receipt_max_bytes || !t->pending)
        return C4_TRANSPORT_RECEIPT_IGNORED;
    c4_authenticated_receipt actual = {0};
    if (!t->config.verify_receipt(t->config.context, bytes, length, &actual) ||
        !terminal(actual.disposition) || !same_token(actual.token, t->pending_token) ||
        memcmp(actual.wire_sha256, t->pending_sha256, sizeof(actual.wire_sha256)) != 0)
        return C4_TRANSPORT_RECEIPT_IGNORED;
    uint64_t now;
    if (!t->pipeline->now_ms(&now)) return C4_TRANSPORT_CLOCK_FAILED;
    r->token = actual.token;
    r->outbox_status = c4_outbox_finish(&t->pipeline->outbox, now, actual.token,
                                        C4_DELIVERY_CONFIRMED);
    if (r->outbox_status == C4_OUTBOX_DELIVERED) {
        clear_pending(t);
        r->disposition = actual.disposition;
        return C4_TRANSPORT_DELIVERED;
    }
    if (r->outbox_status == C4_OUTBOX_STALE_CONFIRMATION)
        return C4_TRANSPORT_RECEIPT_IGNORED;
    return C4_TRANSPORT_QUEUE_ERROR;
}
