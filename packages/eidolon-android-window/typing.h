/*
 * Keys, text and the clipboard of eidolon-android-window. Part of that file,
 * which has the windows and send_input (scrcpy-server); ime_link.h is the way to
 * Android's text fields.
 *
 * All windows share one field and one clipboard, as in Android. What Android
 * tells about the field is used only while the same window has Arch's focus, and
 * the clipboard goes either way only while one of the windows has it.
 */

static struct win *keyed;  /* has the keyboard focus */
static struct { uint32_t slot, flags, type; } field; /* Android's last F (android_input.h) */
static int ask_send(const char *line);

static int in_field(const struct win *w)
{
    return ime_fd >= 0 && field.slot == w->id && field.flags & (FIELD | WANTED);
}

/* scrcpy's INJECT_TEXT. It presses keys, and knows none for more than ASCII. */
static void type_text(struct win *w, const char *s)
{
    uint8_t m[5 + 32] = {1};
    size_t n = strlen(s);
    int ascii = n <= 32;
    for (const char *c = s; *c; c++) ascii &= (uint8_t)*c < 0x80;
    if (in_field(w) || !ascii) {
        ime_send('T', w->id, s, n);
        return;
    }
    be(m + 1, n, 4);
    memcpy(m + 5, s, n);
    send_input(w, 1, m, 5 + n);
}

/* ---- the on-screen keyboard: this window as a text-input-v3 field ---- */

static struct zwp_text_input_manager_v3 *text_manager;
static struct zwp_text_input_v3 *text;
static struct win *text_in; /* the compositor's text focus */
static int text_on;         /* a field there, the keyboard is up */
static int text_composing;
static struct { char *commit, *preedit; uint32_t before, after; } text_next; /* until done */
/* An app that redraws its screen lets the keyboard go and takes it again. */
#define PUT_AWAY_MS 200
static int64_t put_away_at;

/* hyprphone keeps "1" or "0" in a file for whether its keyboard is up, whichever
 * keyboard it is. The user can put it away, which no protocol tells: Android has to
 * hear it, or it takes the keyboard for shown and the next tap brings none. */
#define OSK_GONE_MS 300 /* they go and come at once when the field changes */
static int osk_fd = -1, osk_up;
static int64_t osk_gone_at;
static int osk_state(char *path, size_t n)
{
    char c = 0;
    const char *dir = getenv("XDG_RUNTIME_DIR");
    snprintf(path, n, "%s/hyprphone-kbd.visible", dir ? dir : "/tmp");
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    if (read(fd, &c, 1) != 1) c = 0;
    close(fd);
    return c == '1';
}
static void osk_watch(void)
{
    char path[256];
    if (osk_fd >= 0) return;
    osk_up = osk_state(path, sizeof path);
    osk_fd = inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
    if (osk_fd >= 0 && inotify_add_watch(osk_fd, path, IN_CLOSE_WRITE) < 0) { /* not hyprphone, or not yet */
        close(osk_fd);
        osk_fd = -1;
    }
}
static void osk_changed(void)
{
    char path[256];
    _Alignas(struct inotify_event) char buf[1024];
    int gone = 0;
    ssize_t n;
    while ((n = read(osk_fd, buf, sizeof buf)) > 0)
        for (char *p = buf; p < buf + n; p += sizeof(struct inotify_event) + ((struct inotify_event *)p)->len)
            gone |= ((struct inotify_event *)p)->mask & IN_IGNORED;
    int up = osk_state(path, sizeof path);
    if (osk_up && !up && text_on) osk_gone_at = now_ms() + OSK_GONE_MS;
    if (up) osk_gone_at = 0;
    osk_up = up;
    if (gone) { /* the file was made anew: watched again with the next field */
        close(osk_fd);
        osk_fd = -1;
    }
}

static void text_end(void)
{
    if (text_composing && text_in) ime_send('E', text_in->id, NULL, 0);
    text_composing = text_on = 0;
    put_away_at = osk_gone_at = 0;
}
/* Arch's keyboard as Android wants it. again: Android asked for it once more. */
static void text_sync(int again)
{
    int want = text_in && in_field(text_in) && field.flags & WANTED;
    if (!text) return;
    if (want) {
        put_away_at = 0;
        if (osk_gone_at && now_ms() >= osk_gone_at) {
            osk_gone_at = 0;
            ime_send('H', -1, NULL, 0);
            return;
        }
        if (text_on && !again) return;
        if (!text_on) osk_watch();
        text_on = 1;
        zwp_text_input_v3_enable(text);
        zwp_text_input_v3_set_content_type(text, hints_of(field.type, field.flags & DISCREET), purpose_of(field.type));
        zwp_text_input_v3_commit(text);
    } else if (text_on) {
        int64_t now = now_ms();
        osk_gone_at = 0;
        if (!put_away_at) put_away_at = now + PUT_AWAY_MS;
        if (now < put_away_at) return;
        text_end();
        zwp_text_input_v3_disable(text);
        zwp_text_input_v3_commit(text);
    }
}
static void text_enter(void *d, struct zwp_text_input_v3 *t, struct wl_surface *s)
{
    text_in = win_of(s);
    text_on = 0;
    text_sync(0);
}
static void text_leave(void *d, struct zwp_text_input_v3 *t, struct wl_surface *s)
{
    text_end();
    text_in = NULL;
}
static void text_preedit(void *d, struct zwp_text_input_v3 *t, const char *s, int32_t begin, int32_t end)
{
    free(text_next.preedit);
    text_next.preedit = s ? strdup(s) : NULL;
}
static void text_commit(void *d, struct zwp_text_input_v3 *t, const char *s)
{
    free(text_next.commit);
    text_next.commit = s ? strdup(s) : NULL;
}
static void text_delete(void *d, struct zwp_text_input_v3 *t, uint32_t before, uint32_t after)
{
    text_next.before = before;
    text_next.after = after;
}
/* The protocol's order: what was being composed goes, delete, commit, compose anew. */
static void text_done(void *d, struct zwp_text_input_v3 *t, uint32_t serial)
{
    const char *commit = text_next.commit, *pre = text_next.preedit;
    if (text_in && text_on) {
        int composing = pre && *pre;
        if (text_next.before || text_next.after) {
            uint8_t m[8];
            be(m, text_next.before, 4);
            be(m + 4, text_next.after, 4);
            if (text_composing) ime_send('P', text_in->id, NULL, 0);
            text_composing = 0;
            ime_send('D', text_in->id, m, sizeof m);
        }
        if (commit && *commit) type_text(text_in, commit); /* takes the place of what was composed */
        if (composing || (text_composing && !(commit && *commit))) ime_send('P', text_in->id, composing ? pre : "", composing ? strlen(pre) : 0);
        text_composing = composing;
    }
    free(text_next.commit);
    free(text_next.preedit);
    memset(&text_next, 0, sizeof text_next);
}
static const struct zwp_text_input_v3_listener text_l = {
    .enter = text_enter, .leave = text_leave, .preedit_string = text_preedit, .commit_string = text_commit,
    .delete_surrounding_text = text_delete, .done = text_done};

/* ---- the clipboard, text only ---- */

#define MIME_TEXT "text/plain;charset=utf-8"
#define MIME_SECRET "x-kde-passwordManagerHint" /* password managers mark theirs with it */
static struct wl_data_device_manager *data_manager;
static struct wl_data_device *data_device;
struct offer { struct wl_data_offer *o; const char *mime; int secret, ours; };
static struct offer *selection;
static int clip_known; /* the selection has been looked at */
static int clip_fd = -1;
static struct bytes clip_in, clip_last; /* clip_last: the text Android has */
struct source { struct wl_data_source *s; int secret; size_t n; char text[]; };
static struct source *src; /* the selection, if it is Android's */

static const char *mime_ours(void) /* an offer with it is this program's own */
{
    static char m[48];
    if (!*m) snprintf(m, sizeof m, "application/x-eidolon-android-%d", (int)getpid());
    return m;
}
static void offer_mime(void *d, struct wl_data_offer *o, const char *mime)
{
    static const char *const kinds[] = {MIME_TEXT, "UTF8_STRING", "text/plain"};
    struct offer *f = d;
    if (!strcmp(mime, MIME_SECRET)) f->secret = 1;
    if (!strcmp(mime, mime_ours())) f->ours = 1;
    for (int i = 0; i < 3; i++) {
        if (f->mime == kinds[i]) return; /* has a better one */
        if (!strcmp(mime, kinds[i])) { f->mime = kinds[i]; return; }
    }
}
static const struct wl_data_offer_listener offer_l = {.offer = offer_mime};
static void offer_drop(struct wl_data_offer *o)
{
    if (!o) return;
    free(wl_data_offer_get_user_data(o));
    wl_data_offer_destroy(o);
}
static void clip_stop(void)
{
    if (clip_fd >= 0) close(clip_fd);
    clip_fd = -1;
    clip_in.n = 0;
}
/* Arch's clipboard to Android: once for every selection, when a window has the focus. */
static void clip_fetch(void)
{
    int fd[2];
    if (ime_fd < 0 || !keyed || !selection || clip_known) return;
    clip_known = 1;
    clip_stop();
    if (selection->ours || !selection->mime || pipe2(fd, O_CLOEXEC) < 0) return;
    wl_data_offer_receive(selection->o, selection->mime, fd[1]);
    wl_display_flush(dpy);
    close(fd[1]);
    fcntl(fd[0], F_SETFL, O_NONBLOCK);
    clip_fd = fd[0];
}
static void clip_read(void)
{
    uint8_t part[4096];
    ssize_t n;
    while ((n = read(clip_fd, part, sizeof part)) > 0)
        if (clip_in.n + n > CLIP_MAX || !bytes_add(&clip_in, part, n)) {
            fprintf(stderr, "eidolon-android-window: the clipboard is too long for Android\n");
            clip_stop();
            return;
        }
    if (n < 0 && (errno == EAGAIN || errno == EINTR)) return;
    if (!n && clip_in.n && (clip_in.n != clip_last.n || memcmp(clip_in.p, clip_last.p, clip_in.n))) {
        struct bytes m = {0};
        uint8_t secret = selection && selection->secret;
        clip_last.n = 0;
        bytes_add(&clip_last, clip_in.p, clip_in.n);
        if (bytes_add(&m, &secret, 1) && bytes_add(&m, clip_in.p, clip_in.n)) ime_send('C', -1, m.p, m.n);
        free(m.p);
    }
    clip_stop();
}
static void dd_offer(void *d, struct wl_data_device *dd, struct wl_data_offer *o)
{
    struct offer *f = calloc(1, sizeof *f);
    if (!f) exit(1);
    f->o = o;
    wl_data_offer_add_listener(o, &offer_l, f);
}
static void dd_selection(void *d, struct wl_data_device *dd, struct wl_data_offer *o)
{
    if (selection) offer_drop(selection->o);
    selection = o ? wl_data_offer_get_user_data(o) : NULL;
    clip_known = 0;
    clip_stop();
    clip_fetch();
}
/* Nothing is dropped into the windows. */
static void dd_enter(void *d, struct wl_data_device *dd, uint32_t serial, struct wl_surface *s, wl_fixed_t x, wl_fixed_t y,
                     struct wl_data_offer *o) { offer_drop(o); }
static void dd_leave(void *d, struct wl_data_device *dd) {}
static void dd_motion(void *d, struct wl_data_device *dd, uint32_t time, wl_fixed_t x, wl_fixed_t y) {}
static void dd_drop(void *d, struct wl_data_device *dd) {}
static const struct wl_data_device_listener data_device_l = {
    .data_offer = dd_offer, .enter = dd_enter, .leave = dd_leave, .motion = dd_motion, .drop = dd_drop, .selection = dd_selection};

static void src_target(void *d, struct wl_data_source *s, const char *mime) {}
static void src_send(void *d, struct wl_data_source *s, const char *mime, int32_t fd)
{
    struct source *c = d;
    int hint = !strcmp(mime, MIME_SECRET);
    /* Whoever pastes may read slowly, and the windows do not wait for it. */
    if (!fork()) {
        const char *p = hint ? "secret" : c->text;
        size_t left = hint ? 6 : c->n;
        ssize_t n;
        while (left && (n = write(fd, p, left)) > 0) p += n, left -= n;
        _exit(0);
    }
    close(fd);
}
static void src_cancelled(void *d, struct wl_data_source *s)
{
    if (src == d) src = NULL;
    wl_data_source_destroy(s);
    free(d);
}
static const struct wl_data_source_listener src_l = {.target = src_target, .send = src_send, .cancelled = src_cancelled};
/* Android's clipboard to Arch. What an app copies with no window in front stays in Android. */
static void clip_take(const uint8_t *text_, size_t n, int secret)
{
    clip_last.n = 0;
    bytes_add(&clip_last, text_, n);
    struct source *c = keyed && data_device ? malloc(sizeof *c + n) : NULL;
    if (!c) return;
    memcpy(c->text, text_, n);
    c->n = n;
    c->secret = secret;
    c->s = wl_data_device_manager_create_data_source(data_manager);
    wl_data_source_add_listener(c->s, &src_l, c);
    wl_data_source_offer(c->s, MIME_TEXT);
    wl_data_source_offer(c->s, "UTF8_STRING");
    wl_data_source_offer(c->s, "text/plain");
    wl_data_source_offer(c->s, mime_ours());
    if (secret) wl_data_source_offer(c->s, MIME_SECRET);
    wl_data_device_set_selection(data_device, c->s, input_serial);
    src = c;
}
/* The end of the program. A Wayland clipboard goes with its program, and here
 * that is the last window: wl-copy (wl-clipboard) keeps what was copied. */
static void leave(void)
{
    int fd = src && !src->secret ? memfd_create("clipboard", MFD_CLOEXEC) : -1;
    if (fd >= 0 && write(fd, src->text, src->n) == (ssize_t)src->n && !lseek(fd, 0, SEEK_SET) && !fork()) {
        dup2(fd, 0);
        signal(SIGCHLD, SIG_DFL);
        execlp("wl-copy", "wl-copy", "-t", "text/plain", (char *)NULL);
        _exit(0);
    }
    exit(0);
}

static void from_android(char what, const uint8_t *m, size_t n)
{
    if (what == 'F' && n >= 6) {
        field.slot = m[0];
        field.flags = m[1];
        field.type = rd32(m + 2);
        text_sync(1);
    } else if (what == 'C' && n > 1) {
        clip_take(m + 1, n - 1, m[0]);
    }
}

/* ---- keys ---- */

static struct xkb_context *xkb;
static struct xkb_state *keys;
/* Where a key that is down went: its release goes to the same place. */
enum { NOWHERE, DISPLAY_KEY, FIELD_KEY };
#define KEYS 768
static struct { uint8_t to; uint16_t code; } held[KEYS];
static int repeat_rate = 25, repeat_delay = 600, repeat_n; /* the compositor tells */
static uint32_t repeat_key;
static int64_t repeat_at;

static void send_key(int to, int action, int code, int repeat, int meta)
{
    uint8_t m[KEY_LEN];
    if (to == DISPLAY_KEY) {
        key_msg(m, action, code, repeat, meta);
        send_input(keyed, action == 0, m, sizeof m);
    } else if (to == FIELD_KEY) {
        m[0] = action;
        be(m + 1, code, 4);
        be(m + 5, repeat, 4);
        be(m + 9, meta, 4);
        ime_send('K', keyed->id, m, 13);
    }
}
static void press_key(uint32_t key, int repeat)
{
    struct stroke s = stroke_of(keys, key + 8);
    int to = in_field(keyed) ? FIELD_KEY : DISPLAY_KEY;
    if (s.text[0] && (to == FIELD_KEY || !s.code)) {
        type_text(keyed, s.text);
        return;
    }
    if (!s.code || (to == FIELD_KEY && is_modifier(s.code))) return;
    held[key].to = to;
    held[key].code = s.code;
    send_key(to, 0, s.code, repeat, s.meta);
}
static void release_key(uint32_t key)
{
    int to = held[key].to;
    held[key].to = NOWHERE;
    if (to) send_key(to, 1, held[key].code, 0, stroke_of(keys, key + 8).meta);
}
static void key_repeat(void)
{
    if (!keyed || repeat_rate <= 0) { repeat_at = 0; return; }
    press_key(repeat_key, ++repeat_n);
    repeat_at = now_ms() + (repeat_rate < 1000 ? 1000 / repeat_rate : 1);
}
static void no_keys(void)
{
    for (uint32_t k = 0; keyed && keys && k < KEYS; k++)
        if (held[k].to) release_key(k);
    repeat_at = 0;
    keyed = NULL;
}

/* The keymap is needed: on-screen keyboards' virtual ones have key codes of their own. */
static void k_keymap(void *d, struct wl_keyboard *k, uint32_t format, int32_t fd, uint32_t size)
{
    struct xkb_keymap *map = NULL;
    char *s = format == WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1 ? mmap(NULL, size, PROT_READ, MAP_PRIVATE, fd, 0) : MAP_FAILED;
    close(fd);
    if (!xkb) xkb = xkb_context_new(XKB_CONTEXT_NO_FLAGS);
    if (s != MAP_FAILED) {
        if (xkb) map = xkb_keymap_new_from_buffer(xkb, s, strnlen(s, size), XKB_KEYMAP_FORMAT_TEXT_V1, 0);
        munmap(s, size);
    }
    xkb_state_unref(keys);
    keys = map ? xkb_state_new(map) : NULL;
    xkb_keymap_unref(map); /* the state has it */
    repeat_at = 0;
}
static void k_enter(void *d, struct wl_keyboard *k, uint32_t serial, struct wl_surface *s, struct wl_array *down)
{
    keyed = win_of(s);
    input_serial = serial;
    if (!keyed) return;
    /* Android's focus follows a touch or a key for the display, not Arch's focus; its
     * keyboard is with the window in front there. A key that means nothing does it. */
    static uint32_t front; /* asked for before, and nothing says otherwise */
    if (front != keyed->id || (ime_fd >= 0 && field.slot != keyed->id)) {
        uint8_t m[2 * KEY_LEN];
        key_msg(m, 0, KEYCODE_UNKNOWN, 0, 0);
        key_msg(m + KEY_LEN, 1, KEYCODE_UNKNOWN, 0, 0);
        send_input(keyed, 1, m, sizeof m);
        front = keyed->input_fd >= 0 ? keyed->id : 0;
    }
    clip_fetch();
}
static void k_leave(void *d, struct wl_keyboard *k, uint32_t serial, struct wl_surface *s) { no_keys(); }
static void k_key(void *d, struct wl_keyboard *k, uint32_t serial, uint32_t time, uint32_t key, uint32_t state)
{
    const xkb_keysym_t *sym;
    int down = state == WL_KEYBOARD_KEY_STATE_PRESSED;
    input_serial = serial;
    if (!keys || !keyed || !keyed->used || key >= KEYS) return;
    struct xkb_keymap *map = xkb_state_get_keymap(keys);
    if (xkb_keymap_key_get_syms_by_level(map, key + 8, 0, 0, &sym) == 1 && *sym == XKB_KEY_Escape) {
        send_key(DISPLAY_KEY, !down, KEYCODE_BACK, 0, 0);
        if (down) return;
        /* Back on its first screen ends an app: then the window goes too. */
        char line[32];
        snprintf(line, sizeof line, "left %u\n", keyed->id);
        int fd = ask_send(line);
        if (fd >= 0) close(fd);
        return;
    }
    if (!down) {
        if (key == repeat_key) repeat_at = 0;
        release_key(key);
        return;
    }
    press_key(key, 0);
    if (repeat_rate <= 0 || !xkb_keymap_key_repeats(map, key + 8)) return;
    repeat_key = key;
    repeat_n = 0;
    repeat_at = now_ms() + repeat_delay;
}
static void k_mods(void *d, struct wl_keyboard *k, uint32_t serial, uint32_t down, uint32_t latched, uint32_t locked, uint32_t group)
{
    if (keys) xkb_state_update_mask(keys, down, latched, locked, 0, 0, group);
}
static void k_repeat(void *d, struct wl_keyboard *k, int32_t rate, int32_t delay)
{
    repeat_rate = rate;
    repeat_delay = delay;
}
static const struct wl_keyboard_listener keyboard_l = {
    .keymap = k_keymap, .enter = k_enter, .leave = k_leave, .key = k_key, .modifiers = k_mods, .repeat_info = k_repeat};
