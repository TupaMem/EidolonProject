/*
 * eidolon-android-window: the Arch side of windowed Android apps. eidolon-composer
 * (the small Android's display HAL) sends each composed frame of an Android
 * display over a unix socket; this shows every display in its own Wayland
 * window (xdg-shell), so Hyprland places it like any other app. The picture is
 * fitted into the window's size, keeping its shape (wp_viewporter).
 *
 *   eidolon-android-window [SOCKET]   (default /run/eidolon-android-sock/display)
 *
 * The frame (a gralloc dma-buf) is copied by the CPU into wl_shm.
 *
 * Input goes back two ways (docs/ANDROID_APPS.md, "Typing, scrolling, the clipboard"):
 * - touches, left clicks, scrolling, and keys outside of text fields through
 *   scrcpy-server's control socket (abstract name "scrcpy_N", started by
 *   eidolon-android-mini open), each to its own display. Escape is always
 *   Android's Back (the shell's edge swipe sends it);
 * - text, keys in a text field and the clipboard to eidolon-input.apk, Android's
 *   keyboard (ime_link.h). It tells which window has a text field, and that window
 *   then is a text-input-v3 field for Arch's on-screen keyboard.
 *
 * EIDOLON_WINDOW_THUMB=SECONDS: every so often, when the picture changed, a
 * small text picture of it on stderr, so that a log shows what was drawn.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/dma-buf.h>
#include <poll.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <signal.h>
#include <sys/inotify.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include <xkbcommon/xkbcommon.h>
#include "ime_link.h"
#include "text-input-unstable-v3-client-protocol.h"
#include "viewporter-client-protocol.h"
#include "presentation-time-client-protocol.h"
#include "linux-dmabuf-v1-client-protocol.h"
#include "xdg-shell-client-protocol.h"

#define MAX_DISPLAYS 8
#define WIRE_MAGIC 0x57444945 /* "EIDW" */
#define WIRE_VERSION 2
#define NBUF 4 /* the compositor may hold two; one more is always free */
#define QTI_MAGIC 0x676d736d /* "gmsm": the Qualcomm gralloc handle */

struct wire_frame { /* WireFrame in eidolon-composer.cpp: change both */
    uint32_t magic, version, seq, display, width, height, stride;
    int32_t format;
    uint32_t nfds, nints;
};

struct win {
    int used;
    uint32_t id, w, h;
    struct wl_surface *surface;
    struct xdg_surface *xs;
    struct xdg_toplevel *top;
    struct wp_viewport *view;
    int dw, dh; /* the size the picture is shown at */
    int tw, th; /* the window's size, from the compositor */
    int lw, lh; /* Android's screen: the panel's size until a resize is taken */
    int resize; /* tw, th not yet asked of Android */
    int asked;  /* socket of a size not yet answered, 0 none */
    int aw, ah; /* that size */
    int closing; /* hidden, Android not done with it yet */
    int configured;
    struct wl_buffer *buf[NBUF];
    void *mem[NBUF];
    int busy[NBUF];
    int pending; /* drawn, not shown yet: the compositor has not placed the window */
    int last;    /* the buffer shown last, -1 none */
    struct zbuf *zshown; /* Android's own buffer on the screen, if the last was one */
    int input_fd;        /* to this display's scrcpy-server, -1 not connected */
    uint64_t frames, dropped;
    uint32_t last_sum;
    time_t last_thumb;
};

static struct wl_display *dpy;
static struct wl_compositor *compositor;
static struct wl_shm *shm;
static struct wp_presentation *presentation;
static struct zwp_linux_dmabuf_v1 *dmabuf;
/* Android's own buffers as wl_buffers, so that a frame is shown without a copy.
 * The dma-buf's inode names it: every message brings a new fd. */
#define NZ 8
static struct zbuf { struct wl_buffer *buf; ino_t ino; int busy; uint64_t used; } zbufs[NZ];
/* The composer's answer, held until the compositor lets go of the buffer shown
 * before: Android may draw into that one next. */
static struct zbuf *ack_wait;
static int ack_conn = -1;
static uint32_t ack_seq;
static int64_t ack_due; /* answered without the compositor then */
/* The panel's timing, for eidolon-composer's vsync (WireAck in window_link.h). */
static uint32_t refresh_ns;
static uint64_t present_ns;
static struct xdg_wm_base *wm;
static struct wp_viewporter *viewporter;
static struct win wins[MAX_DISPLAYS];
static int scale = 3;
static int logged_handle, thumb_every;

static int64_t now_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}
/* Of the last press: the compositor wants one before it takes a clipboard. */
static uint32_t input_serial;

#define FINGERS 10
static struct finger { int down, x, y; int32_t id; struct win *win; } fingers[FINGERS + 1]; /* last: the mouse */
static struct win *pointed;
static int ptr_x, ptr_y;

/* Never blocks: a server that is gone or asleep loses the event, and the next
 * press connects again. */
static void send_input(struct win *win, int press, const uint8_t *m, size_t n)
{
    if (win->input_fd < 0) {
        if (!press) return;
        struct sockaddr_un a = {.sun_family = AF_UNIX};
        /* eidolon-android-mini starts one server a display, scid = its number. */
        int len = snprintf(a.sun_path + 1, sizeof a.sun_path - 1, "scrcpy_%08x", win->id);
        win->input_fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
        if (connect(win->input_fd, (struct sockaddr *)&a, offsetof(struct sockaddr_un, sun_path) + 1 + len) < 0) {
            fprintf(stderr, "eidolon-android-window: no touch: scrcpy socket: %s\n", strerror(errno));
            close(win->input_fd);
            win->input_fd = -1;
            return;
        }
        fprintf(stderr, "eidolon-android-window: display %u: touch connected\n", win->id);
    }
    char drop[512]; /* the server's hello and clipboard messages */
    while (recv(win->input_fd, drop, sizeof drop, MSG_DONTWAIT) > 0) {}
    if (send(win->input_fd, m, n, MSG_DONTWAIT | MSG_NOSIGNAL) != (ssize_t)n) {
        close(win->input_fd);
        win->input_fd = -1;
    }
}
static void inject(int action, struct finger *f)
{
    uint8_t m[TOUCH_LEN];
    touch_msg(m, action, f - fingers, f->x, f->y, f->win->lw, f->win->lh);
    send_input(f->win, action == 0, m, sizeof m);
}

static struct win *win_of(struct wl_surface *s)
{
    for (int i = 0; i < MAX_DISPLAYS; i++)
        if (wins[i].used && wins[i].surface == s) return &wins[i];
    return NULL;
}
/* Surface coordinates to Android pixels. */
static int pixel(wl_fixed_t v, int max, int shown)
{
    int p = (int)(wl_fixed_to_double(v) * max / shown);
    return p < 0 ? 0 : p >= max ? max - 1 : p;
}
static void press(struct finger *f, struct win *win, int x, int y)
{
    *f = (struct finger){.down = 1, .x = x, .y = y, .id = f->id, .win = win};
    inject(0, f);
}
static void release(struct finger *f)
{
    if (!f->down) return;
    f->down = 0;
    inject(1, f);
}
static struct finger *finger_of(int32_t id)
{
    for (int i = 0; i < FINGERS; i++)
        if (fingers[i].down && fingers[i].id == id) return &fingers[i];
    return NULL;
}
static void t_down(void *d, struct wl_touch *t, uint32_t serial, uint32_t time, struct wl_surface *s, int32_t id,
                   wl_fixed_t x, wl_fixed_t y)
{
    struct win *win = win_of(s);
    input_serial = serial;
    for (int i = 0; win && i < FINGERS; i++)
        if (!fingers[i].down) {
            fingers[i].id = id;
            press(&fingers[i], win, pixel(x, win->lw, win->dw), pixel(y, win->lh, win->dh));
            return;
        }
}
static void t_up(void *d, struct wl_touch *t, uint32_t serial, uint32_t time, int32_t id)
{
    struct finger *f = finger_of(id);
    if (f) release(f);
}
static void t_motion(void *d, struct wl_touch *t, uint32_t time, int32_t id, wl_fixed_t x, wl_fixed_t y)
{
    struct finger *f = finger_of(id);
    if (!f) return;
    f->x = pixel(x, f->win->lw, f->win->dw);
    f->y = pixel(y, f->win->lh, f->win->dh);
    inject(2, f);
}
static void t_frame(void *d, struct wl_touch *t) {}
static void t_cancel(void *d, struct wl_touch *t)
{
    for (int i = 0; i < FINGERS; i++) release(&fingers[i]);
}
static const struct wl_touch_listener touch_l = {
    .down = t_down, .up = t_up, .motion = t_motion, .frame = t_frame, .cancel = t_cancel};

static void p_motion(void *d, struct wl_pointer *p, uint32_t time, wl_fixed_t x, wl_fixed_t y)
{
    struct finger *f = &fingers[FINGERS];
    if (!pointed) return;
    ptr_x = pixel(x, pointed->lw, pointed->dw);
    ptr_y = pixel(y, pointed->lh, pointed->dh);
    if (!f->down) return;
    f->x = ptr_x;
    f->y = ptr_y;
    inject(2, f);
}
static void p_enter(void *d, struct wl_pointer *p, uint32_t serial, struct wl_surface *s, wl_fixed_t x, wl_fixed_t y)
{
    pointed = win_of(s);
    p_motion(d, p, 0, x, y);
}
static void p_leave(void *d, struct wl_pointer *p, uint32_t serial, struct wl_surface *s)
{
    release(&fingers[FINGERS]);
    pointed = NULL;
}
static void p_button(void *d, struct wl_pointer *p, uint32_t serial, uint32_t time, uint32_t button, uint32_t state)
{
    input_serial = serial;
    if (button != 0x110 || !pointed) return; /* BTN_LEFT */
    if (state) press(&fingers[FINGERS], pointed, ptr_x, ptr_y);
    else release(&fingers[FINGERS]);
}
/* A wheel turns 15 a step, a finger on a touchpad moves logical pixels. Android
 * moves 64 dp a step, and a dp here is about a logical pixel. */
#define WHEEL_STEP 15.0
#define FINGER_STEP 64.0
static double scrolled[2];
static int by_finger, seat_version;
static void p_frame(void *d, struct wl_pointer *p)
{
    uint8_t m[SCROLL_LEN];
    double step = by_finger ? FINGER_STEP : WHEEL_STEP;
    if (pointed && (scrolled[0] != 0 || scrolled[1] != 0)) {
        scroll_msg(m, ptr_x, ptr_y, pointed->lw, pointed->lh, scrolled[1] / step, -scrolled[0] / step);
        send_input(pointed, 1, m, sizeof m);
    }
    scrolled[0] = scrolled[1] = 0;
}
static void p_axis(void *d, struct wl_pointer *p, uint32_t time, uint32_t axis, wl_fixed_t value)
{
    if (axis > 1) return;
    scrolled[axis] += wl_fixed_to_double(value); /* 0 down, 1 to the right */
    if (seat_version < 5) p_frame(d, p); /* no frames come */
}
static void p_source(void *d, struct wl_pointer *p, uint32_t source) { by_finger = source == 1 || source == 2; }
static void p_stop(void *d, struct wl_pointer *p, uint32_t time, uint32_t axis) {}
static void p_discrete(void *d, struct wl_pointer *p, uint32_t axis, int32_t steps) {}
static const struct wl_pointer_listener pointer_l = {
    .enter = p_enter, .leave = p_leave, .motion = p_motion, .button = p_button, .axis = p_axis,
    .frame = p_frame, .axis_source = p_source, .axis_stop = p_stop, .axis_discrete = p_discrete};

#include "typing.h"
static struct wl_seat *seat;
static void seat_caps(void *d, struct wl_seat *s, uint32_t caps)
{
    static struct wl_keyboard *keyboard;
    static struct wl_touch *touch;
    static struct wl_pointer *pointer;
    if ((caps & WL_SEAT_CAPABILITY_TOUCH) && !touch)
        wl_touch_add_listener(touch = wl_seat_get_touch(s), &touch_l, NULL);
    if ((caps & WL_SEAT_CAPABILITY_POINTER) && !pointer)
        wl_pointer_add_listener(pointer = wl_seat_get_pointer(s), &pointer_l, NULL);
    if ((caps & WL_SEAT_CAPABILITY_KEYBOARD) && !keyboard)
        wl_keyboard_add_listener(keyboard = wl_seat_get_keyboard(s), &keyboard_l, NULL);
}
static void seat_name(void *d, struct wl_seat *s, const char *name) {}
static const struct wl_seat_listener seat_l = {.capabilities = seat_caps, .name = seat_name};

static void ping(void *d, struct xdg_wm_base *b, uint32_t serial) { xdg_wm_base_pong(b, serial); }
static const struct xdg_wm_base_listener wm_l = {.ping = ping};

static void global(void *d, struct wl_registry *r, uint32_t name, const char *iface, uint32_t v)
{
    if (!strcmp(iface, wl_compositor_interface.name))
        compositor = wl_registry_bind(r, name, &wl_compositor_interface, 4);
    else if (!strcmp(iface, zwp_linux_dmabuf_v1_interface.name) && v >= 3)
        dmabuf = wl_registry_bind(r, name, &zwp_linux_dmabuf_v1_interface, 3);
    else if (!strcmp(iface, wp_presentation_interface.name))
        presentation = wl_registry_bind(r, name, &wp_presentation_interface, 1);
    else if (!strcmp(iface, wl_shm_interface.name))
        shm = wl_registry_bind(r, name, &wl_shm_interface, 1);
    else if (!strcmp(iface, xdg_wm_base_interface.name)) {
        wm = wl_registry_bind(r, name, &xdg_wm_base_interface, 1);
        xdg_wm_base_add_listener(wm, &wm_l, NULL);
    } else if (!strcmp(iface, wp_viewporter_interface.name))
        viewporter = wl_registry_bind(r, name, &wp_viewporter_interface, 1);
    else if (!strcmp(iface, wl_seat_interface.name) && !seat) {
        seat_version = v < 5 ? v : 5;
        seat = wl_registry_bind(r, name, &wl_seat_interface, seat_version);
        wl_seat_add_listener(seat, &seat_l, NULL);
    } else if (!strcmp(iface, wl_data_device_manager_interface.name))
        data_manager = wl_registry_bind(r, name, &wl_data_device_manager_interface, 1);
    else if (!strcmp(iface, zwp_text_input_manager_v3_interface.name))
        text_manager = wl_registry_bind(r, name, &zwp_text_input_manager_v3_interface, 1);
}
static void global_remove(void *d, struct wl_registry *r, uint32_t name) {}
static const struct wl_registry_listener reg_l = {.global = global, .global_remove = global_remove};

static void fb_output(void *d, struct wp_presentation_feedback *f, struct wl_output *o) {}
static void fb_presented(void *d, struct wp_presentation_feedback *f, uint32_t hi, uint32_t lo, uint32_t nsec,
                         uint32_t refresh, uint32_t seq_hi, uint32_t seq_lo, uint32_t flags)
{
    present_ns = ((uint64_t)hi << 32 | lo) * 1000000000 + nsec;
    refresh_ns = refresh;
    wp_presentation_feedback_destroy(f);
}
static void fb_discarded(void *d, struct wp_presentation_feedback *f) { wp_presentation_feedback_destroy(f); }
static const struct wp_presentation_feedback_listener fb_l = {
    .sync_output = fb_output, .presented = fb_presented, .discarded = fb_discarded};

static void send_ack(int conn, uint32_t seq)
{
    /* Hyprland's clock for these times is CLOCK_MONOTONIC, the composer's own. */
    struct { uint32_t seq, refresh_ns; uint64_t present_ns; } ack = {seq, refresh_ns, present_ns};
    send(conn, &ack, sizeof ack, MSG_NOSIGNAL);
}
static void flush_ack(void)
{
    if (ack_wait) send_ack(ack_conn, ack_seq);
    ack_wait = NULL;
}

static void commit(struct win *w, struct wl_buffer *buf)
{
    wl_surface_attach(w->surface, buf, 0, 0);
    wl_surface_damage_buffer(w->surface, 0, 0, w->w, w->h);
    if (presentation)
        wp_presentation_feedback_add_listener(wp_presentation_feedback(presentation, w->surface), &fb_l, NULL);
    wl_surface_commit(w->surface);
}

static void present(struct win *w, int b)
{
    w->busy[b] = 1;
    w->last = b;
    w->zshown = NULL;
    commit(w, w->buf[b]);
}

static void zbuf_release(void *d, struct wl_buffer *b)
{
    struct zbuf *z = d;
    z->busy = 0;
    if (z == ack_wait) flush_ack();
}
static const struct wl_buffer_listener zbuf_l = {.release = zbuf_release};
static void z_created(void *d, struct zwp_linux_buffer_params_v1 *p, struct wl_buffer *b) { *(struct wl_buffer **)d = b; }
static void z_failed(void *d, struct zwp_linux_buffer_params_v1 *p) {}
static const struct zwp_linux_buffer_params_v1_listener params_l = {.created = z_created, .failed = z_failed};

static void zdrop(struct zbuf *z)
{
    if (ack_wait == z) flush_ack();
    for (int i = 0; i < MAX_DISPLAYS; i++)
        if (wins[i].zshown == z) wins[i].zshown = NULL;
    if (z->buf) wl_buffer_destroy(z->buf);
    memset(z, 0, sizeof *z);
}

/* The wl_buffer of this Android buffer, NULL if the compositor will not take it. */
static struct zbuf *zimport(int fd, uint32_t w, uint32_t h, uint32_t stride)
{
    static uint64_t tick;
    struct stat st;
    if (!dmabuf || fstat(fd, &st) < 0) return NULL;
    struct zbuf *z = &zbufs[0];
    for (int i = 0; i < NZ; i++) {
        if (zbufs[i].buf && zbufs[i].ino == st.st_ino) { zbufs[i].used = ++tick; return &zbufs[i]; }
        if (zbufs[i].used < z->used) z = &zbufs[i];
    }
    zdrop(z);
    /* create, not create_immed: a refusal there ends the connection. */
    struct zwp_linux_buffer_params_v1 *p = zwp_linux_dmabuf_v1_create_params(dmabuf);
    struct wl_buffer *buf = NULL;
    zwp_linux_buffer_params_v1_add_listener(p, &params_l, &buf);
    zwp_linux_buffer_params_v1_add(p, fd, 0, 0, stride * 4, 0, 0); /* linear */
    zwp_linux_buffer_params_v1_create(p, w, h, 0x34324258 /* XB24: Android's RGBA, alpha unused */, 0);
    wl_display_roundtrip(dpy);
    zwp_linux_buffer_params_v1_destroy(p);
    if (!buf) {
        fprintf(stderr, "eidolon-android-window: the compositor refused Android's buffer: frames are copied\n");
        dmabuf = NULL;
        return NULL;
    }
    wl_buffer_add_listener(buf, &zbuf_l, z);
    *z = (struct zbuf){.buf = buf, .ino = st.st_ino, .used = ++tick};
    return z;
}

/* Shows Android's buffer as it is. 1: the answer to the composer waits. */
static int zshow(struct win *win, struct zbuf *z, int conn, uint32_t seq)
{
    struct zbuf *before = win->zshown;
    win->last = -1;
    win->zshown = z;
    z->busy = 1;
    commit(win, z->buf);
    if (!before || before == z || !before->busy) return 0;
    ack_wait = before;
    ack_due = now_ms() + 50;
    ack_conn = conn;
    ack_seq = seq;
    return 1;
}

static void apply_view(struct win *win);
static void xs_configure(void *d, struct xdg_surface *xs, uint32_t serial)
{
    struct win *w = d;
    xdg_surface_ack_configure(xs, serial);
    w->configured = 1;
    apply_view(w);
    if (w->pending >= 0) present(w, w->pending);
    else wl_surface_commit(w->surface); /* a resize without a new frame */
    w->pending = -1;
}
static const struct xdg_surface_listener xs_l = {.configure = xs_configure};
/* The largest size of shape w:h inside bw x bh. */
static void fit_in(int w, int h, int bw, int bh, int *ow, int *oh)
{
    int wide = (int64_t)bw * h > (int64_t)bh * w;
    *ow = wide ? (int)((int64_t)bh * w / h) : bw;
    *oh = wide ? bh : (int)((int64_t)bw * h / w);
    if (*ow < 1) *ow = 1;
    if (*oh < 1) *oh = 1;
}
/* Android's screen for a window: the panel's short side, the window's shape,
 * no longer than the panel. */
static void android_size(int tw, int th, int pw, int ph, int *lw, int *lh)
{
    int small = pw < ph ? pw : ph, big = pw < ph ? ph : pw;
    int longer = (int)((int64_t)small * (tw > th ? tw : th) / (tw < th ? tw : th));
    if (longer > big) longer = big;
    *lw = tw > th ? longer : small;
    *lh = tw > th ? small : longer;
}
/* Where Android's lw x lh screen sits in the panel's frame, and at what size
 * it is shown in the window. */
static void apply_view(struct win *win)
{
    int cw, ch, bw = win->tw > 0 ? win->tw : (int)win->w / scale, bh = win->th > 0 ? win->th : (int)win->h / scale;
    fit_in(win->lw, win->lh, win->w, win->h, &cw, &ch);
    fit_in(win->lw, win->lh, bw, bh, &win->dw, &win->dh);
    wp_viewport_set_source(win->view, wl_fixed_from_int(((int)win->w - cw) / 2),
                           wl_fixed_from_int(((int)win->h - ch) / 2), wl_fixed_from_int(cw), wl_fixed_from_int(ch));
    wp_viewport_set_destination(win->view, win->dw, win->dh);
}
/* One request to eidolon-android-ctl (root's side of the window): the socket
 * the answer comes on, -1 if not sent. */
static int ask_send(const char *line)
{
    struct sockaddr_un a = {.sun_family = AF_UNIX};
    snprintf(a.sun_path, sizeof a.sun_path, "/run/eidolon-android-ctl.sock");
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    int n = strlen(line);
    if (!connect(fd, (struct sockaddr *)&a, sizeof a) && send(fd, line, n, MSG_NOSIGNAL) == n) return fd;
    close(fd);
    return -1;
}
/* Waits for the answer (or takes the one that came) and closes. */
static int answer(int fd)
{
    char reply[8] = "";
    int ok = recv(fd, reply, sizeof reply - 1, 0) >= 2 && !strncmp(reply, "ok", 2);
    close(fd);
    return ok;
}
/* Android takes most of a second for a size: frames go on while it does, so
 * the answer is read by the main loop. Without it the picture is only fitted. */
static void resize_android(void)
{
    for (int i = 0; i < MAX_DISPLAYS; i++) {
        struct win *win = &wins[i];
        if (!win->used || !win->resize || win->asked) continue;
        win->resize = 0;
        int lw, lh;
        android_size(win->tw, win->th, win->w, win->h, &lw, &lh);
        if (lw == win->lw && lh == win->lh) continue;
        char line[48];
        snprintf(line, sizeof line, "size %u %d %d\n", win->id, lw, lh);
        int fd = ask_send(line);
        if (fd < 0) continue;
        win->asked = fd;
        win->aw = lw;
        win->ah = lh;
    }
}
static void resized(struct win *win)
{
    int ok = answer(win->asked);
    win->asked = 0;
    if (!ok) return;
    win->lw = win->aw;
    win->lh = win->ah;
    apply_view(win);
    wl_surface_commit(win->surface);
}
/* Android is asked this long after the last change of size, frames or not. */
#define SETTLE_MS 30
static int64_t sized_at;
/* The window's size; 0: up to us. */
static void top_configure(void *d, struct xdg_toplevel *t, int32_t w, int32_t h, struct wl_array *s)
{
    struct win *win = d;
    if (w <= 0 || h <= 0) return;
    win->tw = w;
    win->th = h;
    win->resize = 1;
    sized_at = now_ms();
}
/* Closed by the user: hidden at once, so the other windows take the room
 * while Android ends the app and unplugs its display, which closes the window
 * (drop_window). With nobody to ask, everything closes. */
static void top_close(void *d, struct xdg_toplevel *t)
{
    struct win *win = d;
    char line[32];
    snprintf(line, sizeof line, "close %u\n", win->id);
    int fd = ask_send(line);
    if (fd < 0) leave();
    close(fd); /* shortcut: a refused close leaves the window hidden, read the answer if that happens */
    win->closing = 1;
    win->resize = 0;
    wl_surface_attach(win->surface, NULL, 0, 0);
    wl_surface_commit(win->surface);
}
static const struct xdg_toplevel_listener top_l = {.configure = top_configure, .close = top_close};

static void buf_release(void *d, struct wl_buffer *b)
{
    int *busy = d;
    *busy = 0;
}
static const struct wl_buffer_listener buf_l = {.release = buf_release};

/* The app_id a display's window gets: the name of the app's menu entry
 * (eidolon-android-PACKAGE.desktop), so that the dock and recents show its icon.
 * eidolon-android-mini lists "DISPLAY PACKAGE" in the file slots by the socket. */
static const char *slots_path = "/run/eidolon-android-sock/slots";
static void app_id_of(uint32_t id, char *out, size_t n)
{
    snprintf(out, n, "eidolon-android");
    FILE *f = fopen(slots_path, "r");
    if (!f) return;
    unsigned d;
    char pkg[128];
    while (fscanf(f, "%u %127s", &d, pkg) == 2)
        if (d == id) {
            snprintf(out, n, "eidolon-android-%s", pkg);
            break;
        }
    fclose(f);
}

static struct win *window_for(uint32_t id, uint32_t w, uint32_t h)
{
    struct win *free_slot = NULL;
    for (int i = 0; i < MAX_DISPLAYS; i++) {
        if (wins[i].used && wins[i].id == id) return &wins[i];
        if (!wins[i].used && !free_slot) free_slot = &wins[i];
    }
    if (!free_slot) return NULL;
    struct win *win = free_slot;
    memset(win, 0, sizeof *win);
    win->used = 1;
    win->id = id;
    win->w = w;
    win->h = h;
    win->pending = -1;
    win->last = -1;
    win->input_fd = -1;
    size_t size = (size_t)w * h * 4;
    for (int i = 0; i < NBUF; i++) {
        int fd = memfd_create("eidolon-android-window", MFD_CLOEXEC);
        if (fd < 0 || ftruncate(fd, size) < 0) { perror("memfd"); exit(1); }
        win->mem[i] = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
        struct wl_shm_pool *pool = wl_shm_create_pool(shm, fd, size);
        win->buf[i] = wl_shm_pool_create_buffer(pool, 0, w, h, w * 4, WL_SHM_FORMAT_XRGB8888);
        wl_buffer_add_listener(win->buf[i], &buf_l, &win->busy[i]);
        wl_shm_pool_destroy(pool);
        close(fd);
    }
    win->surface = wl_compositor_create_surface(compositor);
    win->view = wp_viewporter_get_viewport(viewporter, win->surface);
    win->lw = w;
    win->lh = h;
    win->xs = xdg_wm_base_get_xdg_surface(wm, win->surface);
    xdg_surface_add_listener(win->xs, &xs_l, win);
    win->top = xdg_surface_get_toplevel(win->xs);
    xdg_toplevel_add_listener(win->top, &top_l, win);
    char title[64];
    snprintf(title, sizeof title, "Android %u", id);
    xdg_toplevel_set_title(win->top, title);
    char app_id[160];
    app_id_of(id, app_id, sizeof app_id);
    xdg_toplevel_set_app_id(win->top, app_id);
    wl_surface_commit(win->surface);
    fprintf(stderr, "eidolon-android-window: display %u: window %ux%u (scale %d)\n", id, w, h, scale);
    return win;
}

/* Its display is gone. The last window takes the program with it: no window
 * left is what lets Android sleep (eidolon-power). */
static void drop_window(uint32_t id)
{
    int left = 0;
    for (int i = 0; i < MAX_DISPLAYS; i++) {
        struct win *win = &wins[i];
        if (!win->used) continue;
        if (win->id != id) { left = 1; continue; }
        if (ack_wait && ack_wait == win->zshown) flush_ack();
        for (int f = 0; f <= FINGERS; f++)
            if (fingers[f].win == win) fingers[f].down = 0;
        if (pointed == win) pointed = NULL;
        if (keyed == win) no_keys();
        if (text_in == win) text_in = NULL, text_on = 0;
        if (win->input_fd >= 0) close(win->input_fd);
        if (win->asked) close(win->asked);
        win->asked = 0;
        xdg_toplevel_destroy(win->top);
        xdg_surface_destroy(win->xs);
        wp_viewport_destroy(win->view);
        wl_surface_destroy(win->surface);
        for (int b = 0; b < NBUF; b++) {
            wl_buffer_destroy(win->buf[b]);
            munmap(win->mem[b], (size_t)win->w * win->h * 4);
        }
        win->used = 0;
    }
    if (!left) leave();
}

/* A text picture of the frame, 48 columns, lighter = denser; and how much of
 * it is not black. */
static void thumb(struct win *win, const uint32_t *px)
{
    static const char ramp[] = " .:-=+*#%@";
    time_t now = time(NULL);
    if (!thumb_every || (win->last_thumb && now - win->last_thumb < thumb_every)) return;
    enum { COLS = 48 };
    int rows = (int)((uint64_t)COLS * win->h / win->w / 2);
    if (rows < 1) rows = 1;
    if (rows > 64) rows = 64;
    char text[64 * (COLS + 1) + 1];
    size_t n = 0;
    uint32_t sum = 2166136261u;
    unsigned lit = 0;
    for (int r = 0; r < rows; r++) {
        for (int c = 0; c < COLS; c++) {
            uint32_t v = px[(size_t)(win->h * (2 * r + 1) / (2 * rows)) * win->w + win->w * (2 * c + 1) / (2 * COLS)];
            unsigned y = ((v >> 16 & 255) * 3 + (v >> 8 & 255) * 6 + (v & 255)) / 10;
            sum = (sum ^ (v & 0xffffff)) * 16777619u;
            lit += y > 8;
            text[n++] = ramp[y * 9 / 255];
        }
        text[n++] = '\n';
    }
    text[n] = 0;
    if (win->last_thumb && sum == win->last_sum) return;
    win->last_thumb = now;
    win->last_sum = sum;
    fprintf(stderr, "eidolon-android-window: display %u, frame %llu (%llu dropped), %u%% not black:\n%s", win->id,
            (unsigned long long)win->frames, (unsigned long long)win->dropped, lit * 100 / (rows * COLS), text);
}

/* Copies one Android RGBA frame (dma-buf, rows of `stride` pixels) into a
 * free XRGB buffer of the window and shows it. */
static void show(struct win *win, int fd, uint32_t stride)
{
    int b = win->pending;
    for (int i = 0; b < 0 && i < NBUF; i++)
        if (!win->busy[i] && i != win->last) b = i; /* the last one is compared with */
    win->frames++;
    if (b < 0) { win->dropped++; return; }
    off_t size = lseek(fd, 0, SEEK_END);
    size_t need = (size_t)stride * win->h * 4;
    if (size < 0 || (size_t)size < need) {
        fprintf(stderr, "eidolon-android-window: buffer %lld bytes, frame needs %zu\n", (long long)size, need);
        return;
    }
    uint8_t *src = mmap(NULL, need, PROT_READ, MAP_SHARED, fd, 0);
    if (src == MAP_FAILED) { perror("mmap frame"); return; }
    struct dma_buf_sync sync = {DMA_BUF_SYNC_START | DMA_BUF_SYNC_READ};
    ioctl(fd, DMA_BUF_IOCTL_SYNC, &sync);
    uint32_t *dst = win->mem[b];
    for (uint32_t y = 0; y < win->h; y++) {
        const uint8_t *s = src + (size_t)y * stride * 4;
        uint32_t *d = dst + (size_t)y * win->w;
        for (uint32_t x = 0; x < win->w; x++, s += 4)
            d[x] = 0xff000000u | (uint32_t)s[0] << 16 | (uint32_t)s[1] << 8 | s[2];
    }
    sync.flags = DMA_BUF_SYNC_END | DMA_BUF_SYNC_READ;
    ioctl(fd, DMA_BUF_IOCTL_SYNC, &sync);
    munmap(src, need);
    thumb(win, dst);
    /* The same picture again: nothing to redraw, for the compositor or the panel. */
    if (win->pending < 0 && win->last >= 0 && win->last != b && !memcmp(dst, win->mem[win->last], (size_t)win->w * win->h * 4)) return;
    /* Before the compositor has placed the window it may not be drawn to:
     * the newest frame waits for that. */
    if (win->configured) present(win, b);
    else win->pending = b;
}

static void frame(int conn)
{
    char data[4096];
    char cbuf[CMSG_SPACE(sizeof(int) * 8)];
    struct iovec iov = {data, sizeof data};
    struct msghdr m = {.msg_iov = &iov, .msg_iovlen = 1, .msg_control = cbuf, .msg_controllen = sizeof cbuf};
    ssize_t n = recvmsg(conn, &m, MSG_CMSG_CLOEXEC);
    int fds[8], nfd = 0;
    for (struct cmsghdr *c = CMSG_FIRSTHDR(&m); c; c = CMSG_NXTHDR(&m, c))
        if (c->cmsg_level == SOL_SOCKET && c->cmsg_type == SCM_RIGHTS)
            for (size_t i = 0; i < (c->cmsg_len - CMSG_LEN(0)) / sizeof(int) && nfd < 8; i++)
                fds[nfd++] = ((int *)CMSG_DATA(c))[i];
    struct wire_frame f = {0};
    int held = 0;
    if (n >= (ssize_t)sizeof f) memcpy(&f, data, sizeof f);
    if (n > 0 && (f.magic != WIRE_MAGIC || f.version != WIRE_VERSION)) {
        fprintf(stderr, "eidolon-android-window: eidolon-composer speaks another version of the protocol; "
                        "update eidolon-android-window and the android-tools binaries together\n");
        exit(1);
    }
    if (n > 0 && !f.width) drop_window(f.display);
    if (n > 0 && f.width && f.height && f.width <= 16384 && f.height <= 16384) {
        const int32_t *ints = (const int32_t *)(data + sizeof f);
        uint32_t nints = f.nints;
        if (sizeof f + nints * 4 > (size_t)n) nints = 0;
        if (!logged_handle) {
            fprintf(stderr, "eidolon-android-window: first frame %ux%u, stride %u, %d fds, handle ints:", f.width, f.height, f.stride, nfd);
            for (uint32_t i = 0; i < nints; i++) fprintf(stderr, " %d", ints[i]);
            fprintf(stderr, "\n");
            logged_handle = 1;
        }
        /* The stride gralloc itself named; for an image where it could not
         * be asked, what Qualcomm's handles say, else no padding. */
        uint32_t stride = f.stride;
        if (stride < f.width) {
            stride = f.width;
            if (nints > 3 && (uint32_t)ints[0] == QTI_MAGIC) { /* magic, flags, width, height */
                stride = ints[2];
            } else if (nints >= 16 && ints[0] == 0 && ints[1] == 1 && /* QTI SnapHandle (Android 16+) */
                       ints[6] == (int)f.width && ints[7] == (int)f.height &&
                       ints[4] >= ints[6] && ints[5] >= ints[7]) {
                stride = ints[4]; /* aligned width in pixels */
            }
            if (stride < f.width) stride = f.width;
        }
        struct win *win = window_for(f.display, f.width, f.height);
        struct zbuf *z = NULL;
        if (win && win->closing) win = NULL; /* a late frame must not show it again */
        /* The text picture of the debug log reads the pixels: copy then. */
        if (win && nfd > 0 && win->configured && !thumb_every && f.width == win->w && f.height == win->h)
            z = zimport(fds[0], f.width, f.height, stride);
        if (z) {
            win->frames++;
            held = zshow(win, z, conn, f.seq);
        } else if (win && nfd > 0) {
            show(win, fds[0], stride);
        }
    }
    for (int i = 0; i < nfd; i++) close(fds[i]);
    if (n > 0 && !held) send_ack(conn, f.seq);
}

int main(int argc, char **argv)
{
    const char *path = argc > 1 ? argv[1] : "/run/eidolon-android-sock/display";
    if (getenv("EIDOLON_WINDOW_SCALE")) scale = atoi(getenv("EIDOLON_WINDOW_SCALE"));
    if (scale < 1) scale = 1;
    if (getenv("EIDOLON_WINDOW_THUMB")) thumb_every = atoi(getenv("EIDOLON_WINDOW_THUMB"));
    dpy = wl_display_connect(NULL);
    if (!dpy) { fprintf(stderr, "eidolon-android-window: no Wayland display\n"); return 1; }
    struct wl_registry *reg = wl_display_get_registry(dpy);
    wl_registry_add_listener(reg, &reg_l, NULL);
    wl_display_roundtrip(dpy);
    if (seat && text_manager)
        zwp_text_input_v3_add_listener(text = zwp_text_input_manager_v3_get_text_input(text_manager, seat), &text_l, NULL);
    if (seat && data_manager)
        wl_data_device_add_listener(data_device = wl_data_device_manager_get_data_device(data_manager, seat), &data_device_l, NULL);
    if (!compositor || !shm || !wm || !viewporter) {
        fprintf(stderr, "eidolon-android-window: compositor lacks xdg-shell, shm or viewporter\n");
        return 1;
    }

    int ls = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
    struct sockaddr_un a = {.sun_family = AF_UNIX};
    snprintf(a.sun_path, sizeof a.sun_path, "%s", path);
    unlink(path);
    if (bind(ls, (struct sockaddr *)&a, sizeof a) < 0 || listen(ls, 1) < 0) {
        fprintf(stderr, "eidolon-android-window: %s: %s\n", path, strerror(errno));
        return 1;
    }
    chmod(path, 0666); /* eidolon-composer runs as Android's system user */
    fprintf(stderr, "eidolon-android-window: waiting for eidolon-composer on %s\n", path);
    ime_listen(path);
    signal(SIGCHLD, SIG_IGN); /* src_send's */

    int conn = -1;
    for (;;) {
        wl_display_flush(dpy);
        enum { WAYLAND, COMPOSER, IME_NEW, IME, CLIP, KEYBOARD, SIZES, N = SIZES + MAX_DISPLAYS };
        struct pollfd p[N] = {
            [WAYLAND] = {wl_display_get_fd(dpy), POLLIN, 0}, [COMPOSER] = {conn >= 0 ? conn : ls, POLLIN, 0},
            [IME_NEW] = {ime_ls, POLLIN, 0}, [IME] = {ime_fd, ime_out.n ? POLLIN | POLLOUT : POLLIN, 0},
            [CLIP] = {clip_fd, POLLIN, 0}, [KEYBOARD] = {osk_fd, POLLIN, 0}};
        int waiting = 0;
        for (int i = 0; i < MAX_DISPLAYS; i++) {
            waiting |= wins[i].used && wins[i].resize && !wins[i].asked;
            p[SIZES + i] = (struct pollfd){wins[i].used && wins[i].asked ? wins[i].asked : -1, POLLIN, 0};
        }
        /* The next thing that is due by the clock; most of the time nothing is. */
        int64_t due[] = {ack_wait ? ack_due : 0, waiting ? sized_at + SETTLE_MS : 0, repeat_at, put_away_at, osk_gone_at};
        int64_t first = 0, now = now_ms();
        for (unsigned i = 0; i < sizeof due / sizeof *due; i++)
            if (due[i] && (!first || due[i] < first)) first = due[i];
        int ready = poll(p, N, !first ? -1 : first > now ? (int)(first - now) : 0);
        if (ready < 0 && errno != EINTR) break;
        if (ready < 0) continue;
        now = now_ms();
        /* A compositor that keeps the buffer (screen off) may not stall Android. */
        if (ack_wait && now >= ack_due) flush_ack();
        for (int i = 0; i < MAX_DISPLAYS; i++)
            if (p[SIZES + i].revents && wins[i].used && wins[i].asked) resized(&wins[i]);
        if (waiting && now - sized_at >= SETTLE_MS) resize_android();
        if (p[IME].revents & POLLOUT) ime_flush();
        if (ime_fd >= 0 && p[IME].revents & (POLLIN | POLLHUP | POLLERR)) ime_read(from_android);
        if (p[IME_NEW].revents && ime_accept()) {
            clip_known = 0;
            clip_last.n = 0;
            clip_fetch();
        }
        if (ime_fd < 0) field.flags = 0;
        if (p[CLIP].revents) clip_read();
        if (p[KEYBOARD].revents) osk_changed();
        if (repeat_at && now >= repeat_at) key_repeat();
        text_sync(0);
        if (p[WAYLAND].revents & POLLIN) {
            if (wl_display_dispatch(dpy) < 0) break;
        } else {
            wl_display_dispatch_pending(dpy);
        }
        if (p[COMPOSER].revents & (POLLHUP | POLLERR)) {
            ack_wait = NULL;
            for (int i = 0; i < NZ; i++) zdrop(&zbufs[i]);
            close(conn);
            conn = -1;
            fprintf(stderr, "eidolon-android-window: eidolon-composer went away\n");
        } else if (p[COMPOSER].revents & POLLIN) {
            if (conn < 0) {
                conn = accept4(ls, NULL, NULL, SOCK_CLOEXEC);
                fprintf(stderr, "eidolon-android-window: eidolon-composer connected\n");
            } else {
                frame(conn);
            }
        }
    }
    return 0;
}
