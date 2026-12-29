/* GeoNex C4 sensor node application — ESP-IDF integration skeleton.
 *
 * Wires every portable security module into one device boot:
 *   NVS certificate store -> c4_node_boot (provision restore, secure
 *   session, sensor pipeline, GNXOBX01 snapshot restore over NVS,
 *   receipt trust, transport) -> periodic SNTP-gated sample submit ->
 *   transport poll.
 *
 * EXPLICITLY PENDING (do not claim otherwise):
 * - Real sensor drivers: samples below are SIMULATED placeholders.
 * - Radio driver: node_radio_tx/rx are stubs returning false, so the
 *   GNXLR01 fragmenter runs but no bytes reach the air. Uplink packets
 *   queue and retry per outbox policy; downlink reassembly idles.
 *   Step 25 provides the portable link layer (c4_lora); the SX127x/
 *   SX126x driver and gateway hardware remain pending.
 * - Provisioning channel: device policy (key id, pin, ids) and the
 *   trusted gateway receipt key set are compile-time placeholders.
 *   With placeholder values boot restore fails closed and the node
 *   idles; nothing is signed or sent.
 * - Radio RX path: when the link exists, raw receipt bytes must be
 *   passed to c4_node_receive (see the hook in the main loop).
 */
#include "c4_lora.h"
#include "c4_node.h"
#include "c4_esp_idf_certificate_store.h"
#include "c4_esp_idf_outbox_store.h"
#include "c4_esp_idf_port.h"

#include <esp_heap_caps.h>
#include <esp_log.h>
#include <esp_sntp.h>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <nvs.h>
#include <string.h>
#include <time.h>

static const char *TAG = "c4_node";

/* ---- Provisioning placeholders (Step 26 defines the real channel) ---- */
#define NODE_DEVICE_ID "DEV-UNPROVISIONED"
#define NODE_ZONE_ID "Z01"
#define NODE_KEY_ID ((psa_key_id_t)0x40000001u)
/* SHA-256 pin of the issued device certificate; all-zero = unprovisioned. */
#define NODE_CERT_PIN_HEX \
    "0000000000000000000000000000000000000000000000000000000000000000"
/* Trusted gateway receipt verify keys; 0 = transport disabled (queue only). */
#define NODE_RECEIPT_KEY_COUNT 0u

/* ---- Storage layout ---- */
#define NODE_NVS_CERT_NS "c4cert"
#define NODE_NVS_SNAP_NS "c4snap"

/* ---- Buffers (static, alive for the boot) ---- */
static uint8_t cert_scratch[C4_MAX_CERTIFICATE_DER_BYTES];
static uint8_t queue_storage[2u * 2048u];
static uint8_t canonical[C4_MAX_CANONICAL_BYTES];
static char wire_scratch[2049];
/* 140 KiB snapshot scratch is heap-allocated at boot: it would not fit
 * in the dram0_0_seg static region alongside the other buffers. */
static uint8_t *snapshot_scratch;
static uint8_t tx_buffer[2048];
static uint8_t trust_pubs[C4_RECEIPT_MAX_TRUSTED_KEYS][65];
static c4_string trust_key_ids[C4_RECEIPT_MAX_TRUSTED_KEYS];
static c4_certificate_policy policy;
static c4_node node;
static c4_nvs_certificate_context cert_ctx;
static c4_nvs_outbox_context snap_ctx;
static c4_certificate_store cert_store;
static c4_outbox_store snap_store;

static bool hex_nibble(char c, uint8_t *out)
{
    if (c >= '0' && c <= '9') { *out = (uint8_t)(c - '0'); return true; }
    if (c >= 'a' && c <= 'f') { *out = (uint8_t)(c - 'a' + 10); return true; }
    if (c >= 'A' && c <= 'F') { *out = (uint8_t)(c - 'A' + 10); return true; }
    return false;
}

static bool pin_from_hex(const char *hex, uint8_t pin[C4_SHA256_BYTES])
{
    if (strlen(hex) != 2u * C4_SHA256_BYTES) return false;
    for (size_t i = 0; i < C4_SHA256_BYTES; ++i) {
        uint8_t hi, lo;
        if (!hex_nibble(hex[2u * i], &hi) || !hex_nibble(hex[2u * i + 1u], &lo))
            return false;
        pin[i] = (uint8_t)((hi << 4) | lo);
    }
    return true;
}

/* ---- GNXLR01 link adapter state ----
 * Uplink: c4_node send port -> fragmenter -> radio tx (stub).
 * Downlink: radio rx (stub) -> reassembler -> c4_node_receive. */
static uint8_t dl_slot_a[C4_RECEIPT_MAX_BYTES];
static uint8_t dl_slot_b[C4_RECEIPT_MAX_BYTES];
static c4_lora_reassembler dl_reasm;
static c4_lora_radio node_radio;

/* No radio driver yet (hardware pending). tx returning false makes
 * c4_lora_send fail -> link send returns false -> bounded outbox retry.
 * Returning true without a driver would silently drop fragments. */
static bool node_radio_tx(void *ctx, const uint8_t *frame, size_t length)
{
    (void)ctx; (void)frame; (void)length;
    return false;
}

static bool node_radio_rx(void *ctx, uint8_t *out, size_t capacity,
                          size_t *length)
{
    (void)ctx; (void)out; (void)capacity; (void)length;
    return false;
}

/* Link send port: fragment the complete signed envelope into GNXLR01
 * frames correlated by the outbox message_id and hand each frame to the
 * radio port. Retries reuse the same message_id so the gateway
 * reassembler resumes rather than duplicating state. */
static bool node_link_send(void *ctx, const uint8_t *bytes, size_t length,
                           c4_delivery_token token,
                           const uint8_t wire_sha256[C4_SHA256_BYTES])
{
    (void)ctx; (void)wire_sha256;
    c4_lora_fragmenter f;
    c4_lora_result rc = c4_lora_fragment_begin(
        &f, token.message_id, C4_LORA_DIR_UPLINK, bytes, length,
        C4_LORA_DEFAULT_PAYLOAD);
    if (rc != C4_LORA_OK) {
        ESP_LOGW(TAG, "fragment begin failed: %d", (int)rc);
        return false;
    }
    rc = c4_lora_send(&f, &node_radio);
    c4_lora_fragment_done(&f);
    if (rc != C4_LORA_OK) {
        ESP_LOGW(TAG, "link send failed: %d (%u bytes, msg %llu)",
                 (int)rc, (unsigned)length,
                 (unsigned long long)token.message_id);
        return false;
    }
    return true;
}

static void node_sntp_start(void)
{
    esp_sntp_setoperatingmode(SNTP_OPMODE_POLL);
    esp_sntp_setservername(0, "pool.ntp.org");
    esp_sntp_init();
}

static bool utc_synced(void)
{
    /* Unsynchronized ESP32 time() starts near the epoch; require a sane
     * post-2000 value before claiming clock_synchronized. */
    return (uint64_t)time(NULL) > 946684800u;
}

static void node_submit_sample(void)
{
    /* SIMULATED readings pending real sensor drivers (Step 25+). The
     * instance id marks them as simulated end-to-end. */
    static c4_measurement measures[1];
    measures[0] = (c4_measurement){
        .sensor_instance_id = C4_LITERAL("SIM-TILT-01"),
        .sensor_type = C4_LITERAL("tilt"),
        .value = {true, 0.25},
        .unit = C4_LITERAL("deg")
    };
    c4_telemetry_sample sample = {
        .clock_synchronized = true,
        .observed_at_ms = (int64_t)time(NULL) * 1000,
        .measurements = measures,
        .measurement_count = 1,
        .device_health = {.battery_voltage = {true, 4.05}}
    };
    c4_sensor_report report;
    c4_sensor_result rc = c4_node_submit(&node, &sample, &report);
    if (rc != C4_SENSOR_OK && rc != C4_SENSOR_QUEUED_EVICTED)
        ESP_LOGW(TAG, "sample submit failed: %d (session %d outbox %d)",
                 (int)rc, (int)report.session_status,
                 (int)report.outbox_status);
}

void app_main(void)
{
    policy = (c4_certificate_policy){
        .key_id = NODE_KEY_ID,
        .device_id = C4_LITERAL(NODE_DEVICE_ID),
        .zone_id = C4_LITERAL(NODE_ZONE_ID),
        .storage_ready = true
    };
    if (!pin_from_hex(NODE_CERT_PIN_HEX, policy.expected_sha256)) {
        ESP_LOGE(TAG, "invalid certificate pin configuration");
        return;
    }

    nvs_handle_t cert_handle = 0, snap_handle = 0;
    bool stores_ok =
        nvs_open(NODE_NVS_CERT_NS, NVS_READONLY, &cert_handle) == ESP_OK &&
        nvs_open(NODE_NVS_SNAP_NS, NVS_READWRITE, &snap_handle) == ESP_OK;
    if (stores_ok) {
        c4_nvs_certificate_store_init(cert_handle, &cert_ctx, &cert_store);
        c4_nvs_outbox_store_init(snap_handle, &snap_ctx, &snap_store);
    }

    snapshot_scratch = heap_caps_malloc(C4_OUTBOX_SNAPSHOT_MAX_BYTES,
                                        MALLOC_CAP_8BIT);
    if (!snapshot_scratch)
        ESP_LOGW(TAG, "snapshot scratch alloc failed; queue is volatile");

    c4_node_config cfg = {0};
    cfg.now_ms = c4_esp_idf_now_ms;
    cfg.cert_store = stores_ok ? &cert_store : NULL;
    cfg.policy = &policy;
    cfg.entropy_ready = true;
    cfg.cert_scratch = cert_scratch;
    cfg.cert_scratch_capacity = sizeof(cert_scratch);
    cfg.queue_storage = queue_storage;
    cfg.queue_storage_size = sizeof(queue_storage);
    cfg.slot_count = 2;
    cfg.slot_capacity = sizeof(tx_buffer);
    cfg.outbox_config = (c4_outbox_config){
        .max_attempts = 6, .ack_timeout_ms = 30000,
        .retry_delay_ms = 5000, .max_residence_ms = 3600000
    };
    cfg.canonical_scratch = canonical;
    cfg.canonical_capacity = sizeof(canonical);
    cfg.wire_scratch = wire_scratch;
    cfg.wire_capacity = sizeof(wire_scratch);
    cfg.snapshot_store =
        (stores_ok && snapshot_scratch) ? &snap_store : NULL;
    cfg.snapshot_scratch = snapshot_scratch;
    cfg.snapshot_capacity = snapshot_scratch
        ? C4_OUTBOX_SNAPSHOT_MAX_BYTES : 0;
    cfg.transport_requested = NODE_RECEIPT_KEY_COUNT > 0u;
    cfg.tx_buffer = tx_buffer;
    cfg.tx_capacity = sizeof(tx_buffer);
    cfg.receipt_max_bytes = C4_RECEIPT_MAX_BYTES;
    cfg.send = node_link_send;
    cfg.gateway_public_raw = (const uint8_t (*)[65])trust_pubs;
    cfg.receipt_key_ids = trust_key_ids;
    cfg.receipt_key_count = NODE_RECEIPT_KEY_COUNT;
    cfg.receipt_issuer_id = C4_LITERAL("c4-backend");

    /* GNXLR01 downlink reassembly (receipts from the gateway). */
    c4_lora_slot_buf dl_slots[2] = {
        {dl_slot_a, sizeof(dl_slot_a)}, {dl_slot_b, sizeof(dl_slot_b)}
    };
    node_radio = (c4_lora_radio){NULL, node_radio_tx, node_radio_rx};
    c4_lora_reassembler_init(&dl_reasm, dl_slots, 2,
                             C4_LORA_DEFAULT_PAYLOAD, 30000u);

    c4_node_report report;
    c4_node_result rc = c4_node_boot(&node, &cfg, &report);
    ESP_LOGI(TAG, "boot: node=%d provision=%d snapshot=%d transport=%d attached=%d",
             (int)rc, (int)report.provision, (int)report.snapshot,
             (int)report.transport, report.transport_attached ? 1 : 0);
    if (stores_ok) {
        nvs_close(cert_handle);
        nvs_close(snap_handle);
    }
    if (rc != C4_NODE_OK) {
        ESP_LOGE(TAG, "node not ready; idling (unprovisioned or storage error)");
        for (;;) vTaskDelay(pdMS_TO_TICKS(10000));
    }

    node_sntp_start();
    const int64_t sample_period_ms = 60000;
    int64_t last_sample_ms = -sample_period_ms;
    for (;;) {
        c4_transport_report trep;
        c4_transport_result pr = c4_node_poll(&node, &trep);
        if (pr == C4_TRANSPORT_LOCAL_SEND_FAILED ||
            pr == C4_TRANSPORT_QUEUE_ERROR ||
            pr == C4_TRANSPORT_DROPPED)
            ESP_LOGW(TAG, "transport poll: %d outbox=%d", (int)pr,
                     (int)trep.outbox_status);
        /* GNXLR01 downlink: reassemble gateway->device frames, then
         * hand complete receipt bytes to the transport authenticator.
         * Radio rx is a stub until the driver lands, so this idles. */
        bool dl_complete = false;
        const uint8_t *dl_msg = NULL;
        size_t dl_len = 0;
        uint64_t dl_msg_id = 0;
        int64_t link_now_ms = (int64_t)esp_timer_get_time() / 1000;
        c4_lora_result lrc = c4_lora_poll_message(
            &dl_reasm, &node_radio, (uint64_t)link_now_ms,
            &dl_complete, &dl_msg, &dl_len, &dl_msg_id);
        if (dl_complete) {
            c4_transport_report drep;
            c4_transport_result drc =
                c4_node_receive(&node, dl_msg, dl_len, &drep);
            c4_lora_reassembler_consume(&dl_reasm, dl_msg_id,
                                        C4_LORA_DIR_DOWNLINK);
            ESP_LOGI(TAG, "downlink receipt: transport=%d", (int)drc);
        } else if (lrc != C4_LORA_NO_MESSAGE && lrc != C4_LORA_OK) {
            ESP_LOGW(TAG, "downlink poll: %d", (int)lrc);
        }
        int64_t now_ms = (int64_t)esp_timer_get_time() / 1000;
        if (utc_synced() && now_ms - last_sample_ms >= sample_period_ms) {
            last_sample_ms = now_ms;
            node_submit_sample();
        }
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}
