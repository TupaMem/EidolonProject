/* eidolon-refreshd: lower the panel's refresh rate while nothing happens on
 * screen and raise it again on the next touch or key press.
 * NOT TESTED ON A PHONE YET.
 *
 * It is a Wayland client of the compositor (Phoc or any wlroots-based one):
 *   - ext-idle-notify-v1 says when the user has been idle for --idle-ms
 *     (an idle inhibitor, as video players set, keeps the rate up);
 *   - wlr-output-management-v1 lists the panel's modes and switches between
 *     those of the current size that differ only in refresh rate.
 * Android's SurfaceFlinger does the same with its idle and touch timers; on
 * the OnePlus 13 the composer HAL then picks the LTPO panel's timing for the
 * mode. The compositor's hwcomposer backend (wlroots0.17-hwc) lists the
 * composer's display configs as modes and applies a mode change with
 * hwc2_compat_display_set_active_config, which the container's
 * libhwc2_compat_layer.so has from eidolon-hwc2-compat; with the GSI's own
 * copy there is one mode and this daemon has nothing to switch.
 *
 * D-Bus (session bus), name org.eidolon.Display1, object /org/eidolon/Display1:
 *   Hold(u min_hz, s reason) -> u cookie   keep at least min_hz while idle
 *   Release(u cookie)                      (holds also end with the client)
 *   CurrentRate u, Rates au, Idle b (Hz), Enabled b (writable: false keeps
 *   the highest rate)
 */
#include "policy.h"
#include "ext-idle-notify-v1-client-protocol.h"
#include "wlr-output-management-unstable-v1-client-protocol.h"
#include <errno.h>
#include <getopt.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <systemd/sd-bus.h>
#include <systemd/sd-event.h>
#include <wayland-client.h>

/* Events are handled up to version 4; bind no higher than the XML this was
 * built against either, since its listener has no slots for later events. */
#define OUTPUT_MGR_VERSION_MAX 4
#define BUS_NAME "org.eidolon.Display1"
#define BUS_PATH "/org/eidolon/Display1"

struct mode {
    struct wl_list link;
    struct head *head;
    struct zwlr_output_mode_v1 *wl;
    int32_t width, height, refresh;
};

struct head {
    struct wl_list link;
    struct zwlr_output_head_v1 *wl;
    char name[64];
    bool enabled;
    struct mode *current;
    struct wl_list modes;
};

struct state {
    struct wl_display *display;
    struct zwlr_output_manager_v1 *mgr;
    struct ext_idle_notifier_v1 *notifier;
    struct wl_seat *seat;
    struct ext_idle_notification_v1 *idle_note;
    struct wl_list heads;
    uint32_t serial;
    bool have_serial;
    struct zwlr_output_configuration_v1 *pending;
    bool retry;
    uint32_t applied_mhz;

    struct eidolon_policy policy;
    uint32_t idle_ms;
    const char *want_output;
    uint32_t reported_mhz;

    sd_event *event;
    sd_bus *bus;
};

static uint32_t hz(uint32_t mhz) { return (mhz + 500) / 1000; }

static struct head *panel(struct state *s) {
    struct head *h;
    wl_list_for_each(h, &s->heads, link) {
        if (s->want_output ? strcmp(h->name, s->want_output) == 0 : h->enabled)
            return h;
    }
    return NULL;
}

/* --- applying ------------------------------------------------------------ */
static void cfg_done(struct state *s, struct zwlr_output_configuration_v1 *c, const char *how) {
    zwlr_output_configuration_v1_destroy(c);
    if (s->pending == c)
        s->pending = NULL;
    if (how)
        fprintf(stderr, "eidolon-refreshd: configuration %s\n", how);
}
static void cfg_succeeded(void *d, struct zwlr_output_configuration_v1 *c) { cfg_done(d, c, NULL); }
static void cfg_failed(void *d, struct zwlr_output_configuration_v1 *c) {
    struct state *s = d;
    s->applied_mhz = 0;
    cfg_done(s, c, "failed");
}
static void cfg_cancelled(void *d, struct zwlr_output_configuration_v1 *c) {
    struct state *s = d;
    s->retry = true;  /* the layout changed meanwhile; try again after the next done */
    cfg_done(s, c, NULL);
}
static const struct zwlr_output_configuration_v1_listener cfg_listener = {
    .succeeded = cfg_succeeded, .failed = cfg_failed, .cancelled = cfg_cancelled,
};

static void emit_changes(struct state *s);

static void update(struct state *s) {
    struct head *p = panel(s);
    if (p && p->current) {
        uint32_t rates[EIDOLON_MAX_RATES * 2];
        size_t n = 0;
        struct mode *m;
        wl_list_for_each(m, &p->modes, link)
            if (m->width == p->current->width && m->height == p->current->height && n < EIDOLON_MAX_RATES * 2)
                rates[n++] = (uint32_t)m->refresh;
        eidolon_policy_set_rates(&s->policy, rates, n);
    } else {
        eidolon_policy_set_rates(&s->policy, NULL, 0);
    }
    emit_changes(s);
    uint32_t want = eidolon_policy_target(&s->policy);
    if (!p || !p->current || !want || !s->mgr || !s->have_serial || s->pending)
        return;
    if ((uint32_t)p->current->refresh == want)
        return;
    struct mode *target = NULL, *m;
    wl_list_for_each(m, &p->modes, link)
        if (m->width == p->current->width && m->height == p->current->height && (uint32_t)m->refresh == want)
            target = m;
    if (!target)
        return;
    if (s->applied_mhz == want && !s->retry)
        return;  /* asked already and it did not take; wait for a change */
    struct zwlr_output_configuration_v1 *c = zwlr_output_manager_v1_create_configuration(s->mgr, s->serial);
    zwlr_output_configuration_v1_add_listener(c, &cfg_listener, s);
    struct head *h;
    wl_list_for_each(h, &s->heads, link) {
        if (!h->enabled) {
            zwlr_output_configuration_v1_disable_head(c, h->wl);
            continue;
        }
        struct zwlr_output_configuration_head_v1 *ch = zwlr_output_configuration_v1_enable_head(c, h->wl);
        if (h == p)
            zwlr_output_configuration_head_v1_set_mode(ch, target->wl);
        else if (h->current)
            zwlr_output_configuration_head_v1_set_mode(ch, h->current->wl);
    }
    zwlr_output_configuration_v1_apply(c);
    s->pending = c;
    s->retry = false;
    s->applied_mhz = want;
    fprintf(stderr, "eidolon-refreshd: %s: %u Hz -> %u Hz\n", p->name, hz((uint32_t)p->current->refresh), hz(want));
}

/* --- output management ---------------------------------------------------- */
/* release appeared in version 3; before it, destroy is all there is. */
static void mode_free(struct zwlr_output_mode_v1 *w) {
#ifdef ZWLR_OUTPUT_MODE_V1_RELEASE_SINCE_VERSION
    if (zwlr_output_mode_v1_get_version(w) >= ZWLR_OUTPUT_MODE_V1_RELEASE_SINCE_VERSION) {
        zwlr_output_mode_v1_release(w);
        return;
    }
#endif
    zwlr_output_mode_v1_destroy(w);
}
static void head_free(struct zwlr_output_head_v1 *w) {
#ifdef ZWLR_OUTPUT_HEAD_V1_RELEASE_SINCE_VERSION
    if (zwlr_output_head_v1_get_version(w) >= ZWLR_OUTPUT_HEAD_V1_RELEASE_SINCE_VERSION) {
        zwlr_output_head_v1_release(w);
        return;
    }
#endif
    zwlr_output_head_v1_destroy(w);
}
static void mode_size(void *d, struct zwlr_output_mode_v1 *w, int32_t width, int32_t height) {
    (void)w; struct mode *m = d; m->width = width; m->height = height;
}
static void mode_refresh(void *d, struct zwlr_output_mode_v1 *w, int32_t refresh) {
    (void)w; struct mode *m = d; m->refresh = refresh;
}
static void mode_preferred(void *d, struct zwlr_output_mode_v1 *w) { (void)d; (void)w; }
static void mode_finished(void *d, struct zwlr_output_mode_v1 *w) {
    struct mode *m = d;
    if (m->head && m->head->current == m)
        m->head->current = NULL;
    wl_list_remove(&m->link);
    mode_free(w);
    free(m);
}
static const struct zwlr_output_mode_v1_listener mode_listener = {
    .size = mode_size, .refresh = mode_refresh, .preferred = mode_preferred, .finished = mode_finished,
};

static void head_name(void *d, struct zwlr_output_head_v1 *w, const char *name) {
    (void)w; struct head *h = d;
    snprintf(h->name, sizeof(h->name), "%s", name);
}
static void head_str(void *d, struct zwlr_output_head_v1 *w, const char *v) { (void)d; (void)w; (void)v; }
static void head_size(void *d, struct zwlr_output_head_v1 *w, int32_t a, int32_t b) {
    (void)d; (void)w; (void)a; (void)b;
}
static void head_mode(void *d, struct zwlr_output_head_v1 *w, struct zwlr_output_mode_v1 *wm) {
    (void)w; struct head *h = d;
    struct mode *m = calloc(1, sizeof(*m));
    if (!m) { mode_free(wm); return; }
    m->head = h;
    m->wl = wm;
    wl_list_insert(h->modes.prev, &m->link);
    zwlr_output_mode_v1_add_listener(wm, &mode_listener, m);
}
static void head_enabled(void *d, struct zwlr_output_head_v1 *w, int32_t on) {
    (void)w; struct head *h = d; h->enabled = on;
    if (!on) h->current = NULL;
}
static void head_current(void *d, struct zwlr_output_head_v1 *w, struct zwlr_output_mode_v1 *wm) {
    (void)w; struct head *h = d; struct mode *m;
    wl_list_for_each(m, &h->modes, link)
        if (m->wl == wm) h->current = m;
}
static void head_int(void *d, struct zwlr_output_head_v1 *w, int32_t v) { (void)d; (void)w; (void)v; }
static void head_scale(void *d, struct zwlr_output_head_v1 *w, wl_fixed_t v) { (void)d; (void)w; (void)v; }
#ifdef ZWLR_OUTPUT_HEAD_V1_ADAPTIVE_SYNC_SINCE_VERSION
static void head_adaptive(void *d, struct zwlr_output_head_v1 *w, uint32_t v) { (void)d; (void)w; (void)v; }
#endif
static void head_finished(void *d, struct zwlr_output_head_v1 *w) {
    struct head *h = d;
    struct mode *m, *tmp;
    wl_list_for_each_safe(m, tmp, &h->modes, link) {
        wl_list_remove(&m->link);
        m->head = NULL;
        wl_list_init(&m->link);  /* the mode's own finished event may still come */
    }
    wl_list_remove(&h->link);
    head_free(w);
    free(h);
}
static const struct zwlr_output_head_v1_listener head_listener = {
    .name = head_name, .description = head_str, .physical_size = head_size, .mode = head_mode,
    .enabled = head_enabled, .current_mode = head_current, .position = head_size,
    .transform = head_int, .scale = head_scale, .finished = head_finished,
#ifdef ZWLR_OUTPUT_HEAD_V1_MAKE_SINCE_VERSION
    .make = head_str, .model = head_str, .serial_number = head_str,
#endif
#ifdef ZWLR_OUTPUT_HEAD_V1_ADAPTIVE_SYNC_SINCE_VERSION
    .adaptive_sync = head_adaptive,
#endif
};

static void mgr_head(void *d, struct zwlr_output_manager_v1 *w, struct zwlr_output_head_v1 *wh) {
    (void)w; struct state *s = d;
    struct head *h = calloc(1, sizeof(*h));
    if (!h) { head_free(wh); return; }
    h->wl = wh;
    wl_list_init(&h->modes);
    wl_list_insert(s->heads.prev, &h->link);
    zwlr_output_head_v1_add_listener(wh, &head_listener, h);
}
static void mgr_done(void *d, struct zwlr_output_manager_v1 *w, uint32_t serial) {
    (void)w; struct state *s = d;
    s->serial = serial;
    s->have_serial = true;
    update(s);
}
static void mgr_finished(void *d, struct zwlr_output_manager_v1 *w) {
    struct state *s = d;
    zwlr_output_manager_v1_destroy(w);
    s->mgr = NULL;
}
static const struct zwlr_output_manager_v1_listener mgr_listener = {
    .head = mgr_head, .done = mgr_done, .finished = mgr_finished,
};

/* --- idle ------------------------------------------------------------------ */
static void idled(void *d, struct ext_idle_notification_v1 *w) {
    (void)w; struct state *s = d; s->policy.idle = true; update(s);
}
static void resumed(void *d, struct ext_idle_notification_v1 *w) {
    (void)w; struct state *s = d; s->policy.idle = false; s->applied_mhz = 0; update(s);
}
static const struct ext_idle_notification_v1_listener idle_listener = { .idled = idled, .resumed = resumed };

static void reg_global(void *d, struct wl_registry *r, uint32_t name, const char *iface, uint32_t ver) {
    struct state *s = d;
    if (!strcmp(iface, zwlr_output_manager_v1_interface.name) && !s->mgr) {
        uint32_t v = (uint32_t)zwlr_output_manager_v1_interface.version;
        if (v > OUTPUT_MGR_VERSION_MAX) v = OUTPUT_MGR_VERSION_MAX;
        if (ver < v) v = ver;
        s->mgr = wl_registry_bind(r, name, &zwlr_output_manager_v1_interface, v);
        zwlr_output_manager_v1_add_listener(s->mgr, &mgr_listener, s);
    } else if (!strcmp(iface, ext_idle_notifier_v1_interface.name) && !s->notifier) {
        s->notifier = wl_registry_bind(r, name, &ext_idle_notifier_v1_interface, 1);
    } else if (!strcmp(iface, wl_seat_interface.name) && !s->seat) {
        s->seat = wl_registry_bind(r, name, &wl_seat_interface, 1);
    }
}
static void reg_remove(void *d, struct wl_registry *r, uint32_t name) { (void)d; (void)r; (void)name; }
static const struct wl_registry_listener reg_listener = { .global = reg_global, .global_remove = reg_remove };

/* --- D-Bus ----------------------------------------------------------------- */
static void emit_changes(struct state *s) {
    struct head *p = panel(s);
    uint32_t cur = p && p->current ? (uint32_t)p->current->refresh : 0;
    if (s->bus && cur != s->reported_mhz) {
        s->reported_mhz = cur;
        sd_bus_emit_properties_changed(s->bus, BUS_PATH, BUS_NAME, "CurrentRate", "Rates", "Idle", NULL);
    }
}

static int get_current(sd_bus *b, const char *p, const char *i, const char *prop, sd_bus_message *r,
                       void *d, sd_bus_error *e) {
    (void)b; (void)p; (void)i; (void)prop; (void)e;
    struct state *s = d; struct head *h = panel(s);
    return sd_bus_message_append(r, "u", h && h->current ? hz((uint32_t)h->current->refresh) : 0);
}
static int get_rates(sd_bus *b, const char *p, const char *i, const char *prop, sd_bus_message *r,
                     void *d, sd_bus_error *e) {
    (void)b; (void)p; (void)i; (void)prop; (void)e;
    struct state *s = d;
    int k = sd_bus_message_open_container(r, 'a', "u");
    for (size_t n = 0; k >= 0 && n < s->policy.n_rates; n++)
        k = sd_bus_message_append(r, "u", hz(s->policy.rates[n]));
    return k < 0 ? k : sd_bus_message_close_container(r);
}
static int get_bool(sd_bus *b, const char *p, const char *i, const char *prop, sd_bus_message *r,
                    void *d, sd_bus_error *e) {
    (void)b; (void)p; (void)i; (void)e;
    struct state *s = d;
    return sd_bus_message_append(r, "b", strcmp(prop, "Idle") ? s->policy.enabled : s->policy.idle);
}
static int set_enabled(sd_bus *b, const char *p, const char *i, const char *prop, sd_bus_message *v,
                       void *d, sd_bus_error *e) {
    (void)b; (void)p; (void)i; (void)prop; (void)e;
    struct state *s = d; int on;
    int k = sd_bus_message_read(v, "b", &on);
    if (k < 0) return k;
    s->policy.enabled = on;
    s->applied_mhz = 0;
    update(s);
    return 1;
}
static int m_hold(sd_bus_message *m, void *d, sd_bus_error *e) {
    struct state *s = d; uint32_t min_hz; const char *reason;
    int k = sd_bus_message_read(m, "us", &min_hz, &reason);
    if (k < 0) return k;
    if (min_hz > 1000) return sd_bus_error_set(e, SD_BUS_ERROR_INVALID_ARGS, "min_hz is in Hz");
    uint32_t c = eidolon_policy_hold(&s->policy, min_hz * 1000, sd_bus_message_get_sender(m));
    if (!c) return sd_bus_error_set(e, SD_BUS_ERROR_LIMITS_EXCEEDED, "too many holds");
    fprintf(stderr, "eidolon-refreshd: hold %u Hz for %s (%s)\n", min_hz, sd_bus_message_get_sender(m), reason);
    update(s);
    return sd_bus_reply_method_return(m, "u", c);
}
static int m_release(sd_bus_message *m, void *d, sd_bus_error *e) {
    struct state *s = d; uint32_t c;
    int k = sd_bus_message_read(m, "u", &c);
    if (k < 0) return k;
    if (!eidolon_policy_release(&s->policy, c, sd_bus_message_get_sender(m)))
        return sd_bus_error_set(e, SD_BUS_ERROR_INVALID_ARGS, "no such hold of yours");
    update(s);
    return sd_bus_reply_method_return(m, "");
}
static int name_lost(sd_bus_message *m, void *d, sd_bus_error *e) {
    (void)e; struct state *s = d; const char *name, *old, *new_owner;
    if (sd_bus_message_read(m, "sss", &name, &old, &new_owner) >= 0 && name[0] == ':' && !new_owner[0])
        if (eidolon_policy_release_owner(&s->policy, name))
            update(s);
    return 0;
}
static const sd_bus_vtable vtable[] = {
    SD_BUS_VTABLE_START(0),
    SD_BUS_PROPERTY("CurrentRate", "u", get_current, 0, SD_BUS_VTABLE_PROPERTY_EMITS_CHANGE),
    SD_BUS_PROPERTY("Rates", "au", get_rates, 0, SD_BUS_VTABLE_PROPERTY_EMITS_CHANGE),
    SD_BUS_PROPERTY("Idle", "b", get_bool, 0, SD_BUS_VTABLE_PROPERTY_EMITS_CHANGE),
    SD_BUS_WRITABLE_PROPERTY("Enabled", "b", get_bool, set_enabled, 0, SD_BUS_VTABLE_PROPERTY_EMITS_CHANGE),
    SD_BUS_METHOD("Hold", "us", "u", m_hold, SD_BUS_VTABLE_UNPRIVILEGED),
    SD_BUS_METHOD("Release", "u", "", m_release, SD_BUS_VTABLE_UNPRIVILEGED),
    SD_BUS_VTABLE_END
};

/* --- event loop ------------------------------------------------------------ */
static int on_wayland(sd_event_source *src, int fd, uint32_t revents, void *d) {
    (void)src; (void)fd; struct state *s = d;
    if ((revents & (EPOLLHUP | EPOLLERR)) || wl_display_dispatch(s->display) < 0) {
        fprintf(stderr, "eidolon-refreshd: lost the compositor\n");
        return sd_event_exit(s->event, 1);
    }
    return 0;
}
static int on_post(sd_event_source *src, void *d) {
    (void)src; struct state *s = d;
    wl_display_dispatch_pending(s->display);
    wl_display_flush(s->display);
    return 0;
}

static void usage(void) {
    fputs("usage: eidolon-refreshd [--idle-ms N] [--idle-floor-hz N] [--output NAME]\n", stderr);
}

int main(int argc, char **argv) {
    static struct state s;
    wl_list_init(&s.heads);
    eidolon_policy_init(&s.policy);
    s.idle_ms = 2000;
    static const struct option opts[] = {
        {"idle-ms", required_argument, 0, 'i'}, {"idle-floor-hz", required_argument, 0, 'f'},
        {"output", required_argument, 0, 'o'}, {"help", no_argument, 0, 'h'}, {0, 0, 0, 0}};
    for (int c; (c = getopt_long(argc, argv, "", opts, NULL)) != -1;) {
        char *end;
        switch (c) {
        case 'i': s.idle_ms = (uint32_t)strtoul(optarg, &end, 10); if (*end || s.idle_ms < 100) { usage(); return 2; } break;
        case 'f': s.policy.idle_floor_mhz = (uint32_t)strtoul(optarg, &end, 10) * 1000; if (*end) { usage(); return 2; } break;
        case 'o': s.want_output = optarg; break;
        default: usage(); return c == 'h' ? 0 : 2;
        }
    }

    s.display = wl_display_connect(NULL);
    if (!s.display) { fprintf(stderr, "eidolon-refreshd: no Wayland compositor\n"); return 1; }
    struct wl_registry *reg = wl_display_get_registry(s.display);
    wl_registry_add_listener(reg, &reg_listener, &s);
    wl_display_roundtrip(s.display);
    if (!s.mgr || !s.notifier || !s.seat) {
        fprintf(stderr, "eidolon-refreshd: the compositor lacks %s\n",
                !s.mgr ? "wlr-output-management" : !s.notifier ? "ext-idle-notify" : "a seat");
        return 1;
    }
    s.idle_note = ext_idle_notifier_v1_get_idle_notification(s.notifier, s.idle_ms, s.seat);
    ext_idle_notification_v1_add_listener(s.idle_note, &idle_listener, &s);
    wl_display_roundtrip(s.display);

    int k = sd_event_default(&s.event);
    if (k >= 0) k = sd_bus_open_user(&s.bus);
    if (k >= 0) k = sd_bus_add_object_vtable(s.bus, NULL, BUS_PATH, BUS_NAME, vtable, &s);
    if (k >= 0) k = sd_bus_match_signal(s.bus, NULL, "org.freedesktop.DBus", "/org/freedesktop/DBus",
                                        "org.freedesktop.DBus", "NameOwnerChanged", name_lost, &s);
    if (k >= 0) k = sd_bus_request_name(s.bus, BUS_NAME, 0);
    if (k >= 0) k = sd_bus_attach_event(s.bus, s.event, 0);
    if (k >= 0) k = sd_event_add_io(s.event, NULL, wl_display_get_fd(s.display), EPOLLIN, on_wayland, &s);
    if (k >= 0) k = sd_event_add_post(s.event, NULL, on_post, &s);
    if (k >= 0) k = sd_event_set_signal_exit(s.event, true);
    if (k < 0) { fprintf(stderr, "eidolon-refreshd: setup failed: %s\n", strerror(-k)); return 1; }

    update(&s);
    wl_display_flush(s.display);
    struct head *p = panel(&s);
    fprintf(stderr, "eidolon-refreshd: output %s, %zu rates, idle after %u ms\n",
            p ? p->name : "(none)", s.policy.n_rates, s.idle_ms);
    k = sd_event_loop(s.event);
    /* Leave the panel at its highest rate. */
    s.policy.enabled = false;
    s.applied_mhz = 0;
    if (s.pending) { zwlr_output_configuration_v1_destroy(s.pending); s.pending = NULL; }
    update(&s);
    wl_display_roundtrip(s.display);
    return k < 0 ? 1 : k;
}
