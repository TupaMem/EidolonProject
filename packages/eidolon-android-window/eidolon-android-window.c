/*
 * eidolon-android-window: the Arch side of windowed Android apps. eidolon-composer
 * (the small Android's display HAL) sends each composed frame of an Android
 * display over a unix socket; this shows every display in its own Wayland
 * window (xdg-shell), so Hyprland places it like any other app.
 *
 *   eidolon-android-window [SOCKET]   (default /run/eidolon-android-sock/display)
 *
 * First version: the frame (a gralloc dma-buf) is copied by the CPU into
 * wl_shm. Input back to Android is not done yet.
 * NOT TESTED ON A PHONE YET (2026-12-20).
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/dma-buf.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>
#include <wayland-client.h>
#include "xdg-shell-client-protocol.h"

#define MAX_DISPLAYS 8
#define QTI_MAGIC 0x676d736d /* "gmsm": the Qualcomm gralloc handle */

struct wire_frame {
    uint32_t magic, type, display, width, height;
    int32_t format;
    uint32_t nfds, nints;
};

struct win {
    int used;
    uint32_t id, w, h;
    struct wl_surface *surface;
    struct xdg_surface *xs;
    struct xdg_toplevel *top;
    int configured, closed;
    struct wl_buffer *buf[2];
    void *mem[2];
    int busy[2], next;
};

static struct wl_display *dpy;
static struct wl_compositor *compositor;
static struct wl_shm *shm;
static struct xdg_wm_base *wm;
static struct win wins[MAX_DISPLAYS];
static int scale = 3;
static int logged_handle;

static void ping(void *d, struct xdg_wm_base *b, uint32_t serial) { xdg_wm_base_pong(b, serial); }
static const struct xdg_wm_base_listener wm_l = {.ping = ping};

static void global(void *d, struct wl_registry *r, uint32_t name, const char *iface, uint32_t v)
{
    if (!strcmp(iface, wl_compositor_interface.name))
        compositor = wl_registry_bind(r, name, &wl_compositor_interface, 4);
    else if (!strcmp(iface, wl_shm_interface.name))
        shm = wl_registry_bind(r, name, &wl_shm_interface, 1);
    else if (!strcmp(iface, xdg_wm_base_interface.name)) {
        wm = wl_registry_bind(r, name, &xdg_wm_base_interface, 1);
        xdg_wm_base_add_listener(wm, &wm_l, NULL);
    }
}
static void global_remove(void *d, struct wl_registry *r, uint32_t name) {}
static const struct wl_registry_listener reg_l = {.global = global, .global_remove = global_remove};

static void xs_configure(void *d, struct xdg_surface *xs, uint32_t serial)
{
    struct win *w = d;
    xdg_surface_ack_configure(xs, serial);
    w->configured = 1;
}
static const struct xdg_surface_listener xs_l = {.configure = xs_configure};
static void top_configure(void *d, struct xdg_toplevel *t, int32_t w, int32_t h, struct wl_array *s) {}
static void top_close(void *d, struct xdg_toplevel *t) { ((struct win *)d)->closed = 1; }
static const struct xdg_toplevel_listener top_l = {.configure = top_configure, .close = top_close};

static void buf_release(void *d, struct wl_buffer *b)
{
    int *busy = d;
    *busy = 0;
}
static const struct wl_buffer_listener buf_l = {.release = buf_release};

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
    size_t size = (size_t)w * h * 4;
    for (int i = 0; i < 2; i++) {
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
    wl_surface_set_buffer_scale(win->surface, scale);
    win->xs = xdg_wm_base_get_xdg_surface(wm, win->surface);
    xdg_surface_add_listener(win->xs, &xs_l, win);
    win->top = xdg_surface_get_toplevel(win->xs);
    xdg_toplevel_add_listener(win->top, &top_l, win);
    char title[64];
    snprintf(title, sizeof title, "Android %u", id);
    xdg_toplevel_set_title(win->top, title);
    xdg_toplevel_set_app_id(win->top, "eidolon-android");
    wl_surface_commit(win->surface);
    fprintf(stderr, "eidolon-android-window: display %u: window %ux%u (scale %d)\n", id, w, h, scale);
    return win;
}

/* Copies one Android RGBA frame (dma-buf, rows of `stride` pixels) into the
 * window's free XRGB buffer and shows it. */
static void show(struct win *win, int fd, uint32_t stride, uint32_t rows)
{
    if (!win->configured || win->closed) return;
    int b = win->busy[win->next] ? !win->next : win->next;
    if (win->busy[b]) return; /* both still with the compositor: drop */
    off_t size = lseek(fd, 0, SEEK_END);
    size_t need = (size_t)stride * rows * 4;
    if (size < 0 || (size_t)size < need) {
        fprintf(stderr, "eidolon-android-window: buffer %lld bytes, frame needs %zu\n", (long long)size, need);
        return;
    }
    uint8_t *src = mmap(NULL, need, PROT_READ, MAP_SHARED, fd, 0);
    if (src == MAP_FAILED) { perror("mmap frame"); return; }
    struct dma_buf_sync sync = {DMA_BUF_SYNC_START | DMA_BUF_SYNC_READ};
    ioctl(fd, DMA_BUF_IOCTL_SYNC, &sync);
    uint32_t *dst = win->mem[b];
    for (uint32_t y = 0; y < win->h && y < rows; y++) {
        const uint8_t *s = src + (size_t)y * stride * 4;
        uint32_t *d = dst + (size_t)y * win->w;
        for (uint32_t x = 0; x < win->w; x++, s += 4)
            d[x] = 0xff000000u | (uint32_t)s[0] << 16 | (uint32_t)s[1] << 8 | s[2];
    }
    sync.flags = DMA_BUF_SYNC_END | DMA_BUF_SYNC_READ;
    ioctl(fd, DMA_BUF_IOCTL_SYNC, &sync);
    munmap(src, need);
    win->busy[b] = 1;
    win->next = !b;
    wl_surface_attach(win->surface, win->buf[b], 0, 0);
    wl_surface_damage_buffer(win->surface, 0, 0, win->w, win->h);
    wl_surface_commit(win->surface);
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
    struct wire_frame f;
    if (n >= (ssize_t)sizeof f) {
        memcpy(&f, data, sizeof f);
        const int32_t *ints = (const int32_t *)(data + sizeof f);
        uint32_t nints = f.nints;
        if (sizeof f + nints * 4 > (size_t)n) nints = 0;
        if (!logged_handle) {
            fprintf(stderr, "eidolon-android-window: first frame %ux%u, %u fds, handle ints:", f.width, f.height, nfd);
            for (uint32_t i = 0; i < nints; i++) fprintf(stderr, " %d", ints[i]);
            fprintf(stderr, "\n");
            logged_handle = 1;
        }
        uint32_t stride = f.width, rows = f.height;
        if (nints > 3 && (uint32_t)ints[0] == QTI_MAGIC) { /* magic, flags, width, height */
            stride = ints[2];
            rows = ints[3];
        } else if (nints >= 16 && ints[0] == 0 && ints[1] == 1 && /* QTI SnapHandle (Android 16+) */
                   ints[6] == (int)f.width && ints[7] == (int)f.height &&
                   ints[4] >= ints[6] && ints[5] >= ints[7]) {
            stride = ints[4]; /* aligned width in pixels */
            rows = ints[5];
        }
        struct win *win = window_for(f.display, f.width, f.height);
        if (win && nfd > 0) show(win, fds[0], stride, rows);
    }
    for (int i = 0; i < nfd; i++) close(fds[i]);
    char ack = 1;
    if (n > 0) send(conn, &ack, 1, MSG_NOSIGNAL);
}

int main(int argc, char **argv)
{
    const char *path = argc > 1 ? argv[1] : "/run/eidolon-android-sock/display";
    if (getenv("EIDOLON_WINDOW_SCALE")) scale = atoi(getenv("EIDOLON_WINDOW_SCALE"));
    if (scale < 1) scale = 1;
    dpy = wl_display_connect(NULL);
    if (!dpy) { fprintf(stderr, "eidolon-android-window: no Wayland display\n"); return 1; }
    struct wl_registry *reg = wl_display_get_registry(dpy);
    wl_registry_add_listener(reg, &reg_l, NULL);
    wl_display_roundtrip(dpy);
    if (!compositor || !shm || !wm) { fprintf(stderr, "eidolon-android-window: compositor lacks xdg-shell or shm\n"); return 1; }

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

    int conn = -1;
    for (;;) {
        wl_display_flush(dpy);
        struct pollfd p[2] = {{wl_display_get_fd(dpy), POLLIN, 0}, {conn >= 0 ? conn : ls, POLLIN, 0}};
        if (poll(p, 2, -1) < 0 && errno != EINTR) break;
        if (p[0].revents & POLLIN) {
            if (wl_display_dispatch(dpy) < 0) break;
        } else {
            wl_display_dispatch_pending(dpy);
        }
        if (p[1].revents & (POLLHUP | POLLERR)) {
            close(conn);
            conn = -1;
            fprintf(stderr, "eidolon-android-window: eidolon-composer went away\n");
        } else if (p[1].revents & POLLIN) {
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
