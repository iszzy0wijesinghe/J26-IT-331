/* Development-only harness: full sensor pipeline + transport adapter
 * with the REAL GNXRCPT1 receipt authenticator (c4_receipt_auth_verify).
 *
 * argv: cert_der_hex pin_hex device_id zone_id observed_at_ms
 *       issuer_id then 1..4 pairs of gateway_public_raw_hex key_id
 * stdin line 1: device private scalar hex (disposable test key)
 * stdin line 2: GNXRCPT1 receipt hex, written by the test driver AFTER
 *               the transmitted wire bytes have been observed.
 *
 * Prints the transmitted wire hex and its SHA-256 hex (two lines), then
 * RESULT/DISP lines for the first and a duplicate receipt delivery.
 */
#include "c4_transport.h"
#include "c4_receipt.h"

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
static c4_receipt_auth auth;

static bool send_packet(void *ctx, const uint8_t *bytes, size_t length,
                        c4_delivery_token token, const uint8_t digest[C4_SHA256_BYTES])
{
    (void)ctx; (void)token;
    for (size_t i = 0; i < length; ++i) printf("%02x", (unsigned)bytes[i]);
    putchar('\n');
    for (size_t i = 0; i < C4_SHA256_BYTES; ++i) printf("%02x", (unsigned)digest[i]);
    putchar('\n');
    fflush(stdout);
    return true;
}

static const char *result_name(c4_transport_result r)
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

static uint64_t monotonic;
static bool now_ms(uint64_t *out) { *out = monotonic; return true; }

int main(int argc, char **argv)
{
    /* argv[1..5]=cert pin device zone obs; argv[6]=issuer; then pairs. */
    if (argc < 9 || (argc - 7) % 2 != 0 ||
        (size_t)((argc - 7) / 2) > C4_RECEIPT_MAX_TRUSTED_KEYS) return 1;
    const size_t key_count = (size_t)(argc - 7) / 2;
    uint8_t pubs[C4_RECEIPT_MAX_TRUSTED_KEYS][65];
    c4_string receipt_key_ids[C4_RECEIPT_MAX_TRUSTED_KEYS];
    for (size_t i = 0; i < key_count; ++i) {
        size_t len = 0;
        if (!unhex(argv[7 + 2 * i], pubs[i], 65u, &len) || len != 65u)
            return 2;
        receipt_key_ids[i] = as_text(argv[8 + 2 * i]);
    }
    uint8_t cert[C4_MAX_CERTIFICATE_DER_BYTES], pin[C4_SHA256_BYTES],
            scalar[32];
    size_t cert_len = 0, pin_len = 0, scalar_len = 0;
    char line[68];
    if (!unhex(argv[1], cert, sizeof(cert), &cert_len) ||
        !unhex(argv[2], pin, sizeof(pin), &pin_len) || pin_len != sizeof(pin) ||
        !fgets(line, sizeof(line), stdin)) return 2;
    line[strcspn(line, "\r\n")] = '\0';
    if (!unhex(line, scalar, sizeof(scalar), &scalar_len) || scalar_len != sizeof(scalar))
        return 2;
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
    assert(c4_identity_bind(key, as_text(argv[3]), as_text(argv[4]), cert, cert_len,
                            pin, &runtime.identity) == C4_IDENTITY_OK);
    assert(c4_session_start_secure(&runtime.session, &runtime.identity) == C4_SESSION_OK);

    c4_measurement measures[] = {
        {.sensor_instance_id = C4_LITERAL("TILT-01"), .sensor_type = C4_LITERAL("tilt"),
         .value = {true, 0.25}, .unit = C4_LITERAL("deg")}
    };
    c4_telemetry_sample sample = {.clock_synchronized = true,
        .observed_at_ms = (int64_t)strtoll(argv[5], NULL, 10),
        .measurements = measures, .measurement_count = 1,
        .device_health = {.battery_voltage = {true, 4.05}}};
    const c4_sensor_pipeline_config config = {
        .queue_storage = storage, .queue_storage_size = sizeof(storage),
        .slot_count = 2, .slot_capacity = C4_MAX_ENVELOPE_BYTES,
        .outbox_config = {2, 10, 5, 100},
        .canonical_scratch = canonical, .canonical_capacity = sizeof(canonical),
        .wire_scratch = wire_scratch, .wire_capacity = sizeof(wire_scratch),
        .now_ms = now_ms
    };
    c4_sensor_pipeline pipeline = {0};
    assert(c4_sensor_pipeline_init(&pipeline, &runtime, &config) == C4_SENSOR_OK);

    /* Bind the REAL receipt authenticator to the live outbox before the
     * transport attaches. The gateway public key is verify-only. */
    assert(c4_receipt_auth_init(&auth, (const uint8_t (*)[65])pubs,
                                receipt_key_ids, key_count,
                                as_text(argv[6]), as_text(argv[3]),
                                &pipeline.outbox) == C4_TRANSPORT_OK);

    c4_transport transport = {0};
    const c4_transport_config link = {
        .tx_buffer = tx, .tx_capacity = sizeof(tx),
        .receipt_max_bytes = C4_RECEIPT_MAX_BYTES,
        .send = send_packet, .verify_receipt = c4_receipt_auth_verify,
        .context = &auth
    };
    assert(c4_transport_init(&transport, &pipeline, &link) == C4_TRANSPORT_OK);

    monotonic = 0;
    c4_sensor_report report;
    assert(c4_sensor_pipeline_submit(&pipeline, &sample, &report) == C4_SENSOR_OK);
    c4_transport_report tr;
    assert(c4_transport_poll(&transport, &tr) == C4_TRANSPORT_SENT);

    /* Wait for the driver-supplied receipt, then deliver it twice to
     * prove duplicate receipts are ignored after completion. */
    char receipt_line[2u * C4_RECEIPT_MAX_BYTES + 2u];
    if (!fgets(receipt_line, sizeof(receipt_line), stdin)) return 3;
    receipt_line[strcspn(receipt_line, "\r\n")] = '\0';
    uint8_t receipt[C4_RECEIPT_MAX_BYTES];
    size_t receipt_len = 0;
    if (!unhex(receipt_line, receipt, sizeof(receipt), &receipt_len)) return 3;

    c4_transport_result r1 = c4_transport_receive(&transport, receipt,
                                                  receipt_len, &tr);
    printf("RESULT1 %s", result_name(r1));
    if (r1 == C4_TRANSPORT_DELIVERED) printf(" DISP %u", (unsigned)tr.disposition);
    putchar('\n'); fflush(stdout);

    c4_transport_result r2 = c4_transport_receive(&transport, receipt,
                                                  receipt_len, &tr);
    printf("RESULT2 %s\n", result_name(r2));
    fflush(stdout);

    c4_identity_clear(&runtime.identity);
    assert(psa_destroy_key(key) == PSA_SUCCESS);
    puts("DONE");
    return 0;
}
