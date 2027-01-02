"""The socket between eidolon-composer and eidolon-android-window, without Android:
window_link.h (the composer's end) is built for this machine and talks to a stand-in window."""
import array
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINK = ROOT / "packages/eidolon-android/composer/window_link.h"
WINDOW = ROOT / "packages/eidolon-android-window/eidolon-android-window.c"

# Reads lines "VALUE" on stdin and sends a 4x2 frame, rows of 6 pixels, filled with VALUE.
SENDER = r"""
#include <stdio.h>
#include <sys/mman.h>
#define LOG(...) (fprintf(stderr, __VA_ARGS__), fputc('\n', stderr))
#define ERR(...) LOG(__VA_ARGS__)
#include "window_link.h"
int main(int argc, char** argv) {
    static Window* w = new Window(argv[1]);
    unsigned v;
    while (scanf("%u", &v) == 1) {
        uint32_t px[12];
        for (auto& p : px) p = v;
        int fd = memfd_create("frame", 0);
        if (write(fd, px, sizeof px) != sizeof px) return 1;
        w->send(0, Frame{4, 2, 6, {fd}, {7, 8, 9}});
        printf("sent %u\n", v);
        fflush(stdout);
    }
    usleep(200000);
    _exit(0);
}
"""
HEAD = struct.Struct("=7IiII")


def take(conn):
    data, anc, _, _ = conn.recvmsg(4096, socket.CMSG_SPACE(32))
    fds = array.array("i")
    for level, kind, raw in anc:
        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
            fds.frombytes(raw)
    f = HEAD.unpack_from(data)
    px = os.pread(fds[0], 48, 0)
    for fd in fds:
        os.close(fd)
    return {"magic": f[0], "version": f[1], "seq": f[2], "size": f[4:6], "stride": f[6],
            "ints": struct.unpack_from("=3i", data, HEAD.size), "value": struct.unpack("=12I", px)[0]}


@unittest.skipUnless(shutil.which("gcc") and Path("/usr/include/xkbcommon/xkbcommon.h").exists(), "no C compiler or xkbcommon")
class MessageTests(unittest.TestCase):
    def out(self, main):
        with tempfile.TemporaryDirectory() as tmp:
            c = Path(tmp) / "t.c"
            c.write_text('#include <stdio.h>\n#include "android_input.h"\nint main(void) {' + main + "return 0; }")
            subprocess.run(["gcc", "-Wno-unused-function", f"-I{WINDOW.parent}", "-o", f"{tmp}/t", str(c), "-lxkbcommon"], check=True)
            return subprocess.run([f"{tmp}/t"], capture_output=True, check=True).stdout

    def test_scrcpy_event_bytes(self):
        out = self.out("""uint8_t m[TOUCH_LEN]; touch_msg(m, 0, 3, 540, 800, 1080, 2400); fwrite(m, 1, TOUCH_LEN, stdout);
                  key_msg(m, 1, KEYCODE_BACK, 2, META_CTRL); fwrite(m, 1, KEY_LEN, stdout);
                  scroll_msg(m, 1, 2, 1080, 2400, 0.5, -40); fwrite(m, 1, SCROLL_LEN, stdout);""")
        self.assertEqual(out, struct.pack(">BBqiiHHHii", 2, 0, 3, 540, 800, 1080, 2400, 0xFFFF, 0, 0)
                         + struct.pack(">BBiii", 0, 1, 4, 2, 0x3000)
                         + struct.pack(">BiiHHhhi", 3, 1, 2, 1080, 2400, 1024, -32768, 0))

    def test_what_a_key_means(self):
        """Evdev numbers 46 (c), 2 (1), 71 (keypad 7), 28 (Enter), 16 (q); layouts us, ru."""
        out = self.out("""
            struct xkb_context *x = xkb_context_new(0);
            struct xkb_rule_names names = {.layout = "us,ru"};
            struct xkb_keymap *k = xkb_keymap_new_from_names(x, &names, 0);
            if (!k) return 1;
            struct xkb_state *s = xkb_state_new(k);
            unsigned ctrl = 1 << xkb_keymap_mod_get_index(k, "Control"), num = 1 << xkb_keymap_mod_get_index(k, "Mod2");
            struct { int key; unsigned mods, group; } t[] = {
                {46, 0, 0}, {46, 1, 0}, {46, 0, 1}, {46, ctrl, 1}, {2, 1, 0}, {71, 0, 0}, {71, num, 0}, {28, 0, 1}, {16, 1, 1}};
            for (unsigned i = 0; i < sizeof t / sizeof *t; i++) {
                xkb_state_update_mask(s, t[i].mods, 0, 0, 0, 0, t[i].group);
                struct stroke r = stroke_of(s, t[i].key + 8);
                printf("%s %d %x\\n", *r.text ? r.text : "-", r.code, r.meta);
            }""").decode()
        self.assertEqual(out.splitlines(), ["c 31 0", "C 31 41", "с 31 0", "- 31 3000", "! 8 41", "- 122 0", "7 151 0", "- 66 0", "Й 45 41"])

    def test_kinds_of_fields(self):
        kinds = {0: "13 0", 0x1: "0 3", 0x24001: "0 207", 0x80001: "0 0", 0x81: "8 c0", 0x91: "8 80", 0x2: "3 0", 0x12: "9 c0",
                 0x3: "4 0", 0x4: "12 0", 0x21: "6 3", 0x11: "5 3"}
        out = self.out('unsigned t[] = {%s}; for (int i = 0; i < %d; i++) printf("%%u %%x\\n", purpose_of(t[i]), hints_of(t[i], 0));'
                       % (",".join(map(str, kinds)), len(kinds)))
        self.assertEqual(out.decode().splitlines(), list(kinds.values()))


@unittest.skipUnless(shutil.which("gcc") and shutil.which("wayland-scanner")
                     and Path("/usr/share/wayland-protocols/stable").is_dir(), "no Wayland build tools")
class BuildTests(unittest.TestCase):
    def test_window_compiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            protocols = []
            for name in ("xdg-shell", "viewporter", "presentation-time", "linux-dmabuf", "text-input"):
                v = {"linux-dmabuf": "-v1", "text-input": "-unstable-v3"}.get(name, "")
                xml = f"/usr/share/wayland-protocols/{'unstable' if name == 'text-input' else 'stable'}/{name}/{name}{v}.xml"
                subprocess.run(["wayland-scanner", "client-header", xml, f"{tmp}/{name}{v}-client-protocol.h"], check=True)
                subprocess.run(["wayland-scanner", "private-code", xml, f"{tmp}/{name}.c"], check=True)
                protocols.append(f"{tmp}/{name}.c")
            r = subprocess.run(["gcc", "-Wall", "-Werror=implicit-function-declaration", f"-I{tmp}", "-o", f"{tmp}/w",
                                str(WINDOW), *protocols, "-lwayland-client", "-lxkbcommon"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


@unittest.skipUnless(shutil.which("gcc"), "no C compiler")
class ResizeTests(unittest.TestCase):
    def test_android_takes_the_windows_shape(self):
        src = WINDOW.read_text()
        code = src[src.index("static void android_size"):src.index("/* Where Android's lw x lh")]
        main = """int main(void) { int w, h;
            int t[][2] = {{470, 998}, {998, 470}, {500, 500}, {100, 900}};
            for (int i = 0; i < 4; i++) { android_size(t[i][0], t[i][1], 1080, 2400, &w, &h); printf("%dx%d ", w, h); }
            return 0; }"""
        with tempfile.TemporaryDirectory() as tmp:
            c = Path(tmp) / "t.c"
            c.write_text("#include <stdint.h>\n#include <stdio.h>\n" + code + main)
            subprocess.run(["gcc", "-o", str(c.with_suffix("")), str(c)], check=True)
            out = subprocess.run([str(c.with_suffix(""))], capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.split(), ["1080x2293", "2293x1080", "1080x1080", "1080x2400"])


class VsyncTests(unittest.TestCase):
    def test_vsync_locks_to_the_panel(self):
        main = '''int main() { int64_t n = 8333, t = 100000;
            // the panel's own rate, 5 us off the grid; then 60 Hz; then unknown
            printf("%ld ", long(next_vsync(t, n, 3, 8338, 0)));
            printf("%ld %ld ", long(next_vsync(t, n, 108433, 16667, 0)), long(next_vsync(t, n, 116666, 16667, 0)));
            printf("%ld %ld", long(next_vsync(t, n, 0, 0, 0)), long(next_vsync(t, n, 0, 0, 900000))); }'''
        with tempfile.TemporaryDirectory() as tmp:
            c = Path(tmp) / "t.cpp"
            c.write_text('#include <stdio.h>\n#define LOG(...)\n#define ERR(...)\n#include "window_link.h"\n' + main)
            subprocess.run(["g++", "-std=c++17", "-pthread", f"-I{LINK.parent}", "-o", f"{tmp}/t", str(c)], check=True)
            out = subprocess.run([f"{tmp}/t"], capture_output=True, text=True, check=True).stdout.split()
        # 13 * 8338 = 108397 (+3); 108433 is the panel's; 116666 - 16667 is too far off: kept
        self.assertEqual(out, ["108397", "108433", "108333", "108333", "900000"])


# Stand-ins for Android's properties and callbacks around the composer's own loop.
PROPERTIES = r"""
#pragma once
#include <condition_variable>
#include <mutex>
#include <string>
#include <stdint.h>
#include <string.h>
#define PROP_VALUE_MAX 92
struct prop_info { uint32_t serial = 0; std::string v; };
inline std::mutex pm; inline std::condition_variable pc;
inline prop_info displays; inline uint32_t all = 7; inline bool exists = false; inline int waits = 0;
inline const prop_info* __system_property_find(const char*) { std::lock_guard l(pm); return exists ? &displays : nullptr; }
inline int __system_property_get(const char*, char* o) { std::lock_guard l(pm); strcpy(o, displays.v.c_str()); return 0; }
inline bool __system_property_wait(const prop_info* p, uint32_t old, uint32_t* out, const timespec* t) {
    std::unique_lock l(pm); waits++;
    const uint32_t& s = p ? p->serial : all;
    if (!pc.wait_for(l, std::chrono::seconds(t->tv_sec), [&] { return s != old; })) return false;
    *out = s; return true;
}
inline void setprop(const char* v) { { std::lock_guard l(pm); displays.v = v; displays.serial += 2; all++; exists = true; } pc.notify_all(); }
"""
LOOP = r"""
#include <atomic>
#include <chrono>
#include <map>
#include <memory>
#include <thread>
#include <vector>
#include <stdio.h>
#include <stdlib.h>
#define LOG(...)
#define ERR(...)
#include "property_watch.h"
#include "window_link.h"
namespace gc { enum class DisplayHotplugEvent { CONNECTED, DISCONNECTED }; }
namespace c3 { struct IComposerCallback {
    std::atomic<int> ticks{0}, plugs{0}, unplugs{0};
    void onVsync(int64_t, int64_t, int32_t) { ticks++; }
    void onHotplugEvent(int64_t, gc::DisplayHotplugEvent e) { (e == gc::DisplayHotplugEvent::CONNECTED ? plugs : unplugs)++; }
}; }
struct Display { int32_t width, height, dpi; uint32_t stride; std::map<int, int> a, b; int c; int d; bool vsync; };
struct FakeWindow { void panel(int64_t* a, int64_t* p) { *a = *p = 0; } void forget(uint32_t) {} };
struct Client {
    Client() { displays_[0] = {}; vsync_ = std::thread([this] { vsyncLoop(); }); }
    ~Client() DESTRUCTOR
    LOOK
    static constexpr int32_t kVsync = 8333333;
    Display* find(int64_t d) { auto it = displays_.find(d); return it == displays_.end() ? nullptr : &it->second; }
    void ticks(bool on) { { std::lock_guard<std::mutex> l(mu_); displays_[0].vsync = on; } wake_.notify_one(); }
    BODY
    static constexpr int kDisplays = 8;
    std::mutex mu_; std::condition_variable wake_; std::map<int64_t, Display> displays_;
    std::shared_ptr<c3::IComposerCallback> cb_; std::thread vsync_; bool look_ = false; std::atomic<bool> stop_{false};
    FakeWindow window_;
};
int main() {
    auto nap = [](int ms) { std::this_thread::sleep_for(std::chrono::milliseconds(ms)); };
    auto cb = std::make_shared<c3::IComposerCallback>();
    auto* c = new Client;
    std::thread([&] { watch_property("eidolon.displays", [&] { c->look(); }); }).detach();
    setprop("2"); nap(100);
    printf("%d ", int(cb->plugs));                  // nobody to tell yet
    { std::lock_guard<std::mutex> l(c->mu_); c->cb_ = cb; } c->look(); nap(50);
    printf("%d ", int(cb->plugs));                  // the callback came: told of display 1
    setprop("6"); nap(50); printf("%d ", int(cb->plugs));
    int before = waits; nap(400); printf("%d ", waits - before);   // nothing happens: nobody wakes
    c->ticks(true); nap(200); setprop("4"); nap(50);
    printf("%d %d ", cb->ticks > 10, int(cb->unplugs));            // ticks go on, and a window that closes meanwhile
    c->ticks(false); nap(50); int t = cb->ticks; nap(100); printf("%d ", cb->ticks - t);
    { std::lock_guard<std::mutex> l(c->mu_); } delete c; printf("end"); fflush(stdout); _exit(0);
}
"""


@unittest.skipUnless(shutil.which("g++"), "no C++ compiler")
class WindowsComeAndGoTests(unittest.TestCase):
    def test_the_composer_sleeps_until_a_window_comes_or_goes(self):
        src = (LINK.parent / "eidolon-composer.cpp").read_text()
        def cut(a, b):
            i = src.index(a)
            return src[i:src.index(b, i)]
        code = LOOP.replace("DESTRUCTOR", cut("~Client() override {", "    // A window may have come").split("override ", 1)[1])
        code = code.replace("LOOK", cut("void look() {", "    ScopedAStatus registerCallback"))
        code = code.replace("BODY", cut("void vsyncLoop() {", "    static constexpr int kDisplays"))
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "sys").mkdir()
            (Path(tmp) / "sys/system_properties.h").write_text(PROPERTIES)
            (Path(tmp) / "t.cpp").write_text(code)
            subprocess.run(["g++", "-std=c++17", "-Wall", "-pthread", f"-I{tmp}", f"-I{LINK.parent}", "-o", f"{tmp}/t", f"{tmp}/t.cpp"], check=True)
            out = subprocess.run([f"{tmp}/t"], capture_output=True, text=True, timeout=20).stdout
        self.assertEqual(out, "0 1 2 0 1 1 0 end")


class CtlTests(unittest.TestCase):
    def ask(self, line):
        with tempfile.TemporaryDirectory() as tmp:
            mini = Path(tmp) / "mini"
            mini.write_text('#!/bin/sh\necho "$@" >> "$0.log"\n')
            mini.chmod(0o755)
            r = subprocess.run(["sh", str(ROOT / "packages/eidolon-android/eidolon-android-ctl")], input=line + "\n",
                               capture_output=True, text=True, env={"EIDOLON_ANDROID_MINI": str(mini), "PATH": "/usr/bin:/bin"})
            log = Path(tmp) / "mini.log"
            return r.stdout.strip(), log.read_text().replace("status apps\n", "").strip() if log.exists() else ""

    def test_open_starts_the_apps_level_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in (("mini", '[ "$1" != status ] || exit 3'), ("systemctl", ":")):
                f = Path(tmp) / name
                f.write_text(f'#!/bin/sh\necho {name} "$@" >> {tmp}/log\n{body}\n')
                f.chmod(0o755)
            subprocess.run(["sh", str(ROOT / "packages/eidolon-android/eidolon-android-ctl")], input="open a.b\n", text=True,
                           capture_output=True, env={"EIDOLON_ANDROID_MINI": f"{tmp}/mini", "PATH": f"{tmp}:/usr/bin:/bin"})
            self.assertEqual((Path(tmp) / "log").read_text().splitlines(),
                             ["mini status apps", "systemctl start eidolon-android-apps", "mini open a.b"])

    def test_install_takes_exactly_the_bytes_it_was_told(self):
        with tempfile.TemporaryDirectory() as tmp:
            mini = Path(tmp) / "mini"
            mini.write_text(f'#!/bin/sh\n[ "$1" != install ] || cat "$2" >> {tmp}/got\n')
            mini.chmod(0o755)
            env = {"EIDOLON_ANDROID_MINI": str(mini), "EIDOLON_ANDROID_TMP": tmp, "PATH": "/usr/bin:/bin"}
            ctl = ["sh", str(ROOT / "packages/eidolon-android/eidolon-android-ctl")]
            for data, answer in ((b"install 4\nPK\x00\n", b"ok"), (b"install 9\nshort", b"error"),
                                 (b"install /etc/shadow\n", b"error"), (b"install 9999999999\n", b"error")):
                self.assertEqual(subprocess.run(ctl, input=data, capture_output=True, env=env).stdout.strip(), answer, data)
            self.assertEqual((Path(tmp) / "got").read_bytes(), b"PK\x00\n")
            self.assertEqual(list(Path(tmp).glob("eidolon-apk.*")), [])

    def test_notifications_reach_the_desktop(self):
        s = (ROOT / "packages/eidolon-android/eidolon-android-mini").read_text()
        dump = """    NotificationRecord(0x1: pkg=a.b user=U id=1 tag=null key=0|a.b|1|null|10: Notification(flags=AUTO_CANCEL))
                android.title=String (Hi (you))
                android.text=SpannableString (1 < 2 & more)
    NotificationRecord(0x2: pkg=a.b user=U id=2 tag=null key=0|a.b|2|null|10: Notification(flags=ONGOING_EVENT))
                android.title=String (Downloading)
"""
        with tempfile.TemporaryDirectory() as tmp:
            code = s[:s.rindex('case "${1:-}" in')] + f"""W={tmp}; inside() {{ printf %s "$DUMP"; }}
session() {{ echo "$@" >> {tmp}/sent; }}
for n in 1 1 2; do show_note "0|a.b|$n|null|10"; wait; done"""
            r = subprocess.run(["sh", "-c", code], capture_output=True, text=True, env={"DUMP": dump, "PATH": "/usr/bin:/bin"})
            self.assertEqual(r.returncode, 0, r.stderr)
            sent = (Path(tmp) / "sent").read_text().splitlines()
        self.assertEqual(sent, ["notify-send -a a.b -i android -A default=Open -- Hi (you) 1 &lt; 2 &amp; more"])

    def test_status_fails_when_not_running(self):
        s = (ROOT / "packages/eidolon-android/eidolon-android-mini").read_text()
        r = subprocess.run(["sh", "-c", s[:s.rindex('case "${1:-}" in')] + "running() { false; }; status"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 3, r.stderr)

    def test_back_closes_only_a_window_without_its_app(self):
        s = (ROOT / "packages/eidolon-android/eidolon-android-mini").read_text()
        code = s[:s.rindex('case "${1:-}" in')] + "display_id() { echo 2; }; inside() { echo \"$TASKS\"; }; close_app() { echo closed $1; }; left_app 1"
        for tasks, out in (("RootTask id=1 displayId=0 userId=0", "closed 1"), ("RootTask id=9 displayId=2 userId=0", ""), ("", "")):
            r = subprocess.run(["sh", "-c", code], capture_output=True, text=True,
                               env={"PATH": "/usr/bin:/bin", "TASKS": tasks, "EIDOLON_ANDROID_LEFT_WAIT": "0"})
            self.assertEqual(r.stdout.strip(), out, r.stderr)

    def test_plug_tells_the_window_which_app_a_display_holds(self):
        s = (ROOT / "packages/eidolon-android/eidolon-android-mini").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "slots").write_text("1 com.example.app\n")
            (Path(tmp) / "sock").mkdir()
            code = s[:s.rindex('case "${1:-}" in')] + f"W={tmp}; inside() {{ :; }}; plug"
            subprocess.run(["sh", "-c", code], check=True, env={"PATH": "/usr/bin:/bin", "EIDOLON_ANDROID_SOCK": f"{tmp}/sock"})
            self.assertEqual((Path(tmp) / "sock/slots").read_text(), "1 com.example.app\n")

    def keyboard(self, tmp, uid="10123", ok="true"):
        s = (ROOT / "packages/eidolon-android/eidolon-android-mini").read_text()
        (Path(tmp) / "sock").mkdir(exist_ok=True)
        code = s[:s.rindex('case "${1:-}" in')] + f"""W={tmp}
inside() {{ echo "$*" >> {tmp}/log; case "$*" in *"list packages"*) echo "package:org.eidolon.input uid:{uid}" ;; *) {ok} ;; esac; }}
keyboard; keyboard; keyboard_here 2 17; keyboard_here 2 18; echo done"""
        r = subprocess.run(["sh", "-c", code], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "EIDOLON_ANDROID_SOCK": f"{tmp}/sock"})
        self.assertEqual(r.stdout, "done\n", r.stderr)
        log = Path(tmp) / "log"
        return [l for l in log.read_text().splitlines() if l.startswith("/") or "ImeHere" in l] if log.exists() else []

    def test_arch_is_androids_keyboard(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.keyboard(tmp), [])  # LINUX_KEYBOARD=0, or no apk
            (Path(tmp) / "input.apk").touch()
            log = self.keyboard(tmp)
            self.assertEqual([l.split()[1] for l in log[:3]], ["package", "input_method", "input_method"])
            self.assertIn("set org.eidolon.input/.InputService", log[2])
            self.assertEqual(len([l for l in log if "ImeHere" in l]), 1)  # once for a window
            self.assertTrue(log[-1].endswith(" 17"), log)
            self.assertEqual((Path(tmp) / "sock/ime").read_text(), "10123\n")
            self.assertEqual((Path(tmp) / "sock/ime").stat().st_mode & 0o777, 0o644)

    def test_android_starts_also_without_the_keyboard(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "input.apk").touch()
            self.keyboard(tmp, ok="false")
            self.assertFalse((Path(tmp) / "ime").exists())

    def test_only_open_and_size(self):
        self.assertEqual(self.ask("open com.example.app"), ("ok", "open com.example.app"))
        self.assertEqual(self.ask("size 1 1080 2293"), ("ok", "size 1 1080 2293"))
        self.assertEqual(self.ask("close 2"), ("ok", "close 2"))
        self.assertEqual(self.ask("left 2"), ("ok", "left 2"))
        self.assertEqual(self.ask("settings"), ("ok", "settings"))
        self.assertEqual(self.ask("set screen 1440x3168"), ("ok", "set screen 1440x3168"))
        self.assertEqual(self.ask("set dpi default"), ("ok", "set dpi default"))
        self.assertEqual(self.ask("restart apps"), ("ok", "restart apps"))
        for bad in ("settings x", "set HALS x", "set dpi", "set dpi 1 2", "set theme $(id)", "set theme a;b", "set theme ../../etc/x", "restart", "restart sshd", "restart apps container"):
            self.assertEqual(self.ask(bad), ("error", ""), bad)
        for bad in ("left 0", "left 1 2", "stop", "exec /system/bin/sh", "open -x", "open a;reboot", "open a b", "size 1 1 1", "size 1080 2293", "close 0", "close 1 2", "close $(id)",
                    "size 1", "size 1 1080 2000 3", "size $(id) 500 500", "size 8 500 500", "install /etc/passwd"):
            self.assertEqual(self.ask(bad), ("error", ""), bad)


@unittest.skipUnless(shutil.which("g++"), "no C++ compiler")
class WindowLinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        (cls.tmp / "sender.cpp").write_text(SENDER)
        subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Wno-unused-parameter", "-Werror", "-pthread",
                        "-I", str(LINK.parent), "-o", str(cls.tmp / "sender"), str(cls.tmp / "sender.cpp")], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def setUp(self):
        self.path = self.tmp / "display"
        self.path.unlink(missing_ok=True)
        self.p = subprocess.Popen([str(self.tmp / "sender"), str(self.path)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def tearDown(self):
        self.p.kill()
        self.p.communicate()

    def listen(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        s.settimeout(5)
        s.bind(str(self.path))
        s.listen(1)
        self.addCleanup(s.close)
        return s

    def accept(self, s):
        c, _ = s.accept()
        c.settimeout(5)
        self.addCleanup(c.close)
        return c

    def send(self, value):
        self.p.stdin.write(f"{value}\n")
        self.p.stdin.flush()

    def sent(self):
        return self.p.stdout.readline().strip()

    def test_a_window_that_opens_late_gets_the_last_frame(self):
        for v in (1, 2):
            self.send(v)
            self.assertEqual(self.sent(), f"sent {v}")  # nobody listens: not held up
        c = self.accept(self.listen())
        f = take(c)
        self.assertEqual((f["value"], f["size"], f["stride"], f["ints"]), (2, (4, 2), 6, (7, 8, 9)))
        c.sendall(struct.pack("=I", f["seq"]))

    def test_the_composer_waits_for_the_answer_to_this_frame(self):
        c = self.accept(self.listen())
        self.send(1)
        first = take(c)
        self.assertEqual(self.sent(), "sent 1")  # gave up after 200 ms
        self.send(2)
        second = take(c)
        self.assertEqual(second["seq"], first["seq"] + 1)
        # The late answer to frame 1 does not count for frame 2.
        c.sendall(struct.pack("=I", first["seq"]))
        c.sendall(struct.pack("=I", second["seq"]))
        self.assertEqual(self.sent(), "sent 2")
        self.send(3)
        self.assertEqual(take(c)["value"], 3)

    def test_a_new_window_after_the_old_one_went(self):
        s = self.listen()
        c = self.accept(s)
        self.send(5)
        c.sendall(struct.pack("=I", take(c)["seq"]))
        self.assertEqual(self.sent(), "sent 5")
        c.close()
        self.send(6)  # finds the socket closed
        self.sent()
        self.assertEqual(take(self.accept(s))["value"], 6)


class ProtocolTests(unittest.TestCase):
    def test_both_ends_name_the_same_protocol(self):
        link, window = LINK.read_text(), WINDOW.read_text()
        self.assertIn("kMagic = 0x57444945, kWireVersion = 2;", link)
        self.assertIn("#define WIRE_MAGIC 0x57444945", window)
        self.assertIn("#define WIRE_VERSION 2\n", window)


if __name__ == "__main__":
    unittest.main()
