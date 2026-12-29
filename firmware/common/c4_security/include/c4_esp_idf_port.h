#ifndef GEONEX_C4_ESP_IDF_PORT_H
#define GEONEX_C4_ESP_IDF_PORT_H

#include <stdbool.h>
#include <stdint.h>

/* Monotonic milliseconds in this ESP-IDF boot only. Not UTC and not a
 * synchronized observation timestamp. On failure set *now_ms to zero
 * (if supplied); the caller MUST check the Boolean return value.
 * Do not carry an old queue or its attempt tokens through a clock reset. */
bool c4_esp_idf_now_ms(uint64_t *now_ms);

#endif
