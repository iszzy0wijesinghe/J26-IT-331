/* Host formatting test harness; input is public canonical bytes and a DER
 * signature. No key material or signing operations are used. */
#include "c4_wire.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int nibble(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}

static bool read_hex(char *line, size_t line_size, uint8_t *out,
                     size_t cap, size_t *len)
{
    if (!fgets(line, (int)line_size, stdin)) return false;
    size_t n = strcspn(line, "\r\n");
    if (n % 2u || n / 2u > cap || !line[n]) return false;
    for (size_t i = 0; i < n / 2u; ++i) {
        int hi = nibble(line[2u * i]), lo = nibble(line[2u * i + 1u]);
        if (hi < 0 || lo < 0) return false;
        out[i] = (uint8_t)((hi << 4) | lo);
    }
    *len = n / 2u;
    return true;
}

int main(int argc, char **argv)
{
    if (argc != 2) return 1;
    const size_t capacity = (size_t)strtoul(argv[1], NULL, 10);
    uint8_t canonical[C4_MAX_CANONICAL_BYTES + 1u];
    uint8_t signature[C4_P256_DER_SIGNATURE_MAX_BYTES + 1u];
    char line[2u * sizeof(canonical) + 3u];
    char output[C4_MAX_ENVELOPE_BYTES + 3u];
    size_t n = 0, sig_len = 0, written = 999u;
    if (capacity >= sizeof(output) ||
        !read_hex(line, sizeof(line), canonical, sizeof(canonical), &n) ||
        !read_hex(line, sizeof(line), signature, sizeof(signature), &sig_len))
        return 2;
    memset(output, 0xa5, sizeof(output));
    c4_wire_result rc = c4_wire_from_canonical(
        canonical, n, signature, sig_len, output, capacity, &written);
    for (size_t i = capacity; i < sizeof(output); ++i)
        if ((unsigned char)output[i] != 0xa5u) return 3;
    if (rc == C4_WIRE_OK) {
        if (!capacity || written >= capacity || written > C4_MAX_ENVELOPE_BYTES ||
            output[written] || strlen(output) != written) return 4;
    } else if (written || (capacity && output[0])) return 5;
    printf("%d\n", (int)rc);
    for (size_t i = 0; i < written; ++i)
        printf("%02x", (unsigned)(unsigned char)output[i]);
    putchar('\n');
    return 0;
}
