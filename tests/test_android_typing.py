"""Typing, scrolling and the clipboard of eidolon-android-window, in a headless sway with Android's three
ends played here: eidolon-composer (one frame for each window), scrcpy-server and eidolon-input.apk.
Arch's side is real: wtype and wl-clipboard, and an input method and a pointer spoken on the wire below."""
import array
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "packages/eidolon-android-window"
PROTOCOLS = Path("/usr/share/wayland-protocols")
XML = {"xdg-shell": "stable/xdg-shell/xdg-shell.xml", "viewporter": "stable/viewporter/viewporter.xml",
       "presentation-time": "stable/presentation-time/presentation-time.xml",
       "linux-dmabuf-v1": "stable/linux-dmabuf/linux-dmabuf-v1.xml",
       "text-input-unstable-v3": "unstable/text-input/text-input-unstable-v3.xml"}
TOOLS = ("gcc", "wayland-scanner", "sway", "wtype", "wl-copy", "wl-paste")
FIELD, WANTED, DISCREET = 1, 2, 4
TEXT, SENTENCES, PASSWORD = 0x1, 0x4001, 0x81


def build(out: Path, *flags):
    code = []
    for name, xml in XML.items():
        subprocess.run(["wayland-scanner", "client-header", PROTOCOLS / xml, out / f"{name}-client-protocol.h"], check=True)
        subprocess.run(["wayland-scanner", "private-code", PROTOCOLS / xml, out / f"{name}.c"], check=True)
        code.append(out / f"{name}.c")
    subprocess.run(["gcc", "-g", "-Wall", *flags, f"-I{out}", f"-I{SRC}", "-o", out / "window", SRC / "eidolon-android-window.c", *code,
                    "-lwayland-client", "-lxkbcommon"], check=True)
    return out / "window"


class Wire:
    """As much of a Wayland client as the input method and the virtual pointer need."""

    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.connect(path)
        self.s.settimeout(0.05)
        self.last, self.buf, self.globals, self.events = 1, b"", {}, []
        self.registry = self.new()
        self.send(1, 1, self.registry)
        self.pump(0.3)
        for obj, op, body in self.events:
            if obj == self.registry and op == 0:
                name, n = struct.unpack_from("=II", body)
                iface = body[8:8 + n - 1].decode()
                self.globals[iface] = (name, struct.unpack_from("=I", body, 8 + (n + 3 & ~3))[0])
        self.events.clear()

    def new(self):
        self.last += 1
        return self.last

    def send(self, obj, op, *args):
        body = b""
        for a in args:
            if isinstance(a, str):
                raw = a.encode() + b"\0"
                body += struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)
            else:
                body += struct.pack("=i", int(a * 256)) if isinstance(a, float) else struct.pack("=I", a & 0xFFFFFFFF)
        self.s.sendall(struct.pack("=II", obj, (8 + len(body)) << 16 | op) + body)

    def bind(self, iface, version=1):
        i = self.new()
        self.send(self.registry, 0, self.globals[iface][0], iface, version, i)
        return i

    def pump(self, seconds=0.1):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                self.buf += self.s.recv(65536)
            except TimeoutError:
                pass
            while len(self.buf) >= 8:
                obj, head = struct.unpack_from("=II", self.buf)
                if len(self.buf) < head >> 16:
                    break
                self.events.append((obj, head & 0xFFFF, self.buf[8:head >> 16]))
                self.buf = self.buf[head >> 16:]


class InputMethod(Wire):
    """An on-screen keyboard without a screen (zwp_input_method_v2)."""

    def __init__(self, path):
        super().__init__(path)
        seat, manager = self.bind("wl_seat"), self.bind("zwp_input_method_manager_v2")
        self.im, self.serial, self.up, self.ups, self.content = self.new(), 0, False, 0, None
        self.send(manager, 0, seat, self.im)
        self.look()

    def look(self, seconds=0.3):
        self.pump(seconds)
        for obj, op, body in self.events:
            if obj != self.im:
                continue
            if op == 0:
                self.up, self.ups = True, self.ups + 1
            elif op == 1:
                self.up = False
            elif op == 4:
                self.content = struct.unpack("=II", body)
            elif op == 5:
                self.serial += 1
        self.events.clear()
        return self.up

    def say(self, commit=None, preedit=None, delete=None):
        if commit is not None:
            self.send(self.im, 0, commit)
        if preedit is not None:
            self.send(self.im, 1, preedit, len(preedit.encode()), len(preedit.encode()))
        if delete:
            self.send(self.im, 2, *delete)
        self.send(self.im, 3, self.serial)


class Pointer(Wire):
    def __init__(self, path):
        super().__init__(path)
        seat, manager = self.bind("wl_seat"), self.bind("zwlr_virtual_pointer_manager_v1")
        self.p = self.new()
        self.send(manager, 0, seat, self.p)

    def scroll(self, source, axis, value):
        self.send(self.p, 1, 0, 50, 50, 100, 100)  # into the middle
        self.send(self.p, 4)
        self.pump()
        self.send(self.p, 3, 0, axis, float(value))
        self.send(self.p, 5, source)  # of the axis named last
        self.send(self.p, 4)
        self.pump()


def until(what, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        r = what()
        if r:
            return r
        time.sleep(0.02)
    raise AssertionError("did not happen")


@unittest.skipUnless(all(map(shutil.which, TOOLS)) and PROTOCOLS.is_dir(), "no sway, wtype or wl-clipboard")
class TypingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.tmp)
        cls.window = build(cls.tmp, *os.environ.get("EIDOLON_TEST_CFLAGS", "").split())
        cls.run_dir = cls.tmp / "run"
        cls.run_dir.mkdir(mode=0o700)
        (cls.tmp / "sway.conf").write_text("xwayland disable\ndefault_border none\n"
                                           "workspace_layout tabbed\n")
        cls.env = {**os.environ, "XDG_RUNTIME_DIR": str(cls.run_dir), "WLR_BACKENDS": "headless", "WLR_LIBINPUT_NO_DEVICES": "1",
                   "WLR_RENDERER": "pixman", "LC_ALL": "C.UTF-8"}
        cls.env.pop("WAYLAND_DISPLAY", None)
        if os.getuid() == 0:  # sway refuses root's own start only when it is set-uid
            cls.env["HOME"] = str(cls.tmp)
        with (cls.tmp / "sway.log").open("w") as log:
            cls.sway = subprocess.Popen(["sway", "-c", str(cls.tmp / "sway.conf")], env=cls.env, stderr=log)
        cls.addClassCleanup(cls.sway.wait)
        cls.addClassCleanup(cls.sway.terminate)
        sock = until(lambda: [p for p in cls.run_dir.glob("wayland-*") if p.suffix != ".lock"], 15)[0]
        cls.wayland = str(sock)
        cls.env["WAYLAND_DISPLAY"] = sock.name
        # A seat without any keyboard has no focus to give, and the phone has one: its buttons.
        cls.buttons = subprocess.Popen(["wtype", "-s", "600000"], env=cls.env)
        cls.addClassCleanup(cls.buttons.wait)
        cls.addClassCleanup(cls.buttons.terminate)

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=self.tmp))
        os.chmod(self.dir, 0o755)
        (self.dir / "ime").write_text(f"{os.getuid()}\n")
        self.osk = self.run_dir / "hyprphone-kbd.visible"
        self.osk.write_text("0\n")
        self.run_("wl-copy", "-c")
        self.scrcpy = {}
        for n in (1, 2):
            s = socket.socket(socket.AF_UNIX)
            s.bind(f"\0scrcpy_{n:08x}")
            s.listen(1)
            s.settimeout(5)
            self.addCleanup(s.close)
            self.scrcpy[n] = s
        with (self.dir / "log").open("w") as log:
            self.p = subprocess.Popen([self.window, self.dir / "display"], env=self.env, stderr=log)
        self.addCleanup(self.stop)
        until(lambda: (self.dir / "input").exists())
        time.sleep(0.05)
        self.composer = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.composer.connect(str(self.dir / "display"))
        self.addCleanup(self.composer.close)
        self.got, self.inbox = {}, b""

    def stop(self):
        if self.p.poll() is None:
            self.p.terminate()
        self.p.wait(5)
        log = (self.dir / "log").read_text()
        self.assertNotIn("ERROR: AddressSanitizer", log)
        self.assertNotIn("runtime error", log)

    def open(self, n):
        """Window N, 100x200 pixels of Android, and its scrcpy-server."""
        fd = os.memfd_create("frame")
        os.ftruncate(fd, 100 * 200 * 4)
        self.composer.sendmsg([struct.pack("=7IiII", 0x57444945, 2, n, n, 100, 200, 100, 1, 1, 0)],
                              [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))])
        os.close(fd)
        c, _ = self.scrcpy[n].accept()  # the window asks for Android's focus as it gets Arch's
        c.settimeout(0.3)
        self.addCleanup(c.close)
        self.got[n] = c
        self.assertEqual(self.events(n), [("key", 0, 0, 0, 0), ("key", 1, 0, 0, 0)])

    def events(self, n):
        raw, out = b"", []
        try:
            while True:
                part = self.got[n].recv(65536)
                if not part:
                    break
                raw += part
        except TimeoutError:
            pass
        while raw:
            if raw[0] == 0:
                out.append(("key", *struct.unpack(">Biii", raw[1:14])))
                raw = raw[14:]
            elif raw[0] == 1:
                size = struct.unpack(">I", raw[1:5])[0]
                out.append(("text", raw[5:5 + size].decode()))
                raw = raw[5 + size:]
            elif raw[0] == 3:
                out.append(("scroll", *struct.unpack(">iiHHhhi", raw[1:21])))
                raw = raw[21:]
            else:
                self.fail(raw)
        return out

    def keyboard(self):
        self.ime = socket.socket(socket.AF_UNIX)
        self.ime.connect(str(self.dir / "input"))
        self.ime.settimeout(0.4)
        self.addCleanup(self.ime.close)

    def tell(self, slot, flags, kind=TEXT):
        self.ime.sendall(b"F" + struct.pack(">IBBI", 6, slot, flags, kind))
        time.sleep(0.05)

    def typed(self):
        """What came to Android's keyboard, as (letter, window or None, rest)."""
        try:
            while True:
                part = self.ime.recv(65536)
                if not part:
                    break
                self.inbox += part
        except TimeoutError:
            pass
        out = []
        while self.inbox:
            what, n = self.inbox[:1].decode(), struct.unpack(">I", self.inbox[1:5])[0]
            body, self.inbox = self.inbox[5:5 + n], self.inbox[5 + n:]
            if what == "C":
                out.append((what, body[0], body[1:].decode()))
            elif what == "H":
                out.append((what,))
            elif what == "K":
                out.append((what, body[0], *struct.unpack(">Biii", body[1:])))
            elif what == "D":
                out.append((what, body[0], *struct.unpack(">II", body[1:])))
            else:
                out.append((what, body[0], body[1:].decode()))
        return out

    def run_(self, *cmd, **kw):
        return subprocess.run(cmd, env=self.env, check=True, timeout=10, **kw)

    def test_keys_without_a_text_field_go_to_the_display(self):
        self.open(1)
        self.run_("wtype", "a!")
        self.assertEqual(self.events(1), [("key", 0, 29, 0, 0), ("key", 1, 29, 0, 0), ("text", "!")])
        self.run_("wtype", "-M", "ctrl", "-k", "c", "-m", "ctrl")
        keys = self.events(1)
        self.assertIn(("key", 0, 31, 0, 0x3000), keys)
        self.run_("wtype", "-k", "Escape")
        self.assertEqual(self.events(1), [("key", 0, 4, 0, 0), ("key", 1, 4, 0, 0)])

    def test_text_goes_into_the_field(self):
        self.open(1)
        self.keyboard()
        self.tell(1, FIELD)
        self.run_("wtype", "Жук, ok")
        self.assertEqual("".join(t[2] for t in self.typed() if t[:2] == ("T", 1)), "Жук, ok")
        self.run_("wtype", "-k", "BackSpace", "-k", "Return", "-M", "ctrl", "-k", "v")
        self.assertEqual([t for t in self.typed() if t[2] == 0],
                         [("K", 1, 0, 67, 0, 0), ("K", 1, 0, 66, 0, 0), ("K", 1, 0, 50, 0, 0x3000)])
        self.assertEqual(self.events(1), [])
        self.run_("wtype", "-k", "Escape")  # Back is the display's, also from a field
        self.assertEqual(self.events(1), [("key", 0, 4, 0, 0), ("key", 1, 4, 0, 0)])
        self.assertEqual(self.typed(), [])

    def test_a_held_key_repeats_until_it_is_let_go(self):
        self.open(1)
        self.keyboard()
        self.tell(1, FIELD)
        self.run_("wtype", "-P", "Left", "-s", "900", "-p", "Left")
        keys = [t[2:5] for t in self.typed()]
        self.assertEqual(keys[0], (0, 21, 0))
        self.assertEqual(keys[-1], (1, 21, 0))
        self.assertEqual([k[2] for k in keys[:-1]], list(range(len(keys) - 1)))
        self.assertGreater(len(keys), 4)

    def test_text_for_one_window_never_reaches_another(self):
        self.open(1)
        self.keyboard()
        self.tell(1, FIELD | WANTED)
        self.open(2)  # in front now; Android's focus is still in window 1
        self.run_("wtype", "a")
        self.assertEqual([e for e in self.events(2) if e[2]], [("key", 0, 29, 0, 0), ("key", 1, 29, 0, 0)])
        self.run_("wtype", "ж")
        self.assertEqual(self.typed(), [("T", 2, "ж")])  # the app drops what is not for its window

    def test_the_on_screen_keyboard_follows_the_field(self):
        im = InputMethod(self.wayland)
        self.addCleanup(im.s.close)
        self.open(1)
        self.keyboard()
        self.assertFalse(im.look())
        self.tell(1, FIELD, SENTENCES)
        self.assertFalse(im.look())  # the focus alone brings no keyboard, as in Android
        self.tell(1, FIELD | WANTED, SENTENCES)
        self.assertTrue(im.look())
        self.assertEqual(im.content, (0x7, 0))
        self.tell(1, FIELD | WANTED, PASSWORD)
        self.assertTrue(im.look())
        self.assertEqual(im.content, (0xC0, 8))
        self.tell(1, 0)
        self.tell(1, FIELD | WANTED)  # an app that redraws: it stays
        self.assertTrue(im.look(0.5))
        self.tell(1, FIELD)
        self.assertFalse(im.look(0.6))

    def test_words_are_composed_in_the_field(self):
        im = InputMethod(self.wayland)
        self.addCleanup(im.s.close)
        self.open(1)
        self.keyboard()
        self.tell(1, FIELD | WANTED)
        self.assertTrue(im.look())
        im.say(preedit="при")
        im.say(preedit="привет")
        im.say(commit="привет ")
        self.assertEqual(self.typed(), [("P", 1, "при"), ("P", 1, "привет"), ("T", 1, "привет ")])
        im.say(delete=(3, 0))
        im.say(preedit="ab")
        im.say()  # given up
        self.assertEqual(self.typed(), [("D", 1, 3, 0), ("P", 1, "ab"), ("P", 1, "")])
        im.say(preedit="ab")
        self.typed()
        self.tell(1, FIELD)  # the keyboard goes: what was composed stays
        time.sleep(0.4)
        self.assertEqual(self.typed(), [("E", 1, "")])

    def test_android_hears_that_the_user_put_the_keyboard_away(self):
        im = InputMethod(self.wayland)
        self.addCleanup(im.s.close)
        self.open(1)
        self.keyboard()
        self.tell(1, FIELD | WANTED)
        self.assertTrue(im.look())
        self.osk.write_text("1\n280\n")
        time.sleep(0.1)
        self.osk.write_text("0\n")  # gone and back at once: nothing
        self.osk.write_text("1\n280\n")
        time.sleep(0.5)
        self.assertEqual(self.typed(), [])
        self.osk.write_text("0\n")
        time.sleep(0.5)
        self.assertEqual(self.typed(), [("H",)])
        self.tell(1, FIELD)
        self.assertFalse(im.look(0.6))
        self.tell(1, FIELD | WANTED)  # the next tap
        self.assertTrue(im.look())

    def test_scrolling(self):
        p = Pointer(self.wayland)
        self.addCleanup(p.s.close)
        self.open(1)
        p.scroll(0, 0, 15)  # a wheel, one step down
        p.scroll(1, 1, 32)  # a finger, 32 pixels to the right
        got = [e for e in self.events(1) if e[0] == "scroll"]
        self.assertEqual([e[5:] for e in got], [(0, -2048, 0), (1024, 0, 0)])
        self.assertEqual(got[0][3:5], (100, 200))

    def test_the_clipboard_goes_both_ways_and_not_in_circles(self):
        self.run_("wl-copy", "из Arch")
        self.open(1)
        self.keyboard()
        self.assertEqual(self.typed(), [("C", 0, "из Arch")])
        self.ime.sendall(b"C" + struct.pack(">I", 1 + len("из Android".encode())) + b"\0" + "из Android".encode())
        self.assertEqual(self.typed(), [])
        self.assertEqual(self.run_("wl-paste", "-n", capture_output=True).stdout.decode(), "из Android")
        self.run_("wl-copy", "снова Arch")
        self.assertEqual(self.typed(), [("C", 0, "снова Arch")])
        self.run_("wl-copy", "снова Arch")  # the text Android has
        self.assertEqual(self.typed(), [])
        self.run_("wtype", "-k", "Shift_L")  # a compositor takes a clipboard only after a press newer than the last one
        self.ime.sendall(b"C" + struct.pack(">I", 4) + b"\1abc")
        time.sleep(0.2)
        self.assertIn("x-kde-passwordManagerHint", self.run_("wl-paste", "-l", capture_output=True, text=True).stdout)

    def test_a_long_clipboard_arrives_whole(self):
        long = "абв" * 40000
        self.open(1)
        self.keyboard()
        raw = long.encode()
        self.ime.sendall(b"C" + struct.pack(">I", 1 + len(raw)) + b"\0" + raw)
        time.sleep(0.2)
        self.assertEqual(self.run_("wl-paste", "-n", capture_output=True).stdout, raw)
        self.run_("wl-copy", input=raw + b"!")
        self.assertEqual(self.typed(), [("C", 0, long + "!")])

    def test_what_android_copied_outlives_its_last_window(self):
        self.open(1)
        self.keyboard()
        self.ime.sendall(b"C" + struct.pack(">I", 5) + b"\0kept")
        time.sleep(0.2)
        self.composer.sendmsg([struct.pack("=7IiII", 0x57444945, 2, 9, 1, 0, 0, 0, 0, 0, 0)])
        self.p.wait(5)
        time.sleep(0.3)
        self.assertEqual(self.run_("wl-paste", "-n", capture_output=True).stdout, b"kept")

    def test_another_process_is_not_taken_for_androids_keyboard(self):
        self.open(1)
        (self.dir / "ime").write_text(f"{os.getuid() + 1}\n")
        self.keyboard()
        self.assertEqual(self.ime.recv(1), b"")
        (self.dir / "ime").unlink()
        self.keyboard()
        self.assertEqual(self.ime.recv(1), b"")


if __name__ == "__main__":
    unittest.main()
