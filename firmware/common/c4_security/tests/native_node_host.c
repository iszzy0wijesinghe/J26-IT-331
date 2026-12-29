/* Development-only harness for c4_node: the portable orchestration that
 * connects provisioning/restore, sensor pipeline, durable outbox
 * snapshot, receipt trust and transport.
 *
 * argv: mode cert_der_hex pin_hex device_id zone_id observed_at_ms
 *       issuer_id key_id_dec [gateway_public_raw_hex key_id_str]*
 * stdin line 1: device private scalar hex (imported as the persistent
 *               device key; disposable test key only)
 * stdin lines 2..: one GNXRCPT1 receipt hex per SENT, written by the
 *               Python driver after observing the transmitted bytes.
 *
 * mode "deliver": one boot, submit, send, deliver receipt.
 * mode "reboot":  boot1 submit+send (no receipt), shutdown, boot2 with a
 *                 RESET monotonic clock restores the snapshot, re-sends
 *                 the identical wire bytes and delivers the receipt.
 * mode "corrupt": like reboot but the stored snapshot is damaged between
 *                 boots; boot2 must report CORRUPT and stay empty.
 *
 * Prints BOOT/SNAPSHOT/SENT/RESULT lines for the Python driver.
 */
#include "c4_node.h"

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

/* ---------- in-memory certificate store ---------- */
static uint8_t cert_der[C4_MAX_CERTIFICATE_DER_BYTES];
static size_t cert_der_len;

static c4_store_result cert_read(void *ctx, uint8_t *out, size_t cap, size_t *len)
{
    (void)ctx;
    if (cert_der_len > cap) return C4_STORE_TOO_LARGE;
    memcpy(out, cert_der, cert_der_len);
    *len = cert_der_len;
    return C4_STORE_OK;
}
static c4_store_result cert_write_new(void *ctx, const uint8_t *der, size_t len)
{
    (void)ctx; (void)der; (void)len;
    return C4_STORE_ALREADY_EXISTS;
}
static const c4_certificate_store cert_store = {
    NULL, cert_read, cert_write_new
};

/* ---------- in-memory GNXOBX01 snapshot store ---------- */
#define SNAP_CAP C4_OUTBOX_SNAPSHOT_MAX_BYTES
static uint8_t snap_blob[SNAP_CAP];
static size_t snap_len;
static bool snap_present;

static c4_store_result snap_read(void *ctx, uint8_t *out, size_t cap, size_t *len)
{
    (void)ctx;
    if (!snap_present) return C4_STORE_NOT_FOUND;
    if (cap < snap_len) return C4_STORE_TOO_LARGE;
    memcpy(out, snap_blob, snap_len);
    *len = snap_len;
    return C4_STORE_OK;
}
static c4_store_result snap_write(void *ctx, const uint8_t *data, size_t len)
{
    (void)ctx;
    if (len > SNAP_CAP) return C4_STORE_IO_ERROR;
    memcpy(snap_blob, data, len);
    snap_len = len;
    snap_present = true;
    return C4_STORE_OK;
}
static c4_store_result snap_erase(void *ctx)
{
    (void)ctx;
    snap_present = false;
    snap_len = 0;
    return C4_STORE_OK;
}
static const c4_outbox_store snap_store = {
    NULL, snap_read, snap_write, snap_erase
};

/* ---------- node buffers ---------- */
static uint8_t cert_scratch[C4_MAX_CERTIFICATE_DER_BYTES];
static uint8_t queue_storage[2u * 2048u];
static uint8_t canonical[C4_MAX_CANONICAL_BYTES];
static char wire_scratch[2049];
static uint8_t snapshot_scratch[SNAP_CAP];
static uint8_t tx[2048];
static uint64_t mono;
static bool mono_ok = true;

static bool now_ms(uint64_t *out)
{
    if (!mono_ok) return false;
    *out = mono;
    return true;
}

static bool send_packet(void *ctx, const uint8_t *bytes, size_t length,
                        c4_delivery_token token, const uint8_t digest[C4_SHA256_BYTES])
{
    (void)ctx; (void)token;
    printf("SENT ");
    for (size_t i = 0; i < length; ++i) printf("%02x", (unsigned)bytes[i]);
    printf(" ");
    for (size_t i = 0; i < C4_SHA256_BYTES; ++i) printf("%02x", (unsigned)digest[i]);
    putchar('\n');
    fflush(stdout);
    return true;
}

static const char *node_result_name(c4_node_result r)
{
    switch (r) {
        case C4_NODE_OK: return "OK";
        case C4_NODE_INVALID: return "INVALID";
        case C4_NODE_NOT_READY: return "NOT_READY";
        case C4_NODE_CLOCK_FAILED: return "CLOCK_FAILED";
        default: return "UNKNOWN";
    }
}
static const char *transport_name(c4_transport_result r)
{
    switch (r) {
        case C4_TRANSPORT_OK: return "OK";
        case C4_TRANSPORT_INVALID: return "INVALID";
        case C4_TRANSPORT_NOT_READY: return "NOT_READY";
        case C4_TRANSPORT_CLOCK_FAILED: return "CLOCK_FAILED";
        case C4_TRANSPORT_QUEUE_ERROR: return "QUEUE_ERROR";
        case C4_TRANSPORT_EMPTY: return "EMPTY";
        case C4_TRANSPORT_SENT: return "SENT";
        case C4_TRANSPORT_WAIT_ACK: return "WAIT_ACK";
        case C4_TRANSPORT_WAIT_RETRY: return "WAIT_RETRY";
        case C4_TRANSPORT_DROPPED: return "DROPPED";
        case C4_TRANSPORT_HASH_FAILED: return "HASH_FAILED";
        case C4_TRANSPORT_LOCAL_SEND_FAILED: return "LOCAL_SEND_FAILED";
        case C4_TRANSPORT_RECEIPT_IGNORED: return "RECEIPT_IGNORED";
        case C4_TRANSPORT_DELIVERED: return "DELIVERED";
        default: return "UNKNOWN";
    }
}

static const char *persist_name(c4_outbox_persist_result r)
{
    switch (r) {
        case C4_OUTBOX_PERSIST_OK: return "OK";
        case C4_OUTBOX_PERSIST_INVALID: return "INVALID";
        case C4_OUTBOX_PERSIST_NOT_FOUND: return "NOT_FOUND";
        case C4_OUTBOX_PERSIST_STORAGE_ERROR: return "STORAGE_ERROR";
        case C4_OUTBOX_PERSIST_TOO_LARGE: return "TOO_LARGE";
        case C4_OUTBOX_PERSIST_CORRUPT: return "CORRUPT";
        case C4_OUTBOX_PERSIST_MISMATCH: return "MISMATCH";
        case C4_OUTBOX_PERSIST_CLOCK_FAILED: return "CLOCK_FAILED";
        default: return "UNKNOWN";
    }
}

/* Trusted gateway verify set (argv tail) + provisioned policy values. */
static uint8_t gw_pubs[C4_RECEIPT_MAX_TRUSTED_KEYS][65];
static c4_string gw_key_ids[C4_RECEIPT_MAX_TRUSTED_KEYS];
static size_t gw_key_count;
static const char *issuer_id, *device_id, *zone_id;
static int64_t observed_ms;
static psa_key_id_t device_key_id;
static uint8_t pin_bytes[C4_SHA256_BYTES];
static c4_certificate_policy policy;

static c4_node_config make_config(void)
{
    c4_node_config cfg = {0};
    cfg.now_ms = now_ms;
    cfg.cert_store = &cert_store;
    cfg.policy = &policy;
    cfg.entropy_ready = true;
    cfg.cert_scratch = cert_scratch;
    cfg.cert_scratch_capacity = sizeof(cert_scratch);
    cfg.queue_storage = queue_storage;
    cfg.queue_storage_size = sizeof(queue_storage);
    cfg.slot_count = 2;
    cfg.slot_capacity = 2048;
    cfg.outbox_config = (c4_outbox_config){4, 60000, 100, 600000};
    cfg.canonical_scratch = canonical;
    cfg.canonical_capacity = sizeof(canonical);
    cfg.wire_scratch = wire_scratch;
    cfg.wire_capacity = sizeof(wire_scratch);
    cfg.snapshot_store = &snap_store;
    cfg.snapshot_scratch = snapshot_scratch;
    cfg.snapshot_capacity = sizeof(snapshot_scratch);
    cfg.transport_requested = true;
    cfg.tx_buffer = tx;
    cfg.tx_capacity = sizeof(tx);
    cfg.receipt_max_bytes = C4_RECEIPT_MAX_BYTES;
    cfg.send = send_packet;
    cfg.gateway_public_raw = (const uint8_t (*)[65])gw_pubs;
    cfg.receipt_key_ids = gw_key_ids;
    cfg.receipt_key_count = gw_key_count;
    cfg.receipt_issuer_id = as_text(issuer_id);
    return cfg;
}

/* Returns the poll result, or a negative code on boot/submit failure. */
static int do_boot(const char *mode_label, c4_node *node, bool submit)
{
    c4_node_config cfg = make_config();
    c4_node_report report;
    c4_node_result rc = c4_node_boot(node, &cfg, &report);
    printf("BOOT %s %s SNAP %s TR %s ATT %u\n", mode_label,
           node_result_name(rc), persist_name(report.snapshot),
           transport_name(report.transport),
           report.transport_attached ? 1u : 0u);
    fflush(stdout);
    if (rc != C4_NODE_OK || report.transport_attached != 1u)
        return -1;
    if (submit) {
        c4_measurement measures[] = {
            {.sensor_instance_id = C4_LITERAL("TILT-01"),
             .sensor_type = C4_LITERAL("tilt"),
             .value = {true, 0.25}, .unit = C4_LITERAL("deg")}
        };
        c4_telemetry_sample sample = {
            .clock_synchronized = true,
            .observed_at_ms = observed_ms,
            .measurements = measures,
            .measurement_count = 1,
            .device_health = {.battery_voltage = {true, 4.05}}
        };
        c4_sensor_report srep;
        if (c4_node_submit(node, &sample, &srep) != C4_SENSOR_OK)
            return -2;
    }
    c4_transport_report trep;
    c4_transport_result pr = c4_node_poll(node, &trep);
    printf("POLL %s\n", transport_name(pr));
    fflush(stdout);
    return (int)pr;
}

static int do_receive(c4_node *node)
{
    char line[2u * C4_RECEIPT_MAX_BYTES + 2u];
    if (!fgets(line, sizeof(line), stdin)) return 4;
    line[strcspn(line, "\r\n")] = '\0';
    uint8_t receipt[C4_RECEIPT_MAX_BYTES];
    size_t receipt_len = 0;
    if (!unhex(line, receipt, sizeof(receipt), &receipt_len)) return 4;
    c4_transport_report trep;
    c4_transport_result rr = c4_node_receive(node, receipt, receipt_len, &trep);
    printf("RESULT %s", transport_name(rr));
    if (rr == C4_TRANSPORT_DELIVERED) printf(" DISP %u", (unsigned)trep.disposition);
    putchar('\n');
    fflush(stdout);
    return rr == C4_TRANSPORT_DELIVERED ? 0 : 5;
}

/* argv: mode cert_der_hex pin_hex device_id zone_id observed_at_ms
 *       issuer_id key_id_dec [gateway_public_raw_hex key_id_str]*
 * stdin line 1: device private scalar hex. */
int main(int argc, char **argv)
{
    if (argc < 9 || (argc - 9) % 2 != 0 ||
        (size_t)((argc - 9) / 2) > C4_RECEIPT_MAX_TRUSTED_KEYS)
        return 1;
    const char *mode = argv[1];
    size_t len = 0;
    if (!unhex(argv[2], cert_der, sizeof(cert_der), &len))
        return 2;
    cert_der_len = len;
    if (!unhex(argv[3], pin_bytes, sizeof(pin_bytes), &len) ||
        len != C4_SHA256_BYTES)
        return 2;
    device_id = argv[4];
    zone_id = argv[5];
    observed_ms = strtoll(argv[6], NULL, 10);
    issuer_id = argv[7];
    {
        char *end = NULL;
        unsigned long v = strtoul(argv[8], &end, 10);
        if (!end || *end || v > UINT32_MAX) return 2;
        device_key_id = (psa_key_id_t)v;
    }
    gw_key_count = (size_t)(argc - 9) / 2;
    for (size_t i = 0; i < gw_key_count; ++i) {
        size_t klen = 0;
        if (!unhex(argv[9 + 2 * i], gw_pubs[i], 65u, &klen) || klen != 65u)
            return 2;
        gw_key_ids[i] = as_text(argv[10 + 2 * i]);
    }
    policy = (c4_certificate_policy){
        .key_id = device_key_id,
        .device_id = as_text(device_id),
        .zone_id = as_text(zone_id),
        .storage_ready = true
    };
    memcpy(policy.expected_sha256, pin_bytes, C4_SHA256_BYTES);

    /* Import the disposable device private key as the persistent key. */
    char line[80];
    if (!fgets(line, sizeof(line), stdin)) return 3;
    line[strcspn(line, "\r\n")] = '\0';
    uint8_t scalar[32];
    size_t scalar_len = 0;
    if (!unhex(line, scalar, sizeof(scalar), &scalar_len) ||
        scalar_len != sizeof(scalar))
        return 3;
    memset(line, 0, sizeof(line));
    assert(psa_crypto_init() == PSA_SUCCESS);
    psa_key_attributes_t attrs = PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_lifetime(&attrs, PSA_KEY_LIFETIME_PERSISTENT);
    psa_set_key_id(&attrs, device_key_id);
    psa_set_key_type(&attrs, PSA_KEY_TYPE_ECC_KEY_PAIR(PSA_ECC_FAMILY_SECP_R1));
    psa_set_key_bits(&attrs, 256u);
    psa_set_key_usage_flags(&attrs, PSA_KEY_USAGE_SIGN_HASH);
    psa_set_key_algorithm(&attrs, PSA_ALG_ECDSA(PSA_ALG_SHA_256));
    psa_key_id_t imported = 0;
    psa_status_t rc = psa_import_key(&attrs, scalar, scalar_len, &imported);
    psa_reset_key_attributes(&attrs);
    memset(scalar, 0, sizeof(scalar));
    assert(rc == PSA_SUCCESS && imported == device_key_id);

    mono = 1000;
    c4_node node1 = {0};
    const bool corrupt = strcmp(mode, "corrupt") == 0;
    if (strcmp(mode, "deliver") != 0 && !corrupt &&
        strcmp(mode, "reboot") != 0)
        return 1;

    int poll1 = do_boot("B1", &node1, true);
    if (poll1 < 0 || poll1 != (int)C4_TRANSPORT_SENT)
        return 20;
    if (strcmp(mode, "deliver") == 0) {
        if (do_receive(&node1) != 0) return 21;
    } else {
        /* Packet is in-flight/unreceipted at "power loss". */
        if (corrupt && snap_present && snap_len > 40u)
            snap_blob[40] ^= 0xFF;
        c4_node_shutdown(&node1);
        /* Simulated reboot: fresh node state AND a reset monotonic clock. */
        memset(&node1, 0, sizeof(node1));
        memset(queue_storage, 0, sizeof(queue_storage));
        mono = 50;
        int poll2 = do_boot("B2", &node1, false);
        if (poll2 < 0) return 22;
        if (corrupt) {
            /* Corrupt snapshot: queue stays empty, nothing is sent. */
            if (poll2 != (int)C4_TRANSPORT_EMPTY) return 23;
        } else {
            if (poll2 != (int)C4_TRANSPORT_SENT) return 24;
            if (do_receive(&node1) != 0) return 25;
        }
    }
    assert(psa_destroy_key(device_key_id) == PSA_SUCCESS);
    puts("DONE");
    return 0;
}
