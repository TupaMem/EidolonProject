/* eidolon-refreshd: refresh-rate policy. See policy.h. */
#include "policy.h"
#include <string.h>

void eidolon_policy_init(struct eidolon_policy *p) {
    memset(p, 0, sizeof(*p));
    p->enabled = true;
    p->next_cookie = 1;
}

void eidolon_policy_set_rates(struct eidolon_policy *p, const uint32_t *mhz, size_t n) {
    p->n_rates = 0;
    for (size_t i = 0; i < n; i++) {
        uint32_t r = mhz[i];
        if (r == 0)
            continue;
        size_t j = 0;
        while (j < p->n_rates && p->rates[j] < r)
            j++;
        if (j < p->n_rates && p->rates[j] == r)
            continue;
        if (p->n_rates == EIDOLON_MAX_RATES) {
            if (j == 0)
                continue;  /* keep the highest rates when there are too many */
            memmove(p->rates, p->rates + 1, (j - 1) * sizeof(p->rates[0]));
            p->rates[j - 1] = r;
            continue;
        }
        memmove(p->rates + j + 1, p->rates + j, (p->n_rates - j) * sizeof(p->rates[0]));
        p->rates[j] = r;
        p->n_rates++;
    }
}

uint32_t eidolon_policy_round_up(const struct eidolon_policy *p, uint32_t min_mhz) {
    if (p->n_rates == 0)
        return 0;
    for (size_t i = 0; i < p->n_rates; i++)
        if (p->rates[i] >= min_mhz)
            return p->rates[i];
    return p->rates[p->n_rates - 1];
}

uint32_t eidolon_policy_hold(struct eidolon_policy *p, uint32_t min_mhz, const char *owner) {
    for (size_t i = 0; i < EIDOLON_MAX_HOLDS; i++) {
        struct eidolon_hold *h = &p->holds[i];
        if (h->cookie)
            continue;
        h->cookie = p->next_cookie++;
        if (p->next_cookie == 0)
            p->next_cookie = 1;
        h->min_mhz = min_mhz;
        strncpy(h->owner, owner ? owner : "", sizeof(h->owner) - 1);
        h->owner[sizeof(h->owner) - 1] = 0;
        return h->cookie;
    }
    return 0;
}

bool eidolon_policy_release(struct eidolon_policy *p, uint32_t cookie, const char *owner) {
    if (!cookie)
        return false;
    for (size_t i = 0; i < EIDOLON_MAX_HOLDS; i++) {
        struct eidolon_hold *h = &p->holds[i];
        if (h->cookie == cookie && strcmp(h->owner, owner ? owner : "") == 0) {
            memset(h, 0, sizeof(*h));
            return true;
        }
    }
    return false;
}

size_t eidolon_policy_release_owner(struct eidolon_policy *p, const char *owner) {
    size_t n = 0;
    for (size_t i = 0; i < EIDOLON_MAX_HOLDS; i++) {
        struct eidolon_hold *h = &p->holds[i];
        if (h->cookie && strcmp(h->owner, owner) == 0) {
            memset(h, 0, sizeof(*h));
            n++;
        }
    }
    return n;
}

uint32_t eidolon_policy_target(const struct eidolon_policy *p) {
    if (p->n_rates == 0)
        return 0;
    uint32_t high = p->rates[p->n_rates - 1];
    if (!p->enabled || !p->idle)
        return high;
    uint32_t want = eidolon_policy_round_up(p, p->idle_floor_mhz);
    for (size_t i = 0; i < EIDOLON_MAX_HOLDS; i++)
        if (p->holds[i].cookie) {
            uint32_t r = eidolon_policy_round_up(p, p->holds[i].min_mhz);
            if (r > want)
                want = r;
        }
    return want;
}
