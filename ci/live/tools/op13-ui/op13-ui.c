// op13-ui: the on-screen installer of the live system. LVGL draws into a
// DRM dumb buffer (no GPU, no libdrm, the same legacy mode set as
// op13-drm-test), touch comes from evdev, and every action is a call of
// op13-installer, the shell back end that also works over SSH:
//
//   status (modem, Wi-Fi, address) -> pick a Wi-Fi network -> type its
//   password on the screen keyboard -> pick package sets -> the phone
//   downloads Arch Linux ARM and installs it into the running system in RAM
//   -> "SSH: root@ADDRESS"; a root password for SSH can be set here too.
//
// Runs as root under busybox init (screen-run). Nothing here touches the
// phone's storage. Static binary, built by ci/live/tools/op13-ui/build.sh.
#define _GNU_SOURCE
#include <ctype.h>
#include <dirent.h>
#include <drm/drm.h>
#include <drm/drm_mode.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "lvgl.h"

extern const unsigned char op13_font_ttf[];
extern const unsigned int op13_font_ttf_len;

#define BACKEND "op13-installer"

// ---------------------------------------------------------------- DRM ---

static struct {
    int fd;
    uint32_t crtc, conn, fb[2], pitch, w, h;
    uint8_t *map[2];
    size_t size;
    int cur, flip;
    struct drm_mode_modeinfo mode;
} drm = {.fd = -1, .flip = 1};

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
        fprintf(stderr, "op13-ui: out of memory\n");
        exit(1);
    }
    return p;
}

// Connector, mode and CRTC as op13-drm-test picks them: the first connected
// DSI connector, its 60 Hz mode if there is one.
static int drm_setup(const char *dev)
{
    drm.fd = open(dev, O_RDWR | O_CLOEXEC);
    if (drm.fd < 0)
        return -1;
    if (ioctl(drm.fd, DRM_IOCTL_SET_MASTER, 0) != 0)
        fprintf(stderr, "op13-ui: not DRM master (%s)\n", strerror(errno));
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
        fprintf(stderr, "op13-ui: no connected connector with a mode\n");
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
        fprintf(stderr, "op13-ui: no CRTC for the connector\n");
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
    printf("op13-ui: %ux%u %s, connector %u, CRTC %u\n", drm.w, drm.h, drm.mode.name, drm.conn, drm.crtc);
    return 0;
}

// The panel is a command-mode DSI panel: it shows a frame when the display
// controller sends one, so every new frame goes out as a page flip (or a
// mode set where flips are refused).
static int dump_mode;  // --dump: draw without a display, for checks on a PC

static void drm_present(void)
{
    if (dump_mode)
        return;
    int back = drm.cur ^ 1;
    for (uint32_t y = 0; y < drm.h; y++)
        memcpy(drm.map[back] + (size_t)y * drm.pitch, shadow + (size_t)y * drm.w * 4, (size_t)drm.w * 4);
    if (drm.flip) {
        struct drm_mode_crtc_page_flip f = {.crtc_id = drm.crtc, .fb_id = drm.fb[back],
                                            .flags = DRM_MODE_PAGE_FLIP_EVENT};
        if (ioctl(drm.fd, DRM_IOCTL_MODE_PAGE_FLIP, &f) == 0) {
            struct pollfd p = {.fd = drm.fd, .events = POLLIN};
            char ev[1024];
            if (poll(&p, 1, 200) > 0)
                (void)!read(drm.fd, ev, sizeof(ev));
            drm.cur = back;
            return;
        }
        fprintf(stderr, "op13-ui: page flip refused (%s); mode set per frame\n", strerror(errno));
        drm.flip = 0;
    }
    struct drm_mode_crtc set = {.crtc_id = drm.crtc, .fb_id = drm.fb[back], .count_connectors = 1,
                                .set_connectors_ptr = (uintptr_t)&drm.conn, .mode = drm.mode,
                                .mode_valid = 1};
    if (xioctl(DRM_IOCTL_MODE_SETCRTC, &set) == 0)
        drm.cur = back;
}

static void flush_cb(lv_display_t *disp, const lv_area_t *area, uint8_t *px)
{
    (void)area;
    (void)px;
    if (lv_display_flush_is_last(disp))
        drm_present();
    lv_display_flush_ready(disp);
}

// -------------------------------------------------------------- touch ---

static lv_indev_t *touch;

// The touch controller: the first input device whose name has "touch". Its
// range comes from the multi-touch axes (the OPLUS driver has no ABS_X).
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
        close(fd);
        touch = lv_evdev_create(LV_INDEV_TYPE_POINTER, path);
        if (!touch)
            continue;
        if (ok)
            lv_evdev_set_calibration(touch, ax.minimum, ay.minimum, ax.maximum, ay.maximum);
        printf("op13-ui: touch %s (%s), x %d..%d, y %d..%d\n", path, strtok(name, "\n"), ax.minimum,
               ax.maximum, ay.minimum, ay.maximum);
        break;
    }
    closedir(d);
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
    const char *argv[24];
    char args[24][96];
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

// act_start(done, input, "join", ssid, sec, NULL)
static int act_start(done_fn done, const char *input, ...)
{
    if (act.busy)
        return -1;
    va_list ap;
    va_start(ap, input);
    int n = 0;
    act.argv[n++] = BACKEND;
    const char *a;
    while (n < 23 && (a = va_arg(ap, const char *))) {
        snprintf(act.args[n], sizeof(act.args[n]), "%s", a);
        act.argv[n] = act.args[n];
        n++;
    }
    act.argv[n] = NULL;
    va_end(ap);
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
    const char *argv[] = {BACKEND, "state", NULL};
    for (;;) {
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

// ----------------------------------------------------------------- UI ---

static lv_font_t *f_title, *f_text, *f_small;
static lv_obj_t *scr_main, *scr_wifi, *scr_pass, *scr_pkgs, *scr_rootpw;
static lv_obj_t *l_modem, *l_wifi, *l_ip, *l_usb, *l_msg, *l_ssh, *l_prog, *bar;
static lv_obj_t *b_wifi, *b_install, *b_rootpw;
static lv_obj_t *wifi_list, *l_wifi_head, *l_pass_head, *ta_pass, *l_pass_msg, *kb_pass;
static lv_obj_t *pkgs_box, *l_pkgs_msg, *ta_root, *l_root_msg, *kb_root;
static char cur_ssid[64], cur_sec[64];
static char nets[40][2][64];
static int n_nets;
static char pkg_ids[16][32];
static lv_obj_t *pkg_cb[16];
static int n_pkgs;
static int online, installing;

static lv_obj_t *label(lv_obj_t *parent, const lv_font_t *font, const char *text)
{
    lv_obj_t *l = lv_label_create(parent);
    lv_obj_set_style_text_font(l, font, 0);
    lv_label_set_long_mode(l, LV_LABEL_LONG_MODE_WRAP);
    lv_obj_set_width(l, lv_pct(100));
    lv_label_set_text(l, text);
    return l;
}

static lv_obj_t *button(lv_obj_t *parent, const char *text, lv_event_cb_t cb, void *data)
{
    lv_obj_t *b = lv_button_create(parent);
    lv_obj_set_width(b, lv_pct(100));
    lv_obj_set_style_pad_ver(b, 36, 0);
    lv_obj_t *l = lv_label_create(b);
    lv_obj_set_style_text_font(l, f_text, 0);
    lv_label_set_text(l, text);
    lv_obj_center(l);
    lv_obj_add_event_cb(b, cb, LV_EVENT_CLICKED, data);
    return b;
}

static lv_obj_t *screen(void)
{
    lv_obj_t *s = lv_obj_create(NULL);
    lv_obj_set_style_bg_color(s, lv_color_black(), 0);
    lv_obj_set_style_pad_all(s, 60, 0);
    lv_obj_set_style_pad_top(s, 140, 0);  // below the camera cut-out
    lv_obj_set_style_pad_row(s, 36, 0);
    lv_obj_set_flex_flow(s, LV_FLEX_FLOW_COLUMN);
    return s;
}

static void msg(const char *text) { lv_label_set_text(l_msg, text); }

// First line of a back end answer, without "op13-installer: ".
static const char *short_err(char *out)
{
    char *p = strstr(out, "op13-installer: ");
    if (p)
        out = p + strlen("op13-installer: ");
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
        return "В пароле WPA от 8 до 63 символов";
    if (strstr(e, "802.1X"))
        return "Сети с логином (802.1X) пока не поддерживаются";
    if (strstr(e, "no wlan0") || strstr(e, "no wlan"))
        return "Wi-Fi ещё нет: ждём модем";
    if (strstr(e, "at least 6"))
        return "Не меньше 6 символов";
    return e;
}

static void go_main(lv_event_t *e)
{
    (void)e;
    lv_screen_load(scr_main);
}

// --- Wi-Fi list

static void scan_done(int rc, char *out);
static void net_clicked(lv_event_t *e);

static void wifi_scan(lv_event_t *e)
{
    (void)e;
    lv_obj_clean(wifi_list);
    lv_label_set_text(l_wifi_head, "Ищу сети...");
    if (act_start(scan_done, NULL, "scan", NULL))
        lv_label_set_text(l_wifi_head, "Подождите, идёт другое действие");
}

static void scan_done(int rc, char *out)
{
    lv_obj_clean(wifi_list);
    n_nets = 0;
    if (rc != 0) {
        lv_label_set_text(l_wifi_head, ru(short_err(out)));
        return;
    }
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
        snprintf(nets[n_nets][1], 64, "%s", sec);
        char line[200];
        snprintf(line, sizeof(line), "%s\n%s%%  %s", l, sig,
                 (!sec[0] || !strcmp(sec, "--")) ? "открытая" : sec);
        lv_obj_t *b = lv_button_create(wifi_list);
        lv_obj_set_width(b, lv_pct(100));
        lv_obj_set_style_pad_ver(b, 30, 0);
        lv_obj_t *bl = label(b, f_text, line);
        (void)bl;
        lv_obj_add_event_cb(b, net_clicked, LV_EVENT_CLICKED, (void *)(intptr_t)n_nets);
        n_nets++;
    }
    lv_label_set_text(l_wifi_head, n_nets ? "Выберите сеть" : "Сетей не видно. Обновить?");
}

static void join_done(int rc, char *out)
{
    if (rc == 0) {
        char t[160];
        snprintf(t, sizeof(t), "Подключено к %s", cur_ssid);
        msg(t);
        lv_textarea_set_text(ta_pass, "");
        lv_screen_load(scr_main);
    } else {
        lv_label_set_text(l_pass_msg, ru(short_err(out)));
        if (lv_screen_active() != scr_pass)
            msg(ru(short_err(out)));
    }
}

static void net_clicked(lv_event_t *e)
{
    int i = (int)(intptr_t)lv_event_get_user_data(e);
    snprintf(cur_ssid, sizeof(cur_ssid), "%s", nets[i][0]);
    snprintf(cur_sec, sizeof(cur_sec), "%s", nets[i][1]);
    if (!cur_sec[0] || !strcmp(cur_sec, "--")) {
        msg("Подключаюсь...");
        lv_screen_load(scr_main);
        act_start(join_done, "", "join", cur_ssid, "--", NULL);
        return;
    }
    char t[160];
    snprintf(t, sizeof(t), "Пароль для «%s»", cur_ssid);
    lv_label_set_text(l_pass_head, t);
    lv_label_set_text(l_pass_msg, "");
    lv_textarea_set_text(ta_pass, "");
    lv_screen_load(scr_pass);
}

static void pass_submit(lv_event_t *e)
{
    (void)e;
    char in[100];
    snprintf(in, sizeof(in), "%s\n", lv_textarea_get_text(ta_pass));
    lv_label_set_text(l_pass_msg, "Подключаюсь...");
    if (act_start(join_done, in, "join", cur_ssid, cur_sec, NULL))
        lv_label_set_text(l_pass_msg, "Подождите, идёт другое действие");
    explicit_bzero(in, sizeof(in));
}

static void pass_show(lv_event_t *e)
{
    lv_obj_t *cb = lv_event_get_target(e);
    lv_textarea_set_password_mode(ta_pass, !lv_obj_has_state(cb, LV_STATE_CHECKED));
}

// --- package sets and install

static void profiles_done(int rc, char *out)
{
    lv_obj_clean(pkgs_box);
    n_pkgs = 0;
    if (rc != 0) {
        lv_label_set_text(l_pkgs_msg, ru(short_err(out)));
        return;
    }
    char *save = NULL;
    for (char *l = strtok_r(out, "\n", &save); l && n_pkgs < 16; l = strtok_r(NULL, "\n", &save)) {
        char *t1 = strchr(l, '\t'), *t2 = t1 ? strchr(t1 + 1, '\t') : NULL;
        if (!t2)
            continue;
        *t1 = 0;
        *t2 = 0;
        snprintf(pkg_ids[n_pkgs], 32, "%s", l);
        lv_obj_t *cb = lv_checkbox_create(pkgs_box);
        lv_checkbox_set_text(cb, t2 + 1);
        lv_obj_set_style_text_font(cb, f_text, 0);
        lv_obj_set_style_text_font(cb, &lv_font_montserrat_48, LV_PART_INDICATOR);
        lv_obj_set_style_pad_ver(cb, 24, 0);
        if (t1[1] == '1')
            lv_obj_add_state(cb, LV_STATE_CHECKED);
        pkg_cb[n_pkgs++] = cb;
    }
    lv_label_set_text(l_pkgs_msg, "NetworkManager и система обновятся в любом случае.");
}

static void open_pkgs(lv_event_t *e)
{
    (void)e;
    if (!online) {
        msg("Сначала подключите Wi-Fi");
        return;
    }
    lv_label_set_text(l_pkgs_msg, "Загружаю список...");
    lv_screen_load(scr_pkgs);
    act_start(profiles_done, NULL, "profiles", NULL);
}

static void install_done(int rc, char *out)
{
    msg(rc == 0 ? "Установка началась" : ru(short_err(out)));
}

static void install_go(lv_event_t *e)
{
    (void)e;
    const char *a[18] = {0};
    int n = 0;
    for (int i = 0; i < n_pkgs && n < 16; i++)
        if (lv_obj_has_state(pkg_cb[i], LV_STATE_CHECKED))
            a[n++] = pkg_ids[i];
    lv_screen_load(scr_main);
    msg("Начинаю установку...");
    // act_start takes a NULL-ended list: pass up to 16 ids.
    act_start(install_done, NULL, "install", a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7], a[8],
              a[9], a[10], a[11], a[12], a[13], a[14], a[15], NULL);
}

// --- root password

static void rootpw_done(int rc, char *out)
{
    if (rc == 0) {
        lv_textarea_set_text(ta_root, "");
        msg("Пароль root задан, вход по паролю по SSH включён");
        lv_screen_load(scr_main);
    } else {
        lv_label_set_text(l_root_msg, ru(short_err(out)));
    }
}

static void rootpw_submit(lv_event_t *e)
{
    (void)e;
    char in[100];
    snprintf(in, sizeof(in), "%s\n", lv_textarea_get_text(ta_root));
    lv_label_set_text(l_root_msg, "Сохраняю...");
    act_start(rootpw_done, in, "password", NULL);
    explicit_bzero(in, sizeof(in));
}

static void open_wifi(lv_event_t *e)
{
    lv_screen_load(scr_wifi);
    wifi_scan(e);
}

static void open_rootpw(lv_event_t *e)
{
    (void)e;
    lv_label_set_text(l_root_msg, "Не меньше 6 символов. Вход по ключу с ПК работает и без пароля.");
    lv_screen_load(scr_rootpw);
}

static void kb_event(lv_event_t *e)
{
    lv_event_code_t c = lv_event_get_code(e);
    if (c == LV_EVENT_READY)
        ((lv_event_cb_t)lv_event_get_user_data(e))(e);
    else if (c == LV_EVENT_CANCEL)
        lv_screen_load(scr_main);
}

static lv_obj_t *keyboard(lv_obj_t *parent, lv_obj_t *ta, lv_event_cb_t submit)
{
    lv_obj_t *kb = lv_keyboard_create(parent);
    lv_obj_set_size(kb, lv_pct(100), 1150);
    lv_obj_set_style_text_font(kb, &lv_font_montserrat_48, 0);
    lv_keyboard_set_textarea(kb, ta);
    lv_obj_add_event_cb(kb, kb_event, LV_EVENT_READY, (void *)submit);
    lv_obj_add_event_cb(kb, kb_event, LV_EVENT_CANCEL, NULL);
    return kb;
}

static lv_obj_t *password_area(lv_obj_t *parent)
{
    lv_obj_t *ta = lv_textarea_create(parent);
    lv_obj_set_width(ta, lv_pct(100));
    lv_textarea_set_one_line(ta, true);
    lv_textarea_set_password_mode(ta, true);
    lv_textarea_set_max_length(ta, 63);
    lv_obj_set_style_text_font(ta, &lv_font_montserrat_48, 0);
    return ta;
}

static void build_ui(void)
{
    // Main
    scr_main = screen();
    label(scr_main, f_title, "Arch Linux ARM\nOnePlus 13");
    l_modem = label(scr_main, f_text, "Модем: ...");
    l_wifi = label(scr_main, f_text, "Wi-Fi: ...");
    l_ip = label(scr_main, f_text, "");
    l_usb = label(scr_main, f_small, "");
    b_wifi = button(scr_main, "Выбрать сеть Wi-Fi", open_wifi, NULL);
    b_install = button(scr_main, "Установить Arch в RAM", open_pkgs, NULL);
    bar = lv_bar_create(scr_main);
    lv_obj_set_size(bar, lv_pct(100), 60);
    lv_bar_set_range(bar, 0, 100);
    lv_obj_set_hidden(bar, true);
    l_prog = label(scr_main, f_text, "");
    l_ssh = label(scr_main, f_text, "");
    b_rootpw = button(scr_main, "Пароль root для SSH", open_rootpw, NULL);
    l_msg = label(scr_main, f_small, "Всё в RAM: на память телефона ничего не пишется.");

    // Wi-Fi list
    scr_wifi = screen();
    l_wifi_head = label(scr_wifi, f_title, "Wi-Fi");
    wifi_list = lv_obj_create(scr_wifi);
    lv_obj_set_width(wifi_list, lv_pct(100));
    lv_obj_set_flex_grow(wifi_list, 1);
    lv_obj_set_flex_flow(wifi_list, LV_FLEX_FLOW_COLUMN);
    lv_obj_set_style_pad_row(wifi_list, 20, 0);
    button(scr_wifi, "Обновить", wifi_scan, NULL);
    button(scr_wifi, "Назад", go_main, NULL);

    // Wi-Fi password
    scr_pass = screen();
    l_pass_head = label(scr_pass, f_title, "Пароль");
    ta_pass = password_area(scr_pass);
    lv_obj_t *show = lv_checkbox_create(scr_pass);
    lv_checkbox_set_text(show, "Показать пароль");
    lv_obj_set_style_text_font(show, f_text, 0);
    lv_obj_set_style_text_font(show, &lv_font_montserrat_48, LV_PART_INDICATOR);
    lv_obj_add_event_cb(show, pass_show, LV_EVENT_VALUE_CHANGED, NULL);
    l_pass_msg = label(scr_pass, f_text, "");
    button(scr_pass, "Подключить", pass_submit, NULL);
    button(scr_pass, "Назад", open_wifi, NULL);
    kb_pass = keyboard(scr_pass, ta_pass, pass_submit);

    // Package sets
    scr_pkgs = screen();
    label(scr_pkgs, f_title, "Что поставить");
    pkgs_box = lv_obj_create(scr_pkgs);
    lv_obj_set_width(pkgs_box, lv_pct(100));
    lv_obj_set_flex_grow(pkgs_box, 1);
    lv_obj_set_flex_flow(pkgs_box, LV_FLEX_FLOW_COLUMN);
    l_pkgs_msg = label(scr_pkgs, f_small, "");
    button(scr_pkgs, "Установить", install_go, NULL);
    button(scr_pkgs, "Назад", go_main, NULL);

    // Root password
    scr_rootpw = screen();
    label(scr_rootpw, f_title, "Пароль root для SSH");
    ta_root = password_area(scr_rootpw);
    l_root_msg = label(scr_rootpw, f_text, "");
    button(scr_rootpw, "Сохранить", rootpw_submit, NULL);
    button(scr_rootpw, "Назад", go_main, NULL);
    kb_root = keyboard(scr_rootpw, ta_root, rootpw_submit);

    lv_screen_load(scr_main);
}

static const char *modem_ru(const char *s)
{
    if (!strcmp(s, "running"))
        return "работает";
    if (!strcmp(s, "offline"))
        return "выключен";
    if (!strcmp(s, "none"))
        return "не найден (DSP ещё стартуют?)";
    return s;
}

static void show_state(const char *t)
{
    char v[256], v2[256], line[600];
    kv(t, "modem", v, sizeof(v));
    kv(t, "modem_msg", v2, sizeof(v2));
    snprintf(line, sizeof(line), "Модем: %s%s%s", modem_ru(v), v2[0] ? "\n" : "", v2);
    lv_label_set_text(l_modem, line);

    char wlan[16], nm[32], ssid[128];
    kv(t, "wlan", wlan, sizeof(wlan));
    kv(t, "nm", nm, sizeof(nm));
    kv(t, "wifi_state", v, sizeof(v));
    kv(t, "wifi_ssid", ssid, sizeof(ssid));
    if (strcmp(nm, "running"))
        snprintf(line, sizeof(line), "Wi-Fi: %s", !strcmp(nm, "missing") ? "нет NetworkManager" : "NetworkManager запускается");
    else if (strcmp(wlan, "yes"))
        snprintf(line, sizeof(line), "Wi-Fi: ждёт модем (MAC приходит от модема)");
    else if (strstr(v, "connected") && !strstr(v, "disconnected") && !strstr(v, "connecting"))
        snprintf(line, sizeof(line), "Wi-Fi: %s", ssid);
    else
        snprintf(line, sizeof(line), "Wi-Fi: не подключено");
    lv_label_set_text(l_wifi, line);

    char ip[64], usb[64], on[8], sshpw[8];
    kv(t, "ip", ip, sizeof(ip));
    kv(t, "usb", usb, sizeof(usb));
    kv(t, "online", on, sizeof(on));
    kv(t, "sshpw", sshpw, sizeof(sshpw));
    online = !strcmp(on, "yes");
    snprintf(line, sizeof(line), "%s%s", ip[0] ? "Адрес: " : "", ip);
    lv_label_set_text(l_ip, line);
    snprintf(line, sizeof(line), "%s%s", usb[0] ? "USB: ssh root@" : "", usb);
    lv_label_set_text(l_usb, line);

    char inst[16], pct[8], text[256];
    kv(t, "install", inst, sizeof(inst));
    kv(t, "pct", pct, sizeof(pct));
    kv(t, "text", text, sizeof(text));
    installing = !strcmp(inst, "running");
    if (!strcmp(inst, "idle")) {
        lv_obj_set_hidden(bar, true);
        lv_label_set_text(l_prog, "");
    } else {
        lv_obj_set_hidden(bar, false);
        lv_bar_set_value(bar, atoi(pct), LV_ANIM_OFF);
        snprintf(line, sizeof(line), "%s%s", !strcmp(inst, "error") ? "Ошибка: " : "", text);
        lv_label_set_text(l_prog, line);
    }
    if (installing || !online)
        lv_obj_add_state(b_install, LV_STATE_DISABLED);
    else
        lv_obj_remove_state(b_install, LV_STATE_DISABLED);
    if (!strcmp(inst, "done") && ip[0])
        snprintf(line, sizeof(line), "SSH: root@%s%s", ip, !strcmp(sshpw, "on") ? "\n(ключ или пароль)" : "\n(ключ с ПК)");
    else if (ip[0])
        snprintf(line, sizeof(line), "SSH по Wi-Fi: root@%s", ip);
    else
        line[0] = 0;
    lv_label_set_text(l_ssh, line);
}

static void tick_timer(lv_timer_t *t)
{
    (void)t;
    static int seen = -1;
    act_poll();
    pthread_mutex_lock(&stat.lock);
    int seq = stat.seq;
    char text[4096];
    memcpy(text, stat.text, sizeof(text));
    pthread_mutex_unlock(&stat.lock);
    if (seq != seen) {
        seen = seq;
        show_state(text);
    }
}

static void touch_timer(lv_timer_t *t)
{
    touch_find();
    if (touch)
        lv_timer_delete(t);
}

static uint32_t tick_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint32_t)(ts.tv_sec * 1000 + ts.tv_nsec / 1000000);
}

// op13-ui --dump FILE.ppm [main|wifi|pass|pkgs|rootpw]: draws one screen
// at the panel's size with no display and no touch, writes it, exits.
static void dump(const char *file, const char *which)
{
    if (!strcmp(which, "wifi"))
        open_wifi(NULL);
    else if (!strcmp(which, "pass")) {
        snprintf(cur_ssid, sizeof(cur_ssid), "OpenWrt");
        lv_label_set_text(l_pass_head, "Пароль для «OpenWrt»");
        lv_textarea_set_text(ta_pass, "secret12");
        lv_screen_load(scr_pass);
    } else if (!strcmp(which, "pkgs")) {
        online = 1;
        open_pkgs(NULL);
    } else if (!strcmp(which, "rootpw"))
        open_rootpw(NULL);
    for (int i = 0; i < 60; i++) {  // 6 s: the state, then the action, arrive
        lv_timer_handler();
        usleep(100 * 1000);
    }
    lv_obj_invalidate(lv_screen_active());
    lv_refr_now(NULL);
    FILE *f = fopen(file, "wb");
    if (!f) {
        perror(file);
        exit(1);
    }
    fprintf(f, "P6\n%u %u\n255\n", drm.w, drm.h);
    for (size_t p = 0; p < (size_t)drm.w * drm.h; p++) {
        uint8_t *px = shadow + p * 4;  // XRGB8888 little endian: B G R X
        fputc(px[2], f);
        fputc(px[1], f);
        fputc(px[0], f);
    }
    fclose(f);
    exit(0);
}

int main(int argc, char **argv)
{
    const char *dev = argc > 1 ? argv[1] : "/dev/dri/card0";
    setvbuf(stdout, NULL, _IOLBF, 0);
    signal(SIGPIPE, SIG_IGN);
    if (argc > 2 && !strcmp(argv[1], "--dump")) {
        dump_mode = 1;
        drm.w = 1440;
        drm.h = 3168;
    }
    // The display driver may come a little after boot (op13-display-on).
    for (int i = 0; !dump_mode && drm_setup(dev) != 0; i++) {
        if (i == 0)
            fprintf(stderr, "op13-ui: %s not ready (%s); waiting\n", dev, strerror(errno));
        if (drm.fd >= 0)
            close(drm.fd);
        drm.fd = -1;
        if (i >= 60) {
            fprintf(stderr, "op13-ui: no display after 120 s\n");
            return 1;
        }
        sleep(2);
    }
    shadow = zalloc((size_t)drm.w * drm.h * 4);

    lv_init();
    lv_tick_set_cb(tick_ms);
    lv_display_t *disp = lv_display_create((int32_t)drm.w, (int32_t)drm.h);
    lv_display_set_color_format(disp, LV_COLOR_FORMAT_XRGB8888);
    lv_display_set_buffers(disp, shadow, NULL, drm.w * drm.h * 4, LV_DISPLAY_RENDER_MODE_DIRECT);
    lv_display_set_flush_cb(disp, flush_cb);

    f_title = lv_tiny_ttf_create_data(op13_font_ttf, op13_font_ttf_len, 84);
    f_text = lv_tiny_ttf_create_data(op13_font_ttf, op13_font_ttf_len, 60);
    f_small = lv_tiny_ttf_create_data(op13_font_ttf, op13_font_ttf_len, 46);
    if (!f_title || !f_text || !f_small) {
        fprintf(stderr, "op13-ui: font failed\n");
        return 1;
    }
    lv_theme_t *th = lv_theme_default_init(disp, lv_palette_main(LV_PALETTE_BLUE),
                                           lv_palette_main(LV_PALETTE_TEAL), true, f_text);
    lv_display_set_theme(disp, th);
    build_ui();

    pthread_t st;
    pthread_create(&st, NULL, stat_thread, NULL);
    pthread_detach(st);
    lv_timer_create(tick_timer, 200, NULL);
    if (dump_mode)
        dump(argv[2], argc > 3 ? argv[3] : "main");
    touch_find();
    if (!touch)
        lv_timer_create(touch_timer, 3000, NULL);

    for (;;) {
        uint32_t wait = lv_timer_handler();
        if (wait > 100)
            wait = 100;
        usleep(wait * 1000);
    }
}
