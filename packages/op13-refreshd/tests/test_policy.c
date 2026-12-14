/* Unit tests for the refresh-rate policy; no Wayland or D-Bus needed. */
#include "../daemon/policy.h"
#include <stdio.h>
#include <stdlib.h>

static int failures;
#define CHECK(c) do { if (!(c)) { fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)

int main(void) {
    struct op13_policy p;
    op13_policy_init(&p);
    CHECK(op13_policy_target(&p) == 0);

    uint32_t modes[] = {120000, 60000, 1000, 60000, 0, 10000};
    op13_policy_set_rates(&p, modes, 6);
    CHECK(p.n_rates == 4);
    CHECK(p.rates[0] == 1000 && p.rates[3] == 120000);

    /* Active: highest. Idle: lowest, or the floor rounded up. */
    CHECK(op13_policy_target(&p) == 120000);
    p.idle = true;
    CHECK(op13_policy_target(&p) == 1000);
    p.idle_floor_mhz = 24000;
    CHECK(op13_policy_target(&p) == 60000);
    p.idle_floor_mhz = 0;

    /* A hold keeps the rate up while idle, only for its own owner. */
    uint32_t c = op13_policy_hold(&p, 50000, ":1.7");
    CHECK(c != 0);
    CHECK(op13_policy_target(&p) == 60000);
    CHECK(!op13_policy_release(&p, c, ":1.8"));
    CHECK(op13_policy_target(&p) == 60000);
    uint32_t c2 = op13_policy_hold(&p, 200000, ":1.8");
    CHECK(op13_policy_target(&p) == 120000);
    CHECK(op13_policy_release_owner(&p, ":1.8") == 1);
    CHECK(op13_policy_release(&p, c, ":1.7"));
    CHECK(!op13_policy_release(&p, c2, ":1.8"));
    CHECK(op13_policy_target(&p) == 1000);

    /* Turned off: always the highest. */
    p.enabled = false;
    CHECK(op13_policy_target(&p) == 120000);
    p.enabled = true;

    /* Full table: hold returns 0, nothing breaks. */
    for (int i = 0; i < OP13_MAX_HOLDS; i++)
        CHECK(op13_policy_hold(&p, 1, "x") != 0);
    CHECK(op13_policy_hold(&p, 1, "x") == 0);
    CHECK(op13_policy_release_owner(&p, "x") == OP13_MAX_HOLDS);

    /* More modes than fit: the highest ones are kept. */
    uint32_t many[20];
    for (int i = 0; i < 20; i++)
        many[i] = (uint32_t)(i + 1) * 1000;
    op13_policy_set_rates(&p, many, 20);
    CHECK(p.n_rates == OP13_MAX_RATES);
    CHECK(p.rates[0] == 5000 && p.rates[OP13_MAX_RATES - 1] == 20000);

    if (failures) {
        fprintf(stderr, "%d checks failed\n", failures);
        return 1;
    }
    puts("policy: all checks passed");
    return 0;
}
