#include "esp_timer.h"
#include <assert.h>
#include <string.h>

/* Same app code as the target build. Only the timer source is mocked. */
int c4_idf_smoke_run(void);
static int64_t ticks = 123456;

int64_t esp_timer_get_time(void)
{
    return ticks;
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    if (strcmp(argv[1], "smoke") == 0)
        return c4_idf_smoke_run();
    if (strcmp(argv[1], "bad_clock") == 0) {
        ticks = -1;
        return c4_idf_smoke_run() == 1 ? 0 : 1;
    }
    return 2;
}
