#include "c4_esp_idf_port.h"
#include "esp_timer.h"
#include <stddef.h>

bool c4_esp_idf_now_ms(uint64_t *now_ms)
{
    if (!now_ms) return false;
    *now_ms = 0;
    const int64_t us = esp_timer_get_time();
    if (us < 0) return false;
    *now_ms = (uint64_t)us / UINT64_C(1000);
    return true;
}
