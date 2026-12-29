/* Development-only harness for c4_receipt_auth_verify.
 *
 * argv: issuer_id device_id then 1..4 pairs of
 *       gateway_public_raw_hex(130) key_id
 * stdin line 1: packet bytes hex (enqueued into a real c4_outbox and
 *               marked in-flight via c4_outbox_next)
 * stdin line 2: GNXRCPT1 receipt bytes hex
 *
 * Prints PASS plus the derived token/disposition on success, FAIL on
 * rejection. No private key material is used; the packet payload is
 * opaque to the receipt layer (only its SHA-256 is bound).
 */
#include "c4_receipt.h"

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

static uint8_t storage[C4_MAX_ENVELOPE_BYTES];
static uint8_t tx[C4_MAX_ENVELOPE_BYTES];

int main(int argc, char **argv)
{
    /* argv[1]=issuer_id argv[2]=device_id, then pub/key_id pairs. */
    if (argc < 5 || (argc - 3) % 2 != 0 ||
        (size_t)((argc - 3) / 2) > C4_RECEIPT_MAX_TRUSTED_KEYS)
        return 1;
    const size_t key_count = (size_t)(argc - 3) / 2;
    uint8_t pubs[C4_RECEIPT_MAX_TRUSTED_KEYS][65];
    c4_string key_ids[C4_RECEIPT_MAX_TRUSTED_KEYS];
    for (size_t i = 0; i < key_count; ++i) {
        size_t len = 0;
        if (!unhex(argv[3 + 2 * i], pubs[i], 65u, &len) || len != 65u)
            return 2;
        key_ids[i] = as_text(argv[4 + 2 * i]);
    }
    uint8_t packet[C4_MAX_ENVELOPE_BYTES], receipt[C4_RECEIPT_MAX_BYTES];
    size_t packet_len = 0, receipt_len = 0;
    char line[2u * C4_MAX_ENVELOPE_BYTES + 2u];
    if (!fgets(line, sizeof(line), stdin)) return 2;
    line[strcspn(line, "\r\n")] = '\0';
    if (!unhex(line, packet, sizeof(packet), &packet_len) || !packet_len)
        return 2;
    if (!fgets(line, sizeof(line), stdin)) return 2;
    line[strcspn(line, "\r\n")] = '\0';
    if (!unhex(line, receipt, sizeof(receipt), &receipt_len)) return 2;

    c4_outbox_config config = {4u, 1000u, 100u, 60000u};
    c4_outbox queue = {0};
    if (c4_outbox_init(&queue, storage, sizeof(storage), 1u,
                       sizeof(storage), config) != C4_OUTBOX_OK)
        return 3;
    c4_enqueue_receipt enq = {0};
    if (c4_outbox_enqueue(&queue, packet, packet_len, 1000u, &enq)
            != C4_OUTBOX_OK)
        return 3;
    c4_outbox_action action;
    if (c4_outbox_next(&queue, 1000u, tx, sizeof(tx), &action)
            != C4_OUTBOX_READY)
        return 3;

    c4_receipt_auth auth = {0};
    if (c4_receipt_auth_init(&auth, (const uint8_t (*)[65])pubs, key_ids,
                             key_count, as_text(argv[1]), as_text(argv[2]),
                             &queue) != C4_TRANSPORT_OK)
        return 4;

    c4_authenticated_receipt out = {0};
    if (!c4_receipt_auth_verify(&auth, receipt, receipt_len, &out)) {
        puts("FAIL");
        return 0;
    }
    printf("PASS %llu %u %u\n",
           (unsigned long long)out.token.message_id,
           (unsigned)out.token.attempt_no, (unsigned)out.disposition);
    return 0;
}
