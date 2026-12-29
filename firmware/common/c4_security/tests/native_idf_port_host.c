#include "c4_esp_idf_port.h"
#include "esp_timer.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static int64_t ticks = 0;
static unsigned calls = 0;

int64_t esp_timer_get_time(void)
{
    ++calls;
    return ticks;
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    uint64_t ms = UINT64_MAX;
    if (strcmp(argv[1], "null") == 0) {
        assert(!c4_esp_idf_now_ms(NULL) && calls == 0);
    } else if (strcmp(argv[1], "negative") == 0) {
        ticks = -1;
        assert(!c4_esp_idf_now_ms(&ms) && ms == 0 && calls == 1);
    } else if (strcmp(argv[1], "zero") == 0) {
        assert(c4_esp_idf_now_ms(&ms) && ms == 0 && calls == 1);
    } else if (strcmp(argv[1], "floor") == 0) {
        ticks = 1999;
        assert(c4_esp_idf_now_ms(&ms) && ms == 1 && calls == 1);
    } else if (strcmp(argv[1], "limit") == 0) {
        ticks = INT64_MAX;
        assert(c4_esp_idf_now_ms(&ms) && ms == UINT64_C(9223372036854775));
    } else if (strcmp(argv[1], "successive") == 0) {
        ticks = 999;
        assert(c4_esp_idf_now_ms(&ms) && ms == 0);
        ticks = 1000;
        assert(c4_esp_idf_now_ms(&ms) && ms == 1);
        ticks = 5000000;
        assert(c4_esp_idf_now_ms(&ms) && ms == 5000 && calls == 3);
    } else {
        return 2;
    }
    puts("PASS");
    return 0;
}
