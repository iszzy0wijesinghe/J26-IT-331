#ifndef C4_TEST_ESP_TIMER_H
#define C4_TEST_ESP_TIMER_H
/* Host test double ONLY. Not in the ESP-IDF component include path. */
#include <stdint.h>
int64_t esp_timer_get_time(void);
#endif
