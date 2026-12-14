/* op13-refreshd: the refresh-rate decision, kept free of Wayland and D-Bus
 * so that it can be tested on any machine. Rates are in mHz, as Wayland's
 * output management reports them (120000 = 120 Hz). */
#ifndef OP13_POLICY_H
#define OP13_POLICY_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define OP13_MAX_RATES 16
#define OP13_MAX_HOLDS 64

struct op13_hold {
    uint32_t cookie;      /* 0 = free slot */
    uint32_t min_mhz;
    char owner[64];       /* D-Bus unique name of the client that asked */
};

struct op13_policy {
    uint32_t rates[OP13_MAX_RATES];  /* sorted ascending, no duplicates */
    size_t n_rates;
    uint32_t idle_floor_mhz;  /* lowest rate allowed when idle; 0 = lowest mode */
    bool enabled;             /* false: always the highest rate */
    bool idle;                /* the compositor reports no user input for a while */
    struct op13_hold holds[OP13_MAX_HOLDS];
    uint32_t next_cookie;
};

void op13_policy_init(struct op13_policy *p);
/* Replace the list of rates the panel offers at its current size. */
void op13_policy_set_rates(struct op13_policy *p, const uint32_t *mhz, size_t n);
/* Lowest offered rate that is at least min_mhz (the highest one if none is). */
uint32_t op13_policy_round_up(const struct op13_policy *p, uint32_t min_mhz);
/* Returns a cookie (never 0), or 0 when the table is full. */
uint32_t op13_policy_hold(struct op13_policy *p, uint32_t min_mhz, const char *owner);
bool op13_policy_release(struct op13_policy *p, uint32_t cookie, const char *owner);
/* Drop every hold of a client that went away; returns how many. */
size_t op13_policy_release_owner(struct op13_policy *p, const char *owner);
/* The rate the panel should run at now; 0 when no rates are known. */
uint32_t op13_policy_target(const struct op13_policy *p);
#endif
