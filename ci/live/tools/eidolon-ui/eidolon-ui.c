// eidolon-ui: the on-screen installer of the live system, in the steps of
// Android's first-time setup: welcome -> Wi-Fi (list, password) -> package
// sets -> root password for SSH -> install with progress -> a black screen
// with the address for SSH, off while someone is logged in. Material You look
// (dark, orange), Roboto, Material Icons, animations, an own screen keyboard.
//
// LVGL draws into a DRM dumb buffer (no GPU, no libdrm, the same legacy mode
// set as eidolon-drm-test), only the changed parts go to the panel, touch comes
// from evdev, and every action is a call of eidolon-installer, the shell back end
// that also works over SSH. Runs as root under busybox init (screen-run).
// Nothing here touches the phone's storage. Static binary, built by
// ci/live/tools/eidolon-ui/build.sh; eidolon-ui --dump / --shots draw it on a PC.
#define _GNU_SOURCE
#include <ctype.h>
#include <dirent.h>
#include <drm/drm.h>
#include <drm/drm_mode.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <poll.h>
#include <math.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "lvgl.h"

// Fonts built in by build.sh (Roboto, Material Icons).
extern const unsigned char eidolon_roboto[], eidolon_roboto_medium[], eidolon_icons[];
extern const unsigned int eidolon_roboto_len, eidolon_roboto_medium_len, eidolon_icons_len;

#define BACKEND "eidolon-installer"
// The screen's language for the back end's texts: every call runs as
// "env EIDOLON_LANG=xx eidolon-installer ..." (no setenv: the state thread forks).
static const char *volatile eidolon_lang = "EIDOLON_LANG=ru";

// ---------------------------------------------------------------- DRM ---

static struct {
    int fd;
    uint32_t crtc, conn, fb[2], pitch, w, h;
    uint8_t *map[2];
    size_t size;
    int cur, flip, flip_fails, flipped;
    struct drm_mode_modeinfo mode;
} drm = {.fd = -1, .flip = 1};
// EIDOLON_UI_FLIP=0 (screen-run reads /etc/eidolon/ui.env): a mode set per
// frame, never a page flip (a check for colours that change once flips start).

static uint8_t *shadow;  // what LVGL draws into, copied to the panel per frame

static int xioctl(unsigned long req, void *arg)
{
    int r;
    do {
        r = ioctl(drm.fd, req, arg);
    } while (r == -1 && (errno == EINTR || errno == EAGAIN));
    return r;
}

static void *zalloc(size_t n)
{
    void *p = calloc(n ? n : 1, 1);
    if (!p) {
        fprintf(stderr, "eidolon-ui: out of memory\n");
        exit(1);
    }
    return p;
}

static int spr_apply(int fd, uint32_t crtc);

// Connector, mode and CRTC as eidolon-drm-test picks them: the first connected
// DSI connector, its 60 Hz mode if there is one.
static int drm_setup(const char *dev)
{
    drm.fd = open(dev, O_RDWR | O_CLOEXEC);
    if (drm.fd < 0)
        return -1;
    if (ioctl(drm.fd, DRM_IOCTL_SET_MASTER, 0) != 0)
        fprintf(stderr, "eidolon-ui: not DRM master (%s)\n", strerror(errno));
    struct drm_mode_card_res res = {0};
    if (xioctl(DRM_IOCTL_MODE_GETRESOURCES, &res))
        return -1;
    uint32_t *crtcs = zalloc(res.count_crtcs * 4), *conns = zalloc(res.count_connectors * 4);
    uint32_t *encs = zalloc(res.count_encoders * 4), *fbs = zalloc(res.count_fbs * 4);
    res.crtc_id_ptr = (uintptr_t)crtcs;
    res.connector_id_ptr = (uintptr_t)conns;
    res.encoder_id_ptr = (uintptr_t)encs;
    res.fb_id_ptr = (uintptr_t)fbs;
    if (xioctl(DRM_IOCTL_MODE_GETRESOURCES, &res))
        return -1;
    int found = 0, found_dsi = 0;
    uint32_t enc_id = 0, enc0 = 0;
    for (uint32_t i = 0; i < res.count_connectors; i++) {
        struct drm_mode_get_connector c = {.connector_id = conns[i]};
        if (xioctl(DRM_IOCTL_MODE_GETCONNECTOR, &c))
            continue;
        struct drm_mode_modeinfo *modes = zalloc(c.count_modes * sizeof(*modes));
        uint32_t *cencs = zalloc(c.count_encoders * 4);
        uint32_t *props = zalloc(c.count_props * 4);
        uint64_t *vals = zalloc(c.count_props * 8);
        c.modes_ptr = (uintptr_t)modes;
        c.encoders_ptr = (uintptr_t)cencs;
        c.props_ptr = (uintptr_t)props;
        c.prop_values_ptr = (uintptr_t)vals;
        if (xioctl(DRM_IOCTL_MODE_GETCONNECTOR, &c) == 0 && c.connection == 1 && c.count_modes > 0 &&
            (!found || (c.connector_type == DRM_MODE_CONNECTOR_DSI && !found_dsi))) {
            drm.conn = c.connector_id;
            drm.mode = modes[0];
            for (uint32_t m = 0; m < c.count_modes; m++)
                if (modes[m].vrefresh == 60) {
                    drm.mode = modes[m];
                    break;
                }
            enc_id = c.encoder_id;
            enc0 = c.count_encoders ? cencs[0] : 0;
            found = 1;
            found_dsi = c.connector_type == DRM_MODE_CONNECTOR_DSI;
        }
        free(modes);
        free(cencs);
        free(props);
        free(vals);
    }
    if (!found) {
        fprintf(stderr, "eidolon-ui: no connected connector with a mode\n");
        return -1;
    }
    uint32_t ids[2] = {enc_id, enc0};
    for (int e = 0; e < 2 && !drm.crtc; e++) {
        struct drm_mode_get_encoder enc = {.encoder_id = ids[e]};
        if (!ids[e] || xioctl(DRM_IOCTL_MODE_GETENCODER, &enc))
            continue;
        if (enc.crtc_id) {
            drm.crtc = enc.crtc_id;
            break;
        }
        for (uint32_t i = 0; i < res.count_crtcs && i < 32; i++)
            if (enc.possible_crtcs & (1u << i)) {
                drm.crtc = crtcs[i];
                break;
            }
    }
    if (!drm.crtc) {
        fprintf(stderr, "eidolon-ui: no CRTC for the connector\n");
        return -1;
    }
    drm.w = drm.mode.hdisplay;
    drm.h = drm.mode.vdisplay;
    for (int b = 0; b < 2; b++) {
        struct drm_mode_create_dumb dumb = {.width = drm.w, .height = drm.h, .bpp = 32};
        if (xioctl(DRM_IOCTL_MODE_CREATE_DUMB, &dumb))
            return -1;
        struct drm_mode_fb_cmd fb = {.width = drm.w, .height = drm.h, .pitch = dumb.pitch,
                                     .bpp = 32, .depth = 24, .handle = dumb.handle};
        if (xioctl(DRM_IOCTL_MODE_ADDFB, &fb))
            return -1;
        struct drm_mode_map_dumb map = {.handle = dumb.handle};
        if (xioctl(DRM_IOCTL_MODE_MAP_DUMB, &map))
            return -1;
        drm.map[b] = mmap(NULL, dumb.size, PROT_READ | PROT_WRITE, MAP_SHARED, drm.fd, (off_t)map.offset);
        if (drm.map[b] == MAP_FAILED)
            return -1;
        memset(drm.map[b], 0, dumb.size);
        drm.fb[b] = fb.fb_id;
        drm.pitch = dumb.pitch;
        drm.size = dumb.size;
    }
    struct drm_mode_crtc set = {.crtc_id = drm.crtc, .fb_id = drm.fb[0], .count_connectors = 1,
                                .set_connectors_ptr = (uintptr_t)&drm.conn, .mode = drm.mode,
                                .mode_valid = 1};
    if (xioctl(DRM_IOCTL_MODE_SETCRTC, &set))
        return -1;
    printf("eidolon-ui: %ux%u %s, connector %u, CRTC %u\n", drm.w, drm.h, drm.mode.name, drm.conn, drm.crtc);
    spr_apply(drm.fd, drm.crtc);
    return 0;
}

// ---------------------------------------------------------------- SPR ---
//
// Sub-pixel rendering for a PenTile panel that runs "SPR in AP" (the panel's
// own on-command says so): the display controller's DSPP SPR block packs RGB
// into the panel's sub-pixel layout. The bootloader sets that block up for
// the splash, so the first frames look right; the first time the screen goes
// off the display controller loses power and the block comes back empty. The
// kernel puts back only what was set through the CRTC property
// SDE_SPR_INIT_CFG_V<n> (Android's display HAL sets it), so without it the
// panel gets plain RGB and every colour shifts to green (2026-12-21: orange
// UI turned green at the first screen off; the block at DSPP0 + 0x15400
// read 00281127 ... before, zeros after).
//
// The layout is struct drm_msm_spr_init_cfg of the msm display driver
// (include/uapi/display/drm/msm_drm_pp.h); the kernel checks the size.
struct eidolon_spr_init_cfg {
    uint64_t flags;
    uint16_t cfg0, cfg1, cfg2, cfg3, cfg4, cfg5, cfg6, cfg7, cfg8, cfg9;
    uint32_t cfg10;
    uint16_t cfg11[4], cfg12[4], cfg13[4], cfg14[5], cfg15[32];
    int32_t cfg16[16], cfg17[24];
    uint16_t cfg18_en;
    uint8_t cfg18[7];
};
_Static_assert(sizeof(struct eidolon_spr_init_cfg) == 304, "drm_msm_spr_init_cfg is 304 bytes on arm64");

// profile: (device oneplus-dodge, panel AA569 P 3 A0019) the bootloader's SPR
// set-up, read back from the registers (config 0x00281127, cfg17 at +0x24,
// cfg16 at +0x34) and turned into the driver's fields
// (reg_dmav1_setup_spr_init_common / _kickoff). EIDOLON_UI_SPR=0 leaves the
// block alone.
static const struct eidolon_spr_init_cfg spr_dodge = {
    .cfg0 = 1, .cfg1 = 1, .cfg2 = 1, .cfg5 = 8, .cfg6 = 2, .cfg7 = 2,
    .cfg11 = {1, 0, 1, 0},
    .cfg16 = {0x80, 0x100, 0x80, 0, 0x56, 0xf1, 0xa4, 0x15,
              0x34, 0xcc, 0xcc, 0x34, 0x15, 0xa4, 0xf1, 0x56},
    .cfg17 = {30, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
              2, 30, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0},
};

// Sets SDE_SPR_INIT_CFG_V<n> on the CRTC once; the driver keeps it in the
// CRTC's state and writes the block again after every power collapse.
// Returns 1 when set, 0 when the CRTC has no such property, -1 on errors.
static int spr_apply(int fd, uint32_t crtc)
{
    const char *e = getenv("EIDOLON_UI_SPR");
    if (e && !strcmp(e, "0")) {
        printf("eidolon-ui: EIDOLON_UI_SPR=0: SPR left as it is\n");
        return 0;
    }
    uint32_t props[128];
    uint64_t vals[128];
    struct drm_mode_obj_get_properties gp = {.props_ptr = (uintptr_t)props,
                                             .prop_values_ptr = (uintptr_t)vals,
                                             .count_props = 128, .obj_id = crtc,
                                             .obj_type = DRM_MODE_OBJECT_CRTC};
    if (ioctl(fd, DRM_IOCTL_MODE_OBJ_GETPROPERTIES, &gp)) {
        fprintf(stderr, "eidolon-ui: CRTC %u properties: %s\n", crtc, strerror(errno));
        return -1;
    }
    uint32_t prop = 0;
    for (uint32_t i = 0; i < gp.count_props && i < 128 && !prop; i++) {
        struct drm_mode_get_property p = {.prop_id = props[i]};
        if (ioctl(fd, DRM_IOCTL_MODE_GETPROPERTY, &p) == 0 &&
            !strncmp(p.name, "SDE_SPR_INIT_CFG_V", 18))
            prop = props[i];
    }
    if (!prop)
        return 0;
    struct drm_mode_create_blob b = {.data = (uintptr_t)&spr_dodge, .length = sizeof(spr_dodge)};
    if (ioctl(fd, DRM_IOCTL_MODE_CREATEPROPBLOB, &b)) {
        fprintf(stderr, "eidolon-ui: SPR blob: %s\n", strerror(errno));
        return -1;
    }
    struct drm_mode_obj_set_property s = {.value = b.blob_id, .prop_id = prop, .obj_id = crtc,
                                          .obj_type = DRM_MODE_OBJECT_CRTC};
    if (ioctl(fd, DRM_IOCTL_MODE_OBJ_SETPROPERTY, &s)) {
        fprintf(stderr, "eidolon-ui: SPR on CRTC %u: %s\n", crtc, strerror(errno));
        return -1;
    }
    printf("eidolon-ui: SPR set on CRTC %u (blob %u, %zu bytes)\n", crtc, b.blob_id, sizeof(spr_dodge));
    return 1;
}

// SPR for a desktop (eidolon-ui --spr, run as root by eidolon-desktop). The
// display driver drops every colour property when the last user of card0
// closes it (msm_lastclose, sde_cp_crtc_clear), so what this program sets for
// its own screen is gone when a compositor starts, and only the DRM master
// may set it again. So this borrows the compositor's own card0
// (pidfd_getfd: the same open file, the compositor stays master), sets the
// property once, and does it again for the next compositor.

#ifndef SYS_pidfd_open
#define SYS_pidfd_open 434
#endif
#ifndef SYS_pidfd_getfd
#define SYS_pidfd_getfd 438
#endif

// The CRTC that shows a picture on the DSI panel, 0 if there is none (yet).
static uint32_t spr_panel_crtc(int fd)
{
    uint32_t conns[64];
    struct drm_mode_card_res res = {0};
    if (ioctl(fd, DRM_IOCTL_MODE_GETRESOURCES, &res) || res.count_connectors > 64)
        return 0;
    res = (struct drm_mode_card_res){.connector_id_ptr = (uintptr_t)conns, .count_connectors = 64};
    if (ioctl(fd, DRM_IOCTL_MODE_GETRESOURCES, &res))
        return 0;
    for (uint32_t i = 0; i < res.count_connectors && i < 64; i++) {
        // one mode asked for: with none the kernel would probe the connector
        struct drm_mode_modeinfo mode;
        struct drm_mode_get_connector c = {.connector_id = conns[i], .count_modes = 1, .modes_ptr = (uintptr_t)&mode};
        if (ioctl(fd, DRM_IOCTL_MODE_GETCONNECTOR, &c) || c.connector_type != DRM_MODE_CONNECTOR_DSI || !c.encoder_id)
            continue;
        struct drm_mode_get_encoder enc = {.encoder_id = c.encoder_id};
        if (ioctl(fd, DRM_IOCTL_MODE_GETENCODER, &enc) || !enc.crtc_id)
            continue;
        struct drm_mode_crtc crtc = {.crtc_id = enc.crtc_id};
        if (ioctl(fd, DRM_IOCTL_MODE_GETCRTC, &crtc) == 0 && crtc.mode_valid)
            return enc.crtc_id;
    }
    return 0;
}

// A copy of process PID's descriptor for DEV if that one is the DRM master.
static int spr_borrow(int pidfd, const char *pid, const char *dev)
{
    char path[300], to[64];
    snprintf(path, sizeof(path), "/proc/%s/fd", pid);
    DIR *d = opendir(path);
    if (!d)
        return -1;
    int got = -1;
    struct dirent *e;
    while (got < 0 && (e = readdir(d))) {
        snprintf(path, sizeof(path), "/proc/%s/fd/%.20s", pid, e->d_name);
        ssize_t n = readlink(path, to, sizeof(to) - 1);
        if (n <= 0)
            continue;
        to[n] = 0;
        if (strcmp(to, dev))
            continue;
        got = (int)syscall(SYS_pidfd_getfd, pidfd, atoi(e->d_name), 0);
        // libdrm's drmIsMaster: only the master may authenticate a magic
        struct drm_auth a = {0};
        if (got >= 0 && ioctl(got, DRM_IOCTL_AUTH_MAGIC, &a) && errno == EACCES) {
            close(got);
            got = -1;
        }
    }
    closedir(d);
    return got;
}

static int spr_session(const char *dev)
{
    prctl(PR_SET_NAME, "eidolon-spr");  // the installer ends "eidolon-ui" by name
    printf("eidolon-spr: waiting for a compositor on %s\n", dev);
    for (;; usleep(500000)) {
        DIR *d = opendir("/proc");
        if (!d)
            return 1;
        int pidfd = -1, done = 0;
        struct dirent *e;
        while (!done && (e = readdir(d))) {
            int pid = atoi(e->d_name);
            if (pid <= 0 || pid == getpid())
                continue;
            if ((pidfd = (int)syscall(SYS_pidfd_open, pid, 0)) < 0)
                continue;
            int fd = spr_borrow(pidfd, e->d_name, dev);
            uint32_t crtc = fd >= 0 ? spr_panel_crtc(fd) : 0;
            if (crtc) {
                printf("eidolon-spr: process %d has the panel\n", pid);
                int r = spr_apply(fd, crtc);
                if (r == 0) {
                    printf("eidolon-spr: nothing to set on this display\n");
                    return 0;
                }
                done = r > 0;  // on an error: again in half a second
            }
            if (fd >= 0)
                close(fd);  // not kept: it would hold card0 open
            if (!done)
                close(pidfd);
        }
        closedir(d);
        if (done) {
            struct pollfd p = {.fd = pidfd, .events = POLLIN};
            while (poll(&p, 1, -1) < 0 && errno == EINTR)
                ;
            close(pidfd);
            printf("eidolon-spr: that compositor ended\n");
        }
    }
}

// The panel is a command-mode DSI panel: it shows a frame when the display
// controller sends one, so every new frame goes out as a page flip (or a
// mode set where flips are refused).
static int dump_mode;  // --dump/--shots: draw without a display, for checks on a PC
static int screen_on = 1;  // off: the power key, 15 s untouched, or an SSH login on the last screen

// Only what changed goes to the panel. The two scan-out buffers alternate, so
// the back one also misses what changed in the frame before: both frames'
// areas are copied (all of it when there are too many).
#define MAX_AREAS 48
static lv_area_t areas[2][MAX_AREAS];
static int n_areas[2], full[2] = {1, 1}, frame;

static void copy_area(const lv_area_t *a, uint8_t *dst)
{
    int32_t x1 = LV_MAX(a->x1, 0), y1 = LV_MAX(a->y1, 0);
    int32_t x2 = LV_MIN(a->x2, (int32_t)drm.w - 1), y2 = LV_MIN(a->y2, (int32_t)drm.h - 1);
    if (x2 < x1 || y2 < y1)
        return;
    size_t len = (size_t)(x2 - x1 + 1) * 4;
    for (int32_t y = y1; y <= y2; y++)
        memcpy(dst + (size_t)y * drm.pitch + (size_t)x1 * 4, shadow + ((size_t)y * drm.w + x1) * 4, len);
}

static void drm_present(void)
{
    int cur = frame & 1, prev = cur ^ 1;
    if (dump_mode || !screen_on)
        goto next;
    int back = drm.cur ^ 1;
    if (full[cur] || full[prev]) {
        lv_area_t all = {0, 0, (int32_t)drm.w - 1, (int32_t)drm.h - 1};
        copy_area(&all, drm.map[back]);
    } else {
        for (int k = 0; k < 2; k++)
            for (int i = 0; i < n_areas[k]; i++)
                copy_area(&areas[k][i], drm.map[back]);
    }
    if (drm.flip) {
        struct drm_mode_crtc_page_flip f = {.crtc_id = drm.crtc, .fb_id = drm.fb[back],
                                            .flags = DRM_MODE_PAGE_FLIP_EVENT};
        if (ioctl(drm.fd, DRM_IOCTL_MODE_PAGE_FLIP, &f) == 0) {
            struct pollfd p = {.fd = drm.fd, .events = POLLIN};
            char ev[1024];
            if (poll(&p, 1, 200) > 0)
                (void)!read(drm.fd, ev, sizeof(ev));
            drm.cur = back;
            if (!drm.flipped) {  // when the panel first goes from mode sets to flips
                printf("eidolon-ui: first page flip at frame %d\n", frame);
                drm.flipped = 1;
            }
            drm.flip_fails = 0;
            goto next;
        }
        // A mode set per frame is slow on this panel: one refused flip (the
        // panel just woke) gets a mode set for that frame only; ten in a row
        // turn flips off.
        if (++drm.flip_fails >= 10) {
            fprintf(stderr, "eidolon-ui: page flip refused (%s); mode set per frame\n", strerror(errno));
            drm.flip = 0;
        }
    }
    struct drm_mode_crtc set = {.crtc_id = drm.crtc, .fb_id = drm.fb[back], .count_connectors = 1,
                                .set_connectors_ptr = (uintptr_t)&drm.conn, .mode = drm.mode,
                                .mode_valid = 1};
    if (xioctl(DRM_IOCTL_MODE_SETCRTC, &set) == 0)
        drm.cur = back;
next:
    frame++;
    n_areas[frame & 1] = 0;
    full[frame & 1] = 0;
}

static void flush_cb(lv_display_t *disp, const lv_area_t *area, uint8_t *px)
{
    (void)px;
    int cur = frame & 1;
    if (n_areas[cur] < MAX_AREAS)
        areas[cur][n_areas[cur]++] = *area;
    else
        full[cur] = 1;
    if (lv_display_flush_is_last(disp))
        drm_present();
    lv_display_flush_ready(disp);
}

// -------------------------------------------------------------- touch ---

static lv_indev_t *touch;

// The touch controller: the first input device whose name has "touch". Its
// range comes from the multi-touch axes (the OPLUS driver has no ABS_X).
//
// Read in a thread of its own, as Android's input reader does, and not by
// LVGL's evdev driver: that one only looks when the screen is not drawing and
// keeps the last state, so a quick tap during a frame (a full frame on this
// panel takes tens of ms) was lost, and a second finger moved the first.
// Here every press, move and release goes into a queue; one finger is
// followed (multi-touch protocol B: the slot that touched first), the others
// are ignored until it lifts.
static struct {
    pthread_mutex_t lock;
    int fd, xmin, xmax, ymin, ymax;
    struct tev { int x, y, down; uint32_t ms; } q[256];  // ms: when, on LVGL's clock
    int head, tail;   // q[tail..head) waits for LVGL
    int mono;         // the event times are CLOCK_MONOTONIC
    int warned, logged;
    int last_x, last_y, last_down;
} tq = {.lock = PTHREAD_MUTEX_INITIALIZER, .fd = -1};

static void tq_push(int x, int y, int down, uint32_t ms)
{
    pthread_mutex_lock(&tq.lock);
    int n = (tq.head - tq.tail + 256) % 256;
    int prev = (tq.head + 255) % 256;
    // Every move is kept: LVGL takes the step between two reads as the speed
    // of a fling, so moves merged after a slow frame made one big step and a
    // tap that moved a little sent the list four rows on. Merged only when
    // LVGL is far behind.
    if (n > 192 && down && tq.q[prev].down)
        tq.q[prev] = (struct tev){x, y, 1, ms};
    else if (n < 255) {
        tq.q[tq.head] = (struct tev){x, y, down, ms};
        tq.head = (tq.head + 1) % 256;
    }
    pthread_mutex_unlock(&tq.lock);
}

static void *touch_thread(void *p)
{
    (void)p;
    struct input_event ev[64];
    int slot = 0, follow = -1;     // the slot of the finger we follow
    int id[16], x[16], y[16];
    for (int i = 0; i < 16; i++)
        id[i] = -1, x[i] = y[i] = 0;
    int was_down = 0, btn = 0, ax = 0, ay = 0, have_mt = 0;
    for (;;) {
        ssize_t r = read(tq.fd, ev, sizeof(ev));
        if (r <= 0) {
            if (r < 0 && errno == EINTR)
                continue;
            fprintf(stderr, "eidolon-ui: touch read failed (%s)\n", strerror(errno));
            return NULL;
        }
        for (size_t k = 0; k < (size_t)r / sizeof(ev[0]); k++) {
            struct input_event *e = &ev[k];
            if (e->type == EV_ABS) {
                switch (e->code) {
                case ABS_MT_SLOT: slot = e->value >= 0 && e->value < 16 ? e->value : 15; have_mt = 1; break;
                case ABS_MT_TRACKING_ID: id[slot] = e->value; have_mt = 1; break;
                case ABS_MT_POSITION_X: x[slot] = e->value; have_mt = 1; break;
                case ABS_MT_POSITION_Y: y[slot] = e->value; have_mt = 1; break;
                case ABS_X: ax = e->value; break;
                case ABS_Y: ay = e->value; break;
                }
            } else if (e->type == EV_KEY && e->code == BTN_TOUCH) {
                btn = e->value != 0;
            } else if (e->type == EV_SYN && e->code == SYN_REPORT) {
                int down, px, py;
                if (have_mt) {
                    if (follow < 0 || id[follow] < 0) {  // pick the first finger on the glass
                        follow = -1;
                        for (int i = 0; i < 16; i++)
                            if (id[i] >= 0) {
                                follow = i;
                                break;
                            }
                    }
                    down = follow >= 0 && id[follow] >= 0;
                    px = follow >= 0 ? x[follow] : 0;
                    py = follow >= 0 ? y[follow] : 0;
                    if (!down)
                        follow = -1;
                } else {
                    down = btn, px = ax, py = ay;
                }
                if (down || was_down) {
                    long w = (long)drm.w, h = (long)drm.h;
                    long sx = tq.xmax > tq.xmin ? (px - tq.xmin) * (w - 1) / (tq.xmax - tq.xmin) : px;
                    long sy = tq.ymax > tq.ymin ? (py - tq.ymin) * (h - 1) / (tq.ymax - tq.ymin) : py;
                    sx = sx < 0 ? 0 : sx >= w ? w - 1 : sx;
                    sy = sy < 0 ? 0 : sy >= h ? h - 1 : sy;
                    if (!down) {  // a lift: where the finger last was
                        pthread_mutex_lock(&tq.lock);
                        sx = tq.last_x, sy = tq.last_y;
                        pthread_mutex_unlock(&tq.lock);
                    } else {
                        pthread_mutex_lock(&tq.lock);
                        tq.last_x = (int)sx, tq.last_y = (int)sy;
                        pthread_mutex_unlock(&tq.lock);
                    }
                    // The kernel's time of the event (CLOCK_MONOTONIC, as LVGL's
                    // tick): LVGL weighs a fling by it, and events read in
                    // one go must not count as one instant.
                    // A time more than a second off LVGL's clock is not
                    // used (2026-12-18: touch did nothing on the phone with
                    // the kernel's times taken as they came): a press dated
                    // far off would count as long ago or not yet, and LVGL
                    // then misreads it. The time of reading stands in.
                    struct timespec ts;
                    clock_gettime(CLOCK_MONOTONIC, &ts);
                    uint32_t now = (uint32_t)(ts.tv_sec * 1000 + ts.tv_nsec / 1000000);
                    uint32_t ms = (uint32_t)(e->input_event_sec * 1000 + e->input_event_usec / 1000);
                    uint32_t off = now - ms;  // how long ago, if on the same clock
                    if (!tq.mono || off > 1000) {
                        if (tq.mono && !tq.warned) {
                            tq.warned = 1;
                            printf("eidolon-ui: touch times off LVGL's clock by %d ms; the time of reading is used\n",
                                   (int)off);
                        }
                        ms = now;
                    }
                    if (tq.logged < 6) {  // the first touches in the log, for "touch does nothing"
                        tq.logged++;
                        printf("eidolon-ui: touch %s at %d,%d (screen %s)\n", down ? "down" : "up", (int)sx, (int)sy,
                               screen_on ? "on" : "off");
                        fflush(stdout);
                    }
                    tq_push((int)sx, (int)sy, down, ms ? ms : 1);
                }
                was_down = down;
            }
        }
    }
}

// LVGL takes one queued event per call and asks again while more wait, so a
// press and its release that came during one frame are both seen.
static void touch_read(lv_indev_t *indev, lv_indev_data_t *data)
{
    (void)indev;
    pthread_mutex_lock(&tq.lock);
    if (!screen_on) {  // off: nothing on the glass counts (the power key wakes)
        tq.tail = tq.head;
        tq.last_down = 0;
    }
    if (tq.tail != tq.head) {
        struct tev e = tq.q[tq.tail];
        tq.tail = (tq.tail + 1) % 256;
        tq.last_down = e.down;
        data->point.x = e.x;
        data->point.y = e.y;
        data->timestamp = e.ms;
        data->continue_reading = tq.tail != tq.head;
    } else {
        data->point.x = tq.last_x;
        data->point.y = tq.last_y;
    }
    data->state = tq.last_down ? LV_INDEV_STATE_PRESSED : LV_INDEV_STATE_RELEASED;
    pthread_mutex_unlock(&tq.lock);
}

static void touch_find(void)
{
    if (touch)
        return;
    DIR *d = opendir("/sys/class/input");
    if (!d)
        return;
    struct dirent *e;
    char path[300], name[128];
    while ((e = readdir(d))) {
        if (strncmp(e->d_name, "event", 5))
            continue;
        snprintf(path, sizeof(path), "/sys/class/input/%s/device/name", e->d_name);
        FILE *f = fopen(path, "r");
        if (!f)
            continue;
        name[0] = 0;
        if (!fgets(name, sizeof(name), f))
            name[0] = 0;
        fclose(f);
        for (char *c = name; *c; c++)
            *c = (char)tolower((unsigned char)*c);
        if (!strstr(name, "touch"))
            continue;
        snprintf(path, sizeof(path), "/dev/input/%s", e->d_name);
        int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd < 0)
            continue;
        struct input_absinfo ax = {0}, ay = {0};
        int ok = ioctl(fd, EVIOCGABS(ABS_MT_POSITION_X), &ax) == 0 &&
                 ioctl(fd, EVIOCGABS(ABS_MT_POSITION_Y), &ay) == 0 && ax.maximum > ax.minimum;
        if (!ok)
            ok = ioctl(fd, EVIOCGABS(ABS_X), &ax) == 0 && ioctl(fd, EVIOCGABS(ABS_Y), &ay) == 0 &&
                 ax.maximum > ax.minimum;
        if (!ok) {
            close(fd);
            continue;
        }
        int clk = CLOCK_MONOTONIC;  // event times on the clock LVGL's tick runs on
        tq.mono = ioctl(fd, EVIOCSCLOCKID, &clk) == 0;
        if (!tq.mono)
            fprintf(stderr, "eidolon-ui: touch clock: %s\n", strerror(errno));
        tq.fd = fd;
        tq.xmin = ax.minimum, tq.xmax = ax.maximum, tq.ymin = ay.minimum, tq.ymax = ay.maximum;
        pthread_t t;
        if (pthread_create(&t, NULL, touch_thread, NULL)) {
            close(fd);
            tq.fd = -1;
            continue;
        }
        pthread_detach(t);
        touch = lv_indev_create();
        lv_indev_set_type(touch, LV_INDEV_TYPE_POINTER);
        lv_indev_set_read_cb(touch, touch_read);
        // Android's touch slop: 8 dp before a press becomes a drag (LVGL's
        // default of 10 px is under 3 dp here, so a resting finger scrolled
        // and the tap was lost).
        lv_indev_set_scroll_limit(touch, (int32_t)(8 * drm.w / 411));
        printf("eidolon-ui: touch %s (%s), x %d..%d, y %d..%d\n", path, strtok(name, "\n"), ax.minimum,
               ax.maximum, ay.minimum, ay.maximum);
        break;
    }
    closedir(d);
}

// ------------------------------------------------------------ buttons ---
//
// Power and the volume keys (pwrkey, resin and gpio-keys on this phone): every
// input device that has one of them, read in a thread into a queue that the
// UI takes in its loop. Nobody else reads them under busybox (no logind).

static struct {
    pthread_mutex_t lock;
    struct kev { int code, down; } q[64];
    int head, tail, n_fds, fds[8];
    char names[8][64];
} kq = {.lock = PTHREAD_MUTEX_INITIALIZER};

static int test_bit(const unsigned long *b, int n) { return (b[n / (8 * sizeof(long))] >> (n % (8 * sizeof(long)))) & 1; }

static void *key_thread(void *p)
{
    (void)p;
    struct pollfd pf[8];
    for (int i = 0; i < kq.n_fds; i++)
        pf[i] = (struct pollfd){.fd = kq.fds[i], .events = POLLIN};
    struct input_event ev[32];
    for (;;) {
        if (poll(pf, (nfds_t)kq.n_fds, -1) < 0) {
            if (errno == EINTR)
                continue;
            return NULL;
        }
        for (int i = 0; i < kq.n_fds; i++) {
            if (!(pf[i].revents & POLLIN))
                continue;
            ssize_t r = read(pf[i].fd, ev, sizeof(ev));
            for (size_t k = 0; r > 0 && k < (size_t)r / sizeof(ev[0]); k++) {
                int c = ev[k].code;
                if (ev[k].type != EV_KEY || ev[k].value == 2 ||
                    (c != KEY_POWER && c != KEY_VOLUMEUP && c != KEY_VOLUMEDOWN))
                    continue;
                pthread_mutex_lock(&kq.lock);
                if ((kq.head + 1) % 64 != kq.tail) {
                    kq.q[kq.head] = (struct kev){c, ev[k].value != 0};
                    kq.head = (kq.head + 1) % 64;
                }
                pthread_mutex_unlock(&kq.lock);
            }
        }
    }
}

static int key_pop(int *code, int *down)
{
    pthread_mutex_lock(&kq.lock);
    int got = kq.tail != kq.head;
    if (got) {
        *code = kq.q[kq.tail].code;
        *down = kq.q[kq.tail].down;
        kq.tail = (kq.tail + 1) % 64;
    }
    pthread_mutex_unlock(&kq.lock);
    return got;
}

static int keys_have_power;
static void keys_find(void)  // once the power key is found, the thread runs
{
    if (keys_have_power)
        return;
    DIR *d = opendir("/dev/input");
    if (!d)
        return;
    int fds[8], n = 0, power = 0;
    char names[8][64];
    struct dirent *e;
    while ((e = readdir(d)) && n < 8) {
        if (strncmp(e->d_name, "event", 5))
            continue;
        char path[300];
        snprintf(path, sizeof(path), "/dev/input/%s", e->d_name);
        int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd < 0)
            continue;
        unsigned long bits[KEY_MAX / (8 * sizeof(long)) + 1];
        memset(bits, 0, sizeof(bits));
        if (ioctl(fd, EVIOCGBIT(EV_KEY, sizeof(bits)), bits) < 0 || test_bit(bits, BTN_TOUCH) ||
            !(test_bit(bits, KEY_POWER) || test_bit(bits, KEY_VOLUMEUP) || test_bit(bits, KEY_VOLUMEDOWN))) {
            close(fd);
            continue;
        }
        power |= test_bit(bits, KEY_POWER);
        names[n][0] = 0;
        ioctl(fd, EVIOCGNAME(sizeof(names[n])), names[n]);
        fds[n++] = fd;
    }
    closedir(d);
    if (!power) {  // the power key's driver may come later: look again
        for (int i = 0; i < n; i++)
            close(fds[i]);
        return;
    }
    kq.n_fds = n;
    for (int i = 0; i < n; i++) {
        kq.fds[i] = fds[i];
        printf("eidolon-ui: buttons from %s\n", names[i]);
    }
    pthread_t t;
    if (pthread_create(&t, NULL, key_thread, NULL) == 0) {
        pthread_detach(t);
        keys_have_power = 1;
    }
}

// ---------------------------------------------------- back end calls ---

// Runs BACKEND with ARGV (no shell), INPUT on its stdin, output into OUT.
static int run(const char *const *argv, const char *input, char *out, size_t outsz)
{
    int in[2], o[2];
    if (pipe2(in, O_CLOEXEC) || pipe2(o, O_CLOEXEC))
        return -1;
    pid_t pid = fork();
    if (pid < 0)
        return -1;
    if (pid == 0) {
        dup2(in[0], 0);
        dup2(o[1], 1);
        dup2(o[1], 2);
        execvp(argv[0], (char *const *)argv);
        _exit(127);
    }
    close(in[0]);
    close(o[1]);
    if (input)
        (void)!write(in[1], input, strlen(input));
    close(in[1]);
    size_t n = 0;
    ssize_t r;
    char tmp[4096];
    while ((r = read(o[0], tmp, sizeof(tmp))) > 0 || (r < 0 && errno == EINTR)) {
        if (r <= 0)
            continue;
        size_t k = (size_t)r;
        if (n + k >= outsz)
            k = outsz - 1 - n;
        memcpy(out + n, tmp, k);
        n += k;
    }
    out[n] = 0;
    close(o[0]);
    int st = 0;
    while (waitpid(pid, &st, 0) < 0 && errno == EINTR) {
    }
    return WIFEXITED(st) ? WEXITSTATUS(st) : -1;
}

// One action at a time, in a thread; the UI picks the result up in a timer.
typedef void (*done_fn)(int rc, char *out);
static struct {
    pthread_mutex_t lock;
    int busy, ready, rc;
    const char *argv[40];
    char args[40][96];
    char input[128];
    char out[16384];
    done_fn done;
} act = {.lock = PTHREAD_MUTEX_INITIALIZER};

static void *act_thread(void *p)
{
    (void)p;
    char *out = malloc(sizeof(act.out));
    int rc = run(act.argv, act.input[0] ? act.input : NULL, out, sizeof(act.out));
    pthread_mutex_lock(&act.lock);
    memcpy(act.out, out, sizeof(act.out));
    act.rc = rc;
    act.ready = 1;
    pthread_mutex_unlock(&act.lock);
    explicit_bzero(act.input, sizeof(act.input));
    free(out);
    return NULL;
}

// act_startv(done, input, list): LIST is "cmd", args..., NULL.
static int act_startv(done_fn done, const char *input, const char *const *list)
{
    if (act.busy)
        return -1;
    int n = 0;
    act.argv[n++] = "env";
    act.argv[n++] = eidolon_lang;
    act.argv[n++] = BACKEND;
    for (; n < 39 && list && *list; list++, n++) {
        snprintf(act.args[n], sizeof(act.args[n]), "%s", *list);
        act.argv[n] = act.args[n];
    }
    act.argv[n] = NULL;
    snprintf(act.input, sizeof(act.input), "%s", input ? input : "");
    act.done = done;
    act.busy = 1;
    act.ready = 0;
    pthread_t t;
    if (pthread_create(&t, NULL, act_thread, NULL)) {
        act.busy = 0;
        return -1;
    }
    pthread_detach(t);
    return 0;
}

// act_start(done, input, "join", ssid, sec, NULL)
static int act_start(done_fn done, const char *input, ...)
{
    const char *list[40];
    int n = 0;
    va_list ap;
    va_start(ap, input);
    const char *a;
    while (n < 39 && (a = va_arg(ap, const char *)))
        list[n++] = a;
    va_end(ap);
    list[n] = NULL;
    return act_startv(done, input, list);
}

static void act_poll(void)
{
    pthread_mutex_lock(&act.lock);
    int ready = act.ready;
    pthread_mutex_unlock(&act.lock);
    if (!ready)
        return;
    act.ready = 0;
    act.busy = 0;
    if (act.done)
        act.done(act.rc, act.out);
}

// The state, polled every 1.5 s in its own thread.
static struct {
    pthread_mutex_t lock;
    char text[4096];
    int seq;
} stat = {.lock = PTHREAD_MUTEX_INITIALIZER};

static void *stat_thread(void *p)
{
    (void)p;
    static char buf[4096];
    for (;;) {
        const char *argv[] = {"env", eidolon_lang, BACKEND, "state", NULL};
        run(argv, NULL, buf, sizeof(buf));
        pthread_mutex_lock(&stat.lock);
        memcpy(stat.text, buf, sizeof(buf));
        stat.seq++;
        pthread_mutex_unlock(&stat.lock);
        usleep(1500 * 1000);
    }
    return NULL;
}

// VALUE of KEY in a KEY=VALUE text, into OUT.
static const char *kv(const char *text, const char *key, char *out, size_t n)
{
    size_t kl = strlen(key);
    out[0] = 0;
    for (const char *l = text; l && *l; l = strchr(l, '\n') ? strchr(l, '\n') + 1 : NULL) {
        if (strncmp(l, key, kl) == 0 && l[kl] == '=') {
            const char *v = l + kl + 1, *e = strchr(v, '\n');
            size_t len = e ? (size_t)(e - v) : strlen(v);
            if (len >= n)
                len = n - 1;
            memcpy(out, v, len);
            out[len] = 0;
            break;
        }
    }
    return out;
}

// --------------------------------------------------------- the look ---
//
// Material You (Material 3), dark scheme from an orange seed, in the spirit
// of OrangeFox Recovery; the steps follow Android's first-time setup:
// welcome -> Wi-Fi -> package sets -> root password -> install -> a black
// screen with the address for SSH that turns off while someone is logged in.

#define DP(x) ((int32_t)((x) * 7 / 2))  // 1440 px wide panel: about 411 dp
#define C(x) lv_color_hex(x)

enum {
    C_PRIMARY = 0xFFB68B, C_ON_PRIMARY = 0x522300, C_PRIMARY_CONT = 0x743500,
    C_ON_PRIMARY_CONT = 0xFFDBC9, C_SECONDARY = 0xE5BFA9, C_SEC_CONT = 0x5D4130,
    C_ON_SEC_CONT = 0xFFDBC9, C_TER_CONT = 0x4A4819, C_ON_TER_CONT = 0xE7E3A6,
    C_SURFACE = 0x1A120D, C_SC_LOW = 0x221A15, C_SC = 0x271E19, C_SC_HIGH = 0x322823,
    C_SC_HIGHEST = 0x3D332D, C_ON_SURFACE = 0xF0DFD7, C_ON_SURFACE_VAR = 0xD7C2B8,
    C_OUTLINE = 0x9F8D84, C_OUTLINE_VAR = 0x52443C, C_ERROR = 0xFFB4AB,
    C_ERROR_CONT = 0x93000A, C_ON_ERROR_CONT = 0xFFDAD6, C_INV_SURFACE = 0xF0DFD7,
    C_INV_ON = 0x382E29, C_INV_PRIMARY = 0x8F4C27, C_BLACK = 0x000000,
};

// Material Icons, as UTF-8 (the font maps them to private-use code points).
#define I_WIFI "\xEE\x98\xBE"
#define I_LOCK "\xEE\xA2\x97"
#define I_W4 "\xEE\x87\x98"
#define I_W3 "\xEE\xAF\xA1"
#define I_W2 "\xEE\xAF\x96"
#define I_W1 "\xEE\xAF\xA4"
#define I_BACK "\xEE\x97\x84"
#define I_REFRESH "\xEE\x97\x95"
#define I_CHECK "\xEE\x97\x8A"
#define I_EYE "\xEE\xA3\xB4"
#define I_EYE_OFF "\xEE\xA3\xB5"
#define I_BKSP "\xEE\x85\x8A"
#define I_ENTER "\xEE\x8C\x9B"
#define I_CAPS "\xEE\x8C\x98"
#define I_SHIFT "\xEE\x97\x98"
#define I_TOWER "\xEE\xAE\xBA"
#define I_USB "\xEE\x87\xA0"
#define I_BAT "\xEE\x86\xA4"
#define I_BAT_CH "\xEE\x86\xA3"
#define I_DOWNLOAD "\xEF\x82\x90"
#define I_TERMINAL "\xEE\xAE\x8E"
#define I_CODE "\xEE\xA1\xAF"
#define I_DESKTOP "\xEE\x8C\x8C"
#define I_BOX "\xEE\x86\xA1"
#define I_INFO "\xEE\xA2\x8E"
#define I_ERROR "\xEE\x80\x80"
#define I_SHIELD "\xEE\xA7\xA0"
#define I_KEY "\xEE\x9C\xBC"
#define I_ARROW_FWD "\xEE\x97\x88"
#define I_ADD "\xEE\x85\x85"
#define I_CLOSE "\xEE\x97\x8D"
#define I_SEARCH "\xEE\xA2\xB6"
#define I_GROUP "\xEE\x95\xB4"
#define I_LANG "\xEE\xA2\x94"
#define I_PERSON "\xEE\x9F\xBD"
#define I_POWER "\xEE\xA2\xAC"
#define I_RESTART "\xEF\x81\x93"
#define I_CHIP "\xEE\x8C\xA2"
#define I_SCREEN_OFF "\xEE\x88\x81"
#define I_CLOCK "\xEE\xA2\xB5"
#define I_ANDROID "\xEE\xA1\x99"

static lv_font_t *f_disp, *f_head, *f_title, *f_tm, *f_body, *f_bodys, *f_label, *f_small,
    *f_key, *f_pop, *f_ip, *i_hero, *i_xl, *i_l, *i_m, *i_s, *i_key;

static lv_style_transition_dsc_t tr_fast, tr_slow;

// ------------------------------------------------------- the language ---
//
// The code writes Russian; with English chosen, every text that is in this
// table shows in English. Labels remember their Russian text, so a switch on
// the welcome screen changes them all in place. The back end's texts come in
// the same language (EIDOLON_LANG for every call).

static int lang_en;
static const char *const TR[][2] = {
    {"пробел", "space"},
    {"ошибка", "error"},
    {"Пароль не подошёл", "Wrong password"},
    {"В пароле Wi-Fi от 8 до 63 символов", "A Wi-Fi password has 8 to 63 characters"},
    {"Сети с логином (802.1X) пока не поддерживаются", "Networks with a user name (802.1X) are not supported yet"},
    {"Wi-Fi ещё нет: ждём модем", "No Wi-Fi yet: waiting for the modem"},
    {"Введите пароль", "Type a password"},
    {"Часовой пояс", "Time zone"},
    {"Выбрано: %s (UTC%s)", "Selected: %s (UTC%s)"},
    {"Город или регион, например: Vladivostok", "A city or a region, e.g. Vladivostok"},
    {"Загружаю часовые пояса…", "Loading time zones…"},
    {"Список поясов недоступен: остаётся UTC", "No list of time zones: UTC stays"},
    {"Любой", "Any"},
    {"Нет списков пакетов: проверьте интернет", "No package lists: check the internet connection"},
    {"Только латинские буквы, цифры и @._+-", "Latin letters, digits and @._+- only"},
    {"Установка уже идёт", "An install is already running"},
    {"Привет!", "Hi there!"},
    {"Установим Arch Linux ARM на OnePlus 13", "Let's set up Arch Linux ARM on the OnePlus 13"},
    {"Телефон сам скачает систему по Wi-Fi и запустит её в оперативной памяти. "
     "На память телефона ничего не пишется.",
     "The phone downloads the system over Wi-Fi by itself and runs it in RAM. "
     "Nothing is written to the phone's storage."},
    {"Начать", "Start"},
    {"Подключено", "Connected"},
    {"Открытая сеть", "Open network"},
    {"Сетей не видно. Обновите список.", "No networks in sight. Refresh the list."},
    {"Подключаюсь...", "Connecting..."},
    {"%s. Введите пароль сети.", "%s. Enter the network password."},
    {"Подключитесь к Wi-Fi", "Connect to Wi-Fi"},
    {"Через эту сеть телефон скачает Arch Linux ARM.", "The phone downloads Arch Linux ARM over this network."},
    {"Доступные сети", "Networks in range"},
    {"Далее", "Next"},
    {"Подключаю", "Connecting"},
    {"Подключить", "Connect"},
    {"Подождите, идёт другое действие", "One moment, something else is running"},
    {"Подключено к «%s»", "Connected to \xE2\x80\x9C%s\xE2\x80\x9D"},
    {"Пароль", "Password"},
    {"От 8 до 63 символов", "8 to 63 characters"},
    {"Отмена", "Cancel"},
    {"Сначала подключите Wi-Fi", "Connect to Wi-Fi first"},
    {"Что установить", "What to install"},
    {"Arch Linux ARM, NetworkManager и SSH обновятся в любом случае. Остальное по выбору.",
     "Arch Linux ARM, NetworkManager and SSH are updated anyway. The rest is up to you."},
    {"Пакеты ставятся в оперативную память и живут до перезагрузки.",
     "Packages go into RAM and stay until a reboot."},
    {"Назад", "Back"},
    {"Рабочий стол", "Desktop"},
    {"Выберите одно окружение или оставьте без него. Поставить его можно и позже.",
     "Pick one desktop or none. You can install one later too."},
    {"Без рабочего стола", "No desktop"},
    {"Только SSH и чёрный экран с адресом", "Only SSH and a black screen with the address"},
    {"Рабочий стол ставится в оперативную память вместе с остальными пакетами.",
     "The desktop goes into memory with the other packages."},
    {"Пароли не совпадают", "The passwords don't match"},
    {"Учётная запись", "Your account"},
    {"Ваш пользователь для SSH, sudo и рабочего стола. root входит только по ключу с ПК.",
     "Your user for SSH, sudo and the desktop. root logs in with the PC's key only."},
    {"Имя пользователя", "User name"},
    {"Латинские буквы, цифры, _ и -", "Latin letters, digits, _ and -"},
    {"Введите имя", "Enter a name"},
    {"Имя: маленькие латинские буквы, цифры, _ и -", "Name: small latin letters, digits, _ and -"},
    {"Это имя занято", "This name is taken"},
    {"Имя длиннее 32 символов", "The name is longer than 32 characters"},
    {"Вход по паролю или по ключу с ПК, sudo с тем же паролем",
     "Log in with the password or the PC's key, sudo with the same password"},
    {"Пароль для SSH", "Password for SSH"},
    {"Выключить", "Power off"},
    {"Перезагрузить", "Restart"},
    {"Погасить экран", "Screen off"},
    {"Запустится Android", "Android starts"},
    {"Для загрузки с ПК", "To boot from the PC"},
    {"Кнопкой питания включится снова", "The power key turns it on again"},
    {"С кабелем USB включится снова", "With the USB cable in, it turns on again"},
    {"Выключаю...", "Powering off..."},
    {"Перезагружаю...", "Restarting..."},
    {"Перехожу в fastboot...", "Going to fastboot..."},
    {"Wi-Fi не подключён", "Wi-Fi is not connected"},
    {"Пароль пользователя root, чтобы войти без ПК. Ключ с ПК работает и без него.",
     "The root password, to log in without a PC. The PC's key works without it."},
    {"Ещё раз", "Once more"},
    {"Повторите пароль", "Repeat the password"},
    {"Пропустить", "Skip"},
    {"Установить", "Install"},
    {"Устанавливаю Arch Linux ARM", "Installing Arch Linux ARM"},
    {"Ключи и зеркала", "Keys and mirrors"},
    {"Скачивание пакетов", "Downloading packages"},
    {"Установка в память", "Installing into RAM"},
    {"Запуск SSH", "Starting SSH"},
    {"Установка прервалась", "The install stopped"},
    {"К пакетам", "To packages"},
    {"Повторить", "Try again"},
    {"Можно не ждать у экрана: когда всё будет готово, здесь появится адрес для SSH.",
     "No need to wait by the screen: when it's done, the SSH address shows here."},
    {"SSH запущен", "SSH is on"},
    {"Подключитесь к устройству по его IP:", "Connect to the device at its IP:"},
    {"Модем работает", "Modem on"},
    {"Модем выключен", "Modem off"},
    {"Модем: ждём DSP", "Modem: waiting for DSPs"},
    {"Модем запускается", "Modem starting"},
    {"Wi-Fi готов", "Wi-Fi ready"},
    {"Wi-Fi ждёт модем", "Wi-Fi waits for the modem"},
    {"Запускается NetworkManager", "NetworkManager is starting"},
    {"Ждём модем: MAC-адрес Wi-Fi приходит от него", "Waiting for the modem: the Wi-Fi MAC address comes from it"},
    {"Готово", "Done"},
    {"нет адреса Wi-Fi", "no Wi-Fi address"},
    {"Вход по паролю root или по ключу с ПК", "Log in with the root password or the PC's key"},
    {"Вход по ключу с ПК", "Log in with the PC's key"},
    {"По кабелю USB: ", "Over the USB cable: "},
    {"Дополнительные пакеты", "Extra packages"},
    {"Любые пакеты из репозиториев, как в archinstall", "Any packages from the repositories, as in archinstall"},
    {"Найдите пакет по имени или описанию и нажмите на него, чтобы добавить.",
     "Find a package by name or description and tap it to add it."},
    {"Поиск", "Search"},
    {"Например: vim, tmux, python", "For example: vim, tmux, python"},
    {"Начните вводить имя или описание пакета.", "Start typing a package name or description."},
    {"Ничего не нашлось по «%s»", "Nothing found for \xE2\x80\x9C%s\xE2\x80\x9D"},
    {"Ещё %d. Уточните запрос, чтобы увидеть их.", "%d more. Narrow the search to see them."},
    {"Группа, пакетов: %s", "Group of %s packages"},
    {" \xC2\xB7 уже в системе", " \xC2\xB7 already installed"},
    {"Выбрано %d из 16", "%d of 16 selected"},
    {"Можно выбрать до 16 пакетов", "Up to 16 packages"},
    {"Очистить", "Clear"},
    {"Нажмите, чтобы убрать", "Tap to remove"},
};
#define N_TR (int)(sizeof(TR) / sizeof(TR[0]))

static int tr_find(const char *s)  // the row of S (Russian or English), or -1
{
    if (!s || !*s || (unsigned char)*s < 0x20)
        return -1;
    for (int i = 0; i < N_TR; i++)
        if (!strcmp(TR[i][0], s) || !strcmp(TR[i][1], s))
            return i;
    return -1;
}

static const char *tr(const char *s)
{
    int i = tr_find(s);
    return i < 0 ? s : TR[i][lang_en];
}

// Which table row each label shows (-1: a text of its own).
static struct {
    lv_obj_t *o;
    int row;
} lbls[640];
static int n_lbls;

static void lbl_gone(lv_event_t *e)
{
    lv_obj_t *o = lv_event_get_target(e);
    for (int i = 0; i < n_lbls; i++)
        if (lbls[i].o == o)
            lbls[i].o = NULL;
}

static void lbl(lv_obj_t *l, const char *t)
{
    int row = tr_find(t), i;
    for (i = 0; i < n_lbls && lbls[i].o != l; i++) {
    }
    if (i == n_lbls && row >= 0) {  // new: a free place, and forget it when it goes
        for (i = 0; i < n_lbls && lbls[i].o; i++) {
        }
        if (i == n_lbls && n_lbls < (int)(sizeof(lbls) / sizeof(lbls[0])))
            n_lbls++;
        if (i < n_lbls) {
            lbls[i].o = l;
            lv_obj_add_event_cb(l, lbl_gone, LV_EVENT_DELETE, NULL);
        }
    }
    if (i < n_lbls && lbls[i].o == l)
        lbls[i].row = row;
    if (row >= 0)
        t = TR[row][lang_en];
    if (strcmp(lv_label_get_text(l), t))
        lv_label_set_text(l, t);
}

static lv_obj_t *box(lv_obj_t *p)
{
    lv_obj_t *o = lv_obj_create(p);
    lv_obj_remove_style_all(o);
    lv_obj_set_scrollable(o, false);
    lv_obj_set_clickable(o, false);
    lv_obj_set_size(o, LV_SIZE_CONTENT, LV_SIZE_CONTENT);
    return o;
}

static lv_obj_t *col(lv_obj_t *p, int32_t gap)
{
    lv_obj_t *o = box(p);
    lv_obj_set_size(o, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_flex_flow(o, LV_FLEX_FLOW_COLUMN);
    lv_obj_set_style_pad_row(o, gap, 0);
    return o;
}

static lv_obj_t *row(lv_obj_t *p, int32_t gap)
{
    lv_obj_t *o = box(p);
    lv_obj_set_size(o, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_flex_flow(o, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(o, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_set_style_pad_column(o, gap, 0);
    return o;
}

static lv_obj_t *text(lv_obj_t *p, const lv_font_t *f, uint32_t color, const char *t)
{
    lv_obj_t *l = lv_label_create(p);
    lv_obj_set_style_text_font(l, f, 0);
    lv_obj_set_style_text_color(l, C(color), 0);
    lv_label_set_long_mode(l, LV_LABEL_LONG_MODE_WRAP);
    lv_obj_set_width(l, lv_pct(100));
    lbl(l, t);
    return l;
}

static lv_obj_t *icon(lv_obj_t *p, const lv_font_t *f, uint32_t color, const char *glyph)
{
    lv_obj_t *l = lv_label_create(p);
    lv_obj_set_style_text_font(l, f, 0);
    lv_obj_set_style_text_color(l, C(color), 0);
    lbl(l, glyph);
    return l;
}

static lv_obj_t *icon_circle(lv_obj_t *p, int32_t size, uint32_t bg, uint32_t fg, const char *glyph,
                             const lv_font_t *f)
{
    lv_obj_t *o = box(p);
    lv_obj_set_size(o, size, size);
    lv_obj_set_style_radius(o, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_color(o, C(bg), 0);
    lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
    lv_obj_t *i = icon(o, f, fg, glyph);
    lv_obj_center(i);
    return o;
}

static void set_text(lv_obj_t *l, const char *t)  // no redraw when nothing changed
{
    lbl(l, t);
}

static lv_color_t mix(uint32_t over, uint32_t base, int pct)
{
    return lv_color_mix(C(over), C(base), (uint8_t)(pct * 255 / 100));
}

// --- small animations

static void ex_opa(void *o, int32_t v) { lv_obj_set_style_opa(o, (lv_opa_t)v, 0); }
static void ex_ty(void *o, int32_t v) { lv_obj_set_style_translate_y(o, v, 0); }
static void ex_tx(void *o, int32_t v) { lv_obj_set_style_translate_x(o, v, 0); }
static void ex_size(void *o, int32_t v) { lv_obj_set_size(o, v, v); }

static void anim(void *o, lv_anim_exec_xcb_t cb, int32_t from, int32_t to, uint32_t ms, uint32_t delay,
                 lv_anim_path_cb_t path)
{
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, o);
    lv_anim_set_exec_cb(&a, cb);
    lv_anim_set_values(&a, from, to);
    lv_anim_set_duration(&a, ms);
    lv_anim_set_delay(&a, delay);
    lv_anim_set_path_cb(&a, path ? path : lv_anim_path_ease_out);
    if (delay)
        cb(o, from);
    lv_anim_start(&a);
}

// Fades and lifts an object into place.
static void enter(lv_obj_t *o, uint32_t delay)
{
    anim(o, ex_opa, 0, 255, 360, delay, NULL);
    anim(o, ex_ty, DP(28), 0, 420, delay, NULL);
}

// A slow pulse, for "waiting".
static void breathe(lv_obj_t *o, int on)
{
    int running = lv_anim_get(o, ex_opa) != NULL;
    if (on && running)
        return;
    lv_anim_delete(o, ex_opa);
    if (!on) {
        lv_obj_set_style_opa(o, 255, 0);
        return;
    }
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, o);
    lv_anim_set_exec_cb(&a, ex_opa);
    lv_anim_set_values(&a, 60, 255);
    lv_anim_set_duration(&a, 900);
    lv_anim_set_reverse_duration(&a, 900);
    lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
    lv_anim_set_path_cb(&a, lv_anim_path_ease_in_out);
    lv_anim_start(&a);
}

// A sideways shake, for a wrong password.
static void ex_shake(void *o, int32_t v)
{
    int32_t amp = DP(10) * (1000 - v) / 1000;
    lv_obj_set_style_translate_x(o, amp * lv_trigo_sin((int16_t)(v * 1080 / 1000 % 360)) / 32767, 0);
}
static void shake(lv_obj_t *o) { anim(o, ex_shake, 0, 1000, 450, 0, lv_anim_path_linear); }

// --- buttons

enum { B_FILLED, B_TONAL, B_TEXT };
static lv_style_t st_btn, st_btn_pr, st_filled, st_filled_pr, st_tonal, st_tonal_pr, st_tbtn,
    st_tbtn_pr, st_dis, st_row, st_row_pr, st_ibtn_pr;

static void styles_init(void)
{
    static const lv_style_prop_t props[] = {LV_STYLE_BG_COLOR, LV_STYLE_BG_OPA,
                                            LV_STYLE_TRANSFORM_WIDTH, LV_STYLE_TRANSFORM_HEIGHT,
                                            LV_STYLE_TEXT_COLOR, LV_STYLE_BORDER_COLOR,
                                            LV_STYLE_PROP_INV};
    lv_style_transition_dsc_init(&tr_fast, props, lv_anim_path_ease_out, 70, 0, NULL);
    lv_style_transition_dsc_init(&tr_slow, props, lv_anim_path_ease_out, 260, 0, NULL);

    lv_style_init(&st_btn);
    lv_style_set_radius(&st_btn, LV_RADIUS_CIRCLE);
    lv_style_set_height(&st_btn, DP(56));
    lv_style_set_pad_hor(&st_btn, DP(26));
    lv_style_set_bg_opa(&st_btn, LV_OPA_COVER);
    lv_style_set_text_font(&st_btn, f_label);
    lv_style_set_layout(&st_btn, LV_LAYOUT_FLEX);
    lv_style_set_flex_flow(&st_btn, LV_FLEX_FLOW_ROW);
    lv_style_set_flex_main_place(&st_btn, LV_FLEX_ALIGN_CENTER);
    lv_style_set_flex_cross_place(&st_btn, LV_FLEX_ALIGN_CENTER);
    lv_style_set_flex_track_place(&st_btn, LV_FLEX_ALIGN_CENTER);
    lv_style_set_pad_column(&st_btn, DP(8));
    lv_style_set_transition(&st_btn, &tr_slow);
    lv_style_init(&st_btn_pr);
    lv_style_set_transform_width(&st_btn_pr, -DP(3));
    lv_style_set_transform_height(&st_btn_pr, -DP(2));
    lv_style_set_transition(&st_btn_pr, &tr_fast);

    lv_style_init(&st_filled);
    lv_style_set_bg_color(&st_filled, C(C_PRIMARY));
    lv_style_set_text_color(&st_filled, C(C_ON_PRIMARY));
    lv_style_init(&st_filled_pr);
    lv_style_set_bg_color(&st_filled_pr, mix(C_ON_PRIMARY, C_PRIMARY, 14));
    lv_style_init(&st_tonal);
    lv_style_set_bg_color(&st_tonal, C(C_SEC_CONT));
    lv_style_set_text_color(&st_tonal, C(C_ON_SEC_CONT));
    lv_style_init(&st_tonal_pr);
    lv_style_set_bg_color(&st_tonal_pr, mix(C_ON_SEC_CONT, C_SEC_CONT, 14));
    lv_style_init(&st_tbtn);
    lv_style_set_bg_color(&st_tbtn, C(C_SURFACE));
    lv_style_set_bg_opa(&st_tbtn, LV_OPA_TRANSP);
    lv_style_set_text_color(&st_tbtn, C(C_PRIMARY));
    lv_style_set_pad_hor(&st_tbtn, DP(14));
    lv_style_init(&st_tbtn_pr);
    lv_style_set_bg_color(&st_tbtn_pr, mix(C_PRIMARY, C_SURFACE, 14));
    lv_style_set_bg_opa(&st_tbtn_pr, LV_OPA_COVER);
    lv_style_init(&st_dis);
    lv_style_set_bg_color(&st_dis, mix(C_ON_SURFACE, C_SURFACE, 12));
    lv_style_set_text_color(&st_dis, mix(C_ON_SURFACE, C_SURFACE, 38));

    lv_style_init(&st_row);
    lv_style_set_bg_color(&st_row, C(C_SC));
    lv_style_set_bg_opa(&st_row, LV_OPA_COVER);
    lv_style_set_radius(&st_row, DP(6));
    lv_style_set_pad_hor(&st_row, DP(18));
    lv_style_set_pad_ver(&st_row, DP(14));
    lv_style_set_transition(&st_row, &tr_slow);
    lv_style_init(&st_row_pr);
    lv_style_set_bg_color(&st_row_pr, C(C_SC_HIGHEST));
    lv_style_set_transition(&st_row_pr, &tr_fast);

    lv_style_init(&st_ibtn_pr);
    lv_style_set_bg_color(&st_ibtn_pr, mix(C_ON_SURFACE, C_SURFACE, 12));
    lv_style_set_bg_opa(&st_ibtn_pr, LV_OPA_COVER);
    lv_style_set_transition(&st_ibtn_pr, &tr_fast);
}

static lv_obj_t *btn(lv_obj_t *p, int kind, const char *glyph, const char *t, lv_event_cb_t cb, void *data)
{
    lv_obj_t *b = box(p);
    lv_obj_set_size(b, LV_SIZE_CONTENT, DP(56));
    lv_obj_add_style(b, &st_btn, 0);
    lv_obj_add_style(b, &st_btn_pr, LV_STATE_PRESSED);
    lv_style_t *n = kind == B_FILLED ? &st_filled : kind == B_TONAL ? &st_tonal : &st_tbtn;
    lv_style_t *pr = kind == B_FILLED ? &st_filled_pr : kind == B_TONAL ? &st_tonal_pr : &st_tbtn_pr;
    lv_obj_add_style(b, n, 0);
    lv_obj_add_style(b, pr, LV_STATE_PRESSED);
    if (kind != B_TEXT)
        lv_obj_add_style(b, &st_dis, LV_STATE_DISABLED);
    else
        lv_obj_set_style_text_color(b, mix(C_ON_SURFACE, C_SURFACE, 38), LV_STATE_DISABLED);
    lv_obj_set_clickable(b, true);
    if (glyph) {
        lv_obj_t *i = lv_label_create(b);
        lv_obj_set_style_text_font(i, i_m, 0);
        lv_label_set_text(i, glyph);
    }
    lv_obj_t *l = lv_label_create(b);
    lbl(l, t);
    if (cb)
        lv_obj_add_event_cb(b, cb, LV_EVENT_CLICKED, data);
    return b;
}

static lv_obj_t *btn_label(lv_obj_t *b) { return lv_obj_get_child(b, -1); }

static lv_obj_t *icon_btn(lv_obj_t *p, const char *glyph, lv_event_cb_t cb)
{
    lv_obj_t *b = box(p);
    lv_obj_set_size(b, DP(48), DP(48));
    lv_obj_set_style_radius(b, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_color(b, C(C_SURFACE), 0);
    lv_obj_set_style_transition(b, &tr_slow, 0);
    lv_obj_add_style(b, &st_ibtn_pr, LV_STATE_PRESSED);
    lv_obj_set_clickable(b, true);
    lv_obj_t *i = icon(b, i_l, C_ON_SURFACE_VAR, glyph);
    lv_obj_center(i);
    if (cb)
        lv_obj_add_event_cb(b, cb, LV_EVENT_CLICKED, NULL);
    return b;
}

static lv_obj_t *spinner(lv_obj_t *p, int32_t size, int32_t w, uint32_t color)
{
    lv_obj_t *s = lv_spinner_create(p);
    lv_obj_remove_style_all(s);
    lv_obj_set_size(s, size, size);
    lv_obj_set_style_arc_width(s, w, LV_PART_INDICATOR);
    lv_obj_set_style_arc_color(s, C(color), LV_PART_INDICATOR);
    lv_obj_set_style_arc_rounded(s, true, LV_PART_INDICATOR);
    lv_obj_set_style_arc_opa(s, LV_OPA_TRANSP, 0);
    lv_spinner_set_anim_params(s, 1100, 240);
    lv_obj_set_clickable(s, false);
    return s;
}

// An indeterminate linear progress line (a segment sweeping a thin track).
static void ex_sweep(void *o, int32_t v)
{
    lv_obj_t *track = lv_obj_get_parent(o);
    int32_t w = lv_obj_get_width(track);
    lv_obj_set_x(o, (w + lv_obj_get_width(o)) * v / 1000 - lv_obj_get_width(o));
}

static lv_obj_t *sweep_line(lv_obj_t *p)
{
    lv_obj_t *t = box(p);
    lv_obj_set_size(t, lv_pct(100), DP(4));
    lv_obj_set_style_radius(t, DP(2), 0);
    lv_obj_set_style_bg_color(t, C(C_SEC_CONT), 0);
    lv_obj_set_style_bg_opa(t, LV_OPA_COVER, 0);
    lv_obj_set_style_clip_corner(t, true, 0);
    lv_obj_t *s = box(t);
    lv_obj_set_size(s, lv_pct(36), lv_pct(100));
    lv_obj_set_style_radius(s, DP(2), 0);
    lv_obj_set_style_bg_color(s, C(C_PRIMARY), 0);
    lv_obj_set_style_bg_opa(s, LV_OPA_COVER, 0);
    lv_obj_set_hidden(t, true);
    return t;
}

static void sweep(lv_obj_t *t, int on)
{
    lv_obj_t *s = lv_obj_get_child(t, 0);
    if (on == !lv_obj_is_hidden(t))
        return;
    lv_obj_set_hidden(t, !on);
    lv_anim_delete(s, ex_sweep);
    if (!on)
        return;
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, s);
    lv_anim_set_exec_cb(&a, ex_sweep);
    lv_anim_set_values(&a, 0, 1000);
    lv_anim_set_duration(&a, 1300);
    lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
    lv_anim_set_path_cb(&a, lv_anim_path_ease_in_out);
    lv_anim_start(&a);
}

// --- screens: status bar on top, header, content, the Back/Next row

#define TOP DP(66)  // below the status bar and the camera
static lv_obj_t *s_welcome, *s_net, *s_netpass, *s_pkgs, *s_de, *s_own, *s_tz, *s_rootpw, *s_install, *s_done;

static lv_obj_t *screen(int black)
{
    lv_obj_t *s = lv_obj_create(NULL);
    lv_obj_remove_style_all(s);
    lv_obj_set_style_bg_color(s, C(black ? C_BLACK : C_SURFACE), 0);
    lv_obj_set_style_bg_opa(s, LV_OPA_COVER, 0);
    lv_obj_set_style_pad_top(s, TOP, 0);
    lv_obj_set_style_pad_hor(s, DP(24), 0);
    lv_obj_set_style_pad_bottom(s, DP(20), 0);
    lv_obj_set_style_pad_row(s, DP(16), 0);
    lv_obj_set_flex_flow(s, LV_FLEX_FLOW_COLUMN);
    lv_obj_set_scrollable(s, false);
    return s;
}

// Android setup look: a tonal icon, a headline, a line of text.
static lv_obj_t *header(lv_obj_t *s, const char *glyph, const char *title, const char *sub, lv_obj_t **l_title,
                        lv_obj_t **l_sub)
{
    lv_obj_t *h = col(s, DP(10));
    lv_obj_set_style_pad_top(h, DP(18), 0);
    icon_circle(h, DP(60), C_PRIMARY_CONT, C_ON_PRIMARY_CONT, glyph, i_l);
    lv_obj_t *t = text(h, f_head, C_ON_SURFACE, title);
    lv_obj_set_style_pad_top(t, DP(10), 0);
    lv_obj_t *u = text(h, f_body, C_ON_SURFACE_VAR, sub);
    if (l_title)
        *l_title = t;
    if (l_sub)
        *l_sub = u;
    return h;
}

static lv_obj_t *grow(lv_obj_t *s)  // the content between header and buttons
{
    lv_obj_t *c = col(s, DP(8));
    lv_obj_set_flex_grow(c, 1);
    lv_obj_set_style_pad_top(c, DP(14), 0);
    return c;
}

static lv_obj_t *nav(lv_obj_t *s, lv_obj_t **left, const char *lt, lv_event_cb_t lcb, lv_obj_t **right,
                     const char *rt, const char *rglyph, lv_event_cb_t rcb)
{
    lv_obj_t *r = row(s, DP(8));
    lv_obj_set_flex_align(r, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_t *l = lt ? btn(r, B_TEXT, NULL, lt, lcb, NULL) : box(r);
    lv_obj_t *x = btn(r, B_FILLED, NULL, rt, rcb, NULL);
    if (rglyph) {  // the icon after the text, as "Next ->"
        lv_obj_t *i = lv_label_create(x);
        lv_obj_set_style_text_font(i, i_m, 0);
        lv_label_set_text(i, rglyph);
    }
    if (left)
        *left = l;
    if (right)
        *right = x;
    return r;
}

static int going_back;
static void screen_entered(lv_obj_t *s);
static void go(lv_obj_t *s, int forward)
{
    if (lv_screen_active() == s)
        return;
    going_back = !forward;
    lv_screen_load_anim(s, forward ? LV_SCREEN_LOAD_ANIM_MOVE_LEFT : LV_SCREEN_LOAD_ANIM_MOVE_RIGHT, 340, 0,
                        false);
    screen_entered(s);
}

// --- status bar and snackbar, on the top layer above every screen

static lv_obj_t *sb, *sb_time, *sb_ip_i, *sb_ip, *sb_bat_i, *sb_bat, *snack, *snack_l;
static lv_timer_t *snack_t;

static void status_bar(void)
{
    sb = row(lv_layer_top(), DP(4));
    lv_obj_set_style_pad_hor(sb, DP(28), 0);
    lv_obj_set_y(sb, DP(12));
    sb_time = icon(sb, f_small, C_ON_SURFACE, "");
    // The address for SSH, always in sight (Wi-Fi, else the USB cable's).
    lv_obj_t *g = box(sb);
    lv_obj_set_width(g, DP(10));
    sb_ip_i = icon(sb, i_s, C_ON_SURFACE_VAR, I_WIFI);
    sb_ip = icon(sb, f_small, C_ON_SURFACE_VAR, "");
    lv_obj_set_hidden(sb_ip_i, true);
    lv_obj_t *sp = box(sb);
    lv_obj_set_flex_grow(sp, 1);
    sb_bat_i = icon(sb, i_m, C_ON_SURFACE, I_BAT);
    sb_bat = icon(sb, f_small, C_ON_SURFACE, "");
}

static void snack_gone(lv_anim_t *a)
{
    (void)a;
    if (!snack_t)
        lv_obj_set_hidden(snack, true);  // nothing invisible left over the keys
}

static void snack_hide(lv_timer_t *t)
{
    (void)t;
    snack_t = NULL;
    anim(snack, ex_ty, 0, DP(20), 220, 0, NULL);
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, snack);
    lv_anim_set_exec_cb(&a, ex_opa);
    lv_anim_set_values(&a, 255, 0);
    lv_anim_set_duration(&a, 220);
    lv_anim_set_completed_cb(&a, snack_gone);
    lv_anim_start(&a);
}

static int32_t kb_h;
static int kb_up;
static void ex_y(void *o, int32_t v) { lv_obj_set_y(o, v); }
// Above the keyboard and the buttons over it while it is up, above the
// buttons when not; it moves
// with the keyboard, and the keyboard always stays on top of the screen.
static int32_t snack_y(void) { return -(kb_up ? kb_h + DP(80) : DP(100)); }  // over the buttons' row
static void snack_follow(uint32_t ms)
{
    if (!snack || lv_obj_is_hidden(snack))
        return;
    int32_t to = snack_y();
    if (lv_obj_get_y_aligned(snack) != to)
        anim(snack, ex_y, lv_obj_get_y_aligned(snack), to, ms, 0, lv_anim_path_ease_out);
}
static void snackbar(const char *t)
{
    lbl(snack_l, t);
    lv_anim_delete(snack, ex_y);
    lv_obj_set_y(snack, snack_y());
    lv_obj_set_hidden(snack, false);
    lv_obj_move_foreground(snack);
    anim(snack, ex_opa, 0, 255, 220, 0, NULL);
    anim(snack, ex_ty, DP(24), 0, 300, 0, NULL);
    if (snack_t)
        lv_timer_delete(snack_t);
    snack_t = lv_timer_create(snack_hide, 3800, NULL);
    lv_timer_set_repeat_count(snack_t, 1);
}

static void snack_tap(lv_event_t *e)  // a tap puts it away at once
{
    (void)e;
    if (snack_t) {
        lv_timer_delete(snack_t);
        snack_hide(NULL);
    }
}

static void snackbar_make(void)
{
    snack = box(lv_layer_top());
    lv_obj_set_size(snack, lv_pct(92), LV_SIZE_CONTENT);
    lv_obj_set_style_bg_color(snack, C(C_INV_SURFACE), 0);
    lv_obj_set_style_bg_opa(snack, LV_OPA_COVER, 0);
    lv_obj_set_style_radius(snack, DP(8), 0);
    lv_obj_set_style_pad_hor(snack, DP(18), 0);
    lv_obj_set_style_pad_ver(snack, DP(14), 0);
    lv_obj_set_style_shadow_width(snack, DP(10), 0);
    lv_obj_set_style_shadow_opa(snack, LV_OPA_50, 0);
    snack_l = text(snack, f_body, C_INV_ON, "");
    lv_obj_set_style_opa(snack, 0, 0);
    lv_obj_set_align(snack, LV_ALIGN_BOTTOM_MID);
    lv_obj_set_clickable(snack, true);
    lv_obj_add_event_cb(snack, snack_tap, LV_EVENT_CLICKED, NULL);
    lv_obj_set_hidden(snack, true);
}

// ------------------------------------------------------- the keyboard ---
//
// One keyboard on the top layer, slid up under the field it types into, like
// a phone's: a number row, letters, two pages of symbols (every printable
// ASCII character: Wi-Fi passwords are ASCII), a bubble above the pressed key
// with its character, Shift (tap: one capital, tap twice: Caps Lock), and
// Backspace that repeats while held.

enum { K_CHAR, K_SHIFT, K_BKSP, K_ENTER, K_SPACE, K_MODE };
typedef struct {
    lv_obj_t *obj, *lbl;
    char lo[2], up[2];
    uint8_t kind, arg, layout;
} kbkey_t;
static kbkey_t keys[160];
static int n_keys, shift, kb_layout;
static uint32_t shift_tap;
static lv_obj_t *kb, *kb_lay[3], *bubble, *bubble_l;
static int32_t KW, KH, KG;
static struct field *kb_field;
static void (*kb_enter)(void);

struct field {
    lv_obj_t *wrap, *ta, *lbl, *eye, *help, *count;
    const char *hint;
    int min;
    void (*changed)(void);  // after every change of the text
};
static void field_focus(struct field *f, int on);
static void field_changed(struct field *f);

static lv_style_t st_key, st_key_pr, st_key_fn, st_key_fn_pr, st_key_enter, st_key_enter_pr, st_key_on,
    st_key_lock;

static void key_labels(void)
{
    for (int i = 0; i < n_keys; i++) {
        kbkey_t *k = &keys[i];
        if (k->kind == K_CHAR && k->up[0] != k->lo[0])
            lv_label_set_text(k->lbl, shift ? k->up : k->lo);
        if (k->kind == K_SHIFT) {
            lv_label_set_text(k->lbl, shift == 2 ? I_CAPS : I_SHIFT);
            lv_obj_set_state(k->obj, LV_STATE_CHECKED, shift == 1);
            lv_obj_set_state(k->obj, LV_STATE_USER_1, shift == 2);
        }
    }
}

static void kb_set_layout(int l)
{
    kb_layout = l;
    for (int i = 0; i < 3; i++)
        lv_obj_set_hidden(kb_lay[i], i != l);
}

static void bubble_show(kbkey_t *k)
{
    lv_area_t a;
    lv_obj_get_coords(k->obj, &a);
    int32_t w = lv_area_get_width(&a) + DP(14), h = KH + DP(34);
    lv_obj_set_size(bubble, w, h);
    lv_obj_set_pos(bubble, a.x1 - DP(7), a.y1 - h + DP(4));
    lv_label_set_text(bubble_l, shift ? k->up : k->lo);
    lv_obj_set_hidden(bubble, false);
    lv_obj_move_foreground(bubble);
    anim(bubble, ex_opa, 120, 255, 60, 0, NULL);
    anim(bubble, ex_ty, DP(12), 0, 90, 0, NULL);
}

static void ta_insert(const char *s)
{
    if (!kb_field)
        return;
    lv_textarea_add_text(kb_field->ta, s);
    field_changed(kb_field);
}

static void key_down(kbkey_t *k)
{
    if (k->kind == K_CHAR)
        bubble_show(k);
    if (k->kind == K_BKSP && kb_field) {
        lv_textarea_delete_char(kb_field->ta);
        field_changed(kb_field);
    }
}

static void key_up(kbkey_t *k)
{
    (void)k;
    lv_obj_set_hidden(bubble, true);
}

static void key_click(kbkey_t *k)
{
    switch (k->kind) {
    case K_CHAR:
        ta_insert(shift ? k->up : k->lo);
        if (shift == 1) {
            shift = 0;
            key_labels();
        }
        break;
    case K_SPACE:
        ta_insert(" ");
        break;
    case K_SHIFT: {
        uint32_t now = lv_tick_get();
        if (shift == 0)
            shift = 1;
        else if (shift == 1 && now - shift_tap < 450)
            shift = 2;
        else
            shift = 0;
        shift_tap = now;
        key_labels();
        break;
    }
    case K_MODE:
        kb_set_layout(k->arg);
        break;
    case K_ENTER:
        if (kb_enter)
            kb_enter();
        break;
    }
}

static void key_event(lv_event_t *e)
{
    kbkey_t *k = lv_event_get_user_data(e);
    switch (lv_event_get_code(e)) {
    case LV_EVENT_PRESSED:
        key_down(k);
        break;
    case LV_EVENT_RELEASED:
    case LV_EVENT_PRESS_LOST:
        key_up(k);
        break;
    case LV_EVENT_CLICKED:
        key_click(k);
        break;
    case LV_EVENT_LONG_PRESSED_REPEAT:
        if (k->kind == K_BKSP && kb_field) {
            lv_textarea_delete_char(kb_field->ta);
            field_changed(kb_field);
        }
        break;
    default:
        break;
    }
}

static void kb_styles(void)
{
    lv_style_init(&st_key);
    lv_style_set_radius(&st_key, DP(8));
    lv_style_set_bg_opa(&st_key, LV_OPA_COVER);
    lv_style_set_bg_color(&st_key, C(C_SC_HIGHEST));
    lv_style_set_text_color(&st_key, C(C_ON_SURFACE));
    lv_style_set_text_font(&st_key, f_key);
    lv_style_set_transition(&st_key, &tr_slow);
    lv_style_init(&st_key_pr);
    lv_style_set_bg_color(&st_key_pr, mix(C_ON_SURFACE, C_SC_HIGHEST, 22));
    lv_style_set_transition(&st_key_pr, &tr_fast);
    lv_style_init(&st_key_fn);
    lv_style_set_bg_color(&st_key_fn, C(C_SEC_CONT));
    lv_style_set_text_color(&st_key_fn, C(C_ON_SEC_CONT));
    lv_style_set_text_font(&st_key_fn, f_label);
    lv_style_init(&st_key_fn_pr);
    lv_style_set_bg_color(&st_key_fn_pr, mix(C_ON_SEC_CONT, C_SEC_CONT, 22));
    lv_style_init(&st_key_enter);
    lv_style_set_bg_color(&st_key_enter, C(C_PRIMARY));
    lv_style_set_text_color(&st_key_enter, C(C_ON_PRIMARY));
    lv_style_set_radius(&st_key_enter, DP(16));
    lv_style_init(&st_key_enter_pr);
    lv_style_set_bg_color(&st_key_enter_pr, mix(C_ON_PRIMARY, C_PRIMARY, 18));
    lv_style_init(&st_key_on);  // Shift for one capital
    lv_style_set_bg_color(&st_key_on, C(C_PRIMARY_CONT));
    lv_style_set_text_color(&st_key_on, C(C_ON_PRIMARY_CONT));
    lv_style_init(&st_key_lock);  // Caps Lock
    lv_style_set_bg_color(&st_key_lock, C(C_PRIMARY));
    lv_style_set_text_color(&st_key_lock, C(C_ON_PRIMARY));
}

static lv_obj_t *kb_row(lv_obj_t *lay)
{
    lv_obj_t *r = row(lay, KG);
    lv_obj_set_flex_align(r, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    return r;
}

// UNITS in tenths of a letter key; 0 = take the rest of the row.
static kbkey_t *kb_key(lv_obj_t *r, int layout, int kind, char c, const char *label, int units, int arg)
{
    kbkey_t *k = &keys[n_keys++];
    k->kind = (uint8_t)kind;
    k->arg = (uint8_t)arg;
    k->layout = (uint8_t)layout;
    k->lo[0] = c;
    k->up[0] = (char)toupper((unsigned char)c);
    k->obj = box(r);
    lv_obj_set_clickable(k->obj, true);
    lv_obj_add_style(k->obj, &st_key, 0);
    lv_obj_add_style(k->obj, &st_key_pr, LV_STATE_PRESSED);
    if (kind == K_ENTER) {
        lv_obj_add_style(k->obj, &st_key_enter, 0);
        lv_obj_add_style(k->obj, &st_key_enter_pr, LV_STATE_PRESSED);
    } else if (kind != K_CHAR && kind != K_SPACE) {
        lv_obj_add_style(k->obj, &st_key_fn, 0);
        lv_obj_add_style(k->obj, &st_key_fn_pr, LV_STATE_PRESSED);
    }
    if (kind == K_SHIFT) {
        lv_obj_add_style(k->obj, &st_key_on, LV_STATE_CHECKED);
        lv_obj_add_style(k->obj, &st_key_lock, LV_STATE_USER_1);
    }
    int32_t w = units ? (KW * units + KG * (units - 10)) / 10 : 1;
    lv_obj_set_size(k->obj, w, KH);
    if (!units)
        lv_obj_set_flex_grow(k->obj, 1);
    k->lbl = lv_label_create(k->obj);
    if (kind == K_SHIFT || kind == K_BKSP || kind == K_ENTER)
        lv_obj_set_style_text_font(k->lbl, i_key, 0);
    if (kind == K_SPACE) {
        lv_obj_set_style_text_font(k->lbl, f_small, 0);
        lv_obj_set_style_text_color(k->lbl, C(C_ON_SURFACE_VAR), 0);
    }
    lbl(k->lbl, label ? label : k->lo);
    lv_obj_center(k->lbl);
    lv_obj_add_event_cb(k->obj, key_event, LV_EVENT_ALL, k);
    return k;
}

static void kb_chars(lv_obj_t *r, int layout, const char *s)
{
    for (; *s; s++)
        kb_key(r, layout, K_CHAR, *s, NULL, 10, 0);
}

static void kb_geom(void)
{
    KG = DP(5);
    KW = (1440 - 2 * DP(4) - 9 * KG) / 10;
    KH = DP(50);
    kb_h = DP(10) + 5 * KH + 4 * DP(7) + DP(18);
}

static void kb_make(void)
{
    kb_styles();
    int32_t pad = DP(4);
    kb = box(lv_layer_top());
    lv_obj_set_size(kb, lv_pct(100), kb_h);
    lv_obj_align(kb, LV_ALIGN_BOTTOM_MID, 0, 0);
    lv_obj_set_style_bg_color(kb, C(C_SC), 0);
    lv_obj_set_style_bg_opa(kb, LV_OPA_COVER, 0);
    lv_obj_set_style_radius(kb, DP(24), 0);
    lv_obj_set_style_pad_top(kb, DP(10), 0);
    lv_obj_set_style_pad_hor(kb, pad, 0);
    static const char *r1[3] = {"qwertyuiop", "@#$%&-+()/", "~`|\\^@#$%&"};
    static const char *r2[3] = {"asdfghjkl", "*\"':;!?_=", "*\"':;!?_="};
    for (int l = 0; l < 3; l++) {
        lv_obj_t *lay = col(kb, DP(7));
        kb_lay[l] = lay;
        kb_chars(kb_row(lay), l, "1234567890");
        kb_chars(kb_row(lay), l, r1[l]);
        kb_chars(kb_row(lay), l, r2[l]);
        lv_obj_t *r = kb_row(lay);
        if (l == 0) {
            kb_key(r, l, K_SHIFT, 0, I_SHIFT, 15, 0);
            kb_chars(r, l, "zxcvbnm");
        } else {
            kb_key(r, l, K_MODE, 0, l == 1 ? "=\\<" : "?123", 15, l == 1 ? 2 : 1);
            kb_chars(r, l, "<>[]{}");
        }
        kb_key(r, l, K_BKSP, 0, I_BKSP, 15, 0);
        r = kb_row(lay);
        kb_key(r, l, K_MODE, 0, l == 0 ? "?123" : "ABC", 15, l == 0 ? 1 : 0);
        kb_key(r, l, K_CHAR, ',', NULL, 10, 0);
        kb_key(r, l, K_SPACE, ' ', "пробел", 0, 0);
        kb_key(r, l, K_CHAR, '.', NULL, 10, 0);
        kb_key(r, l, K_ENTER, 0, I_ENTER, 15, 0);
    }
    kb_set_layout(0);
    bubble = box(lv_layer_top());
    lv_obj_set_style_bg_color(bubble, mix(C_ON_SURFACE, C_SC_HIGHEST, 14), 0);
    lv_obj_set_style_bg_opa(bubble, LV_OPA_COVER, 0);
    lv_obj_set_style_radius(bubble, DP(12), 0);
    lv_obj_set_style_shadow_width(bubble, DP(12), 0);
    lv_obj_set_style_shadow_opa(bubble, LV_OPA_60, 0);
    bubble_l = icon(bubble, f_pop, C_ON_SURFACE, "");
    lv_obj_align(bubble_l, LV_ALIGN_TOP_MID, 0, DP(6));
    lv_obj_set_hidden(bubble, true);
    lv_obj_set_style_translate_y(kb, kb_h, 0);
    lv_obj_set_hidden(kb, true);
}

static void kb_hidden_done(lv_anim_t *a)
{
    (void)a;
    if (!kb_up)
        lv_obj_set_hidden(kb, true);
}

static void kb_room(int up);
static lv_obj_t *kb_scroller;  // a field column that scrolls (the account screen)
static void kb_attach(struct field *f, void (*enter_cb)(void))
{
    if (kb_field && kb_field != f)
        field_focus(kb_field, 0);
    kb_field = f;
    kb_enter = enter_cb;
    field_focus(f, 1);
    // A screen with more fields than room above the keyboard scrolls to it.
    if (kb_scroller && lv_obj_get_parent(lv_obj_get_parent(f->wrap)) == kb_scroller)
        lv_obj_scroll_to_view(lv_obj_get_parent(f->wrap), LV_ANIM_ON);
    shift = 0;
    key_labels();
    if (!kb_up) {
        kb_up = 1;
        kb_set_layout(0);
        lv_obj_set_hidden(kb, false);
        anim(kb, ex_ty, kb_h, 0, 360, 80, lv_anim_path_ease_out);
        snack_follow(440);
        kb_room(1);
    }
}

static void kb_detach(void)
{
    if (kb_field)
        field_focus(kb_field, 0);
    kb_field = NULL;
    lv_obj_set_hidden(bubble, true);
    if (kb_up) {
        kb_up = 0;
        lv_anim_t a;
        lv_anim_init(&a);
        lv_anim_set_var(&a, kb);
        lv_anim_set_exec_cb(&a, ex_ty);
        lv_anim_set_values(&a, 0, kb_h);
        lv_anim_set_duration(&a, 260);
        lv_anim_set_path_cb(&a, lv_anim_path_ease_in);
        lv_anim_set_completed_cb(&a, kb_hidden_done);
        lv_anim_start(&a);
        snack_follow(260);
        kb_room(0);
    }
}

// ------------------------------------------------- the password field ---
//
// Material outlined text field: the label floats onto the border when the
// field has focus or text, an eye shows the password, the help line turns
// red with a shake on a wrong password, a counter shows how many characters
// there are (the dots alone are hard to count).

static void ex_lbl_float(void *o, int32_t v)  // 0: inside as a hint, 1000: on the border
{
    struct field *f = o;
    int32_t h = lv_obj_get_height(f->wrap);
    int32_t inside = (h - lv_font_get_line_height(f_body)) / 2 - DP(1);
    int32_t top = -lv_font_get_line_height(f_small) / 2 - DP(1);
    lv_obj_set_y(f->lbl, inside + (top - inside) * v / 1000);
    lv_obj_set_style_text_font(f->lbl, v > 500 ? f_small : f_body, 0);
}

static int field_floated(struct field *f)
{
    return lv_obj_has_state(f->ta, LV_STATE_FOCUSED) || lv_textarea_get_text(f->ta)[0];
}

static void field_float(struct field *f, int up, int animated)
{
    if (!animated) {
        ex_lbl_float(f, up ? 1000 : 0);
        return;
    }
    anim(f, ex_lbl_float, up ? 0 : 1000, up ? 1000 : 0, 180, 0, lv_anim_path_ease_out);
}

static void field_style(struct field *f, int err)
{
    int focus = lv_obj_has_state(f->ta, LV_STATE_FOCUSED);
    uint32_t c = err ? C_ERROR : focus ? C_PRIMARY : C_OUTLINE;
    lv_obj_set_style_border_color(f->wrap, C(c), 0);
    lv_obj_set_style_border_width(f->wrap, focus || err ? DP(2) : DP(1), 0);
    lv_obj_set_style_text_color(f->lbl, C(err ? C_ERROR : focus ? C_PRIMARY : C_ON_SURFACE_VAR), 0);
    lv_obj_set_style_text_color(f->help, C(err ? C_ERROR : C_ON_SURFACE_VAR), 0);
}

static void field_focus(struct field *f, int on)
{
    int was = field_floated(f);
    lv_obj_set_state(f->ta, LV_STATE_FOCUSED, on);
    lv_obj_send_event(f->ta, on ? LV_EVENT_FOCUSED : LV_EVENT_DEFOCUSED, NULL);
    int now = field_floated(f);
    if (was != now)
        field_float(f, now, 1);
    field_style(f, 0);
}

static void field_error(struct field *f, const char *msg)
{
    set_text(f->help, msg);
    field_style(f, 1);
    shake(f->wrap);
}

static void field_changed(struct field *f)
{
    if (!lv_obj_has_state(f->ta, LV_STATE_FOCUSED))
        field_float(f, field_floated(f), 0);
    char t[16];
    int n = (int)strlen(lv_textarea_get_text(f->ta));
    snprintf(t, sizeof(t), "%d", n);
    set_text(f->count, n ? t : "");
    set_text(f->help, f->hint);
    field_style(f, 0);
    if (f->changed)
        f->changed();
}

static void field_eye(lv_event_t *e)
{
    struct field *f = lv_event_get_user_data(e);
    bool hidden = lv_textarea_get_password_mode(f->ta);
    lv_textarea_set_password_mode(f->ta, !hidden);
    lv_label_set_text(lv_obj_get_child(f->eye, 0), hidden ? I_EYE_OFF : I_EYE);
}

static void field_set(struct field *f, const char *t)
{
    lv_textarea_set_text(f->ta, t);
    field_changed(f);
    field_float(f, field_floated(f), 0);
}

static void field_make(struct field *f, lv_obj_t *p, const char *label, const char *hint, lv_event_cb_t click)
{
    f->hint = hint;
    lv_obj_t *c = col(p, DP(4));
    lv_obj_set_style_pad_top(c, DP(10), 0);  // room for the label on the border
    lv_obj_set_overflow_visible(c, true);
    f->wrap = box(c);
    lv_obj_set_size(f->wrap, lv_pct(100), DP(64));
    lv_obj_set_style_radius(f->wrap, DP(10), 0);
    lv_obj_set_style_border_width(f->wrap, DP(1), 0);
    lv_obj_set_style_border_color(f->wrap, C(C_OUTLINE), 0);
    lv_obj_set_overflow_visible(f->wrap, true);
    lv_obj_set_clickable(f->wrap, true);
    lv_obj_add_event_cb(f->wrap, click, LV_EVENT_CLICKED, f);

    f->ta = lv_textarea_create(f->wrap);
    lv_obj_remove_style_all(f->ta);
    lv_obj_set_size(f->ta, lv_pct(100), lv_pct(100));
    lv_textarea_set_one_line(f->ta, true);
    lv_textarea_set_password_mode(f->ta, true);
    lv_textarea_set_password_bullet(f->ta, "\xE2\x80\xA2");
    lv_textarea_set_password_show_time(f->ta, 1200);  // the last character shows a moment
    lv_textarea_set_max_length(f->ta, 63);
    lv_obj_set_style_text_font(f->ta, f_title, 0);
    lv_obj_set_style_text_color(f->ta, C(C_ON_SURFACE), 0);
    lv_obj_set_style_pad_left(f->ta, DP(16), 0);
    lv_obj_set_style_pad_right(f->ta, DP(56), 0);
    lv_obj_set_style_pad_top(f->ta, (DP(64) - lv_font_get_line_height(f_title)) / 2, 0);
    lv_obj_set_scrollbar_mode(f->ta, LV_SCROLLBAR_MODE_OFF);
    lv_obj_set_style_border_side(f->ta, LV_BORDER_SIDE_LEFT, LV_PART_CURSOR);
    // The cursor only in the field that has the keyboard.
    lv_obj_set_style_border_width(f->ta, 0, LV_PART_CURSOR);
    lv_obj_set_style_border_width(f->ta, DP(1), LV_PART_CURSOR | LV_STATE_FOCUSED);
    lv_obj_set_style_border_color(f->ta, C(C_PRIMARY), LV_PART_CURSOR);
    lv_obj_set_style_anim_duration(f->ta, 500, LV_PART_CURSOR);
    lv_obj_add_event_cb(f->ta, click, LV_EVENT_CLICKED, f);

    // On the column, not the box: text inside the box is cut at its border.
    f->lbl = icon(c, f_body, C_ON_SURFACE_VAR, label);
    lv_obj_set_ignore_layout(f->lbl, true);
    lv_obj_set_x(f->lbl, DP(12));
    lv_obj_set_style_bg_color(f->lbl, C(C_SURFACE), 0);
    lv_obj_set_style_bg_opa(f->lbl, LV_OPA_COVER, 0);
    lv_obj_set_style_pad_hor(f->lbl, DP(4), 0);

    f->eye = icon_btn(f->wrap, I_EYE, NULL);
    lv_obj_align(f->eye, LV_ALIGN_RIGHT_MID, -DP(6), 0);
    lv_obj_add_event_cb(f->eye, field_eye, LV_EVENT_CLICKED, f);

    lv_obj_t *r = row(c, DP(8));
    lv_obj_set_style_pad_hor(r, DP(16), 0);
    f->help = text(r, f_bodys, C_ON_SURFACE_VAR, hint);
    lv_obj_set_flex_grow(f->help, 1);
    f->count = icon(r, f_bodys, C_ON_SURFACE_VAR, "");
    lv_obj_update_layout(f->wrap);
    field_float(f, 0, 0);
}

// ----------------------------------------------------------- screens ---

static char cur_ssid[64], cur_sec[64];
static char nets[40][2][64];
static int n_nets, online, wlan_up, scanning, connecting;
static char pkg_ids[16][32];
static lv_obj_t *pkg_sw[16];
// The desktop screen: one of the "desktop" sets, or none (row 0).
static char de_ids[9][32];
static lv_obj_t *de_mark[9];
static int n_de = 1, de_pick;
static char st_inst[16], st_ip[64], st_usb[64], st_ssid[128], st_sshpw[8], st_user[40];
static int st_pct, ssh_clients;

// A plain text field for search: no dots, a clear button in place of the eye.
static void field_clear(lv_event_t *e)
{
    struct field *f = lv_event_get_user_data(e);
    field_set(f, "");
}

static void field_make_search(struct field *f, lv_obj_t *p, const char *label, const char *hint,
                              lv_event_cb_t click)
{
    field_make(f, p, label, hint, click);
    lv_textarea_set_password_mode(f->ta, false);
    lv_textarea_set_max_length(f->ta, 60);
    lv_obj_remove_event_cb(f->eye, field_eye);
    lv_obj_add_event_cb(f->eye, field_clear, LV_EVENT_CLICKED, f);
    lbl(lv_obj_get_child(f->eye, 0), I_CLOSE);
    lv_obj_set_hidden(f->count, true);
}

// A plain text field for a name: no dots, no eye, no counter.
static void field_make_text(struct field *f, lv_obj_t *p, const char *label, const char *hint,
                            lv_event_cb_t click)
{
    field_make(f, p, label, hint, click);
    lv_textarea_set_password_mode(f->ta, false);
    lv_textarea_set_max_length(f->ta, 32);
    lv_obj_set_hidden(f->eye, true);
    lv_obj_set_hidden(f->count, true);
}

static void show_state(const char *t);
static const char *short_err(char *out)  // first line of an answer, without "eidolon-installer: "
{
    char *p = strstr(out, "eidolon-installer: ");
    if (p)
        out = p + strlen("eidolon-installer: ");
    char *e = strchr(out, '\n');
    if (e)
        *e = 0;
    return out[0] ? out : "ошибка";
}

// Messages from the back end in English, shown in Russian where known.
static const char *ru(const char *e)
{
    if (strstr(e, "password was not accepted"))
        return "Пароль не подошёл";
    if (strstr(e, "8 to 63"))
        return "В пароле Wi-Fi от 8 до 63 символов";
    if (strstr(e, "802.1X"))
        return "Сети с логином (802.1X) пока не поддерживаются";
    if (strstr(e, "no wlan0") || strstr(e, "no wlan"))
        return "Wi-Fi ещё нет: ждём модем";
    if (strstr(e, "user: a name"))
        return "Введите имя";
    if (strstr(e, "user: name in small"))
        return "Имя: маленькие латинские буквы, цифры, _ и -";
    if (strstr(e, "name is taken"))
        return "Это имя занято";
    if (strstr(e, "name too long"))
        return "Имя длиннее 32 символов";
    if (strstr(e, "a password"))
        return "Введите пароль";
    if (strstr(e, "no package lists"))
        return "Нет списков пакетов: проверьте интернет";
    if (strstr(e, "search: letters"))
        return "Только латинские буквы, цифры и @._+-";
    if (strstr(e, "an install is running"))
        return "Установка уже идёт";
    return e;
}

// --- welcome

static lv_obj_t *w_orbit, *w_modem, *w_modem_dot, *w_wifi, *w_wifi_dot, *w_next;

static void ex_rot(void *o, int32_t v) { lv_arc_set_rotation(o, v); }

// Language: two segments, as Android's setup starts with the language.
static lv_obj_t *w_seg[2], *w_seg_ck[2], *w_seg_l[2];
static int n_pkgs;
static void own_summary(void);

static void lang_marks(void)
{
    for (int i = 0; i < 2; i++) {
        int on = i == lang_en;
        lv_obj_set_style_bg_opa(w_seg[i], on ? LV_OPA_COVER : LV_OPA_TRANSP, 0);
        lv_obj_set_hidden(w_seg_ck[i], !on);
        lv_obj_set_style_text_color(w_seg_l[i], C(on ? C_ON_SEC_CONT : C_ON_SURFACE), 0);
    }
}

static void lang_set(int en)
{
    if (en == lang_en)
        return;
    lang_en = en;
    eidolon_lang = en ? "EIDOLON_LANG=en" : "EIDOLON_LANG=ru";
    for (int i = 0; i < n_lbls; i++)
        if (lbls[i].o && lbls[i].row >= 0)
            lv_label_set_text(lbls[i].o, TR[lbls[i].row][en]);
    lang_marks();
    n_pkgs = 0;  // the package sets come again, with titles in this language
    own_summary();
    if (!dump_mode) {  // a restarted screen keeps it
        FILE *f = fopen("/run/eidolon-ui.lang", "w");
        if (f) {
            fputs(en ? "en\n" : "ru\n", f);
            fclose(f);
        }
    }
}

static void lang_click(lv_event_t *e) { lang_set((int)(intptr_t)lv_event_get_user_data(e)); }

static void lang_switch(lv_obj_t *p)
{
    lv_obj_t *r = row(p, DP(12));
    icon(r, i_m, C_ON_SURFACE_VAR, I_LANG);
    lv_obj_t *seg = box(r);
    lv_obj_set_flex_flow(seg, LV_FLEX_FLOW_ROW);
    lv_obj_set_style_radius(seg, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_border_width(seg, DP(1), 0);
    lv_obj_set_style_border_color(seg, C(C_OUTLINE), 0);
    lv_obj_set_style_clip_corner(seg, true, 0);
    static const char *names[2] = {"Русский", "English"};
    for (int i = 0; i < 2; i++) {
        lv_obj_t *b = box(seg);
        w_seg[i] = b;
        lv_obj_set_flex_flow(b, LV_FLEX_FLOW_ROW);
        lv_obj_set_flex_align(b, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
        lv_obj_set_style_pad_column(b, DP(6), 0);
        lv_obj_set_style_pad_hor(b, DP(20), 0);
        lv_obj_set_style_pad_ver(b, DP(10), 0);
        lv_obj_set_style_bg_color(b, C(C_SEC_CONT), 0);
        lv_obj_add_style(b, &st_row_pr, LV_STATE_PRESSED);
        if (i) {
            lv_obj_set_style_border_side(b, LV_BORDER_SIDE_LEFT, 0);
            lv_obj_set_style_border_width(b, DP(1), 0);
            lv_obj_set_style_border_color(b, C(C_OUTLINE), 0);
        }
        lv_obj_set_clickable(b, true);
        lv_obj_add_event_cb(b, lang_click, LV_EVENT_CLICKED, (void *)(intptr_t)i);
        w_seg_ck[i] = icon(b, i_s, C_ON_SEC_CONT, I_CHECK);
        w_seg_l[i] = icon(b, f_label, C_ON_SURFACE, names[i]);
    }
    lang_marks();
}

static lv_obj_t *chip(lv_obj_t *p, const char *glyph, lv_obj_t **l, lv_obj_t **dot)
{
    lv_obj_t *c = row(p, DP(8));
    lv_obj_set_size(c, LV_SIZE_CONTENT, DP(36));
    lv_obj_set_style_pad_hor(c, DP(12), 0);
    lv_obj_set_style_radius(c, DP(10), 0);
    lv_obj_set_style_border_width(c, DP(1), 0);
    lv_obj_set_style_border_color(c, C(C_OUTLINE_VAR), 0);
    icon(c, i_m, C_PRIMARY, glyph);
    *l = icon(c, f_bodys, C_ON_SURFACE_VAR, "");
    *dot = box(c);
    lv_obj_set_size(*dot, DP(8), DP(8));
    lv_obj_set_style_radius(*dot, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_color(*dot, C(C_PRIMARY), 0);
    lv_obj_set_style_bg_opa(*dot, LV_OPA_COVER, 0);
    return c;
}

static void open_net(lv_event_t *e);

static void build_welcome(void)
{
    s_welcome = screen(0);
    lv_obj_t *art = box(s_welcome);  // a tonal disc with an orbit around it
    lv_obj_set_size(art, lv_pct(100), DP(300));
    lv_obj_t *disc = icon_circle(art, DP(196), C_PRIMARY_CONT, C_ON_PRIMARY_CONT, I_TERMINAL, i_hero);
    lv_obj_center(disc);
    w_orbit = lv_arc_create(art);
    lv_obj_remove_style_all(w_orbit);
    lv_obj_set_size(w_orbit, DP(256), DP(256));
    lv_obj_center(w_orbit);
    lv_arc_set_bg_angles(w_orbit, 0, 360);
    lv_arc_set_angles(w_orbit, 0, 70);
    lv_obj_set_style_arc_width(w_orbit, DP(3), 0);
    lv_obj_set_style_arc_color(w_orbit, C(C_OUTLINE_VAR), 0);
    lv_obj_set_style_arc_width(w_orbit, DP(5), LV_PART_INDICATOR);
    lv_obj_set_style_arc_color(w_orbit, C(C_PRIMARY), LV_PART_INDICATOR);
    lv_obj_set_style_arc_rounded(w_orbit, true, LV_PART_INDICATOR);
    lv_obj_set_clickable(w_orbit, false);
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, w_orbit);
    lv_anim_set_exec_cb(&a, ex_rot);
    lv_anim_set_values(&a, 0, 360);
    lv_anim_set_duration(&a, 6000);
    lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
    lv_anim_set_path_cb(&a, lv_anim_path_linear);
    lv_anim_start(&a);

    lv_obj_t *t = col(s_welcome, DP(12));
    text(t, f_disp, C_ON_SURFACE, "Привет!");
    text(t, f_title, C_ON_SURFACE, "Установим Arch Linux ARM на OnePlus 13");
    text(t, f_body, C_ON_SURFACE_VAR,
         "Телефон сам скачает систему по Wi-Fi и запустит её в оперативной памяти. "
         "На память телефона ничего не пишется.");
    lv_obj_t *chips = row(s_welcome, DP(8));
    lv_obj_set_flex_flow(chips, LV_FLEX_FLOW_ROW_WRAP);
    lv_obj_set_style_pad_row(chips, DP(8), 0);
    lv_obj_set_style_pad_top(chips, DP(8), 0);
    chip(chips, I_TOWER, &w_modem, &w_modem_dot);
    chip(chips, I_WIFI, &w_wifi, &w_wifi_dot);
    lang_switch(s_welcome);
    lv_obj_set_flex_grow(box(s_welcome), 1);
    lv_obj_t *r = row(s_welcome, 0);
    lv_obj_set_flex_align(r, LV_FLEX_ALIGN_END, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    w_next = btn(r, B_FILLED, NULL, "Начать", open_net, NULL);
    lv_obj_t *i = lv_label_create(w_next);
    lv_obj_set_style_text_font(i, i_m, 0);
    lv_label_set_text(i, I_ARROW_FWD);
}

// --- Wi-Fi

static lv_obj_t *n_list, *n_sweep, *n_wait, *n_wait_l, *n_wait_dot, *n_next, *n_refresh, *n_spin, *n_head;
static void scan_done(int rc, char *out);
static void open_pkgs(lv_event_t *e);
static void net_clicked(lv_event_t *e);

static void wifi_scan(lv_event_t *e)
{
    (void)e;
    if (!wlan_up || scanning)
        return;
    if (act_start(scan_done, NULL, "scan", NULL))
        return;
    scanning = 1;
    sweep(n_sweep, 1);
    lv_obj_set_hidden(n_spin, false);
    lv_obj_set_hidden(n_refresh, true);
}

static const char *wifi_icon(int sig) { return sig >= 75 ? I_W4 : sig >= 50 ? I_W3 : sig >= 25 ? I_W2 : I_W1; }

static void net_rows(void)
{
    lv_obj_clean(n_list);
    for (int i = 0; i < n_nets; i++) {
        const char *ssid = nets[i][0], *sec = nets[i][1];
        int here = online && !strcmp(ssid, st_ssid);
        int sig = atoi(strchr(sec, '\x01') ? strchr(sec, '\x01') + 1 : "0");
        char secs[64];
        snprintf(secs, sizeof(secs), "%s", sec);
        char *x = strchr(secs, '\x01');
        if (x)
            *x = 0;
        int open = !secs[0] || !strcmp(secs, "--");
        lv_obj_t *r = row(n_list, DP(16));
        lv_obj_add_style(r, &st_row, 0);
        lv_obj_add_style(r, &st_row_pr, LV_STATE_PRESSED);
        lv_obj_set_clickable(r, true);
        if (i == 0)
            lv_obj_set_style_radius(r, DP(20), 0);  // grouped list: round ends
        if (i == n_nets - 1)
            lv_obj_set_style_radius(r, DP(20), 0);
        icon_circle(r, DP(42), here ? C_PRIMARY : C_SEC_CONT, here ? C_ON_PRIMARY : C_ON_SEC_CONT,
                    wifi_icon(sig), i_m);
        lv_obj_t *tc = col(r, DP(2));
        lv_obj_set_flex_grow(tc, 1);
        text(tc, f_tm, C_ON_SURFACE, ssid);
        char sub[160];
        snprintf(sub, sizeof(sub), "%s", here ? "Подключено" : open ? "Открытая сеть" : secs);
        text(tc, f_bodys, here ? C_PRIMARY : C_ON_SURFACE_VAR, sub);
        icon(r, i_m, C_ON_SURFACE_VAR, here ? I_CHECK : open ? "" : I_LOCK);
        lv_obj_add_event_cb(r, net_clicked, LV_EVENT_CLICKED, (void *)(intptr_t)i);
        enter(r, (uint32_t)(i < 8 ? i : 8) * 45);
    }
    if (!n_nets) {
        lv_obj_t *t = text(n_list, f_body, C_ON_SURFACE_VAR, "Сетей не видно. Обновите список.");
        lv_obj_set_style_pad_top(t, DP(20), 0);
        lv_obj_set_style_text_align(t, LV_TEXT_ALIGN_CENTER, 0);
    }
}

static void scan_done(int rc, char *out)
{
    scanning = 0;
    sweep(n_sweep, 0);
    lv_obj_set_hidden(n_spin, true);
    lv_obj_set_hidden(n_refresh, false);
    if (rc != 0) {
        snackbar(ru(short_err(out)));
        return;
    }
    n_nets = 0;
    char *save = NULL;
    for (char *l = strtok_r(out, "\n", &save); l && n_nets < 40; l = strtok_r(NULL, "\n", &save)) {
        char *t1 = strchr(l, '\t');
        if (!t1)
            continue;
        *t1 = 0;
        char *sig = t1 + 1, *t2 = strchr(sig, '\t'), *sec = "";
        if (t2) {
            *t2 = 0;
            sec = t2 + 1;
        }
        snprintf(nets[n_nets][0], 64, "%s", l);
        snprintf(nets[n_nets][1], 64, "%.50s\x01%s", sec, sig);  // security, then signal
        n_nets++;
    }
    net_rows();
}

static struct field fl_wifi;
static lv_obj_t *p_title, *p_sub, *p_go, *p_spin;
static void join_done(int rc, char *out);

static void net_clicked(lv_event_t *e)
{
    int i = (int)(intptr_t)lv_event_get_user_data(e);
    if (connecting)
        return;
    snprintf(cur_ssid, sizeof(cur_ssid), "%s", nets[i][0]);
    snprintf(cur_sec, sizeof(cur_sec), "%s", nets[i][1]);
    char *x = strchr(cur_sec, '\x01');
    if (x)
        *x = 0;
    if (online && !strcmp(cur_ssid, st_ssid)) {
        open_pkgs(NULL);
        return;
    }
    if (!cur_sec[0] || !strcmp(cur_sec, "--")) {
        snackbar("Подключаюсь...");
        connecting = 1;
        sweep(n_sweep, 1);
        act_start(join_done, "", "join", cur_ssid, "--", NULL);
        return;
    }
    set_text(p_title, cur_ssid);
    char t[160];
    snprintf(t, sizeof(t), tr("%s. Введите пароль сети."), cur_sec);
    set_text(p_sub, t);
    field_set(&fl_wifi, "");
    go(s_netpass, 1);
}

static void build_net(void)
{
    s_net = screen(0);
    header(s_net, I_WIFI, "Подключитесь к Wi-Fi", "Через эту сеть телефон скачает Arch Linux ARM.", NULL,
           NULL);
    lv_obj_t *c = grow(s_net);
    lv_obj_t *h = row(c, DP(8));
    n_head = text(h, f_tm, C_ON_SURFACE_VAR, "Доступные сети");
    lv_obj_set_flex_grow(n_head, 1);
    n_spin = spinner(h, DP(30), DP(3), C_PRIMARY);
    lv_obj_set_hidden(n_spin, true);
    n_refresh = icon_btn(h, I_REFRESH, wifi_scan);
    n_sweep = sweep_line(c);
    n_wait = row(c, DP(14));
    lv_obj_add_style(n_wait, &st_row, 0);
    lv_obj_set_style_radius(n_wait, DP(20), 0);
    n_wait_dot = icon_circle(n_wait, DP(42), C_TER_CONT, C_ON_TER_CONT, I_TOWER, i_m);
    n_wait_l = text(n_wait, f_body, C_ON_SURFACE, "");
    lv_obj_set_flex_grow(n_wait_l, 1);
    n_list = col(c, DP(3));
    lv_obj_set_flex_grow(n_list, 1);
    lv_obj_set_scrollable(n_list, true);
    lv_obj_set_scroll_dir(n_list, LV_DIR_VER);
    lv_obj_set_scrollbar_mode(n_list, LV_SCROLLBAR_MODE_OFF);
    nav(s_net, NULL, NULL, NULL, &n_next, "Далее", NULL, open_pkgs);
}

// --- Wi-Fi password

static void pass_submit(void);
static void pass_click(lv_event_t *e) { kb_attach(lv_event_get_user_data(e), pass_submit); }
static void pass_go(lv_event_t *e)
{
    (void)e;
    pass_submit();
}
static void pass_back(lv_event_t *e)
{
    (void)e;
    go(s_net, 0);
}

static void connect_busy(int on)
{
    connecting = on;
    lv_obj_set_state(p_go, LV_STATE_DISABLED, on);
    lv_obj_set_hidden(p_spin, !on);
    set_text(btn_label(p_go), on ? "Подключаю" : "Подключить");
}

static void pass_submit(void)
{
    const char *pw = lv_textarea_get_text(fl_wifi.ta);
    size_t n = strlen(pw);
    if (connecting)
        return;
    if (n < 8 || n > 63) {
        field_error(&fl_wifi, "В пароле Wi-Fi от 8 до 63 символов");
        return;
    }
    char in[100];
    snprintf(in, sizeof(in), "%s\n", pw);
    if (act_start(join_done, in, "join", cur_ssid, cur_sec, NULL))
        snackbar("Подождите, идёт другое действие");
    else
        connect_busy(1);
    explicit_bzero(in, sizeof(in));
}

static void join_done(int rc, char *out)
{
    connect_busy(0);
    sweep(n_sweep, 0);
    if (rc == 0) {
        char t[160];
        snprintf(t, sizeof(t), tr("Подключено к «%s»"), cur_ssid);
        field_set(&fl_wifi, "");
        snprintf(st_ssid, sizeof(st_ssid), "%s", cur_ssid);
        online = 1;
        net_rows();
        snackbar(t);
        open_pkgs(NULL);  // like Android's setup: on to the next step
    } else if (lv_screen_active() == s_netpass) {
        field_error(&fl_wifi, ru(short_err(out)));
    } else {
        snackbar(ru(short_err(out)));
    }
}

static void build_netpass(void)
{
    s_netpass = screen(0);
    lv_obj_set_style_pad_bottom(s_netpass, kb_h + DP(12), 0);
    header(s_netpass, I_LOCK, "", "", &p_title, &p_sub);
    lv_obj_t *c = grow(s_netpass);
    field_make(&fl_wifi, c, "Пароль", "От 8 до 63 символов", pass_click);
    nav(s_netpass, NULL, "Отмена", pass_back, &p_go, "Подключить", NULL, pass_go);
    p_spin = spinner(p_go, DP(22), DP(3), C_ON_SURFACE_VAR);
    lv_obj_move_to_index(p_spin, 0);
    lv_obj_set_hidden(p_spin, true);
}

// --- package sets

static lv_obj_t *k_list, *k_spin, *k_next, *k_own, *k_own_sub;
static void open_own(lv_event_t *e);
static void profiles_done(int rc, char *out);
static void open_rootpw(lv_event_t *e);
static void open_tz(lv_event_t *e);
static void open_de(lv_event_t *e);
static lv_obj_t *d_list;

static const char *pkg_icon(const char *id)
{
    if (!strcmp(id, "base"))
        return I_BOX;
    if (!strcmp(id, "dev"))
        return I_CODE;
    if (!strcmp(id, "modem"))
        return I_TOWER;
    if (!strcmp(id, "android"))
        return I_ANDROID;
    if (!strcmp(id, "screen"))
        return I_TERMINAL;
    if (!strcmp(id, "desktop") || !strcmp(id, "hyprland"))
        return I_DESKTOP;
    return I_DOWNLOAD;
}

static void pkg_row_click(lv_event_t *e)
{
    lv_obj_t *sw = lv_event_get_user_data(e);
    if (lv_event_get_target(e) == sw)
        return;  // the switch toggles itself
    lv_obj_set_state(sw, LV_STATE_CHECKED, !lv_obj_has_state(sw, LV_STATE_CHECKED));
    lv_obj_send_event(sw, LV_EVENT_VALUE_CHANGED, NULL);  // the knob slides
}

static lv_obj_t *m3_switch(lv_obj_t *p)
{
    lv_obj_t *s = lv_switch_create(p);
    lv_obj_remove_style_all(s);
    lv_obj_set_size(s, DP(52), DP(32));
    lv_obj_set_style_radius(s, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_opa(s, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(s, C(C_SC_HIGHEST), 0);
    lv_obj_set_style_border_width(s, DP(2), 0);
    lv_obj_set_style_border_color(s, C(C_OUTLINE), 0);
    lv_obj_set_style_border_color(s, C(C_PRIMARY), LV_STATE_CHECKED);
    lv_obj_set_style_anim_duration(s, 220, 0);
    lv_obj_set_style_radius(s, LV_RADIUS_CIRCLE, LV_PART_INDICATOR);
    lv_obj_set_style_bg_opa(s, LV_OPA_TRANSP, LV_PART_INDICATOR);
    lv_obj_set_style_bg_opa(s, LV_OPA_COVER, LV_PART_INDICATOR | LV_STATE_CHECKED);
    lv_obj_set_style_bg_color(s, C(C_PRIMARY), LV_PART_INDICATOR | LV_STATE_CHECKED);
    lv_obj_set_style_radius(s, LV_RADIUS_CIRCLE, LV_PART_KNOB);
    lv_obj_set_style_bg_opa(s, LV_OPA_COVER, LV_PART_KNOB);
    lv_obj_set_style_bg_color(s, C(C_OUTLINE), LV_PART_KNOB);
    lv_obj_set_style_bg_color(s, C(C_ON_PRIMARY), LV_PART_KNOB | LV_STATE_CHECKED);
    lv_obj_set_style_pad_all(s, -DP(2), LV_PART_KNOB);  // 16 dp knob off, 24 dp on
    lv_obj_set_style_pad_all(s, DP(2), LV_PART_KNOB | LV_STATE_CHECKED);
    lv_obj_set_style_pad_all(s, DP(4), LV_PART_KNOB | LV_STATE_PRESSED);
    return s;
}

// A Material radio button: a ring, and a dot inside while it is picked.
static lv_obj_t *m3_radio(lv_obj_t *p)
{
    lv_obj_t *r = box(p);
    lv_obj_set_size(r, DP(24), DP(24));
    lv_obj_set_style_radius(r, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_border_width(r, DP(2), 0);
    lv_obj_set_style_border_color(r, C(C_OUTLINE), 0);
    lv_obj_set_style_border_color(r, C(C_PRIMARY), LV_STATE_CHECKED);
    lv_obj_t *d = box(r);
    lv_obj_set_size(d, DP(12), DP(12));
    lv_obj_center(d);
    lv_obj_set_style_radius(d, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_opa(d, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(d, C(C_PRIMARY), 0);
    lv_obj_set_hidden(d, true);
    return r;
}

static void de_set(int pick)
{
    de_pick = pick >= 0 && pick < n_de ? pick : 0;
    for (int i = 0; i < n_de; i++) {
        lv_obj_set_state(de_mark[i], LV_STATE_CHECKED, i == de_pick);
        lv_obj_set_hidden(lv_obj_get_child(de_mark[i], 0), i != de_pick);
    }
}

static void de_click(lv_event_t *e) { de_set((int)(intptr_t)lv_event_get_user_data(e)); }

// One row of the desktop screen; I: its place (0: no desktop).
static void de_row(int i, const char *glyph, const char *title, const char *sub)
{
    lv_obj_t *r = row(d_list, DP(16));
    lv_obj_add_style(r, &st_row, 0);
    lv_obj_add_style(r, &st_row_pr, LV_STATE_PRESSED);
    lv_obj_set_clickable(r, true);
    icon_circle(r, DP(42), C_SEC_CONT, C_ON_SEC_CONT, glyph, i_m);
    lv_obj_t *tc = col(r, DP(2));
    lv_obj_set_flex_grow(tc, 1);
    text(tc, f_tm, C_ON_SURFACE, title);
    if (sub)
        text(tc, f_bodys, C_ON_SURFACE_VAR, sub);
    de_mark[i] = m3_radio(r);
    lv_obj_add_event_cb(r, de_click, LV_EVENT_CLICKED, (void *)(intptr_t)i);
    enter(r, (uint32_t)i * 50);
}

static void profiles_done(int rc, char *out)
{
    lv_obj_set_hidden(k_spin, true);
    lv_obj_clean(k_list);
    lv_obj_clean(d_list);
    n_pkgs = 0;
    n_de = 1;
    int de_def = 0;
    de_row(0, I_SCREEN_OFF, "Без рабочего стола", "Только SSH и чёрный экран с адресом");
    de_ids[0][0] = 0;
    if (rc != 0) {
        snackbar(ru(short_err(out)));
        return;
    }
    char *save = NULL;
    for (char *l = strtok_r(out, "\n", &save); l && n_pkgs < 16; l = strtok_r(NULL, "\n", &save)) {
        char *t1 = strchr(l, '\t'), *t2 = t1 ? strchr(t1 + 1, '\t') : NULL;
        if (!t2)
            continue;
        *t1 = 0;
        *t2 = 0;
        char *title = t2 + 1, *grp = strchr(title, '\t');
        if (grp)
            *grp++ = 0;
        char *sub = strstr(title, ": ");
        if (sub) {
            *sub = 0;
            sub += 2;
        }
        if (grp && !strcmp(grp, "desktop")) {  // the next screen, one of them
            if (n_de >= 9)
                continue;
            snprintf(de_ids[n_de], 32, "%s", l);
            if (t1[1] == '1' && !de_def)
                de_def = n_de;
            de_row(n_de, pkg_icon(l), title, sub);
            n_de++;
            continue;
        }
        snprintf(pkg_ids[n_pkgs], 32, "%s", l);
        lv_obj_t *r = row(k_list, DP(16));
        lv_obj_add_style(r, &st_row, 0);
        lv_obj_add_style(r, &st_row_pr, LV_STATE_PRESSED);
        lv_obj_set_clickable(r, true);
        icon_circle(r, DP(42), C_SEC_CONT, C_ON_SEC_CONT, pkg_icon(l), i_m);
        lv_obj_t *tc = col(r, DP(2));
        lv_obj_set_flex_grow(tc, 1);
        text(tc, f_tm, C_ON_SURFACE, title);
        if (sub)
            text(tc, f_bodys, C_ON_SURFACE_VAR, sub);
        lv_obj_t *sw = m3_switch(r);
        if (t1[1] == '1')
            lv_obj_add_state(sw, LV_STATE_CHECKED);
        lv_obj_add_event_cb(r, pkg_row_click, LV_EVENT_CLICKED, sw);
        pkg_sw[n_pkgs] = sw;
        enter(r, (uint32_t)n_pkgs * 50);
        n_pkgs++;
    }
    if (n_pkgs) {
        lv_obj_set_style_radius(lv_obj_get_child(k_list, 0), DP(20), 0);
        lv_obj_set_style_radius(lv_obj_get_child(k_list, -1), DP(20), 0);
    }
    lv_obj_set_style_radius(lv_obj_get_child(d_list, 0), DP(20), 0);
    lv_obj_set_style_radius(lv_obj_get_child(d_list, -1), DP(20), 0);
    de_set(de_def);
}

static void open_pkgs(lv_event_t *e)
{
    (void)e;
    if (!online) {
        snackbar("Сначала подключите Wi-Fi");
        return;
    }
    go(s_pkgs, 1);
    if (!n_pkgs && !act_start(profiles_done, NULL, "profiles", NULL))
        lv_obj_set_hidden(k_spin, false);
}

static void pkgs_back(lv_event_t *e)
{
    (void)e;
    go(s_net, 0);
}

static void build_pkgs(void)
{
    s_pkgs = screen(0);
    header(s_pkgs, I_BOX, "Что установить",
           "Arch Linux ARM, NetworkManager и SSH обновятся в любом случае. Остальное по выбору.", NULL,
           NULL);
    lv_obj_t *c = grow(s_pkgs);
    // More sets than the screen holds: this part scrolls.
    lv_obj_set_height(c, 1);
    lv_obj_set_scrollable(c, true);
    lv_obj_set_scroll_dir(c, LV_DIR_VER);
    lv_obj_set_scrollbar_mode(c, LV_SCROLLBAR_MODE_OFF);
    k_spin = spinner(c, DP(40), DP(4), C_PRIMARY);
    lv_obj_set_hidden(k_spin, true);
    k_list = col(c, DP(3));
    // archinstall's "additional packages": any package, picked by search
    k_own = row(c, DP(16));
    lv_obj_add_style(k_own, &st_row, 0);
    lv_obj_add_style(k_own, &st_row_pr, LV_STATE_PRESSED);
    lv_obj_set_style_radius(k_own, DP(20), 0);
    lv_obj_set_style_margin_top(k_own, DP(10), 0);
    lv_obj_set_clickable(k_own, true);
    lv_obj_add_event_cb(k_own, open_own, LV_EVENT_CLICKED, NULL);
    icon_circle(k_own, DP(42), C_PRIMARY_CONT, C_ON_PRIMARY_CONT, I_ADD, i_m);
    lv_obj_t *kc = col(k_own, DP(2));
    lv_obj_set_flex_grow(kc, 1);
    text(kc, f_tm, C_ON_SURFACE, "Дополнительные пакеты");
    k_own_sub = text(kc, f_bodys, C_ON_SURFACE_VAR, "Любые пакеты из репозиториев, как в archinstall");
    icon(k_own, i_m, C_ON_SURFACE_VAR, I_ARROW_FWD);
    lv_obj_t *info = row(c, DP(14));
    lv_obj_set_style_pad_top(info, DP(16), 0);
    icon(info, i_m, C_ON_SURFACE_VAR, I_INFO);
    lv_obj_t *t = text(info, f_bodys, C_ON_SURFACE_VAR,
                       "Пакеты ставятся в оперативную память и живут до перезагрузки.");
    lv_obj_set_flex_grow(t, 1);
    nav(s_pkgs, NULL, "Назад", pkgs_back, &k_next, "Далее", NULL, open_de);
}

// --- the desktop: one of the "desktop" sets, or none

static void open_de(lv_event_t *e)
{
    (void)e;
    go(s_de, 1);
}

static void de_back(lv_event_t *e)
{
    (void)e;
    go(s_pkgs, 0);
}

static void build_de(void)
{
    s_de = screen(0);
    header(s_de, I_DESKTOP, "Рабочий стол",
           "Выберите одно окружение или оставьте без него. Поставить его можно и позже.", NULL, NULL);
    lv_obj_t *c = grow(s_de);
    lv_obj_set_height(c, 1);
    lv_obj_set_scrollable(c, true);
    lv_obj_set_scroll_dir(c, LV_DIR_VER);
    lv_obj_set_scrollbar_mode(c, LV_SCROLLBAR_MODE_OFF);
    d_list = col(c, DP(3));
    lv_obj_t *info = row(c, DP(14));
    lv_obj_set_style_pad_top(info, DP(16), 0);
    icon(info, i_m, C_ON_SURFACE_VAR, I_INFO);
    lv_obj_t *t = text(info, f_bodys, C_ON_SURFACE_VAR,
                       "Рабочий стол ставится в оперативную память вместе с остальными пакетами.");
    lv_obj_set_flex_grow(t, 1);
    nav(s_de, NULL, "Назад", de_back, NULL, "Далее", NULL, open_tz);
}

// --- extra packages: search the repositories, tap to add (archinstall's
// "additional packages", as a picker). Up to 16; the install checks them
// again against the repositories before it starts.

static struct field fl_own;
static lv_obj_t *o_list, *o_crow, *o_chips, *o_count, *o_sweep;
static char own_pk[16][65];
static int n_own;
static char o_asked[64], o_shown[64];
static lv_timer_t *o_timer;
struct orow {
    char name[65];
    int group;
};

static int own_has(const char *n)
{
    for (int i = 0; i < n_own; i++)
        if (!strcmp(own_pk[i], n))
            return i;
    return -1;
}

static void own_summary(void)
{
    char t[480] = "";  // the first five, then "+N"
    for (int i = 0; i < n_own && i < 5; i++) {
        size_t l = strlen(t);
        snprintf(t + l, sizeof(t) - l, "%s%.64s", i ? ", " : "", own_pk[i]);
    }
    if (n_own > 5) {
        size_t l = strlen(t);
        snprintf(t + l, sizeof(t) - l, " +%d", n_own - 5);
    }
    if (k_own_sub)
        set_text(k_own_sub, n_own ? t : "Любые пакеты из репозиториев, как в archinstall");
    if (o_count) {
        char c[64];
        snprintf(c, sizeof(c), tr("Выбрано %d из 16"), n_own);
        set_text(o_count, c);
        lv_obj_set_hidden(o_crow, !n_own);
    }
}

static void orow_mark(lv_obj_t *r)
{
    struct orow *o = lv_obj_get_user_data(r);
    if (!o)
        return;
    int on = own_has(o->name) >= 0;
    lv_obj_t *ic = lv_obj_get_child(r, 0), *g = lv_obj_get_child(ic, 0);
    lv_obj_set_style_bg_color(ic, C(on ? C_PRIMARY : C_SEC_CONT), 0);
    lv_obj_set_style_text_color(g, C(on ? C_ON_PRIMARY : C_ON_SEC_CONT), 0);
    lbl(g, on ? I_CHECK : o->group ? I_GROUP : I_BOX);
    lv_obj_set_style_bg_color(r, C(on ? C_SC_HIGH : C_SC), 0);
}

static void own_chips(void);
static void own_changed_all(void *p)  // after a chip went: chips, marks, counts
{
    (void)p;
    own_chips();
    for (uint32_t i = 0; i < lv_obj_get_child_count(o_list); i++)
        orow_mark(lv_obj_get_child(o_list, (int32_t)i));
    own_summary();
}

static void own_remove(int i)
{
    memmove(own_pk[i], own_pk[i + 1], (size_t)(n_own - i - 1) * sizeof(own_pk[0]));
    n_own--;
}

static void chip_tap(lv_event_t *e)
{
    int i = (int)(intptr_t)lv_event_get_user_data(e);
    if (i < n_own)
        own_remove(i);
    lv_async_call(own_changed_all, NULL);  // not inside the chip's own event
}

static void own_chips(void)
{
    lv_obj_clean(o_chips);
    lv_obj_t *last = NULL;
    for (int i = 0; i < n_own; i++) {
        lv_obj_t *c = box(o_chips);
        lv_obj_set_flex_flow(c, LV_FLEX_FLOW_ROW);
        lv_obj_set_flex_align(c, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
        lv_obj_set_style_pad_column(c, DP(4), 0);
        lv_obj_set_style_pad_left(c, DP(12), 0);
        lv_obj_set_style_pad_right(c, DP(8), 0);
        lv_obj_set_style_pad_ver(c, DP(6), 0);
        lv_obj_set_style_radius(c, DP(8), 0);
        lv_obj_set_style_bg_opa(c, LV_OPA_COVER, 0);
        lv_obj_set_style_bg_color(c, C(C_SEC_CONT), 0);
        lv_obj_add_style(c, &st_row_pr, LV_STATE_PRESSED);
        lv_obj_set_clickable(c, true);
        lv_obj_add_event_cb(c, chip_tap, LV_EVENT_CLICKED, (void *)(intptr_t)i);
        icon(c, f_label, C_ON_SEC_CONT, own_pk[i]);
        icon(c, i_s, C_ON_SEC_CONT, I_CLOSE);
        last = c;
    }
    if (last) {
        lv_obj_update_layout(o_chips);
        lv_obj_scroll_to_view(last, LV_ANIM_ON);
    }
}

static void orow_free(lv_event_t *e) { lv_free(lv_event_get_user_data(e)); }

static void orow_click(lv_event_t *e)
{
    struct orow *o = lv_event_get_user_data(e);
    int i = own_has(o->name);
    if (i >= 0) {
        own_remove(i);
    } else if (n_own >= 16) {
        snackbar("Можно выбрать до 16 пакетов");
        return;
    } else {
        snprintf(own_pk[n_own++], sizeof(own_pk[0]), "%s", o->name);
    }
    orow_mark(lv_event_get_current_target(e));
    own_chips();
    own_summary();
}

static void own_note(const char *t)
{
    lv_obj_t *l = text(o_list, f_body, C_ON_SURFACE_VAR, t);
    lv_obj_set_style_pad_ver(l, DP(16), 0);
    lv_obj_set_style_pad_hor(l, DP(8), 0);
}

static void own_row(const char *name, const char *repo, const char *ver, const char *inst, const char *desc)
{
    struct orow *o = lv_malloc(sizeof(*o));
    snprintf(o->name, sizeof(o->name), "%s", name);
    o->group = !strcmp(repo, "group");
    lv_obj_t *r = row(o_list, DP(14));
    lv_obj_add_style(r, &st_row, 0);
    lv_obj_add_style(r, &st_row_pr, LV_STATE_PRESSED);
    lv_obj_set_clickable(r, true);
    lv_obj_set_user_data(r, o);
    lv_obj_add_event_cb(r, orow_click, LV_EVENT_CLICKED, o);
    lv_obj_add_event_cb(r, orow_free, LV_EVENT_DELETE, o);
    icon_circle(r, DP(40), C_SEC_CONT, C_ON_SEC_CONT, o->group ? I_GROUP : I_BOX, i_s);
    lv_obj_t *tc = col(r, DP(2));
    lv_obj_set_flex_grow(tc, 1);
    text(tc, f_tm, C_ON_SURFACE, name);
    char meta[200];
    if (o->group)
        snprintf(meta, sizeof(meta), tr("Группа, пакетов: %s"), ver);
    else
        snprintf(meta, sizeof(meta), "%s \xC2\xB7 %s%s", repo, ver,
                 inst[0] == '1' ? tr(" \xC2\xB7 уже в системе") : "");
    text(tc, f_bodys, C_PRIMARY, meta);
    if (desc[0]) {
        lv_obj_t *d = text(tc, f_bodys, C_ON_SURFACE_VAR, desc);
        lv_label_set_long_mode(d, LV_LABEL_LONG_MODE_DOTS);
        lv_obj_set_height(d, lv_font_get_line_height(f_bodys) * 2);
    }
    orow_mark(r);
}

// The query as the back end takes it: lower case, single spaces, only
// a-z 0-9 @ . _ + - (else 0).
static int own_query(char *q, size_t n)
{
    const char *t = lv_textarea_get_text(fl_own.ta);
    size_t k = 0;
    for (; *t && k + 1 < n; t++) {
        char c = (char)tolower((unsigned char)*t);
        if (c == ' ') {
            if (k && q[k - 1] != ' ')
                q[k++] = ' ';
        } else if (isalnum((unsigned char)c) || strchr("@._+-", c)) {
            q[k++] = c;
        } else {
            q[0] = 0;
            return 0;
        }
    }
    while (k && q[k - 1] == ' ')
        k--;
    q[k] = 0;
    return 1;
}

static void own_search_now(void);
static void own_tick(lv_timer_t *t)
{
    (void)t;
    o_timer = NULL;
    own_search_now();
}

static void own_later(uint32_t ms)
{
    if (o_timer)
        lv_timer_delete(o_timer);
    o_timer = lv_timer_create(own_tick, ms, NULL);
    lv_timer_set_repeat_count(o_timer, 1);
}

static void own_done(int rc, char *out);
static void own_search_now(void)
{
    if (o_timer) {
        lv_timer_delete(o_timer);
        o_timer = NULL;
    }
    char q[64];
    if (!own_query(q, sizeof(q))) {
        field_error(&fl_own, "Только латинские буквы, цифры и @._+-");
        return;
    }
    if (strlen(q) < 2) {
        if (o_shown[0] || !lv_obj_get_child_count(o_list)) {
            lv_obj_clean(o_list);
            own_note("Начните вводить имя или описание пакета.");
        }
        o_shown[0] = 0;
        return;
    }
    if (!strcmp(q, o_shown) || (act.busy && !strcmp(q, o_asked)))
        return;
    if (act.busy) {  // one action at a time: try again a little later
        own_later(300);
        return;
    }
    const char *list[] = {"search", q, NULL};
    if (act_startv(own_done, NULL, list) == 0) {
        snprintf(o_asked, sizeof(o_asked), "%s", q);
        sweep(o_sweep, 1);
    }
}

static void own_typed(void) { own_later(550); }  // search as you type, when the typing pauses

static void own_enter(void)  // Enter: search now and put the keyboard away
{
    own_search_now();
    kb_detach();
}

static void own_done(int rc, char *out)
{
    sweep(o_sweep, 0);
    lv_obj_clean(o_list);
    if (rc != 0) {
        o_shown[0] = 0;
        own_note(ru(short_err(out)));
        return;
    }
    snprintf(o_shown, sizeof(o_shown), "%s", o_asked);
    int n = 0, more = 0;
    for (char *l = out, *nl; l && *l; l = nl) {
        nl = strchr(l, '\n');
        if (nl)
            *nl++ = 0;
        if (!strncmp(l, "#more\t", 6)) {
            more = atoi(l + 6);
            continue;
        }
        char *f[5] = {l};
        int k = 1;
        for (char *p = l; *p && k < 5; p++)
            if (*p == '\t') {
                *p = 0;
                f[k++] = p + 1;
            }
        if (k < 4 || !f[0][0])
            continue;
        own_row(f[0], f[1], f[2], f[3], k > 4 ? f[4] : "");
        if (n++ < 8)
            enter(lv_obj_get_child(o_list, -1), 30 + (uint32_t)n * 35);
    }
    char t[160];
    if (!n) {
        snprintf(t, sizeof(t), tr("Ничего не нашлось по «%s»"), o_shown);
        own_note(t);
    } else {
        lv_obj_set_style_radius(lv_obj_get_child(o_list, 0), DP(20), 0);
        lv_obj_set_style_radius(lv_obj_get_child(o_list, -1), DP(20), 0);
        if (more) {
            snprintf(t, sizeof(t), tr("Ещё %d. Уточните запрос, чтобы увидеть их."), more);
            own_note(t);
        }
    }
    lv_obj_scroll_to_y(o_list, 0, LV_ANIM_OFF);
    char q[64];  // typed on in the meantime
    if (own_query(q, sizeof(q)) && strlen(q) >= 2 && strcmp(q, o_shown))
        own_later(10);
}

static void ex_padb(void *o, int32_t v) { lv_obj_set_style_pad_bottom(o, v, 0); }
static void kb_room(int up)  // a picker's list and buttons stay above the keyboard
{
    lv_obj_t *s = lv_screen_active();
    if (!s || (s != s_own && s != s_tz))
        return;
    int32_t from = lv_obj_get_style_pad_bottom(s, 0), to = up ? kb_h + DP(6) : DP(20);
    if (from != to)
        anim(s, ex_padb, from, to, up ? 360 : 260, 0, lv_anim_path_ease_out);
}

static void own_click(lv_event_t *e) { kb_attach(lv_event_get_user_data(e), own_enter); }
static void own_close(lv_event_t *e)
{
    (void)e;
    go(s_pkgs, 0);
}
static void own_clear(lv_event_t *e)
{
    (void)e;
    n_own = 0;
    own_changed_all(NULL);
}
static void open_own(lv_event_t *e)
{
    (void)e;
    go(s_own, 1);
}

static void build_own(void)
{
    s_own = screen(0);
    lv_obj_t *h = col(s_own, DP(6));
    lv_obj_set_style_pad_top(h, DP(12), 0);
    text(h, f_head, C_ON_SURFACE, "Дополнительные пакеты");
    text(h, f_body, C_ON_SURFACE_VAR, "Найдите пакет по имени или описанию и нажмите на него, чтобы добавить.");
    field_make_search(&fl_own, s_own, "Поиск", "Например: vim, tmux, python", own_click);
    fl_own.changed = own_typed;
    o_sweep = sweep_line(s_own);
    o_crow = row(s_own, DP(12));
    o_count = icon(o_crow, f_label, C_PRIMARY, "");
    o_chips = row(o_crow, DP(8));
    lv_obj_set_width(o_chips, 0);
    lv_obj_set_flex_grow(o_chips, 1);
    lv_obj_set_scrollable(o_chips, true);
    lv_obj_set_scroll_dir(o_chips, LV_DIR_HOR);
    lv_obj_set_scrollbar_mode(o_chips, LV_SCROLLBAR_MODE_OFF);
    o_list = col(s_own, DP(3));
    lv_obj_set_flex_grow(o_list, 1);
    lv_obj_set_scrollable(o_list, true);
    lv_obj_set_scroll_dir(o_list, LV_DIR_VER);
    lv_obj_set_scrollbar_mode(o_list, LV_SCROLLBAR_MODE_OFF);
    own_note("Начните вводить имя или описание пакета.");
    nav(s_own, NULL, "Очистить", own_clear, NULL, "Готово", NULL, own_close);
    own_summary();
}

// --- the time zone: the back end lists the zones (zone1970.tab, with
// their offsets now), the search filters them here, the pick goes to the
// back end on Next (/etc/localtime) and to this process (TZ).

static struct field fl_tz;
static lv_obj_t *z_list, *z_pick_l, *z_next;
static char *z_buf;            // the back end's lines, kept: rows point into it
static char *z_name[600], *z_off[600];
static int z_n, z_loaded, z_loading;
static char z_pick[64] = "UTC", z_pick_off[16] = "+00:00";

static void tz_list(void);
static void tz_label(void)
{
    char t[120];
    snprintf(t, sizeof(t), tr("Выбрано: %s (UTC%s)"), z_pick, z_pick_off);
    set_text(z_pick_l, t);
}

static void tz_row_click(lv_event_t *e)
{
    int i = (int)(intptr_t)lv_event_get_user_data(e);
    if (i < 0 || i >= z_n)
        return;
    snprintf(z_pick, sizeof(z_pick), "%s", z_name[i]);
    snprintf(z_pick_off, sizeof(z_pick_off), "%s", z_off[i]);
    tz_label();
    kb_detach();
    tz_list();
}

// "Asia/Vladivostok" shows as "Vladivostok", with "Asia" under it.
static void tz_row(int i)
{
    const char *z = z_name[i], *sl = strrchr(z, '/');
    char city[64], area[64];
    snprintf(city, sizeof(city), "%s", sl ? sl + 1 : z);
    for (char *c = city; *c; c++)
        if (*c == '_')
            *c = ' ';
    snprintf(area, sizeof(area), "%.*s", sl ? (int)(sl - z) : 0, z);
    for (char *c = area; *c; c++)
        if (*c == '_')
            *c = ' ';
    lv_obj_t *r = row(z_list, DP(14));
    lv_obj_add_style(r, &st_row, 0);
    lv_obj_add_style(r, &st_row_pr, LV_STATE_PRESSED);
    lv_obj_set_clickable(r, true);
    lv_obj_add_event_cb(r, tz_row_click, LV_EVENT_CLICKED, (void *)(intptr_t)i);
    int on = !strcmp(z, z_pick);
    icon_circle(r, DP(40), on ? C_PRIMARY : C_SEC_CONT, on ? C_ON_PRIMARY : C_ON_SEC_CONT, on ? I_CHECK : I_CLOCK,
                i_s);
    lv_obj_t *tc = col(r, DP(2));
    lv_obj_set_flex_grow(tc, 1);
    text(tc, f_tm, C_ON_SURFACE, city);
    char meta[100];
    snprintf(meta, sizeof(meta), area[0] ? "UTC%s \xC2\xB7 %s" : "UTC%s", z_off[i], area);
    text(tc, f_bodys, on ? C_PRIMARY : C_ON_SURFACE_VAR, meta);
}

static int tz_match(const char *z, const char *q)  // every word of Q in Z, any case, _ as space
{
    char zz[64], w[64];
    snprintf(zz, sizeof(zz), "%s", z);
    for (char *c = zz; *c; c++)
        *c = *c == '_' ? ' ' : (char)tolower((unsigned char)*c);
    for (const char *p = q; *p;) {
        while (*p == ' ')
            p++;
        size_t k = 0;
        while (*p && *p != ' ' && k + 1 < sizeof(w))
            w[k++] = (char)(*p == '_' ? ' ' : tolower((unsigned char)*p)), p++;
        w[k] = 0;
        if (k && !strstr(zz, w))
            return 0;
    }
    return 1;
}

static void tz_note(const char *t)
{
    lv_obj_t *l = text(z_list, f_body, C_ON_SURFACE_VAR, t);
    lv_obj_set_style_pad_ver(l, DP(16), 0);
    lv_obj_set_style_pad_hor(l, DP(8), 0);
}

static void tz_list(void)
{
    lv_obj_clean(z_list);
    if (!z_loaded) {
        tz_note(z_loading || act.busy ? "Загружаю часовые пояса…" : "Список поясов недоступен: остаётся UTC");
        return;
    }
    const char *q = lv_textarea_get_text(fl_tz.ta);
    int shown = 0, more = 0;
    // The pick first, when the search is empty.
    if (!q[0])
        for (int i = 0; i < z_n; i++)
            if (!strcmp(z_name[i], z_pick)) {
                tz_row(i);
                shown++;
            }
    for (int i = 0; i < z_n; i++) {
        if (!q[0] && !strcmp(z_name[i], z_pick))
            continue;
        if (!tz_match(z_name[i], q))
            continue;
        if (shown >= 40) {
            more++;
            continue;
        }
        tz_row(i);
        shown++;
    }
    char t[160];
    if (!shown) {
        snprintf(t, sizeof(t), tr("Ничего не нашлось по «%s»"), q);
        tz_note(t);
    } else {
        lv_obj_set_style_radius(lv_obj_get_child(z_list, 0), DP(20), 0);
        lv_obj_set_style_radius(lv_obj_get_child(z_list, -1), DP(20), 0);
        if (more) {
            snprintf(t, sizeof(t), tr("Ещё %d. Уточните запрос, чтобы увидеть их."), more);
            tz_note(t);
        }
    }
    lv_obj_scroll_to_y(z_list, 0, LV_ANIM_OFF);
}

static void tz_loaded(int rc, char *out)
{
    z_loading = 0;
    if (rc == 0) {
        free(z_buf);
        z_buf = strdup(out);
        z_n = 0;
        for (char *l = z_buf, *nl; l && *l; l = nl) {
            nl = strchr(l, '\n');
            if (nl)
                *nl++ = 0;
            char *tab = strchr(l, '\t');
            if (!tab)
                continue;
            *tab = 0;
            if (!strcmp(l, "#current")) {  // the zone the system has now
                char *o = strchr(tab + 1, '\t');
                if (o)
                    *o++ = 0;
                snprintf(z_pick, sizeof(z_pick), "%s", tab + 1);
                snprintf(z_pick_off, sizeof(z_pick_off), "%s", o ? o : "+00:00");
                continue;
            }
            if (z_n < 600)
                z_name[z_n] = l, z_off[z_n] = tab + 1, z_n++;
        }
        z_loaded = z_n > 0;
    }
    tz_label();
    tz_list();
}

static void tz_load(void);
static void tz_retry(lv_timer_t *t)
{
    (void)t;
    tz_load();
    tz_list();
}

static void tz_load(void)
{
    if (z_loaded || z_loading)
        return;
    if (act_start(tz_loaded, NULL, "zones", NULL) == 0) {
        z_loading = 1;
    } else if (lv_screen_active() == s_tz) {  // another call runs: a little later
        lv_timer_t *t = lv_timer_create(tz_retry, 400, NULL);
        lv_timer_set_repeat_count(t, 1);
        z_loading = 0;
    }
}

static void tz_typed(void) { tz_list(); }
static void tz_enter(void) { kb_detach(); }
static void tz_click(lv_event_t *e) { kb_attach(lv_event_get_user_data(e), tz_enter); }

static void open_tz(lv_event_t *e)
{
    (void)e;
    go(s_tz, 1);
    tz_load();
    tz_list();
}

static void open_rootpw(lv_event_t *e);
static void tz_done(int rc, char *out)
{
    lv_obj_set_state(z_next, LV_STATE_DISABLED, false);
    if (rc != 0) {
        snackbar(ru(short_err(out)));
        return;
    }
    // This process's clock (the status bar) follows at once.
    char tz[80];
    snprintf(tz, sizeof(tz), ":%s", z_pick);
    setenv("TZ", tz, 1);
    tzset();
    open_rootpw(NULL);
}

static void tz_next(lv_event_t *e)
{
    (void)e;
    kb_detach();
    if (!z_loaded) {  // nothing to set: UTC stays
        open_rootpw(NULL);
        return;
    }
    if (act_start(tz_done, NULL, "timezone", z_pick, NULL) == 0)
        lv_obj_set_state(z_next, LV_STATE_DISABLED, true);
}

static void tz_back(lv_event_t *e)
{
    (void)e;
    kb_detach();
    go(s_de, 0);
}

static void build_tz(void)
{
    s_tz = screen(0);
    lv_obj_t *h = col(s_tz, DP(6));
    lv_obj_set_style_pad_top(h, DP(12), 0);
    text(h, f_head, C_ON_SURFACE, "Часовой пояс");
    z_pick_l = text(h, f_body, C_PRIMARY, "");
    field_make_search(&fl_tz, s_tz, "Поиск", "Город или регион, например: Vladivostok", tz_click);
    fl_tz.changed = tz_typed;
    z_list = col(s_tz, DP(3));
    lv_obj_set_flex_grow(z_list, 1);
    lv_obj_set_scrollable(z_list, true);
    lv_obj_set_scroll_dir(z_list, LV_DIR_VER);
    lv_obj_set_scrollbar_mode(z_list, LV_SCROLLBAR_MODE_OFF);
    nav(s_tz, NULL, "Назад", tz_back, &z_next, "Далее", NULL, tz_next);
    tz_label();
}

// --- your account (name and password), then the install. Not optional
// (Isaac, 2026-12-19): the desktop runs as this user, and a root-only
// system gave more trouble than it saved.

static struct field fl_name, fl_pw1, fl_pw2;
static lv_obj_t *r_go, *r_spin;
static void rootpw_submit(void);
static void start_install(void);
static void rootpw_next(void)
{
    if (kb_field == &fl_name)
        kb_attach(&fl_pw1, rootpw_next);
    else if (kb_field == &fl_pw1)
        kb_attach(&fl_pw2, rootpw_submit);
    else
        rootpw_submit();
}
static void rootpw_click0(lv_event_t *e) { kb_attach(lv_event_get_user_data(e), rootpw_next); }
static void rootpw_click1(lv_event_t *e) { kb_attach(lv_event_get_user_data(e), rootpw_next); }
static void rootpw_click2(lv_event_t *e) { kb_attach(lv_event_get_user_data(e), rootpw_submit); }
static void rootpw_go(lv_event_t *e)
{
    (void)e;
    rootpw_submit();
}
static void rootpw_back(lv_event_t *e)
{
    (void)e;
    kb_detach();
    go(s_tz, 0);
}

static void open_rootpw(lv_event_t *e)
{
    (void)e;
    go(s_rootpw, 1);
}

static void rootpw_done(int rc, char *out)
{
    lv_obj_set_hidden(r_spin, true);
    lv_obj_set_state(r_go, LV_STATE_DISABLED, false);
    if (rc == 0) {
        field_set(&fl_pw1, "");
        field_set(&fl_pw2, "");
        start_install();
    } else if (strstr(out, "user:")) {
        field_error(&fl_name, ru(short_err(out)));
        kb_attach(&fl_name, rootpw_next);
    } else {
        field_error(&fl_pw1, ru(short_err(out)));
        kb_attach(&fl_pw1, rootpw_next);
    }
}

static int name_ok(const char *n)
{
    if (!n[0] || strlen(n) > 32 || !(islower((unsigned char)n[0]) || n[0] == '_'))
        return 0;
    for (const char *c = n; *c; c++)
        if (!(islower((unsigned char)*c) || isdigit((unsigned char)*c) || *c == '_' || *c == '-'))
            return 0;
    return 1;
}

static void rootpw_submit(void)
{
    const char *u = lv_textarea_get_text(fl_name.ta);
    const char *a = lv_textarea_get_text(fl_pw1.ta), *b = lv_textarea_get_text(fl_pw2.ta);
    if (!u[0]) {
        field_error(&fl_name, "Введите имя");
        kb_attach(&fl_name, rootpw_next);
        return;
    }
    if (!name_ok(u)) {
        field_error(&fl_name, "Имя: маленькие латинские буквы, цифры, _ и -");
        kb_attach(&fl_name, rootpw_next);
        return;
    }
    if (!a[0]) {  // any password but an empty one
        field_error(&fl_pw1, "Введите пароль");
        kb_attach(&fl_pw1, rootpw_next);
        return;
    }
    if (strcmp(a, b)) {
        field_error(&fl_pw2, "Пароли не совпадают");
        kb_attach(&fl_pw2, rootpw_submit);
        return;
    }
    static char name[40];
    snprintf(name, sizeof(name), "%s", u);
    char in[100];
    snprintf(in, sizeof(in), "%s\n", a);
    lv_obj_set_hidden(r_spin, false);
    lv_obj_set_state(r_go, LV_STATE_DISABLED, true);
    act_start(rootpw_done, in, "user", name, NULL);
    explicit_bzero(in, sizeof(in));
}

static void build_rootpw(void)
{
    s_rootpw = screen(0);
    lv_obj_set_style_pad_bottom(s_rootpw, kb_h + DP(12), 0);
    header(s_rootpw, I_PERSON, "Учётная запись",
           "Ваш пользователь для SSH, sudo и рабочего стола. root входит только по ключу с ПК.", NULL, NULL);
    lv_obj_t *c = grow(s_rootpw);
    lv_obj_set_style_pad_row(c, DP(18), 0);
    // Three fields do not fit above the keyboard: this part scrolls.
    lv_obj_set_height(c, 1);
    lv_obj_set_scrollable(c, true);
    lv_obj_set_scroll_dir(c, LV_DIR_VER);
    lv_obj_set_scrollbar_mode(c, LV_SCROLLBAR_MODE_OFF);
    kb_scroller = c;
    field_make_text(&fl_name, c, "Имя пользователя", "Латинские буквы, цифры, _ и -", rootpw_click0);
    field_make(&fl_pw1, c, "Пароль", "Любой", rootpw_click1);
    field_make(&fl_pw2, c, "Ещё раз", "Повторите пароль", rootpw_click2);
    nav(s_rootpw, NULL, "Назад", rootpw_back, &r_go, "Установить", NULL, rootpw_go);
    r_spin = spinner(r_go, DP(22), DP(3), C_ON_SURFACE_VAR);
    lv_obj_move_to_index(r_spin, 0);
    lv_obj_set_hidden(r_spin, true);
}

// --- install

static lv_obj_t *i_arc, *i_ring, *i_pct, *i_done, *i_text, *i_title, *i_steps[4], *i_err, *i_err_l,
    *i_body;
static int shown_pct = -1;

static void install_done(int rc, char *out)
{
    if (rc != 0) {
        snprintf(st_inst, sizeof(st_inst), "error");
        set_text(i_err_l, ru(short_err(out)));
        lv_obj_set_hidden(i_err, false);
    }
}

static void start_install(void)
{
    // install SET... -- EXTRA...: at most 16 sets and 16 extra packages
    const char *a[40];
    int n = 0;
    a[n++] = "install";
    for (int i = 0; i < n_pkgs && n < 17; i++)
        if (lv_obj_has_state(pkg_sw[i], LV_STATE_CHECKED))
            a[n++] = pkg_ids[i];
    if (de_pick > 0 && de_pick < n_de)  // the desktop picked on its own screen
        a[n++] = de_ids[de_pick];
    if (n_own) {
        a[n++] = "--";
        for (int i = 0; i < n_own; i++)
            a[n++] = own_pk[i];
    }
    a[n] = NULL;
    lv_obj_set_hidden(i_err, true);
    go(s_install, 1);
    act_startv(install_done, NULL, a);
}

static void ex_pct(void *o, int32_t v)
{
    (void)o;
    char t[8];
    snprintf(t, sizeof(t), "%d%%", (int)v);
    lv_arc_set_value(i_arc, v);
    set_text(i_pct, t);
}

static void retry(lv_event_t *e)
{
    (void)e;
    start_install();
}
static void to_pkgs(lv_event_t *e)
{
    (void)e;
    go(s_pkgs, 0);
}

static void step_mark(int i, int state)  // 0 waiting, 1 now, 2 done
{
    lv_obj_t *r = i_steps[i], *ring = lv_obj_get_child(r, 0), *sp = lv_obj_get_child(r, 1),
             *ok = lv_obj_get_child(r, 2), *l = lv_obj_get_child(r, 3);
    int was_done = !lv_obj_is_hidden(ok);
    lv_obj_set_hidden(ring, state != 0);
    lv_obj_set_hidden(sp, state != 1);
    lv_obj_set_hidden(ok, state != 2);
    if (state == 2 && !was_done)
        anim(ok, ex_size, 0, DP(28), 420, 0, lv_anim_path_overshoot);
    lv_obj_set_style_text_color(l, C(state ? C_ON_SURFACE : C_ON_SURFACE_VAR), 0);
}

static void build_install(void)
{
    s_install = screen(0);
    i_body = col(s_install, DP(12));
    lv_obj_set_style_pad_top(i_body, DP(30), 0);
    i_title = text(i_body, f_head, C_ON_SURFACE, "Устанавливаю Arch Linux ARM");
    i_text = text(i_body, f_body, C_ON_SURFACE_VAR, "");

    lv_obj_t *art = box(s_install);
    lv_obj_set_size(art, lv_pct(100), DP(300));
    i_ring = spinner(art, DP(272), DP(2), C_OUTLINE_VAR);
    lv_spinner_set_anim_params(i_ring, 2400, 60);
    lv_obj_center(i_ring);
    i_arc = lv_arc_create(art);
    lv_obj_remove_style_all(i_arc);
    lv_obj_set_size(i_arc, DP(236), DP(236));
    lv_obj_center(i_arc);
    lv_arc_set_rotation(i_arc, 270);
    lv_arc_set_bg_angles(i_arc, 0, 360);
    lv_arc_set_range(i_arc, 0, 100);
    lv_obj_set_style_arc_width(i_arc, DP(16), 0);
    lv_obj_set_style_arc_color(i_arc, C(C_SEC_CONT), 0);
    lv_obj_set_style_arc_width(i_arc, DP(16), LV_PART_INDICATOR);
    lv_obj_set_style_arc_color(i_arc, C(C_PRIMARY), LV_PART_INDICATOR);
    lv_obj_set_style_arc_rounded(i_arc, true, LV_PART_INDICATOR);
    lv_obj_set_clickable(i_arc, false);
    i_pct = icon(art, f_disp, C_ON_SURFACE, "0%");
    lv_obj_center(i_pct);
    i_done = icon_circle(art, 0, C_PRIMARY, C_ON_PRIMARY, I_CHECK, i_xl);
    lv_obj_center(i_done);
    lv_obj_set_hidden(i_done, true);

    lv_obj_t *steps = col(s_install, DP(14));
    lv_obj_set_style_pad_hor(steps, DP(12), 0);
    static const char *names[4] = {"Ключи и зеркала", "Скачивание пакетов", "Установка в память",
                                   "Запуск SSH"};
    for (int i = 0; i < 4; i++) {
        lv_obj_t *r = row(steps, DP(16));
        lv_obj_set_height(r, DP(36));
        lv_obj_t *ring = box(r);
        lv_obj_set_size(ring, DP(24), DP(24));
        lv_obj_set_style_radius(ring, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_border_width(ring, DP(2), 0);
        lv_obj_set_style_border_color(ring, C(C_OUTLINE), 0);
        spinner(r, DP(24), DP(3), C_PRIMARY);
        lv_obj_t *ok = icon_circle(r, DP(28), C_PRIMARY, C_ON_PRIMARY, I_CHECK, i_m);
        lv_obj_set_style_text_font(lv_obj_get_child(ok, 0), i_s, 0);
        lv_label_set_text(lv_obj_get_child(ok, 0), I_CHECK);
        lv_obj_set_hidden(ok, true);
        lv_obj_t *l = text(r, f_body, C_ON_SURFACE_VAR, names[i]);
        lv_obj_set_flex_grow(l, 1);
        i_steps[i] = r;
        step_mark(i, 0);
    }
    i_err = col(s_install, DP(12));
    lv_obj_add_style(i_err, &st_row, 0);
    lv_obj_set_style_bg_color(i_err, C(C_ERROR_CONT), 0);
    lv_obj_set_style_radius(i_err, DP(20), 0);
    lv_obj_set_style_pad_all(i_err, DP(18), 0);
    lv_obj_t *er = row(i_err, DP(10));
    icon(er, i_l, C_ON_ERROR_CONT, I_ERROR);
    text(er, f_tm, C_ON_ERROR_CONT, "Установка прервалась");
    i_err_l = text(i_err, f_bodys, C_ON_ERROR_CONT, "");
    lv_obj_t *eb = row(i_err, DP(8));
    lv_obj_set_flex_align(eb, LV_FLEX_ALIGN_END, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_t *b1 = btn(eb, B_TEXT, NULL, "К пакетам", to_pkgs, NULL);
    lv_obj_set_style_text_color(b1, C(C_ON_ERROR_CONT), 0);
    btn(eb, B_FILLED, I_REFRESH, "Повторить", retry, NULL);
    lv_obj_set_hidden(i_err, true);
    lv_obj_set_flex_grow(box(s_install), 1);
    text(s_install, f_bodys, C_ON_SURFACE_VAR,
         "Можно не ждать у экрана: когда всё будет готово, здесь появится адрес для SSH.");
}

static void done_check_anim(void)
{
    lv_obj_set_hidden(i_done, false);
    lv_obj_set_hidden(i_pct, true);
    lv_obj_set_hidden(i_ring, true);
    anim(i_done, ex_size, 0, DP(160), 520, 0, lv_anim_path_overshoot);
}

// --- done: black, the address, off while someone is logged in

static lv_obj_t *d_body, *d_ip, *d_how, *d_usb;
static void display_power(int on);
static void screen_wake(void);
static void screen_sleep(void);
static void power_menu_text(void);

static void d_shift(lv_timer_t *t)  // OLED: move the text a little every minute
{
    (void)t;
    static int k;
    static const int8_t dx[] = {0, 6, 10, 4, -4, -10, -6, 0};
    static const int8_t dy[] = {0, -8, 2, 10, 8, -2, -10, 4};
    k = (k + 1) % 8;
    lv_obj_set_style_translate_x(d_body, DP(dx[k]), 0);
    lv_obj_set_style_translate_y(d_body, DP(dy[k]), 0);
}

static void build_done(void)
{
    s_done = screen(1);
    lv_obj_set_flex_align(s_done, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_START);
    d_body = col(s_done, DP(14));
    text(d_body, f_head, C_ON_SURFACE, "SSH запущен");
    text(d_body, f_title, C_ON_SURFACE_VAR, "Подключитесь к устройству по его IP:");
    d_ip = text(d_body, f_ip, C_PRIMARY, "");
    lv_obj_set_style_pad_ver(d_ip, DP(14), 0);
    d_how = text(d_body, f_body, C_ON_SURFACE_VAR, "");
    d_usb = text(d_body, f_body, C_OUTLINE, "");
    lv_timer_create(d_shift, 60000, NULL);
}

// --- state from the back end

static void status_update(const char *t)
{
    char v[32];
    time_t now = time(NULL);
    struct tm tm;
    localtime_r(&now, &tm);
    char hm[16];
    snprintf(hm, sizeof(hm), "%02d:%02d", tm.tm_hour, tm.tm_min);
    set_text(sb_time, hm);
    kv(t, "bat", v, sizeof(v));
    char b[40];
    snprintf(b, sizeof(b), "%.6s%s", v, v[0] ? "%" : "");
    set_text(sb_bat, b);
    lv_obj_set_hidden(sb_bat_i, !v[0]);
    kv(t, "bat_st", v, sizeof(v));
    set_text(sb_bat_i, !strcmp(v, "Charging") || !strcmp(v, "Full") ? I_BAT_CH : I_BAT);
}

static const char *modem_ru(const char *s)
{
    if (!strcmp(s, "running"))
        return "Модем работает";
    if (!strcmp(s, "offline"))
        return "Модем выключен";
    if (!strcmp(s, "none"))
        return "Модем: ждём DSP";
    return "Модем запускается";
}

static void done_go(lv_timer_t *t)
{
    (void)t;
    screen_wake();  // the address for SSH is on it
    lv_screen_load_anim(s_done, LV_SCREEN_LOAD_ANIM_FADE_IN, 900, 0, false);
    screen_entered(s_done);
}

static void show_state(const char *t)
{
    char modem[32], mmsg[256], wlan[16], nm[32], wst[64], on[8], inst[16], pct[8], ptext[256], ssh[16];
    status_update(t);
    kv(t, "modem", modem, sizeof(modem));
    kv(t, "modem_msg", mmsg, sizeof(mmsg));
    kv(t, "wlan", wlan, sizeof(wlan));
    kv(t, "nm", nm, sizeof(nm));
    kv(t, "wifi_state", wst, sizeof(wst));
    kv(t, "wifi_ssid", st_ssid, sizeof(st_ssid));
    kv(t, "ip", st_ip, sizeof(st_ip));
    kv(t, "usb", st_usb, sizeof(st_usb));
    kv(t, "online", on, sizeof(on));
    kv(t, "install", inst, sizeof(inst));
    kv(t, "pct", pct, sizeof(pct));
    kv(t, "text", ptext, sizeof(ptext));
    kv(t, "sshpw", st_sshpw, sizeof(st_sshpw));
    kv(t, "user", st_user, sizeof(st_user));
    kv(t, "ssh_clients", ssh, sizeof(ssh));
    int was_online = online;
    online = !strcmp(on, "yes");
    int wifi_ok = strstr(wst, "connected") && !strstr(wst, "disconnected") && !strstr(wst, "connecting");
    int was_wlan = wlan_up;
    wlan_up = !strcmp(wlan, "yes") && !strcmp(nm, "running");

    // welcome chips
    set_text(w_modem, modem_ru(modem));
    breathe(w_modem_dot, strcmp(modem, "running") != 0);
    lv_obj_set_hidden(w_modem_dot, !strcmp(modem, "running"));
    char wl[200];
    if (wifi_ok)
        snprintf(wl, sizeof(wl), "Wi-Fi: %s", st_ssid);
    else
        snprintf(wl, sizeof(wl), "%s", wlan_up ? "Wi-Fi готов" : "Wi-Fi ждёт модем");
    set_text(w_wifi, wl);
    lv_obj_set_hidden(w_wifi_dot, wlan_up);
    breathe(w_wifi_dot, !wlan_up);

    // Wi-Fi screen
    char wait[400];
    if (!wlan_up) {
        snprintf(wait, sizeof(wait), "%s%s%s",
                 tr(strcmp(nm, "running") ? "Запускается NetworkManager"
                                          : "Ждём модем: MAC-адрес Wi-Fi приходит от него"),
                 mmsg[0] ? "\n" : "", mmsg);
        set_text(n_wait_l, wait);
    }
    lv_obj_set_hidden(n_wait, wlan_up);
    breathe(n_wait_dot, !wlan_up);
    lv_obj_set_state(n_refresh, LV_STATE_DISABLED, !wlan_up);
    lv_obj_set_state(n_next, LV_STATE_DISABLED, !online);
    if (wlan_up && !was_wlan && lv_screen_active() == s_net && !n_nets)
        wifi_scan(NULL);
    if (online != was_online && n_nets)
        net_rows();

    // install
    int prev_done = !strcmp(st_inst, "done");
    snprintf(st_inst, sizeof(st_inst), "%s", inst);
    st_pct = atoi(pct);
    if (strcmp(inst, "idle")) {
        if (!strcmp(inst, "error")) {
            set_text(i_err_l, ptext[0] ? ptext : "ошибка");
            lv_obj_set_hidden(i_err, false);
        } else {
            lv_obj_set_hidden(i_err, true);
        }
        set_text(i_text, ptext);
        int p = !strcmp(inst, "done") ? 100 : st_pct;
        if (p != shown_pct) {
            anim(i_pct, ex_pct, shown_pct < 0 ? 0 : shown_pct, p, 700, 0, NULL);
            shown_pct = p;
        }
        for (int i = 0; i < 4; i++) {
            int lo[4] = {0, 5, 80, 100}, hi[4] = {5, 80, 100, 101};
            int pp = !strcmp(inst, "done") ? 101 : st_pct;
            step_mark(i, pp >= hi[i] ? 2 : pp >= lo[i] && strcmp(inst, "error") ? 1 : 0);
        }
    }
    if (!strcmp(inst, "done") && !prev_done) {
        set_text(i_title, "Готово");
        done_check_anim();
    }
    char ipl[96], how[200], usb[120];
    snprintf(ipl, sizeof(ipl), "%s", st_ip[0] ? st_ip : tr("нет адреса Wi-Fi"));
    set_text(d_ip, ipl);
    snprintf(how, sizeof(how), "ssh %s@%s\n%s", st_user[0] ? st_user : "root", st_ip[0] ? st_ip : "...",
             tr(st_user[0] ? "Вход по паролю или по ключу с ПК, sudo с тем же паролем"
                : !strcmp(st_sshpw, "on") ? "Вход по паролю root или по ключу с ПК"
                                          : "Вход по ключу с ПК"));
    set_text(d_how, how);
    snprintf(usb, sizeof(usb), "%s%s", st_usb[0] ? tr("По кабелю USB: ") : "", st_usb);
    set_text(d_usb, usb);
    set_text(sb_ip, st_ip[0] ? st_ip : st_usb);
    set_text(sb_ip_i, st_ip[0] ? I_WIFI : I_USB);
    lv_obj_set_hidden(sb_ip_i, !st_ip[0] && !st_usb[0]);
    power_menu_text();

    // where to be
    lv_obj_t *cur = lv_screen_active();
    if (strcmp(inst, "idle") && strcmp(inst, "done") && (cur == s_welcome || cur == s_net))
        go(s_install, 1);  // an install that already runs (the screen restarted)
    static int done_planned;
    if (!strcmp(inst, "done") && cur != s_done && !done_planned) {
        done_planned = 1;  // after the check mark has been seen
        lv_timer_t *dt = lv_timer_create(done_go, cur == s_install ? 2200 : 10, NULL);
        lv_timer_set_repeat_count(dt, 1);
    }
    if (strcmp(inst, "done"))
        done_planned = 0;
    // On the last screen: off when someone logs in over SSH, on again (for
    // 15 s, like any wake) when the last one leaves.
    int was_ssh = ssh_clients;
    ssh_clients = atoi(ssh);
    if (lv_screen_active() == s_done || cur == s_done) {
        if (ssh_clients > 0 && !was_ssh && screen_on)
            screen_sleep();
        else if (ssh_clients == 0 && was_ssh > 0 && !screen_on)
            screen_wake();
    }
}

static void screen_entered(lv_obj_t *s)
{
    lv_obj_set_hidden(sb, s == s_done);
    if (s == s_netpass)
        kb_attach(&fl_wifi, pass_submit);
    else if (s == s_rootpw)
        kb_attach(&fl_name, rootpw_next);
    else if (s == s_own)
        kb_attach(&fl_own, own_enter);
    else
        kb_detach();
    if (s == s_net && !n_nets)
        wifi_scan(NULL);
    // the blocks of the new screen come up one after another
    uint32_t n = lv_obj_get_child_count(s);
    for (uint32_t i = 0; i < n && i < 6; i++)
        enter(lv_obj_get_child(s, (int32_t)i), (going_back ? 60 : 140) + i * 55);
    going_back = 0;
}

static void open_net(lv_event_t *e)
{
    (void)e;
    go(s_net, 1);
}

static void build_power(void);
static void build_ui(void)
{
    styles_init();
    kb_geom();
    build_welcome();
    build_net();
    build_netpass();
    build_pkgs();
    build_de();
    build_own();
    build_tz();
    build_rootpw();
    build_install();
    build_done();
    status_bar();
    snackbar_make();
    kb_make();
    build_power();
    lv_screen_load(s_welcome);
}

// --------------------------------------------------- the panel's power ---
//
// Off: backlight 0 and nothing drawn; the panel itself stays powered (see
// display_power for why DPMS is off by default).

static uint32_t dpms_prop;

static void set_dpms(uint64_t v)
{
    if (drm.fd < 0)
        return;
    if (!dpms_prop) {
        uint32_t props[64];
        uint64_t vals[64];
        struct drm_mode_get_connector c = {.connector_id = drm.conn};
        if (xioctl(DRM_IOCTL_MODE_GETCONNECTOR, &c))
            return;
        if (c.count_props > 64)
            c.count_props = 64;
        struct drm_mode_get_connector c2 = {.connector_id = drm.conn, .count_props = c.count_props,
                                            .props_ptr = (uintptr_t)props, .prop_values_ptr = (uintptr_t)vals};
        if (xioctl(DRM_IOCTL_MODE_GETCONNECTOR, &c2))
            return;
        for (uint32_t i = 0; i < c2.count_props && i < 64; i++) {
            struct drm_mode_get_property p = {.prop_id = props[i]};
            if (xioctl(DRM_IOCTL_MODE_GETPROPERTY, &p) == 0 && !strcmp(p.name, "DPMS")) {
                dpms_prop = props[i];
                break;
            }
        }
        if (!dpms_prop)
            return;
    }
    struct drm_mode_obj_set_property s = {.value = v, .prop_id = dpms_prop, .obj_id = drm.conn,
                                          .obj_type = DRM_MODE_OBJECT_CONNECTOR};
    if (xioctl(DRM_IOCTL_MODE_OBJ_SETPROPERTY, &s))
        fprintf(stderr, "eidolon-ui: DPMS %llu: %s\n", (unsigned long long)v, strerror(errno));
}

// Every backlight's brightness is saved before the screen goes dark (the
// fade starts from it) and put back when it comes on.
static int bl_n, bl_have_saved;
static char bl_path[16][300];
static int bl_level[16];

static int bl_read(const char *p)
{
    char v[16] = "";
    FILE *f = fopen(p, "r");
    if (f) {
        if (!fgets(v, sizeof(v), f))
            v[0] = 0;
        fclose(f);
    }
    return atoi(v);
}

static void bl_write(int i, int v)
{
    FILE *f = fopen(bl_path[i], "w");
    if (f) {
        fprintf(f, "%d", v);
        fclose(f);
    }
}

static void bl_find(void)
{
    if (bl_n)
        return;
    DIR *d = opendir("/sys/class/backlight");
    if (!d)
        return;
    struct dirent *e;
    while ((e = readdir(d)) && bl_n < 16) {
        if (e->d_name[0] == '.')
            continue;
        snprintf(bl_path[bl_n], sizeof(bl_path[0]), "/sys/class/backlight/%.200s/brightness", e->d_name);
        bl_n++;
    }
    closedir(d);
}

static void bl_save(void)  // the brightness to come back to
{
    bl_find();
    for (int i = 0; i < bl_n; i++) {
        int v = bl_read(bl_path[i]);
        if (v <= 0) {  // already dark or unreadable: half of the maximum
            char mp[300];
            snprintf(mp, sizeof(mp), "%.*s/max_brightness", (int)(strlen(bl_path[i]) - strlen("/brightness")),
                     bl_path[i]);
            v = bl_read(mp) / 2;
            if (v <= 0)
                v = 1;
        }
        bl_level[i] = v;
    }
    bl_have_saved = 1;
}

// FRAC in ten-thousandths of the saved brightness (0: dark, 10000: as it was).
static int bl_frac = 10000;  // what is set now
static void bl_set(int frac)
{
    if (!bl_have_saved)
        bl_save();
    bl_frac = frac;
    for (int i = 0; i < bl_n; i++) {
        int v = (int)((long)bl_level[i] * frac / 10000);
        if (frac > 0 && v < 1)
            v = 1;  // 0 is off on some panels; the fade ends with off itself
        bl_write(i, v);
    }
}

static void set_backlight(int on)
{
    if (on) {
        bl_set(10000);
        bl_have_saved = 0;  // the next dark saves it again: the user may change it
    } else {
        if (!bl_have_saved)  // a fade has saved it already
            bl_save();
        bl_set(0);
    }
}

// 2026-12-18 on the phone: after DPMS off and on, the AA569 command-mode
// panel never answered again (wr_ptr timeout, "Panel detected error, no
// data read", kickoff timed out) and the phone reset a few seconds later
// during the display driver's register dump. So the panel now stays
// powered: off is backlight 0 and no drawing. EIDOLON_UI_DPMS=1 brings DPMS
// back, for tests only.
static int use_dpms = -1;

static void display_power(int on)
{
    screen_on = on;
    printf("eidolon-ui: screen %s (%d SSH clients)\n", on ? "on" : "off", ssh_clients);
    if (dump_mode)
        return;
    if (use_dpms < 0) {
        const char *e = getenv("EIDOLON_UI_DPMS");
        use_dpms = e && !strcmp(e, "1");
    }
    if (on) {
        if (use_dpms)
            set_dpms(0);
        set_backlight(1);
        full[0] = full[1] = 1;
        lv_obj_invalidate(lv_screen_active());
    } else {
        set_backlight(0);
        if (use_dpms)
            set_dpms(3);
    }
}

// ------------------------------------------- waking, sleeping, power ---
//
// As on Android: a short press of the power key turns the screen off and on,
// a long one (half a second) opens the power menu, and the screen goes off
// by itself after 15 s untouched. Touch does not wake it (its events are
// dropped while the screen is off); the power key does.

#define IDLE_MS 15000
#define LONG_MS 500
// As on Android: 3 s before the screen goes off it dims, smoothly, to a
// fifth of its brightness; at 15 s it fades out. A short press of the power
// key fades it out too, faster. A touch or a key on the way brings the
// brightness back at once.
#define DIM_AT_MS (IDLE_MS - 3000)
#define DIM_MS 1000      // down to DIM_FRAC
#define DIM_FRAC 2000    // of 10000
#define OFF_MS 1600      // from there to dark, after 15 s
#define PW_OFF_MS 450    // the power key

enum { F_NONE, F_DIM, F_OFF };
static int fade;                  // F_DIM: dimming or dimmed; F_OFF: going dark
static int fade_from, fade_to;    // ten-thousandths
static uint32_t fade_t, fade_ms;  // when it started, how long it takes
static uint32_t fade_act;         // the last activity when it started

static void fade_go(int kind, int to, uint32_t ms)
{
    if (!fade)
        bl_save();  // the brightness to come back to
    fade = kind, fade_from = bl_frac, fade_to = to, fade_t = lv_tick_get(), fade_ms = ms;
    fade_act = lv_tick_get() - lv_display_get_inactive_time(NULL);
}

// The level after EL ms: eased in and out, and even to the eye (the step
// is taken on brightness to the power 1/2.2, as the eye sees it).
static int fade_level(uint32_t el)
{
    if (el >= fade_ms)
        return fade_to;
    float p = (float)el / (float)fade_ms;
    p = p * p * (3 - 2 * p);
    float a = powf(fade_from / 10000.f, 1 / 2.2f), b = powf(fade_to / 10000.f, 1 / 2.2f);
    return (int)(10000.f * powf(a + (b - a) * p, 2.2f) + 0.5f);
}

static lv_obj_t *pm, *pm_card, *pm_ssh, *pm_usb, *pm_tiles, *pm_busy;
static int pm_open;

static void fade_stop(int restore)  // a touch or a key during the fade: back as it was
{
    if (!fade)
        return;
    fade = F_NONE;
    if (restore && !dump_mode)
        bl_set(10000);
}

static void screen_wake(void)
{
    fade_stop(1);
    if (!screen_on)
        display_power(1);
    lv_display_trigger_activity(NULL);
}

static void power_menu_close(void);
static void screen_sleep(void)
{
    fade_stop(0);  // the brightness saved when it began is the one to come back to
    power_menu_close();
    if (screen_on)
        display_power(0);
}

static void power_menu_text(void)
{
    if (!pm_ssh)
        return;
    char a[160], u[120];
    if (st_ip[0])
        snprintf(a, sizeof(a), "ssh %s@%s", st_user[0] ? st_user : "root", st_ip);
    else
        snprintf(a, sizeof(a), "%s", tr("Wi-Fi не подключён"));
    set_text(pm_ssh, a);
    snprintf(u, sizeof(u), "%s%s", st_usb[0] ? tr("По кабелю USB: ") : "", st_usb);
    set_text(pm_usb, u);
}

static void power_menu_close(void)
{
    if (!pm_open)
        return;
    pm_open = 0;
    lv_obj_set_hidden(pm, true);
}

static void power_menu_open(void)
{
    if (pm_open || !pm)
        return;
    pm_open = 1;
    power_menu_text();
    lv_obj_set_hidden(pm_tiles, false);
    lv_obj_set_hidden(pm_busy, true);
    lv_obj_set_hidden(pm, false);
    lv_obj_move_foreground(pm);
    anim(pm, ex_opa, 0, 255, 180, 0, NULL);
    anim(pm_card, ex_ty, -DP(30), 0, 260, 0, lv_anim_path_ease_out);
}

static void pm_scrim(lv_event_t *e)  // a tap beside the card closes it
{
    if (lv_event_get_target(e) == pm)
        power_menu_close();
}

// The back end powers off or restarts; this process may not see it return.
static void power_run(const char *how)
{
    pid_t p = fork();
    if (p == 0) {
        setsid();
        execlp("env", "env", eidolon_lang, BACKEND, "power", how, (char *)NULL);
        _exit(127);
    }
}

static void pm_tile(lv_event_t *e)
{
    const char *how = lv_event_get_user_data(e);
    if (!strcmp(how, "screen")) {
        screen_sleep();
        return;
    }
    set_text(lv_obj_get_child(pm_busy, 1), !strcmp(how, "off")      ? "Выключаю..."
                                           : !strcmp(how, "reboot") ? "Перезагружаю..."
                                                                    : "Перехожу в fastboot...");
    lv_obj_set_hidden(pm_tiles, true);
    lv_obj_set_hidden(pm_busy, false);
    lv_refr_now(NULL);  // seen before the phone goes
    power_run(how);
}

static lv_obj_t *pm_make_tile(lv_obj_t *p, const char *glyph, const char *t, const char *sub, const char *how,
                              uint32_t bg, uint32_t fg)
{
    lv_obj_t *b = col(p, DP(6));
    lv_obj_set_width(b, lv_pct(48));
    lv_obj_add_style(b, &st_row, 0);
    lv_obj_add_style(b, &st_row_pr, LV_STATE_PRESSED);
    lv_obj_set_style_radius(b, DP(20), 0);
    lv_obj_set_style_pad_all(b, DP(16), 0);
    lv_obj_set_style_bg_color(b, C(C_SC_HIGHEST), 0);
    lv_obj_set_clickable(b, true);
    lv_obj_add_event_cb(b, pm_tile, LV_EVENT_CLICKED, (void *)how);
    icon_circle(b, DP(48), bg, fg, glyph, i_m);
    lv_obj_t *l = text(b, f_label, C_ON_SURFACE, t);
    lv_obj_set_style_pad_top(l, DP(6), 0);
    text(b, f_small, C_ON_SURFACE_VAR, sub);
    return b;
}

static void build_power(void)
{
    pm = box(lv_layer_top());
    lv_obj_set_size(pm, lv_pct(100), lv_pct(100));
    lv_obj_set_style_bg_color(pm, C(C_BLACK), 0);
    lv_obj_set_style_bg_opa(pm, LV_OPA_60, 0);
    lv_obj_set_clickable(pm, true);
    lv_obj_add_event_cb(pm, pm_scrim, LV_EVENT_CLICKED, NULL);
    pm_card = col(pm, DP(14));
    lv_obj_set_width(pm_card, lv_pct(90));
    lv_obj_set_align(pm_card, LV_ALIGN_CENTER);
    lv_obj_set_style_bg_color(pm_card, C(C_SC_HIGH), 0);
    lv_obj_set_style_bg_opa(pm_card, LV_OPA_COVER, 0);
    lv_obj_set_style_radius(pm_card, DP(28), 0);
    lv_obj_set_style_pad_all(pm_card, DP(22), 0);
    lv_obj_set_clickable(pm_card, true);  // taps on the card stay on it
    lv_obj_t *h = row(pm_card, DP(10));
    icon(h, i_l, C_PRIMARY, I_TERMINAL);
    lv_obj_t *hc = col(h, DP(2));
    lv_obj_set_flex_grow(hc, 1);
    pm_ssh = text(hc, f_tm, C_ON_SURFACE, "");
    pm_usb = text(hc, f_small, C_ON_SURFACE_VAR, "");
    pm_tiles = box(pm_card);
    lv_obj_set_size(pm_tiles, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_flex_flow(pm_tiles, LV_FLEX_FLOW_ROW_WRAP);
    lv_obj_set_flex_align(pm_tiles, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_START);
    lv_obj_set_style_pad_row(pm_tiles, DP(10), 0);
    pm_make_tile(pm_tiles, I_POWER, "Выключить", "С кабелем USB включится снова", "off", C_ERROR_CONT,
                 C_ON_ERROR_CONT);
    pm_make_tile(pm_tiles, I_RESTART, "Перезагрузить", "Запустится Android", "reboot", C_PRIMARY_CONT,
                 C_ON_PRIMARY_CONT);
    pm_make_tile(pm_tiles, I_CHIP, "Fastboot", "Для загрузки с ПК", "bootloader", C_SEC_CONT, C_ON_SEC_CONT);
    pm_make_tile(pm_tiles, I_SCREEN_OFF, "Погасить экран", "Кнопкой питания включится снова", "screen",
                 C_TER_CONT, C_ON_TER_CONT);
    pm_busy = row(pm_card, DP(14));
    lv_obj_set_style_pad_ver(pm_busy, DP(20), 0);
    spinner(pm_busy, DP(36), DP(4), C_PRIMARY);
    lv_obj_t *bl = text(pm_busy, f_body, C_ON_SURFACE, "");
    lv_obj_set_width(bl, LV_SIZE_CONTENT);
    lv_obj_set_hidden(pm_busy, true);
    lv_obj_set_hidden(pm, true);
}

// Keys from the button thread, and the 15 s timeout.
static void keys_timer(lv_timer_t *t)
{
    (void)t;
    static int pw_down, pw_long, pw_woke;
    static uint32_t pw_t;
    int code, down;
    while (key_pop(&code, &down)) {
        if (code == KEY_POWER && down) {
            pw_down = 1, pw_long = 0, pw_t = lv_tick_get();
            pw_woke = !screen_on || fade == F_OFF;  // Android wakes on the press
            screen_wake();
        } else if (code == KEY_POWER && pw_down) {
            pw_down = 0;
            if (!pw_long && !pw_woke) {
                if (dump_mode) {
                    screen_sleep();
                } else {
                    power_menu_close();
                    fade_go(F_OFF, 0, PW_OFF_MS);
                }
            }
        } else if (screen_on) {
            lv_display_trigger_activity(NULL);  // volume keys: no wake, but not idle either
        }
    }
    if (pw_down && !pw_long && lv_tick_elaps(pw_t) >= LONG_MS) {
        pw_long = 1;
        screen_wake();
        power_menu_open();
    }
    // 12 s untouched: dim; 15 s: fade out, then the screen is off. Activity
    // since a fade began (a touch, a key) brings the brightness back.
    if (screen_on && !pw_down) {
        uint32_t idle = lv_display_get_inactive_time(NULL);
        if (fade && (int32_t)(lv_tick_get() - idle - fade_act) > 5) {
            fade_stop(1);
        } else if (dump_mode) {
            if (idle >= IDLE_MS)
                screen_sleep();
        } else if (!fade && idle >= DIM_AT_MS) {
            fade_go(F_DIM, DIM_FRAC < bl_frac ? DIM_FRAC : bl_frac, DIM_MS);
        } else if (fade == F_DIM && idle >= IDLE_MS) {
            fade_go(F_OFF, 0, OFF_MS);
        }
        if (fade) {
            uint32_t el = lv_tick_elaps(fade_t);
            if (fade == F_OFF && el >= fade_ms) {
                screen_sleep();
            } else {
                int v = fade_level(el);
                if (v != bl_frac) {
                    bl_set(v);
                    // A frame with each step: the command-mode panel may
                    // take a new brightness only with the next frame.
                    if (sb_time)
                        lv_obj_invalidate(sb_time);
                }
            }
        }
    }
    if (!keys_have_power) {  // the power key's driver may come later
        static uint32_t looked;
        if (lv_tick_elaps(looked) >= 3000) {
            looked = lv_tick_get();
            keys_find();
        }
    }
}

// Frame times in the log every 30 s, for "the screen feels slow".
static uint32_t fr_n, fr_sum, fr_max, fr_t;
static void frame_note(uint32_t ms)
{
    if (ms >= 4) {  // a frame was drawn (an idle pass takes well under that)
        fr_n++;
        fr_sum += ms;
        if (ms > fr_max)
            fr_max = ms;
    }
    if (lv_tick_elaps(fr_t) >= 30000) {
        if (fr_n)
            printf("eidolon-ui: 30 s: %u frames, %u ms mean, %u ms slowest%s\n", fr_n, fr_sum / fr_n, fr_max,
                   drm.flip ? "" : " (mode set per frame)");
        fr_n = fr_sum = fr_max = 0;
        fr_t = lv_tick_get();
    }
}

// ------------------------------------------------------------ the loop ---

static void tick_timer(lv_timer_t *t)
{
    (void)t;
    static int seen = -1;
    act_poll();
    pthread_mutex_lock(&stat.lock);
    int seq = stat.seq;
    char text_[4096];
    memcpy(text_, stat.text, sizeof(text_));
    pthread_mutex_unlock(&stat.lock);
    if (seq != seen) {
        seen = seq;
        show_state(text_);
    }
}

static void touch_timer(lv_timer_t *t)
{
    touch_find();
    if (touch)
        lv_timer_delete(t);
}

static uint32_t fake_ms;  // --dump/--shots: a clock that moves 33 ms per frame
static uint32_t tick_ms(void)
{
    if (dump_mode)
        return fake_ms;
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint32_t)(ts.tv_sec * 1000 + ts.tv_nsec / 1000000);
}

// ---------------------------------------------- drawing on a PC (checks) ---
//
//   eidolon-ui --dump FILE.ppm [SCREEN]   one screen at the panel's size
//   eidolon-ui --shots DIR                a scripted walk through every step,
//                                      every second frame at a third of the
//                                      size, for an animated preview
// SCREEN: welcome (or main), net (wifi), netpass (pass), pkgs, tz, own (the
// search for extra packages, keyboard up), ownlist (its results, keyboard
// down), rootpw, install, done, power (its menu). EIDOLON_LANG=en draws them in English. Both use
// the eidolon-installer found in PATH (a fake one on a PC).

static void write_ppm(const char *file, int div)
{
    FILE *f = fopen(file, "wb");
    if (!f) {
        perror(file);
        exit(1);
    }
    uint32_t w = drm.w / (uint32_t)div, h = drm.h / (uint32_t)div;
    fprintf(f, "P6\n%u %u\n255\n", w, h);
    for (uint32_t y = 0; y < h; y++)
        for (uint32_t x = 0; x < w; x++) {
            uint32_t r = 0, g = 0, b = 0;
            for (int j = 0; j < div; j++)
                for (int i = 0; i < div; i++) {
                    uint8_t *px = shadow + (((size_t)(y * div + j) * drm.w) + x * div + i) * 4;  // B G R X
                    b += px[0];
                    g += px[1];
                    r += px[2];
                }
            int n = div * div;
            fputc((int)(r / n), f);
            fputc((int)(g / n), f);
            fputc((int)(b / n), f);
        }
    fclose(f);
}

static const char *shots_dir;
static int shot_n, shot_every;
static void step(int frames)  // FRAMES of 33 ms
{
    for (int i = 0; i < frames; i++) {
        fake_ms += 33;
        lv_timer_handler();
        usleep(2000);
        act_poll();
        if (shots_dir && ++shot_every % 2 == 0) {
            char p[512];
            snprintf(p, sizeof(p), "%s/%04d.ppm", shots_dir, shot_n++);
            write_ppm(p, 3);
        }
    }
}

static void wait_action(void)
{
    for (int i = 0; i < 400 && act.busy; i++) {
        usleep(10000);
        act_poll();
    }
}

static const char *ST_BOOT = "modem=offline\nmodem_msg=Жду, пока запустятся DSP\nwlan=no\nnm=running\nonline=no\n"
                             "install=idle\npct=0\nbat=59\nbat_st=Charging\nusb=172.16.42.1\nssh_clients=0\n";
static const char *ST_WLAN = "modem=running\nwlan=yes\nnm=running\nwifi_state=disconnected\nonline=no\n"
                             "install=idle\npct=0\nbat=59\nbat_st=Charging\nusb=172.16.42.1\nssh_clients=0\n";
static const char *ST_ON = "modem=running\nwlan=yes\nnm=running\nwifi_state=connected\nwifi_ssid=OpenWrt\n"
                           "ip=192.168.1.127\nonline=yes\nbat=59\nbat_st=Charging\nusb=172.16.42.1\nssh_clients=0\n";

static void state_inst(const char *inst, int pct, const char *t)
{
    char s[1024];
    snprintf(s, sizeof(s), "%sinstall=%s\npct=%d\ntext=%s\nsshpw=on\nuser=isaac\n", ST_ON, inst, pct, t);
    show_state(s);
}

static void press(kbkey_t *k)
{
    lv_obj_add_state(k->obj, LV_STATE_PRESSED);
    key_down(k);
    step(3);
    lv_obj_remove_state(k->obj, LV_STATE_PRESSED);
    key_up(k);
    key_click(k);
    step(2);
}

static void type(const char *s)
{
    for (; *s; s++) {
        int up = isupper((unsigned char)*s);
        if (up && !shift)
            for (int i = 0; i < n_keys; i++)
                if (keys[i].kind == K_SHIFT && keys[i].layout == kb_layout)
                    press(&keys[i]);
        for (int i = 0; i < n_keys; i++)
            if (keys[i].layout == kb_layout && keys[i].kind == K_CHAR &&
                (keys[i].lo[0] == *s || (up && keys[i].up[0] == *s))) {
                press(&keys[i]);
                break;
            }
    }
}

static void demo(void)
{
    show_state(ST_BOOT);
    step(30);
    lang_set(1);  // the language, both ways
    step(30);
    lang_set(0);
    step(20);
    show_state(ST_WLAN);
    step(20);
    open_net(NULL);
    step(10);
    wait_action();
    step(30);
    lv_obj_send_event(lv_obj_get_child(n_list, 0), LV_EVENT_CLICKED, NULL);
    step(25);
    type("Secret12");
    step(12);
    pass_submit();
    step(6);
    wait_action();
    state_inst("idle", 0, "");
    step(6);
    wait_action();
    step(30);
    lv_obj_send_event(lv_obj_get_child(k_list, 1), LV_EVENT_CLICKED, NULL);
    step(18);
    open_own(NULL);  // extra packages: search, tap two, back
    step(20);
    type("vim");
    step(22);
    wait_action();
    step(25);
    lv_obj_send_event(lv_obj_get_child(o_list, 0), LV_EVENT_CLICKED, NULL);
    step(10);
    lv_obj_send_event(lv_obj_get_child(o_list, 2), LV_EVENT_CLICKED, NULL);
    step(15);
    own_enter();
    step(30);
    own_close(NULL);
    step(30);
    open_rootpw(NULL);
    step(20);
    type("isaac");
    rootpw_next();
    step(6);
    type("hunter22");
    rootpw_next();
    step(6);
    type("hunter22");
    step(8);
    rootpw_submit();
    wait_action();
    state_inst("running", 3, "Обновляю ключи и зеркала");
    step(35);
    state_inst("running", 38, "Скачиваю пакеты: 281 из 740 МиБ");
    step(30);
    state_inst("running", 86, "Устанавливаю: 412 из 480");
    step(30);
    state_inst("done", 100, "Система работает в памяти, SSH запущен");
    step(120);
}

static void dump(const char *file, const char *which)
{
    if (!strcmp(which, "welcome") || !strcmp(which, "main"))
        show_state(ST_BOOT);
    else
        state_inst("idle", 0, "");
    if (!strcmp(which, "net") || !strcmp(which, "wifi")) {
        show_state(ST_WLAN);
        open_net(NULL);
        step(10);
        wait_action();
    } else if (!strcmp(which, "netpass") || !strcmp(which, "pass")) {
        show_state(ST_WLAN);
        open_net(NULL);
        step(10);
        wait_action();
        step(20);
        lv_obj_send_event(lv_obj_get_child(n_list, 0), LV_EVENT_CLICKED, NULL);
        step(20);
        type("Secret12");
        lv_obj_add_state(keys[12].obj, LV_STATE_PRESSED);  // "e" held: its bubble
        key_down(&keys[12]);
    } else if (!strcmp(which, "pkgs")) {
        snprintf(own_pk[0], sizeof(own_pk[0]), "btop");
        snprintf(own_pk[1], sizeof(own_pk[1]), "tmux");
        n_own = 2;
        own_summary();
        open_pkgs(NULL);
        step(5);
        wait_action();
    } else if (!strcmp(which, "de")) {
        open_pkgs(NULL);
        step(5);
        wait_action();
        step(10);
        open_de(NULL);
        step(10);
    } else if (!strcmp(which, "own") || !strcmp(which, "ownlist")) {
        open_pkgs(NULL);
        step(5);
        wait_action();
        open_own(NULL);
        step(15);
        type("vim");
        step(25);
        wait_action();
        step(10);
        lv_obj_send_event(lv_obj_get_child(o_list, 0), LV_EVENT_CLICKED, NULL);
        lv_obj_send_event(lv_obj_get_child(o_list, 2), LV_EVENT_CLICKED, NULL);
        if (!strcmp(which, "ownlist"))
            own_enter();
    } else if (!strcmp(which, "tz")) {
        open_tz(NULL);
        step(10);
        wait_action();
        step(10);
        lv_obj_send_event(lv_obj_get_child(z_list, 2), LV_EVENT_CLICKED, NULL);
        step(10);
        kb_attach(&fl_tz, tz_enter);
        type("asia");
        step(20);
    } else if (!strcmp(which, "rootpw")) {
        open_rootpw(NULL);
        step(15);
        type("isaac");
        rootpw_next();
        step(4);
        type("hunter2");
        rootpw_next();
        step(8);
        type("hunter");
        step(4);
        rootpw_submit();
    } else if (!strcmp(which, "install")) {
        go(s_install, 1);
        state_inst("running", 42, lang_en ? "Downloaded 312 of 740 MiB" : "Скачано 312 из 740 МиБ");
    } else if (!strcmp(which, "power")) {
        state_inst("idle", 0, "");
        power_menu_open();
        step(20);
    } else if (!strcmp(which, "done")) {
        state_inst("done", 100, "Система работает в памяти, SSH запущен");
        step(60);
    }
    step(45);
    lv_obj_invalidate(lv_screen_active());
    lv_refr_now(NULL);
    write_ppm(file, 1);
    exit(0);
}

static lv_font_t *font(const unsigned char *data, unsigned int len, int px)
{
    lv_font_t *f = lv_tiny_ttf_create_data(data, len, px);
    if (!f) {
        fprintf(stderr, "eidolon-ui: font %d px failed\n", px);
        exit(1);
    }
    return f;
}

int main(int argc, char **argv)
{
    const char *dev = "/dev/dri/card0";
    setvbuf(stdout, NULL, _IOLBF, 0);
    signal(SIGPIPE, SIG_IGN);
    if (argc > 1 && !strcmp(argv[1], "--spr"))
        return spr_session(argc > 2 ? argv[2] : dev);
    if (argc > 2 && (!strcmp(argv[1], "--dump") || !strcmp(argv[1], "--shots"))) {
        dump_mode = 1;
        drm.w = 1440;
        drm.h = 3168;
        if (!strcmp(argv[1], "--shots"))
            shots_dir = argv[2];
    } else if (argc > 1) {
        dev = argv[1];
    }
    // The display driver may come a little after boot (eidolon-display-on).
    for (int i = 0; !dump_mode && drm_setup(dev) != 0; i++) {
        if (i == 0)
            fprintf(stderr, "eidolon-ui: %s not ready (%s); waiting\n", dev, strerror(errno));
        if (drm.fd >= 0)
            close(drm.fd);
        drm.fd = -1;
        if (i >= 60) {
            fprintf(stderr, "eidolon-ui: no display after 120 s\n");
            return 1;
        }
        sleep(2);
    }
    shadow = zalloc((size_t)drm.w * drm.h * 4);
    const char *fe = getenv("EIDOLON_UI_FLIP");
    if (fe && !strcmp(fe, "0")) {
        drm.flip = 0;
        printf("eidolon-ui: EIDOLON_UI_FLIP=0: mode set per frame\n");
    }
    // EIDOLON_UI_BARS=1: colour bars through the same path as the screen
    // (white, yellow, cyan, green, magenta, red, blue, grey), a frame a
    // second, to see whether the panel's colours change after a while.
    const char *be = getenv("EIDOLON_UI_BARS");
    if (be && !strcmp(be, "1") && !dump_mode) {
        static const uint32_t bars[8] = {0xffffff, 0xffff00, 0x00ffff, 0x00ff00,
                                         0xff00ff, 0xff0000, 0x0000ff, 0x808080};
        uint32_t *px = (uint32_t *)shadow;
        for (uint32_t y = 0; y < drm.h; y++)
            for (uint32_t x = 0; x < drm.w; x++)
                px[(size_t)y * drm.w + x] = bars[x * 8 / drm.w];
        printf("eidolon-ui: EIDOLON_UI_BARS=1: colour bars, one frame a second\n");
        for (int n = 0;; n++) {
            full[frame & 1] = 1;
            drm_present();
            if (n % 10 == 0)
                printf("eidolon-ui: bars frame %d%s\n", n, drm.flipped ? " (page flips)" : "");
            sleep(1);
        }
    }

    lv_init();
    lv_tick_set_cb(tick_ms);
    lv_display_t *disp = lv_display_create((int32_t)drm.w, (int32_t)drm.h);
    lv_display_set_color_format(disp, LV_COLOR_FORMAT_XRGB8888);
    lv_display_set_buffers(disp, shadow, NULL, drm.w * drm.h * 4, LV_DISPLAY_RENDER_MODE_DIRECT);
    lv_display_set_flush_cb(disp, flush_cb);

    f_disp = font(eidolon_roboto, eidolon_roboto_len, 150);
    f_head = font(eidolon_roboto, eidolon_roboto_len, 100);
    f_title = font(eidolon_roboto, eidolon_roboto_len, 74);
    f_tm = font(eidolon_roboto_medium, eidolon_roboto_medium_len, 57);
    f_body = font(eidolon_roboto, eidolon_roboto_len, 54);
    f_bodys = font(eidolon_roboto, eidolon_roboto_len, 47);
    f_label = font(eidolon_roboto_medium, eidolon_roboto_medium_len, 52);
    f_small = font(eidolon_roboto_medium, eidolon_roboto_medium_len, 44);
    f_key = font(eidolon_roboto, eidolon_roboto_len, 76);
    f_pop = font(eidolon_roboto, eidolon_roboto_len, 118);
    f_ip = font(eidolon_roboto_medium, eidolon_roboto_medium_len, 150);
    i_hero = font(eidolon_icons, eidolon_icons_len, 330);
    i_xl = font(eidolon_icons, eidolon_icons_len, 220);
    i_l = font(eidolon_icons, eidolon_icons_len, 84);
    i_m = font(eidolon_icons, eidolon_icons_len, 66);
    i_key = font(eidolon_icons, eidolon_icons_len, 80);
    i_s = font(eidolon_icons, eidolon_icons_len, 52);
    // The language: the one chosen before a restart, else EIDOLON_LANG, else Russian.
    char lb[8] = "";
    FILE *lf = dump_mode ? NULL : fopen("/run/eidolon-ui.lang", "r");
    if (lf) {
        if (!fgets(lb, sizeof(lb), lf))
            lb[0] = 0;
        fclose(lf);
    }
    const char *le = getenv("EIDOLON_LANG");
    if (!strncmp(lb, "en", 2) || (!lb[0] && le && !strcmp(le, "en"))) {
        lang_en = 1;
        eidolon_lang = "EIDOLON_LANG=en";
    }
    build_ui();

    if (dump_mode) {
        if (shots_dir)
            demo();
        else
            dump(argv[2], argc > 3 ? argv[3] : "welcome");
        return 0;
    }
    pthread_t st;
    pthread_create(&st, NULL, stat_thread, NULL);
    pthread_detach(st);
    lv_timer_create(tick_timer, 100, NULL);
    touch_find();
    if (!touch)
        lv_timer_create(touch_timer, 3000, NULL);
    keys_find();
    lv_timer_create(keys_timer, 20, NULL);
    lv_display_trigger_activity(NULL);

    for (;;) {
        uint32_t t0 = tick_ms();
        uint32_t wait = lv_timer_handler();
        frame_note(tick_ms() - t0);
        if (wait > 50)
            wait = 50;
        if (!screen_on && wait < 50)
            wait = 50;
        usleep(wait * 1000);
    }
}
