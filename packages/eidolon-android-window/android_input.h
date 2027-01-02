/*
 * What eidolon-android-window sends into Android, without Wayland or sockets:
 * the messages of scrcpy-server (events of a display: touch, keys, scroll) and
 * those of eidolon-input.apk (a text field and the clipboard), Android's key
 * codes, and Android's kinds of fields in text-input-v3's words.
 */
#pragma once
#include <stdint.h>
#include <string.h>
#include <xkbcommon/xkbcommon.h>

static void be(uint8_t *p, uint64_t v, int n)
{
    while (n--) { p[n] = v; v >>= 8; }
}
static uint32_t rd32(const uint8_t *p) { return (uint32_t)p[0] << 24 | p[1] << 16 | p[2] << 8 | p[3]; }

/* scrcpy's INJECT_TOUCH_EVENT, big endian: type, action, pointer id (8), x, y,
 * screen width and height, pressure, action button, buttons. */
#define TOUCH_LEN 32
static void touch_msg(uint8_t *m, int action, int64_t id, int x, int y, int w, int h)
{
    memset(m, 0, TOUCH_LEN);
    m[0] = 2;
    m[1] = action; /* 0 down, 1 up, 2 move */
    be(m + 2, id, 8);
    be(m + 10, x, 4);
    be(m + 14, y, 4);
    be(m + 18, w, 2);
    be(m + 20, h, 2);
    be(m + 22, action == 1 ? 0 : 0xffff, 2);
}

/* scrcpy's INJECT_KEYCODE: type, action, keycode (4), repeat (4), meta state (4). */
#define KEY_LEN 14
#define KEYCODE_UNKNOWN 0
#define KEYCODE_BACK 4
static void key_msg(uint8_t *m, int action, int keycode, int repeat, int meta)
{
    memset(m, 0, KEY_LEN);
    m[1] = action; /* 0 down, 1 up */
    be(m + 2, keycode, 4);
    be(m + 6, repeat, 4);
    be(m + 10, meta, 4);
}

/* scrcpy's INJECT_SCROLL_EVENT: type, x, y, screen width and height, how far to
 * the right and up (16 bits each, 1/2048 of a step of a wheel), buttons. */
#define SCROLL_LEN 21
static void scroll_msg(uint8_t *m, int x, int y, int w, int h, double right, double up)
{
    double v[2] = {right * 2048, up * 2048};
    memset(m, 0, SCROLL_LEN);
    m[0] = 3;
    be(m + 1, x, 4);
    be(m + 5, y, 4);
    be(m + 9, w, 2);
    be(m + 11, h, 2);
    for (int i = 0; i < 2; i++) {
        double c = v[i] > 32767 ? 32767 : v[i] < -32768 ? -32768 : v[i];
        be(m + 13 + 2 * i, (uint16_t)(int16_t)c, 2);
    }
}

/*
 * The messages between the window and eidolon-input.apk (input/src in
 * packages/eidolon-android): a letter, the length of the rest (4 bytes, big
 * endian), the rest. To Android; the first byte is the window's number, except
 * for C and H:
 *   T text           typed
 *   P text           being composed, replaces what was before; empty: none
 *   E                what is being composed stays as it is
 *   D before after   delete around the cursor, in bytes of UTF-8 (4 each)
 *   K action code repeat meta   a key: 1, 4, 4, 4 bytes, as Android names them
 *   C secret text    Arch's clipboard
 *   H                the user put the keyboard away
 * From Android:
 *   F window flags type   the window with the focus; 1: in a text field, 2: the
 *                    app wants the keyboard, 4: nothing typed is to be learned;
 *                    type (4): the field's android:inputType. Sent again for a
 *                    tap in the field
 *   C secret text    Android's clipboard
 */
#define INPUT_HEAD 5
#define CLIP_MAX (1 << 18)
#define FIELD 1
#define WANTED 2
#define DISCREET 4

/* Android's key for a symbol, 0 none. Letters by their Latin symbol. */
static int android_key(xkb_keysym_t s)
{
    static const struct { uint32_t sym; int code; } keys[] = {
        {XKB_KEY_Return, 66}, {XKB_KEY_KP_Enter, 160}, {XKB_KEY_Tab, 61}, {XKB_KEY_ISO_Left_Tab, 61},
        {XKB_KEY_BackSpace, 67}, {XKB_KEY_Delete, 112}, {XKB_KEY_Insert, 124}, {XKB_KEY_Home, 122},
        {XKB_KEY_End, 123}, {XKB_KEY_Page_Up, 92}, {XKB_KEY_Page_Down, 93}, {XKB_KEY_Up, 19},
        {XKB_KEY_Down, 20}, {XKB_KEY_Left, 21}, {XKB_KEY_Right, 22}, {XKB_KEY_KP_Delete, 112},
        {XKB_KEY_KP_Insert, 124}, {XKB_KEY_KP_Home, 122}, {XKB_KEY_KP_End, 123}, {XKB_KEY_KP_Page_Up, 92},
        {XKB_KEY_KP_Page_Down, 93}, {XKB_KEY_KP_Up, 19}, {XKB_KEY_KP_Down, 20}, {XKB_KEY_KP_Left, 21},
        {XKB_KEY_KP_Right, 22}, {XKB_KEY_KP_Divide, 154}, {XKB_KEY_KP_Multiply, 155}, {XKB_KEY_KP_Subtract, 156},
        {XKB_KEY_KP_Add, 157}, {XKB_KEY_KP_Decimal, 158}, {XKB_KEY_space, 62}, {XKB_KEY_comma, 55},
        {XKB_KEY_period, 56}, {XKB_KEY_grave, 68}, {XKB_KEY_minus, 69}, {XKB_KEY_equal, 70},
        {XKB_KEY_bracketleft, 71}, {XKB_KEY_bracketright, 72}, {XKB_KEY_backslash, 73}, {XKB_KEY_semicolon, 74},
        {XKB_KEY_apostrophe, 75}, {XKB_KEY_slash, 76}, {XKB_KEY_Menu, 82}, {XKB_KEY_Alt_L, 57},
        {XKB_KEY_Alt_R, 58}, {XKB_KEY_Shift_L, 59}, {XKB_KEY_Shift_R, 60}, {XKB_KEY_Control_L, 113},
        {XKB_KEY_Control_R, 114}};
    if (s >= XKB_KEY_a && s <= XKB_KEY_z) return 29 + s - XKB_KEY_a;
    if (s >= XKB_KEY_A && s <= XKB_KEY_Z) return 29 + s - XKB_KEY_A;
    if (s >= XKB_KEY_0 && s <= XKB_KEY_9) return 7 + s - XKB_KEY_0;
    if (s >= XKB_KEY_KP_0 && s <= XKB_KEY_KP_9) return 144 + s - XKB_KEY_KP_0;
    if (s >= XKB_KEY_F1 && s <= XKB_KEY_F12) return 131 + s - XKB_KEY_F1;
    for (unsigned i = 0; i < sizeof keys / sizeof *keys; i++)
        if (keys[i].sym == s) return keys[i].code;
    return 0;
}
static int is_modifier(int code) { return (code >= 57 && code <= 60) || code == 113 || code == 114; }

/* What a key means in this state: its text (empty for none, and for a shortcut),
 * Android's code (0 none) and meta state. By the symbols, never by the number of
 * the key: on-screen keyboards bring keymaps with numbers of their own. */
#define META_SHIFT 0x41
#define META_ALT 0x12
#define META_CTRL 0x3000
struct stroke { char text[32]; int code, meta; };
static struct stroke stroke_of(struct xkb_state *state, xkb_keycode_t key)
{
    struct stroke s = {{0}, 0, 0};
    struct xkb_keymap *map = xkb_state_get_keymap(state);
    const xkb_keysym_t *sym;
    xkb_layout_index_t now = xkb_state_key_get_layout(state, key), n = xkb_keymap_num_layouts_for_key(map, key);
    struct { const char *name; int meta; } mods[] = {
        {XKB_MOD_NAME_SHIFT, META_SHIFT}, {XKB_MOD_NAME_ALT, META_ALT}, {XKB_MOD_NAME_CTRL, META_CTRL}};
    for (int i = 0; i < 3; i++)
        if (xkb_state_mod_name_is_active(state, mods[i].name, XKB_STATE_MODS_EFFECTIVE) > 0) s.meta |= mods[i].meta;
    /* Ctrl+C with the Russian layout on: the Latin letter on the same key. */
    for (xkb_layout_index_t i = 0; i <= n && !s.code; i++) {
        xkb_layout_index_t l = i ? i - 1 : now;
        if (l != XKB_LAYOUT_INVALID && xkb_keymap_key_get_syms_by_level(map, key, l, 0, &sym) == 1) s.code = android_key(*sym);
        if (!i && s.code && *sym >= XKB_KEY_A && *sym <= XKB_KEY_Z) s.meta |= META_SHIFT;
    }
    /* The number block: digits or arrows is a matter of Num Lock, so of the level. */
    xkb_keysym_t is = xkb_state_key_get_one_sym(state, key);
    if (is >= XKB_KEY_KP_Space && is <= XKB_KEY_KP_9 && android_key(is)) s.code = android_key(is);
    if (!(s.meta & (META_ALT | META_CTRL))) {
        int len = xkb_state_key_get_utf8(state, key, s.text, sizeof s.text);
        if (len <= 0 || len >= (int)sizeof s.text || (uint8_t)s.text[0] < ' ' || s.text[0] == 0x7f) s.text[0] = 0;
    }
    return s;
}

/* text-input-v3's content type of an android:inputType. */
static uint32_t purpose_of(uint32_t type)
{
    uint32_t kind = type & 0xf, of = type & 0xff0;
    switch (kind) {
    case 0: return 13; /* no text field, but the app wants a keyboard: a terminal */
    case 2: return of == 0x10 ? 9 /* pin */ : 3 /* number */;
    case 3: return 4; /* phone */
    case 4: return of == 0x10 ? 10 : of == 0x20 ? 11 : 12; /* date, time, datetime */
    default: break;
    }
    switch (of) {
    case 0x10: return 5; /* url */
    case 0x20: case 0xd0: return 6; /* email */
    case 0x60: return 7; /* name */
    case 0x80: case 0x90: case 0xe0: return 8; /* password */
    default: return 0;
    }
}
static uint32_t hints_of(uint32_t type, int discreet)
{
    uint32_t h = discreet ? 0x80 : 0, purpose = purpose_of(type);
    if (purpose == 8 || purpose == 9) return h | 0x80 | ((type & 0xff0) == 0x90 ? 0 : 0x40); /* sensitive, hidden */
    if ((type & 0xf) != 1) return h;
    if (!(type & 0x80000)) h |= 0x3; /* completion, spelling */
    if (type & 0x4000) h |= 0x4; /* a capital starts a sentence */
    if (type & 0x2000) h |= 0x20; /* every word */
    if (type & 0x1000) h |= 0x10; /* capitals only */
    if (type & 0x20000) h |= 0x200; /* more than one line */
    return h;
}
