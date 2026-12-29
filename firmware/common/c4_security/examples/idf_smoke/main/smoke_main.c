/* Build/run check only, not operational firmware or a provisioned device.
 * Uses the public committed packet_vectors.json example, no private keys,
 * no generated keys, no radio, no trust decisions and no telemetry sends. */
#include "c4_esp_idf_port.h"
#include "c4_outbox_wire.h"
#include "c4_provisioning.h"
#include "c4_sensor_pipeline.h"
#include "c4_transport.h"
#ifdef ESP_PLATFORM
#include "c4_esp_idf_certificate_store.h"
#include "c4_esp_idf_startup.h"
#endif

#include <stdio.h>
#include <string.h>

/* Keep workspace away from the app_main stack. Single invocation/owner. */
static uint8_t canonical[512];
static char wire[1024];
static uint8_t storage[1024];
static c4_outbox queue;
static c4_session session;
static c4_bound_identity identity;
static c4_provisioned_runtime provisioned;
static c4_sensor_pipeline sensor_pipeline;
static uint8_t sensor_storage[64];
static uint8_t sensor_canonical[64];
static char sensor_wire[65];
static uint8_t cert_scratch[C4_MAX_CERTIFICATE_DER_BYTES];
static uint8_t csr[C4_CSR_MAX_DER_BYTES];

#ifndef ESP_PLATFORM
static unsigned store_reads;
static c4_store_result smoke_read(void *ctx, uint8_t *out, size_t cap, size_t *len)
{
    (void)ctx; (void)out; (void)cap; (void)len;
    ++store_reads;
    return C4_STORE_IO_ERROR;
}
static c4_store_result smoke_write(void *ctx, const uint8_t *der, size_t len)
{
    (void)ctx; (void)der; (void)len;
    ++store_reads;
    return C4_STORE_IO_ERROR;
}
#endif

static const uint8_t vector_sha256[C4_SHA256_BYTES] = {
    0x8d, 0x97, 0x9c, 0x25, 0x0f, 0x1b, 0x59, 0x36,
    0xb8, 0x04, 0x27, 0x0d, 0x6d, 0x8b, 0x43, 0x5a,
    0xf8, 0x28, 0x60, 0x53, 0x05, 0x09, 0xad, 0xc8,
    0xd7, 0xc2, 0x02, 0xcf, 0xaf, 0x36, 0xdd, 0x1d
};

int c4_idf_smoke_run(void)
{
    uint64_t now;
    if (!c4_esp_idf_now_ms(&now)) return 1;

    const c4_measurement measurements[] = {
        {
            .sensor_instance_id = C4_LITERAL("PIEZO-1"),
            .sensor_type = C4_LITERAL("piezometer"),
            .value = {true, 12.5},
            .unit = C4_LITERAL("kPa")
        },
        {
            .sensor_instance_id = C4_LITERAL("TILT-1"),
            .sensor_type = C4_LITERAL("tilt"),
            .value = {true, -0.35},
            .unit = C4_LITERAL("deg")
        }
    };
    const c4_signed_fields fields = {
        .packet_id = C4_LITERAL("INTEROP-VEC-0001"),
        .device_id = C4_LITERAL("Z01-PIPE-A-01"),
        .zone_id = C4_LITERAL("Z01"),
        .observed_at_ms = INT64_C(1797336000000),
        .boot_id = C4_LITERAL("boot-interop-0001"),
        .sequence_no = 1,
        .certificate_id = C4_LITERAL(
            "sha256:b0b36cc8fa0439382b85739093c6500675df739af70396267849a4b6d98c8568"),
        .measurements = measurements,
        .measurement_count = 2,
        .device_health = {
            .battery_voltage = {true, 4.05},
            .restart_count = {true, 3},
            .sensor_read_error = {true, false}
        }
    };
    size_t length = 0;
    if (c4_encode_signed_fields(&fields, canonical, sizeof(canonical), &length)
        != C4_ENCODE_OK || length != 289u) return 2;
    uint8_t digest[C4_SHA256_BYTES];
    if (c4_crypto_sha256(canonical, length, digest) != PSA_SUCCESS ||
        memcmp(digest, vector_sha256, sizeof(digest)) != 0) return 3;

    /* Explicitly unprovisioned: exercise full dependency chain without
     * supplying a key, inventing entropy, or claiming a signed packet. */
    if (c4_identity_bind(0, fields.device_id, fields.zone_id, NULL, 0, NULL,
                         &identity) != C4_IDENTITY_INVALID_ARGUMENT ||
        identity.bound) return 4;
    if (c4_session_start_secure(&session, &identity)
        != C4_SESSION_IDENTITY_MISMATCH || session.active) return 5;
    const c4_outbox_config config = {
        .max_attempts = 2,
        .ack_timeout_ms = 10,
        .retry_delay_ms = 5,
        .max_residence_ms = 100
    };
    if (c4_outbox_init(&queue, storage, sizeof(storage), 1, sizeof(storage), config)
        != C4_OUTBOX_OK) return 6;
    const c4_telemetry_sample sample = {
        .clock_synchronized = false,
        .observed_at_ms = fields.observed_at_ms,
        .measurements = measurements,
        .measurement_count = 2
    };
    c4_enqueue_receipt receipt;
    c4_session_result session_status;
    if (c4_outbox_prepare_sample(&queue, &session, &identity, &sample,
                                 now, canonical, sizeof(canonical), wire, sizeof(wire),
                                 &receipt, &session_status) != C4_OUTBOX_PREPARE_FAILED ||
        session_status != C4_SESSION_NOT_STARTED || receipt.message_id != 0 ||
        wire[0] != '\0') return 7;
    c4_outbox_action action;
    if (c4_outbox_next(&queue, now, NULL, 0, &action) != C4_OUTBOX_EMPTY ||
        action.length != 0) return 8;
    /* Link the real coordinator and target NVS adapter, but exercise only
     * denied/unready paths. No NVS handle is opened and no key is created. */
    c4_certificate_store cert_store;
#ifdef ESP_PLATFORM
    c4_nvs_certificate_context nvs_context;
    if (!c4_nvs_certificate_store_init(0, &nvs_context, &cert_store)) return 9;
#else
    cert_store = (c4_certificate_store){NULL, smoke_read, smoke_write};
#endif
    const c4_certificate_policy policy = {
        .key_id = 1, .device_id = C4_LITERAL("SMOKE-UNPROVISIONED"),
        .zone_id = C4_LITERAL("Z01"), .storage_ready = false
    };
    size_t csr_len = 123u;
    if (c4_provision_request(&cert_store, &policy, C4_PROVISION_NEW,
                             false, false, cert_scratch, sizeof(cert_scratch),
                             csr, sizeof(csr), &csr_len) != C4_PROVISION_NOT_AUTHORIZED ||
        csr_len != 0) return 10;
    if (c4_provision_restore(&cert_store, &policy, false, cert_scratch,
                             sizeof(cert_scratch), &provisioned) != C4_PROVISION_NOT_READY ||
        provisioned.identity.bound || provisioned.session.active) return 11;
    if (c4_provision_finish(&cert_store, &policy, false, false, NULL, 0,
                            cert_scratch, sizeof(cert_scratch), &provisioned)
            != C4_PROVISION_NOT_READY ||
        provisioned.identity.bound || provisioned.session.active) return 12;
#ifndef ESP_PLATFORM
    if (store_reads != 0u) return 13;
#else
    /* Target-only link and refusal checks: no partition initialized/opened. */
    const c4_esp_idf_startup_config startup = {
        .partition_label = "c4_cert", .namespace_name = "identity",
        .nvs_ready = false, .policy_authenticated = true, .entropy_ready = false,
        .policy = policy
    };
    if (c4_esp_idf_boot_restore(&startup, cert_scratch, sizeof(cert_scratch),
                                &provisioned) != C4_PROVISION_NOT_READY) return 14;
    if (c4_esp_idf_enroll_request(&startup, C4_PROVISION_NEW, false,
            cert_scratch, sizeof(cert_scratch), csr, sizeof(csr),
            &csr_len) != C4_PROVISION_NOT_AUTHORIZED || csr_len != 0) return 15;
    if (c4_esp_idf_enroll_finish(&startup, false, NULL, 0,
            cert_scratch, sizeof(cert_scratch), &provisioned) != C4_PROVISION_NOT_AUTHORIZED ||
        provisioned.identity.bound || provisioned.session.active) return 16;
#endif
    /* Still unprovisioned: do not initialize a queue or sign any readings. */
    const c4_sensor_pipeline_config sensor_config = {
        .queue_storage = sensor_storage, .queue_storage_size = sizeof(sensor_storage),
        .slot_count = 1, .slot_capacity = sizeof(sensor_storage),
        .outbox_config = config,
        .canonical_scratch = sensor_canonical,
        .canonical_capacity = sizeof(sensor_canonical),
        .wire_scratch = sensor_wire, .wire_capacity = sizeof(sensor_wire),
        .now_ms = c4_esp_idf_now_ms
    };
    c4_sensor_report report;
    if (c4_sensor_pipeline_init(&sensor_pipeline, &provisioned, &sensor_config)
            != C4_SENSOR_NOT_READY || sensor_pipeline.initialized) return 17;
    if (c4_sensor_pipeline_submit(&sensor_pipeline, &sample, &report)
            != C4_SENSOR_NOT_READY || report.receipt.message_id != 0) return 18;
    /* The unprovisioned smoke cannot start transport or send. */
    static c4_transport transport;
    static uint8_t transport_tx[64];
    const c4_transport_config link = {
        .tx_buffer = transport_tx, .tx_capacity = sizeof(transport_tx),
        .receipt_max_bytes = 64
    };
    c4_transport_report transport_report;
    const uint8_t dummy_receipt = 0;
    if (c4_transport_init(&transport, &sensor_pipeline, &link)
            != C4_TRANSPORT_NOT_READY || transport.initialized) return 19;
    if (c4_transport_poll(&transport, &transport_report)
            != C4_TRANSPORT_NOT_READY) return 20;
    if (c4_transport_receive(&transport, &dummy_receipt, 1, &transport_report)
            != C4_TRANSPORT_NOT_READY ||
        transport_report.disposition != C4_GATEWAY_NO_DISPOSITION) return 21;
    return 0;
}

void app_main(void)
{
    const int status = c4_idf_smoke_run();
    if (status == 0)
        puts("C4 BUILD SMOKE PASS: public vector and unprovisioned rejection only");
    else
        printf("C4 BUILD SMOKE FAIL: stage %d\n", status);
}
