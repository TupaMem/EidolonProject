// eidolon-drm-test: puts colour bars on the phone's panel through the kernel's
// DRM interface (dumb buffer + legacy mode set), with no library, so that the
// live system can check its display without modetest or Mesa.
//
//   eidolon-drm-test [SECONDS|hold] [DEVICE]
//
// hold keeps the panel on with a black frame until stopped: the touch
// controller only reports while the panel is on (build 37), and black keeps
// an AMOLED panel's pixels off. eidolon-screen.service runs it at boot.
// SECONDS (default 15; 0 = until Ctrl-C) is how long the bars stay; the
// kernel turns the output off again when the program exits. DEVICE defaults
// to /dev/dri/card0. The first connected DSI connector is used (else any
// connected one), with its 60 Hz mode if it has one.
#include <drm/drm.h>
#include <drm/drm_mode.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

static int fd = -1;

static int xioctl(unsigned long req, void *arg)
{
    int r;
    do {
        r = ioctl(fd, req, arg);
    } while (r == -1 && (errno == EINTR || errno == EAGAIN));
    return r;
}

static void die(const char *what)
{
    fprintf(stderr, "eidolon-drm-test: %s: %s\n", what, strerror(errno));
    exit(1);
}

static void *alloc_ids(uint32_t n, size_t size)
{
    void *p = calloc(n ? n : 1, size);
    if (!p) {
        fprintf(stderr, "eidolon-drm-test: out of memory\n");
        exit(1);
    }
    return p;
}

static void on_signal(int sig)
{
    (void)sig;
}

int main(int argc, char **argv)
{
    int hold = argc > 1 && strcmp(argv[1], "hold") == 0;
    int seconds = hold ? 0 : argc > 1 ? atoi(argv[1]) : 15;
    const char *dev = argc > 2 ? argv[2] : "/dev/dri/card0";

    fd = open(dev, O_RDWR | O_CLOEXEC);
    if (fd < 0)
        die(dev);
    if (ioctl(fd, DRM_IOCTL_SET_MASTER, 0) != 0)
        fprintf(stderr, "eidolon-drm-test: not DRM master (%s); is something else using the display?\n",
                strerror(errno));

    struct drm_mode_card_res res;
    memset(&res, 0, sizeof(res));
    if (xioctl(DRM_IOCTL_MODE_GETRESOURCES, &res))
        die("GETRESOURCES");
    uint32_t *crtcs = alloc_ids(res.count_crtcs, sizeof(uint32_t));
    uint32_t *conns = alloc_ids(res.count_connectors, sizeof(uint32_t));
    uint32_t *encs = alloc_ids(res.count_encoders, sizeof(uint32_t));
    uint32_t *fbs = alloc_ids(res.count_fbs, sizeof(uint32_t));
    res.crtc_id_ptr = (uintptr_t)crtcs;
    res.connector_id_ptr = (uintptr_t)conns;
    res.encoder_id_ptr = (uintptr_t)encs;
    res.fb_id_ptr = (uintptr_t)fbs;
    if (xioctl(DRM_IOCTL_MODE_GETRESOURCES, &res))
        die("GETRESOURCES");
    printf("%u connectors, %u encoders, %u CRTCs\n", res.count_connectors, res.count_encoders,
           res.count_crtcs);

    struct drm_mode_get_connector pick;
    struct drm_mode_modeinfo mode;
    uint32_t *pick_encs = NULL;
    int found = 0;
    for (uint32_t i = 0; i < res.count_connectors; i++) {
        struct drm_mode_get_connector c;
        memset(&c, 0, sizeof(c));
        c.connector_id = conns[i];
        if (xioctl(DRM_IOCTL_MODE_GETCONNECTOR, &c))
            die("GETCONNECTOR");
        struct drm_mode_modeinfo *modes = alloc_ids(c.count_modes, sizeof(*modes));
        uint32_t *cencs = alloc_ids(c.count_encoders, sizeof(uint32_t));
        uint32_t *props = alloc_ids(c.count_props, sizeof(uint32_t));
        uint64_t *vals = alloc_ids(c.count_props, sizeof(uint64_t));
        c.modes_ptr = (uintptr_t)modes;
        c.encoders_ptr = (uintptr_t)cencs;
        c.props_ptr = (uintptr_t)props;
        c.prop_values_ptr = (uintptr_t)vals;
        if (xioctl(DRM_IOCTL_MODE_GETCONNECTOR, &c))
            die("GETCONNECTOR");
        printf("connector %u: type %u, %s, %u modes\n", c.connector_id, c.connector_type,
               c.connection == 1 ? "connected" : "not connected", c.count_modes);
        int better = c.connection == 1 && c.count_modes > 0 &&
                     (!found || (c.connector_type == DRM_MODE_CONNECTOR_DSI &&
                                 pick.connector_type != DRM_MODE_CONNECTOR_DSI));
        if (better) {
            pick = c;
            pick_encs = cencs;
            mode = modes[0];
            for (uint32_t m = 0; m < c.count_modes; m++)
                if (modes[m].vrefresh == 60) {
                    mode = modes[m];
                    break;
                }
            found = 1;
        }
        free(props);
        free(vals);
    }
    if (!found) {
        fprintf(stderr, "eidolon-drm-test: no connected connector with a mode\n");
        return 1;
    }
    printf("using connector %u, mode %s (%ux%u, %u Hz)\n", pick.connector_id, mode.name,
           mode.hdisplay, mode.vdisplay, mode.vrefresh);

    uint32_t crtc_id = 0;
    uint32_t enc_ids[2] = {pick.encoder_id, pick.count_encoders ? pick_encs[0] : 0};
    for (int e = 0; e < 2 && !crtc_id; e++) {
        if (!enc_ids[e])
            continue;
        struct drm_mode_get_encoder enc;
        memset(&enc, 0, sizeof(enc));
        enc.encoder_id = enc_ids[e];
        if (xioctl(DRM_IOCTL_MODE_GETENCODER, &enc))
            continue;
        if (enc.crtc_id) {
            crtc_id = enc.crtc_id;
            break;
        }
        for (uint32_t i = 0; i < res.count_crtcs && i < 32; i++)
            if (enc.possible_crtcs & (1u << i)) {
                crtc_id = crtcs[i];
                break;
            }
    }
    if (!crtc_id) {
        fprintf(stderr, "eidolon-drm-test: no CRTC for the connector\n");
        return 1;
    }
    printf("using CRTC %u\n", crtc_id);

    struct drm_mode_create_dumb dumb;
    memset(&dumb, 0, sizeof(dumb));
    dumb.width = mode.hdisplay;
    dumb.height = mode.vdisplay;
    dumb.bpp = 32;
    if (xioctl(DRM_IOCTL_MODE_CREATE_DUMB, &dumb))
        die("CREATE_DUMB");
    struct drm_mode_fb_cmd fb;
    memset(&fb, 0, sizeof(fb));
    fb.width = dumb.width;
    fb.height = dumb.height;
    fb.pitch = dumb.pitch;
    fb.bpp = 32;
    fb.depth = 24;
    fb.handle = dumb.handle;
    if (xioctl(DRM_IOCTL_MODE_ADDFB, &fb))
        die("ADDFB");
    struct drm_mode_map_dumb map;
    memset(&map, 0, sizeof(map));
    map.handle = dumb.handle;
    if (xioctl(DRM_IOCTL_MODE_MAP_DUMB, &map))
        die("MAP_DUMB");
    uint8_t *px = mmap(NULL, dumb.size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, (off_t)map.offset);
    if (px == MAP_FAILED)
        die("mmap");

    // Eight vertical bars (white, yellow, cyan, green, magenta, red, blue,
    // grey) over the top three quarters, a white-to-black ramp below.
    static const uint32_t bars[8] = {0xffffff, 0xffff00, 0x00ffff, 0x00ff00,
                                     0xff00ff, 0xff0000, 0x0000ff, 0x808080};
    for (uint32_t y = 0; y < dumb.height; y++) {
        uint32_t *row = (uint32_t *)(px + (size_t)y * dumb.pitch);
        for (uint32_t x = 0; x < dumb.width; x++) {
            if (hold) {
                row[x] = 0;
            } else if (y < dumb.height * 3 / 4) {
                row[x] = bars[x * 8 / dumb.width];
            } else {
                uint32_t v = 255 - x * 255 / (dumb.width ? dumb.width : 1);
                row[x] = v << 16 | v << 8 | v;
            }
        }
    }

    struct drm_mode_crtc set;
    memset(&set, 0, sizeof(set));
    set.crtc_id = crtc_id;
    set.fb_id = fb.fb_id;
    set.set_connectors_ptr = (uintptr_t)&pick.connector_id;
    set.count_connectors = 1;
    set.mode = mode;
    set.mode_valid = 1;
    if (xioctl(DRM_IOCTL_MODE_SETCRTC, &set))
        die("SETCRTC");
    printf("%s on the screen%s\n", hold ? "black frame (touch on)" : "colour bars",
           seconds > 0 ? "" : "; Ctrl-C to stop");
    fflush(stdout);

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    if (seconds > 0)
        sleep((unsigned)seconds);
    else
        pause();
    return 0;
}
