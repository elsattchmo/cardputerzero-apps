"""Mode Apps: the CYD as a second screen with our own launcher (the two-screens design,
the CYD Home design).

Slot runs cpzs-slot (our launcher on the virtual screen) and feeds its keyboard and touchscreen; Launcher asks our
launcher to open and close apps (its own list isn't shown); Gestures turns touches on an app into tap / double tap /
hold; Top ties them to the picture cydscreen sends: cydhome.HomeSource (Home, the Apps grid, the detail pages, the app
in its frame at 1:1, the maze) or, with the app filled, TopSource (the virtual screen with the top bar, the scaling
label and the hold's progress line).
KeyRouter hands cp0's keyboard to the CYD and back; cp0_app() and close_tree() find and close the app on cp0."""
import fcntl
import json
import logging
import os
import queue
import re
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import threading
import time

import cydbar
import cydbig
import cydcast
import cydhome

try:
    import cydmaze
except ImportError:   # numpy missing: no maze
    cydmaze = None

log = logging.getLogger("cydscreen")
RAIL_VIEWS = {k: v for k, v, _ in cydbig.RAIL}   # the big screen's rail key: its view
_now = time.monotonic   # the clock for a label's start (tests replace it)

SLOT_CMD = ("/usr/lib/cydscreen/cpzs-slot",)
SLOT_SOCK = "/run/cydscreen-top/slot.sock"
START_S = 5.0          # cpzs-slot has this long to answer on its socket
W, H = 320, 170        # the virtual screen: cp0's fb0 (RGB565, line_length 640); its default mode
CYD_W, CYD_H = 320, 240   # the CYD's own screen: the virtual screen's mode for an AnySize app at Full screen
FBIOGET_VSCREENINFO, FBIOPUT_VSCREENINFO = 0x4600, 0x4601
SIZE_S = 1.0           # TopSource reads the virtual screen's size this often (and right after Top sets a mode)
MEM_FLOOR_KB = 81920   # MemAvailable under this: no video while Apps mode runs (the launcher checks its own opens)
LAUNCHER = "/usr/share/APPLaunch/bin/M5CardputerZero-APPLaunch"   # the stock launcher: cp0's screen
CYD_LAUNCHER = "/usr/lib/cydscreen/cyd-launcher"   # ours in the slot: a stock launcher it starts is the CYD's
APPLAUNCH_DIR = "/usr/share/APPLaunch"   # the stock launcher's working directory: a relative Exec resolves here
APPS_DIR = APPLAUNCH_DIR + "/applications"
EXTRA_APPS_DIR = "/usr/share/cydscreen/applications"   # ours: the stock launcher's built-in Store and Calculator
KEYBOARD = "/dev/input/event3"   # the built-in keyboard (pi is in group input: reading and EVIOCGRAB need no root)
EVIOCGRAB = 0x40044590
KILL_S = 3.0           # closing an app: SIGKILL to what is left this long after SIGTERM
LOST_S = 10.0          # no picture link this long: the CYD is lost (our launcher and its app frozen)
CAST_SCAN_S = 3        # a scan from the Cast page (cast_op's default); the page gives up 5 s after
NO_CAST = "This board's firmware has no Cast: update it"
CAST_STOPPED = "Cast stopped"   # close()'s answer while a cast is on (the chord's label)
WATCH_S = 0.5          # Top's watcher: the CYD lost, the app on top ending, the app on cp0 (0: no watcher, tests)


def mem_available_kb(path="/proc/meminfo"):
    try:
        with open(path) as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _stat(pid):
    """(ppid, state, start time) from /proc/<pid>/stat, or None when it is gone."""
    try:
        with open("/proc/%d/stat" % pid) as f:
            f = f.read().rsplit(")", 1)[1].split()
        return int(f[1]), f[0], int(f[19])
    except (OSError, ValueError, IndexError):
        return None


def _procs():
    return {p: st for p, st in ((int(d), _stat(int(d))) for d in os.listdir("/proc") if d.isdigit()) if st}


def _tree(pid, procs=None):
    """pid and its descendants (from /proc)."""
    kids = {}
    for p, st in (procs or _procs()).items():
        kids.setdefault(st[0], []).append(p)
    out, todo = [], [pid]
    while todo:
        p = todo.pop()
        out.append(p)
        todo += kids.get(p, [])
    return out


def close_tree(pid):
    """SIGTERM to pid and its descendants, SIGKILL to those still there after KILL_S; back once they are gone."""
    procs = _procs()
    tree = [(p, procs[p][2]) for p in _tree(pid, procs) if p in procs]

    def left():   # the same processes (start time: not a reused pid), not yet ended
        return [p for p, t in tree if (lambda st: st and st[2] == t and st[1] != "Z")(_stat(p))]

    def kill(sig, pids):
        for p in pids:
            try:
                os.kill(p, sig)
            except OSError:
                pass
    kill(signal.SIGTERM, left())
    deadline = time.monotonic() + KILL_S
    while left() and time.monotonic() < deadline:
        time.sleep(0.05)
    kill(signal.SIGKILL, left())


def parse_desktop(text, id_):
    """One .desktop file as cyd-launcher reads it (screens/desktop.c): {"id", "name", "exec", "icon", "any_size"} (icon:
    the Icon PNG's absolute path, or ""; any_size: X-CPZ-AnySize=true, the app lays itself out for the screen it gets),
    or None when it isn't listed (not an application, Terminal / NoDisplay / Hidden, no Exec)."""
    entry, skip, name, exe, icon, any_size = False, False, "", "", "", False
    for line in text.splitlines():
        line = line.rstrip("\r ")
        if line.startswith("["):
            entry = line == "[Desktop Entry]"
        elif entry and "=" in line:
            k, v = line.split("=", 1)
            k, v = k.rstrip(" "), v.lstrip(" ")
            if k == "Name":
                name = v
            elif k == "Exec":   # without its field codes (%f %U ...; %% is a %)
                exe = re.sub(" +", " ", re.sub(r"%(.)", lambda m: "%" if m.group(1) == "%" else "", v)).strip()
            elif k == "Icon" and v:
                icon = os.path.join(APPLAUNCH_DIR, v)   # an absolute Icon stays as it is
            elif k == "Type":
                skip |= v != "Application"
            elif k in ("Terminal", "NoDisplay", "Hidden"):
                skip |= v == "true"
            elif k == "X-CPZ-AnySize":
                any_size = v.lower() == "true"
    return None if skip or not exe else {"id": id_, "name": name or id_, "exec": exe, "icon": icon,
                                         "any_size": any_size}


def desktop_apps(d=None):
    """The apps our launcher lists, by name: d's, or (no d) APPS_DIR's plus EXTRA_APPS_DIR's whose program exists
    (an id in APPS_DIR wins; those get "cyd": True, the grid's CYD badge: they are on the CYD only)."""
    if d is None:
        have = desktop_apps(APPS_DIR)
        ids = {e["id"] for e in have}
        extra = [dict(e, cyd=True) for e in desktop_apps(EXTRA_APPS_DIR) if e["id"] not in ids and _exec_ok(e["exec"])]
        return sorted(have + extra, key=lambda e: e["name"].casefold())
    out = []
    try:
        names = os.listdir(d)
    except OSError:
        return out
    for n in names:
        if n.endswith(".desktop") and len(n) > 8:
            try:
                with open(os.path.join(d, n), errors="replace") as f:
                    e = parse_desktop(f.read(8192), n[:-8])
            except OSError:
                continue
            if e:
                out.append(e)
    return sorted(out, key=lambda e: e["name"].casefold())


def _exec_ok(exec_):
    """An Exec's program exists and runs (a bare name is looked up on PATH)."""
    p = shutil.which(_prog_path(_first_word(exec_)) or "-")   # which() checks the X bit and skips directories
    return p is not None


def _first_word(cmd):
    w = _split(cmd)
    return w[0] if w else ""


def _runs(pid):
    """What a process runs: a shell's -c command's first word, its argv[0], its exe."""
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            a = f.read().decode(errors="replace").split("\0")
    except OSError:
        return []
    shell = len(a) > 2 and a[1] == "-c" and os.path.basename(a[0]) in ("sh", "bash", "dash")
    out = [_first_word(a[2])] if shell else []
    out += a[:1]
    try:
        out.append(os.readlink("/proc/%d/exe" % pid))
    except OSError:
        pass
    return [w for w in out if w]


def _split(cmd):
    try:
        return shlex.split(cmd)
    except ValueError:
        return cmd.split()


def _prog_path(named):
    """An Exec's program with a relative path (bin/jumpbox) as the stock launcher runs it: from APPLAUNCH_DIR."""
    return named if "/" not in named or os.path.isabs(named) else os.path.normpath(os.path.join(APPLAUNCH_DIR, named))


def _same_prog(ran, named):   # a bare name in Exec is found on PATH
    return ran == named or ran == _prog_path(named) or "/" not in named and os.path.basename(ran) == named


def _execs(pid, exec_):
    """pid runs exactly exec_ (a .desktop Exec, field codes gone): its whole argv, directly, under sh -c, or after a
    #! interpreter (and its one argument). Only the program may differ in spelling (path, its exe)."""
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            a = f.read().decode(errors="replace").split("\0")[:-1]
    except OSError:
        return False
    try:
        exe = os.readlink("/proc/%d/exe" % pid)
    except OSError:
        exe = ""
    want = _split(exec_)
    cands = [a] + ([_split(a[2])] if len(a) == 3 and a[1] == "-c" and os.path.basename(a[0]) in ("sh", "bash", "dash")
                   else [])
    for c in cands:
        for k in (0, 1, 2):
            r = c[k:]
            if want and len(r) == len(want) and r[1:] == want[1:] and (
                    _same_prog(r[0], want[0]) or k == 0 and c is a and exe and _same_prog(exe, want[0])):
                return True
    return False


_launchers = set()   # the stock launcher's pids, kept: a whole /proc scan costs ~70 ms on cp0 and the watcher asks twice a second
_apps_seen = (None, [])   # (both app dirs' mtimes, desktop_apps()) for _cp0


def _children(pid):
    """pid's children, from /proc/<pid>/task/*/children."""
    out = []
    try:
        for t in os.listdir("/proc/%d/task" % pid):
            with open("/proc/%d/task/%s/children" % (pid, t)) as f:
                out += [int(x) for x in f.read().split()]
    except (OSError, ValueError):
        pass
    return out


def _mtime(d):
    try:
        return os.stat(d).st_mtime_ns
    except OSError:
        return None


def _cp0():
    """(pid, name, .desktop id) of the app on cp0: the stock launcher's child whose whole argv a .desktop Exec names,
    or None. A child no .desktop file names is unknown, never guessed: closing it could hit the launcher's own helpers
    (and a lookalike, another app)."""
    global _launchers, _apps_seen
    # shortcut: a second launcher started while a kept one still runs isn't seen; the stock launcher is one at a time
    _launchers = {p for p in _launchers if LAUNCHER in _runs(p)} or \
        {p for p, st in _procs().items() if LAUNCHER in _runs(p) and CYD_LAUNCHER not in _runs(st[0])}
    kids = sorted(k for p in _launchers for k in _children(p)
                  if k not in _launchers and (_stat(k) or (0, "Z"))[1] != "Z")
    apps = []
    if kids:
        m = tuple(_mtime(d) for d in (APPS_DIR, EXTRA_APPS_DIR))
        if m != _apps_seen[0]:
            _apps_seen = (m, desktop_apps())
        apps = _apps_seen[1]
    for p in kids:   # shortcut: the first child that is a listed app, fine for the stock launcher's one at a time
        for e in apps:
            if _execs(p, e["exec"]):
                return p, e["name"], e["id"]
    return None


def cp0_app():
    """(pid, name) of the app the stock launcher runs on cp0, or None (its menu)."""
    c = _cp0()
    return c and c[:2]


def fb_size(path):
    """The virtual screen's (xres, yres) (struct fb_var_screeninfo, 160 bytes); OSError when it can't be read."""
    with open(path, "rb") as f:
        return struct.unpack_from("2I", fcntl.ioctl(f, FBIOGET_VSCREENINFO, bytes(160)))


def fb_mode(path, w, h):
    """Sets the virtual screen's mode (cpzvfb: 320x170, 320x240 or 800x480): xres, yres and their virtual pair, the
    rest as it is; OSError when it is refused."""
    with open(path, "rb") as f:
        v = bytearray(fcntl.ioctl(f, FBIOGET_VSCREENINFO, bytes(160)))
        struct.pack_into("4I", v, 0, w, h, w, h)
        fcntl.ioctl(f, FBIOPUT_VSCREENINFO, bytes(v))


def evdev_grab(fd, on):
    fcntl.ioctl(fd, EVIOCGRAB, int(on))


def cast_network_words(net):
    """The board's Wi-Fi in a few words: off only when its switch is off; not joined, or no network set, otherwise."""
    if net["state"] == "connected":
        return "Board on %s · %s" % (net["ssid"], net["ip"])
    if net["state"] == "connecting":
        return "Board joining %s…" % net["ssid"]
    if not net.get("radio", True):
        return "Board Wi-Fi off"
    return "Board not on %s" % net["ssid"] if net["ssid"] else "Board has no Wi-Fi network set"


class KeyRouter:
    """cp0's keyboard: watched (not grabbed) while cp0 has it; grabbed (EVIOCGRAB) and every event forwarded to the
    slot while the CYD has it. The chords (Ctrl+Alt+Tab / Up / Backspace) act either way and are swallowed (press,
    repeats and release) only while grabbed."""
    EVENT = struct.Struct("@llHHi")   # struct input_event: 16 bytes on 32-bit, 24 on arm64
    CTRL, ALT = {29, 97}, {56, 100}
    TAB, UP, BACKSPACE = 15, 103, 14

    def __init__(self, top):
        self.top, self.fd, self.lock = top, None, threading.Lock()
        self.holder, self.grabbed = "cp0", False   # a new cydscreen assumes no grab: the kernel dropped the old one
        self.down, self.swallow, self.sent = set(), set(), set()   # keys held; chord keys eaten; keys the slot holds
        self.n = 0   # key events read
        self.at = 0.0   # when a key last went to the slot (typing into the CYD: activity for its sleep rule)
        self.missing = False   # the last open failed (logged once)

    def watch(self, path=None):
        """Starts reading the keyboard (once, and again after its reader ended); a missing device is logged and the
        keyboard stays with cp0."""
        if self.fd is not None:
            return
        path = path or KEYBOARD
        try:
            self.fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
        except OSError as e:
            if not self.missing:
                log.warning("mode Apps: no keyboard %s: %s", path, e)
            self.missing = True
            return
        self.missing = False
        threading.Thread(target=self._read, args=(self.fd,), daemon=True).start()

    def _read(self, fd):
        size, buf = self.EVENT.size, b""
        try:
            while True:
                try:
                    d = os.read(fd, 64 * size)
                except OSError as e:
                    log.warning("mode Apps: keyboard: %s", e)
                    d = b""
                if not d:
                    return
                buf += d
                while len(buf) >= size:
                    _, _, typ, code, value = self.EVENT.unpack_from(buf)
                    buf = buf[size:]
                    if typ == 1:   # EV_KEY; the slot's keyboard makes its own EV_SYN
                        try:
                            self._key(code, value)
                        except Exception:   # noqa: BLE001: one bad key never ends the reader
                            log.exception("mode Apps: keyboard")
        finally:
            self._ended(fd)

    def _ended(self, fd):
        """The reader is gone: cp0 has its keyboard again (never left grabbed); watch() can open it anew."""
        self.give("cp0")
        with self.lock:
            if self.grabbed:   # the ungrab failed with the device: the kernel dropped the grab
                self.grabbed = False
            self.down.clear()
            self.swallow.clear()
            if self.fd == fd:
                self.fd = None
            try:
                os.close(fd)
            except OSError:
                pass

    def _key(self, code, value):
        act = None
        with self.lock:
            self.n += 1
            chord = value == 1 and code in (self.TAB, self.UP, self.BACKSPACE) and \
                bool(self.down & self.CTRL) and bool(self.down & self.ALT) and \
                (self.top.active() or code == self.TAB and self.holder == "cyd")   # the way back always works
            (self.down.add if value else self.down.discard)(code)
            if chord:
                self.swallow.add(code)
                act = code
            if self.grabbed:
                if code in self.swallow:
                    if value == 0:
                        self.swallow.discard(code)
                else:
                    (self.sent.add if value else self.sent.discard)(code)
                    self.top.route_key(code, value)
                    self.at = time.monotonic()
            else:
                if value == 0:
                    self.swallow.discard(code)
                if self.holder == "cyd" and not self.down and self.top.active():
                    self._grab(True)
        why = None
        if act == self.TAB:
            self.give("cp0" if self.holder == "cyd" else "cyd")
        elif act == self.UP:
            why = self.top.move_up()
        elif act == self.BACKSPACE:
            why = self.top.close(self.holder)
        if why:
            log.info("mode Apps: %s", why)
            self.top.msg = why   # the Screens section, and a moment on the CYD
            self.top.label(why, time.monotonic())

    def _grab(self, on):
        if self.fd is not None:
            try:
                evdev_grab(self.fd, on)
                self.grabbed = on
            except OSError as e:
                log.warning("mode Apps: keyboard grab: %s", e)

    def give(self, to):
        """The keyboard to "cyd" (grabbed once no key is held, so cp0's app sees every release) or "cp0"."""
        with self.lock:
            if to == self.holder:
                return
            self.holder = to
            if to == "cp0":
                if self.grabbed:
                    self._grab(False)
                for c in sorted(self.sent):   # nothing stays pressed in the slot
                    self.top.route_key(c, 0)
                self.sent.clear()
            elif not self.down:
                self._grab(True)


class Slot:
    """cpzs-slot and its socket: key and touch lines in, our launcher's pid and the virtual screen's device out."""

    def __init__(self, cmd=None, sock=None):
        self.cmd, self.path = list(cmd or SLOT_CMD), sock or SLOT_SOCK
        self.proc = self.sock = self.fbdev = self.pid = None
        self.err = ""   # its last own stderr line (our launcher and its apps write there too)

    def _stderr(self, proc):
        with proc.stderr:
            for line in proc.stderr:
                line = line.strip()
                log.info("top: %s", line)
                if line.startswith("cpzs-slot:"):
                    self.err = line

    def start(self):
        """None, or why it didn't start (cpzs-slot's own line when it says)."""
        self.err = ""
        try:
            proc = self.proc = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                stderr=subprocess.PIPE, text=True, errors="replace")
        except OSError as e:
            return "cpzs-slot: %s" % e.strerror
        t = threading.Thread(target=self._stderr, args=(proc,), daemon=True)
        t.start()
        deadline = time.monotonic() + START_S
        while True:
            if proc.poll() is not None:
                t.join(1.0)
                return self.err or "cpzs-slot ended (status %d)" % proc.returncode
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.settimeout(1.0)
                s.connect(self.path)
                hello = b""
                while not hello.endswith(b"\n"):
                    d = s.recv(128)
                    if not d:
                        raise OSError("closed")
                    hello += d
                _, pid, fbdev = hello.decode().split()
                self.sock, self.pid, self.fbdev = s, int(pid), fbdev
                return None
            except (OSError, ValueError):
                s.close()   # not listening yet (or an old socket file)
            if time.monotonic() > deadline:
                self.stop()
                return "cpzs-slot didn't answer"
            time.sleep(0.05)

    def stop(self):
        """Our launcher closes its app (SIGTERM, SIGKILL after 3 s) and ends; cpzs-slot with it."""
        if self.sock:
            self.sock.close()
        self.sock = self.fbdev = self.pid = None
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(5.0)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def _send(self, line):
        s = self.sock   # stop() may clear it meanwhile
        if s:
            try:
                s.sendall(line.encode())
            except OSError as e:
                log.debug("top: %s", e)

    def key(self, code, value):
        self._send("key %d %d\n" % (code, value))

    def touch(self, x, y, down):
        self._send("touch %d %d %d\n" % (min(max(x, 0), W - 1), min(max(y, 0), H - 1), bool(down)))

    def _signal(self, sig):
        if self.pid:
            for p in _tree(self.pid):
                try:
                    os.kill(p, sig)
                except OSError:
                    pass

    def freeze(self):   # our launcher and its app (the CYD lost)
        self._signal(signal.SIGSTOP)

    def thaw(self):
        self._signal(signal.SIGCONT)


class Launcher:
    """Our launcher's socket: one line out, one JSON line back."""

    def __init__(self, path=None):
        self.path = path

    def _ask(self, line, timeout=5.0):
        path = self.path or os.environ.get("CYD_LAUNCHER_SOCK") or \
            "/run/user/%d/cydscreen-top/launcher.sock" % os.getuid()
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                s.connect(path)
                s.sendall(line.encode() + b"\n")
                buf = b""
                while not buf.endswith(b"\n"):
                    d = s.recv(512)
                    if not d:
                        break
                    buf += d
            return json.loads(buf)
        except (OSError, ValueError) as e:
            log.debug("launcher %s: %s", line, e)
            return None

    def status(self):
        """{"app", "id", "pid"} (app None: the list shows), or None when it doesn't answer."""
        return self._ask("status", 1.0)

    def open(self, id_):
        return self._ask("open " + id_) or {"ok": False, "error": "the CYD's launcher didn't answer"}

    def close(self):   # answers once the app is gone (up to ~3 s)
        return self._ask("close") or {"ok": False, "error": "the CYD's launcher didn't answer"}

    def cp0(self, name):
        """Tells it the app on cp0 ("" none), for its memory message; False when it didn't take it."""
        name = name.encode()[:47].decode(errors="ignore")   # its buffer: 48 bytes
        return bool((self._ask(("cp0 " + name).strip(), 1.0) or {}).get("ok"))


class Gestures:
    """Touches on an app (screen pixels, the time in s) -> events: ("tap", x, y) once no second tap can follow,
    ("double", x, y), ("progress", f) while a hold builds up, ("hold",), ("cancel",) when one stops short. feed()
    each touch; tick() on every pass too: the CYD sends nothing while a finger rests."""
    HOLD_S, DOUBLE_S, MOVE_PX = 1.0, 0.35, 12

    def __init__(self):
        self.down = self.moved = self.held = False
        self.at = (0, 0, 0.0)   # where and when this touch went down
        self.pending = None     # a tap (x, y, up time) that may still become a double
        self.second = False     # this touch went down within DOUBLE_S of a pending tap

    def feed(self, x, y, down, t):
        ev = []
        if down and not self.down:
            self.down, self.moved, self.held, self.at = True, False, False, (x, y, t)
            self.second = self.pending is not None and t - self.pending[2] <= self.DOUBLE_S
        elif down:
            if not (self.moved or self.held) and max(abs(x - self.at[0]), abs(y - self.at[1])) > self.MOVE_PX:
                self.moved = True
                ev.append(("cancel",))
        elif self.down:
            self.down = False
            if not (self.moved or self.held):
                ev.append(("cancel",))   # the progress line goes
                if self.second:
                    self.pending = None
                    ev.append(("double", x, y))
                else:
                    self.pending = (x, y, t)
        return ev + self.tick(t)

    def tick(self, t):
        ev = []
        if self.pending and not self.down and t - self.pending[2] > self.DOUBLE_S:
            ev.append(("tap",) + self.pending[:2])
            self.pending = None
        if self.down and not (self.moved or self.held):
            f = (t - self.at[2]) / self.HOLD_S
            if f >= 1.0:
                self.held, self.pending = True, None
                ev.append(("hold",))
            else:
                ev.append(("progress", f))
        return ev


class _Prefs(dict):
    """Home's settings without the service's Settings (get / save as Settings): the defaults, kept in memory."""

    def get(self, k):
        if k == "screen_ui":
            return dict.get(self, k, "easy")
        if k in cydbig.CONTROLS:
            return dict.get(self, k, cydbig.CONTROLS[k][2])
        return dict.get(self, k, "on" if k in cydbig.RADIOS else "board" if k == "sd_mode" else
                        "off" if k == "cast_accept" else cydhome.HOME_DEFAULTS[k])

    def save(self, **kw):
        self.update(kw)


class TopSource:
    """The virtual screen as a picture source (Mirror), with the top bar, a label and the progress line drawn on it.
    path None: black (the slot didn't start; the label says why). Its size follows the virtual screen's mode."""

    def __init__(self, path, w=W, h=H):
        self.path, self.w, self.h = path, w, h
        self.size_at = float("-inf")   # when w, h were last read (fb_size); -inf: on the next frame
        self.bar = None        # (layout, pixels) of the top bar
        self.label = None
        self.progress = None   # 0..1
        self.frame = None      # (colour, x0, x1, y1): the keyboard's frame on the columns and rows the CYD shows

    def read(self):
        if self.path and _now() - self.size_at >= SIZE_S:   # not each frame: an ioctl a second
            self.size_at = _now()
            try:
                self.w, self.h = fb_size(self.path)
            except OSError:
                pass   # the size it had
        img = bytearray(2 * self.w * self.h)   # line_length w * 2
        if self.path:
            with open(self.path, "rb") as f:
                d = f.read(len(img))
            img[:len(d)] = d
        if self.frame:   # under the passing overlays (the top bar, the hold's line, a label)
            cydbar.draw_frame(img, *self.frame, w=self.w)
        if self.bar:
            lay, pix = self.bar
            img[2 * self.w * lay["top"]:2 * self.w * (lay["top"] + lay["height"])] = pix
        if self.progress is not None:
            cydbar.draw_progress(img, self.progress, self.w)
        if self.label:
            cydbar.draw_label(img, self.label, self.w)
        return bytes(img)


class Top:
    """Mode Apps on cydscreen's side: the slot, our launcher, the top picture and what touches do (the spec's touch
    table). Runs on the screen loop (tick); the KeyRouter hands cp0's keyboard to route_key. dash: the Dashboard
    (320x190) the detail pages are."""
    BAR_HIDE_S = 4.0
    LABEL_S = 1.0
    OPEN_LABEL_S = 3.0   # why an app didn't open, on the grid
    PRESS_S = 0.15       # a pressed button shows it this long
    KB_ON, KB_BACK = 0x07E0, 0xFFFF   # the keyboard's frame: green while the CYD has it, white a moment on hand-back
    PIN_S = 0.6          # a grid tile held this long: pinned / unpinned
    MOVE = {105: -1, 106: 1, 103: -4, 108: 4}   # the grid's highlight: Left Right Up Down
    cast_key = None      # the service's, while a cast is busy: cp0's keyboard goes to the cast (code, value)

    def __init__(self, slot=None, launcher=None, dash=None, cfg=None):
        self.slot, self.launcher = slot or Slot(), launcher or Launcher()
        self.cfg = cfg or _Prefs()   # the service's Settings: Home's slots, the grid's order and pins
        self.prefs = cydhome.home_prefs(self.cfg.get, [])   # read again by refresh_home
        self.asked = None    # the toggle whose off the confirm asks about
        self.busy_lock = threading.Lock()
        self.down_at = 0.0   # when the touch on our own screens went down (a grid tile's long press)
        self.src, self.error, self.gest = TopSource(None), None, Gestures()
        self.dash, self.said = dash, set()   # set_screen's "big screen UI off" reasons, logged once each
        self.home = cydhome.HomeSource(dash)   # its view: home, grid, detail, app, maze (set_screen: or BigSource)
        self.scan = None   # the service's Wi-Fi scan (Tools on big screens)
        self.ble_scan = None   # the service's Bluetooth scan (Tools on big screens; the devices come to ble_done)
        self.ble_deadline = None   # the scan running gives up then (no answer: link lost or the board silent)
        self.cast = None   # the service's cast_request(op, **kw) (Tools > Cast on big screens): why not, or None
        self.cast_now = None   # the board's cast as its last VNC_STATE said (cast_state)
        self.cast_found, self.cast_deadline = None, None   # the Cast page's scan: None scanning, then its sources
        self.cast_pw = ""   # the password typed on Add: here only, until it is sent or Add is left
        self.cast_back = None   # who had the keyboard before Add took it, while Add has it
        self.kb_return = None   # who Add's leaving gives it back to, while that hand-back (off the thread) is pending
        self.cast_tried = None   # the (host, port) a Cast row last started (no password sent)
        self.cast_prefill = ""   # Add's address when it next opens (that row's cast asked for a password)
        self.cast_listen = False   # the board can Accept casts (the service read its allowed devices)
        self.cast_allowed_now = []   # ... those devices [{addr, name}]
        self.sel = 0   # the grid's highlighted app (the keyboard)
        self.clock_taps = cydmaze.TapCounter() if cydmaze else None
        self.hud_at, self.hud_busy, self.hud_err = float("-inf"), False, None
        self.display_changed = False
        self.has_radios = True
        self.cyd = {}   # the service's CYD stats (cyd_link, cyd_fps, cyd_up), merged into the HUD
        self.touching, self.on_app, self.bar_press = False, False, None
        self.bar_until, self.label_until, self.bar_last = 0.0, 0.0, (None, 0.0)
        self.wanted = False   # started (or failed) since the mode was last set to apps: no retry until stop()
        self.gen = 0          # each start() and stop(): a start of an older one leaves no trace
        self.ops, self.worker = queue.Queue(), None
        self.keys = KeyRouter(self)
        self.seen, self.asleep = time.monotonic(), False   # the last pass with a picture link; the CYD sleeps
        self.lost = self.frozen = False   # no link for LOST_S (once per loss); our launcher and its app stopped
        self.lost_lock = threading.Lock()   # lost / frozen change together: linked(), lost_tick(), a close while lost
        self.last_app, self.last_n = None, 0   # the app on top at the watcher's last look, and launches then
        self.cp0_sent = None   # the cp0 app's name our launcher has (None: not told yet)
        self.msg = ""          # the last open-on-CYD failure, for the Screens section
        self.watcher = None
        self.kb_on, self.kb_flash = False, 0.0   # the frame showed the CYD has the keyboard; white until then
        self.any_size, self.launches = False, 0   # the app open on the CYD is AnySize; opens so far (_launch)
        self.fb_want, self.fb_wh = None, (W, H)   # the virtual screen's mode asked for (None: not yet) and set
        self.mode_lock = threading.Lock()

    def _do(self, fn):
        """Slot start and stop run in order on one worker thread: they wait up to seconds, the screen loop can't
        (the CYD drops a link idle for 3 s)."""
        self.ops.put(fn)
        if self.worker is None:
            self.worker = threading.Thread(target=self._work, daemon=True)
            self.worker.start()

    def _work(self):
        while True:
            fn = self.ops.get()
            try:
                fn()
            except Exception:   # noqa: BLE001: the worker keeps serving
                log.exception("top")
            self.ops.task_done()

    def start(self):
        """Starts the slot off the loop (black until it is up), once per time the mode is set to apps: a failed
        start is not retried on a relink; the error shows on the picture and in self.error."""
        if self.wanted:
            return
        self.gen += 1
        self.wanted, self.error, self.src.label, self.src.path = True, None, None, None
        g = self.gen
        self.seen, self.lost, self.msg = time.monotonic(), False, ""
        self.refresh_home()
        self._do(lambda: self._start(g))
        if WATCH_S and self.watcher is None:
            self.watcher = threading.Thread(target=self._watch, daemon=True)
            self.watcher.start()

    def _start(self, g):
        if g != self.gen:   # stopped (and maybe started again) before it began
            return
        err = self.slot.start()
        if g != self.gen:   # stopped while it started: its result is the stop's
            return
        if err:
            self.error, self.src.label, self.label_until = err, err, float("inf")
            log.warning("mode Apps: %s", err)
        else:
            with self.mode_lock:   # 320x170 before any app opens: a mode left from before isn't kept
                self._set_mode(self.slot.fbdev, (W, H))
            self.error, self.src.label, self.src.path = None, None, self.slot.fbdev
            self.home.app_fb = self.slot.fbdev
            self.cp0_sent = None   # a new launcher: tell it the cp0 app

    def stop(self, wait=False):
        """Stops the slot off the loop (our launcher closes its app: up to 3 s); wait: until it has (service exit)."""
        if self.wanted:
            self.keys.give("cp0")
            if self.frozen:
                self.slot.thaw()
            self.gen += 1
            self.wanted, self.error, self.src.path, self.src.label = False, None, None, None
            self.src.frame, self.kb_on, self.kb_flash = None, False, 0.0
            h = self.home   # our launcher closes its app: Home again next time
            h.view, h.back_app, h.strip, h.frame, h.label, h.app_fb = "home", None, False, None, None, None
            h.menu = False
            self.cast_pw, self.cast_back = "", None   # Add went with the view; the keyboard is cp0's (above)
            self.lost = self.frozen = self.any_size = False
            with self.mode_lock:   # the next slot's apps read the size at start
                if self.slot.fbdev:
                    self._set_mode(self.slot.fbdev, (W, H))
            p = self.slot.proc
            if p:
                p.terminate()   # a start still waiting for the socket gives up now
            self._do(self.slot.stop)
        if wait:
            self.ops.join()

    def app(self):
        """The app open on top (its name), or None (the list, or no launcher). Frozen: the last one seen."""
        if self.frozen:
            return self.last_app
        st = self.launcher.status()
        return st.get("app") if st else None

    def active(self):
        """Apps mode runs with our launcher up and the CYD there: the chords and the keyboard hand-over act."""
        return self.wanted and self.slot.alive() and not (self.frozen or self.lost)

    def give_keyboard(self, to):
        """The keyboard to "cyd" or "cp0"; a tap on an app asks for it."""
        if to == "cp0" or self.active():
            self.keys.give(to)

    def _bg(self, fn):
        threading.Thread(target=fn, daemon=True).start()

    def close(self, which):
        """Closes the app on "cp0", "cyd" or "both" off the caller's thread; why not (nothing open), or None."""
        if which != "cp0" and self.cast and (self.cast_now or {}).get("busy"):   # a cast first: the apps stay
            return self.cast("stop") or CAST_STOPPED
        cp0 = _cp0() if which in ("cp0", "both") else None
        top = self.app() if which in ("cyd", "both") and self.slot.alive() else None
        if not (cp0 or top):
            return {"cp0": "No app on cp0", "cyd": "No app on the CYD"}.get(which, "No app open")
        if top:
            def go():
                with self.lost_lock:
                    if self.frozen:   # the CYD lost: our launcher runs again to close it, then is frozen again
                        self.frozen = False
                        self.slot.thaw()
                self.launcher.close()
                with self.lost_lock:   # not if the CYD came back meanwhile (linked() cleared lost)
                    if self.lost and not self.frozen:
                        self.frozen = True
                        self.slot.freeze()
            self._bg(go)
        if cp0:
            self._bg(lambda: close_tree(cp0[0]))
        return None

    def _top_busy(self):
        if self.lost:
            return "The CYD isn't connected"
        app = self.app()
        return "The CYD has %s: close it first" % app if app else None

    def open(self, id_):
        """Opens the app id on the CYD; why not, or None."""
        why = self._top_busy()
        if why:
            return why
        r = self._launch(id_)
        if r.get("ok"):
            self.show("app")   # from the grid, the Screens section and jbweb alike
            return None
        return r.get("error") or "the CYD's launcher refused"

    def _launch(self, id_):
        """Our launcher opens id_, the virtual screen first set to the size the app gets (it reads it at start)."""
        apps = desktop_apps()
        with self.mode_lock:
            self.any_size = any(e["any_size"] for e in apps if e["id"] == id_)
            self.launches += 1
        self._fit_mode()
        r = self.launcher.open(id_)
        if not r.get("ok"):
            self.any_size = False
        else:   # the grid's Recent order: last opened first
            recent = cydhome.parse_list(self.cfg.get("app_recent"), {e["id"] for e in apps})
            self._keep(app_recent=",".join(([id_] + [i for i in recent if i != id_])[:cydhome.RECENT_N]))
        return r

    def _fit_mode(self):
        """The virtual screen's mode: the CYD's whole screen for an AnySize app at Full screen, else 320x170. Set on a
        change only (each tick asks); a refused mode is logged and the app keeps the size it had."""
        want = (CYD_W, CYD_H) if self.any_size and self.home.fill == "full" else (W, H)
        path = self.slot.fbdev
        if want == self.fb_want or not path:
            return
        with self.mode_lock:   # the screen loop and an open's thread
            if want != self.fb_want:
                self._set_mode(path, want)

    def _set_mode(self, path, want):
        """fb_mode, mode_lock held; fb_wh is the size read back. A mode refused or not taken is logged and the app keeps
        the size it had."""
        self.fb_want = want
        try:
            fb_mode(path, *want)
            err = None
        except OSError as e:
            err = e
        try:   # what it is: an old cpzvfb (still loaded after an upgrade) answers success and stays 320x170
            self.fb_wh = tuple(fb_size(path))
        except OSError:
            pass
        if err is None and self.fb_wh != tuple(want):
            err = "the module stayed at %dx%d (an old cpzvfb still loaded?)" % self.fb_wh
        if err is not None:
            log.warning("mode Apps: the virtual screen at %dx%d: %s", want[0], want[1], err)
        self.src.size_at = float("-inf")   # TopSource reads its size on its next frame

    def move_up(self):
        """Closes the app on cp0 and opens the same one on the CYD (off the caller's thread); why not, or None."""
        c = _cp0()
        if not c:
            return "No app on cp0"
        if not c[2]:
            return "%s can't open on the CYD: not in its list" % c[1]
        why = self._top_busy()
        if why:
            return why

        def go():
            close_tree(c[0])
            r = self._launch(c[2])
            if r.get("ok"):
                self.show("app")
            else:
                self.msg = r.get("error") or "the CYD's launcher refused"
                log.warning("mode Apps: open %s on the CYD: %s", c[2], self.msg)
                self.label(self.msg, time.monotonic())
        self._bg(go)
        return None

    def linked(self, now):
        """Every pass with a picture link: the CYD is there (its launcher continues if it was lost)."""
        self.seen, self.asleep = now, False
        if self.lost or self.frozen:
            with self.lost_lock:
                was, self.lost = self.lost, False
                if self.frozen:   # whatever froze it: linked means running
                    self.frozen = False
                    self.slot.thaw()
                if was:
                    log.info("mode Apps: the CYD is back")

    def lost_tick(self, now):
        """No picture link for LOST_S (the CYD asleep doesn't count): our launcher and its app stop (SIGSTOP), the
        keyboard goes back to cp0."""
        with self.lost_lock:
            if not (self.wanted and not (self.asleep or self.lost) and now - self.seen >= LOST_S):
                return
            log.info("mode Apps: the CYD is lost: the top screen is frozen")
            self.lost = self.frozen = True
            self.slot.freeze()
        self.keys.give("cp0")

    def watch_tick(self, now):
        """The watcher's pass: the CYD lost; the app on top ending gives the keyboard back; the cp0 app's name to
        our launcher whenever it changes."""
        self.lost_tick(now)
        if self.wanted:
            self.keys.watch()   # again, if its reader ended
        if not self.active():   # the slot ended, Apps mode is off or the CYD is lost: cp0 keeps its keyboard
            self.keys.give("cp0")
            return
        n = self.launches   # before the status: an open while it's asked is newer than what it shows
        st = self.launcher.status()
        if st is not None:
            app = st.get("app")
            if self.last_app and not app:   # it ended: Home, cp0 has its keyboard, the virtual screen 320x170 (tick)
                self.keys.give("cp0")
                with self.mode_lock:   # not for an app opened (even the same one again) since it was seen
                    if self.launches == self.last_n:
                        self.any_size = False
                self.home.back_app = None
                if self.home.view == "app":
                    self.show("home")
            self.last_app = app
            if app:
                self.last_n = n
        c = _cp0()
        name = c[1] if c else ""
        self.home.running = c[1] if c else None   # Home's "cp0 is running" row: the HUD doesn't scan again
        if name != self.cp0_sent and self.launcher.cp0(name):
            self.cp0_sent = name

    def _watch(self):
        while True:
            try:
                self.watch_tick(time.monotonic())
            except Exception:   # noqa: BLE001: the watcher keeps watching
                log.exception("top")
            time.sleep(WATCH_S)

    def label(self, text, now):
        self.src.label, self.label_until = text, now + self.LABEL_S

    def woke(self, now):
        """The CYD is awake again: the wake touch doesn't leave the maze by itself."""
        self.asleep, self.seen = False, now
        if self.home.view == "maze":
            self.show("home")

    def show(self, view):
        """Home's view (the key strip goes with the app's frame, the menu closes)."""
        if self.cast_back is not None and view != "cast_add":   # leaving Add
            self._cast_leave()
        self.home.view, self.home.strip, self.home.menu, self.home.confirm = view, False, False, None
        if view in ("home", "custom", "grid"):
            self.refresh_home()
        if view == "maze":
            self.home.maze_cap = 0   # every maze starts at 5 fps

    def set_screen(self, w, h, layout):
        """Our own screens for the CYD's size and the Layout setting: BigSource (800x480) on a big screen when cairo
        is there, else HomeSource ("big" on a smaller screen too). A change keeps the view, the state and the graphs."""
        big = layout in ("auto", "big") and w >= cydbig.W and h >= cydbig.H
        why = ("screen too small" if layout == "big" and not big else
               "pycairo missing" if big and not cydbig.available() else None)
        if why:
            big = False
            if why not in self.said:
                self.said.add(why)
                log.warning("big screen UI off: %s", why)
        old = self.home
        if big == isinstance(old, cydbig.BigSource):
            return
        if self.cast_back is not None:   # Add is the big screen's: left
            self._cast_leave()
        new = cydbig.BigSource(self.dash) if big else cydhome.HomeSource(self.dash)
        for k in cydbig.SYNC:
            setattr(new, k, getattr(old, k))
        new.pressed = None
        if new.view in ("net", "tools", "ble", "cast", "cast_add", "cast_allowed"):   # the big screen's own pages
            new.view = "home"
        new.hist = old.hist
        if big:
            new._small.hist = old.hist   # BigSource's delegated views share it
        self.home = new
        self.refresh_home()

    def src_for(self, fill):
        """The picture for the Picture setting (Mirror's fill: "stretch", "zoom" or None): our own screens, or the
        app filled (TopSource, today's gestures and top bar)."""
        return self.src if self.home.view == "app" and fill and not self.home.menu else self.home

    def screensaver(self):
        """Home left alone (the service's rule): the maze; never with an app open on the CYD."""
        if self.home.view == "home" and not (self.home.back_app or self.last_app) and cydmaze:
            self.show("maze")

    def route_key(self, code, value):
        """cp0's keyboard while the CYD has it: an app's keys to the slot (a release always: nothing stays pressed
        there); on our own screens the arrows, Enter and Esc. While a cast is busy: to the cast."""
        if self.cast_key:
            return self.cast_key(code, value)
        h = self.home
        if h.view == "cast_add" and value:   # Cast's Add: typed into its fields (releases go to the slot, below)
            return self._cast_type(code)
        if h.view == "cast_allowed" and value == 1 and code == 1:   # Esc: back to the Cast page
            return self.show("cast")
        if h.menu and value == 1 and code == 1:   # Esc closes the menu
            h.menu = False
            return
        if h.view == "app" or value == 0:
            self.slot.key(code, value)
            return
        if value != 1:
            return
        if h.view == "maze" or code == 1:   # any key stops the maze; Esc: Home
            self.show("home")
        elif h.view == "home" and code == 28:
            self._press("apps", time.monotonic())
        elif h.view == "grid" and h.apps and code in self.MOVE:
            per, cols = getattr(h, "PER_PAGE", 8), getattr(h, "COLS", 4)
            move = self.MOVE[code] if abs(self.MOVE[code]) == 1 else cols * (1 if self.MOVE[code] > 0 else -1)
            self.sel = max(0, min(len(h.apps) - 1, self.sel + move))
            h.page = self.sel // per
            h.pressed = ("cell%d" % (self.sel % per), float("inf"))   # the highlight: a press until the next tap
        elif h.view == "grid" and h.apps and code == 28:
            self._open_app(self.sel, time.monotonic())

    def _open_app(self, i, now):
        self._open_id(self.home.apps[i]["id"])

    def _open_id(self, id_, native=True):
        if id_ == "cydscreen" and native and isinstance(self.home, cydbig.BigSource):
            if self.home.view == "app":
                self.home.back_app = self.last_app or "App"
            self.show("custom")
            return
        def go():   # the launcher's status and open: up to seconds
            why = self.open(id_)
            if why:
                self.msg = why
                self.src.label, self.label_until = why, _now() + self.OPEN_LABEL_S   # from the answer, not the press
        self._bg(go)

    def _keep(self, **kw):
        """Home's settings saved (kept in memory when the file can't be written); Home redrawn from them."""
        try:
            self.cfg.save(**kw)
        except OSError as e:
            self.cfg.values.update(kw)
            log.warning("cannot save the settings: %s", e)

    def refresh_home(self):
        """Home's slots, the grid's order and pins from the settings, against the apps installed now."""
        # shortcut: read on a view change only, so an app (un)installed while Home shows appears on the next one
        h = self.home
        h.installed = desktop_apps()
        p = self.prefs = cydhome.home_prefs(self.cfg.get, h.installed)
        h.stats, h.actions, h.order, h.pins = p["stats"], p["actions"], p["order"], p["pins"]
        if isinstance(h, cydbig.BigSource):   # the big Settings page's radio rows
            h.radios = {k: self.cfg.get(k) for k in cydbig.RADIOS} if self.has_radios else {}
            h.advanced = self.cfg.get("screen_ui") == "advanced"
            if h.section not in (tuple(cydbig.SECTIONS) + (("GPIO",) if h.has_gpio else ()) if h.advanced else ("Quick", "Home")):
                h.section = "Video" if h.advanced else "Quick"
            h.values = {k: self.cfg.get(k) for k in cydbig.CONTROLS}
            h.sd_mode = self.cfg.get("sd_mode")
            h.p4_stream = self.cfg.get("p4_stream")
            h.p4_fps = self.cfg.get("p4_fps")
        if h.view == "grid":
            h.apps = cydhome.order_apps(h.installed, p)

    def _custom(self, b):
        """Customise Home: a tap steps a slot to its next choice."""
        h, p = self.home, self.prefs

        def step(slots, i, choices):   # the next choice no other slot shows ("none" may repeat)
            choices = [c for c in choices if c == "none" or c == slots[i] or c not in slots]
            slots = list(slots)
            slots[i] = choices[(choices.index(slots[i]) + 1) % len(choices)] if slots[i] in choices else choices[0]
            return ",".join(slots)
        if isinstance(h, cydbig.BigSource):
            if b.startswith("tab_"):
                h.section = b[4:]
                return
            if b in ("ui_easy", "ui_advanced"):
                self._keep(screen_ui=b[3:])
                self.refresh_home()
                return
            if b == "more":
                self._open_id("cydscreen", native=False)
                return
            key = b[4:] if b.startswith("dec_") else b
            if key in cydbig.CONTROLS:
                _, labels, default = cydbig.CONTROLS[key]
                choices = tuple(labels)
                current = self.cfg.get(key)
                index = choices.index(current if current in choices else default)
                step = -1 if key != b else 1
                if key in cydbig.DIALS:
                    index = max(0, min(len(choices)-1, index + step))
                else:
                    index = (index + step) % len(choices)
                if current == choices[index]:
                    return
                self._keep(**{key: choices[index]})
                self.display_changed = True
                self.refresh_home()
                return
        if b.startswith("cs"):
            self._keep(home_stats=step(p["stats"], int(b[2:]), cydhome.STATS))
        elif b.startswith("ca"):
            self._keep(home_actions=step(p["actions"], int(b[2:]), cydhome.action_choices(h.installed)))
        elif b == "order":
            self._keep(app_order="az" if p["order"] == "recent" else "recent")
        elif b in cydbig.RADIOS:   # the service sends them to a board with radio switches
            self._keep(**{b: "off" if self.cfg.get(b) == "on" else "on"})
        elif b == "sd_mode":   # board -> cp0 -> off; the service sends it (or says why not)
            m = list(cydbig.SD_MODES)
            self._keep(sd_mode=m[(m.index(self.cfg.get(b)) + 1) % 3 if self.cfg.get(b) in m else 0])
        elif b == "back":
            self.show("home")
            return
        self.refresh_home()

    def _action(self, i, now):
        """A quick action on Home: an app opens; a toggle runs its ctl command, asking first before an off."""
        a = getattr(self.home, "quick", self.home.actions)[i]
        hud = self.home.hud or {}
        if a.startswith("app:"):
            self._open_id(a[4:])
        elif a not in cydhome.TOGGLES or a in self.home.busy:
            return
        elif hud.get("hotspot") is None:   # no status from jumpboxd
            self.label("JumpBox isn't running", now)
        elif cydhome.toggle_on(a, hud):
            self.asked, self.home.confirm = a, cydhome.ASK[a]
        else:
            self._ctl(a, cydhome.CMDS[a][0])

    def _ctl(self, a, line):
        """jumpboxd's command off the loop: the button shows "…" and ignores taps until it answers; an ERR is shown."""
        with self.busy_lock:
            self.home.busy += (a,)

        def go():
            try:
                ok, why = cydhome.ctl(line)
                if not ok:
                    self.src.label, self.label_until = why or "JumpBox refused", _now() + self.OPEN_LABEL_S
                cydhome.forget_slow()   # the next HUD read shows the new state
                self.hud_at = float("-inf")
            finally:
                with self.busy_lock:
                    self.home.busy = tuple(x for x in self.home.busy if x != a)
        self._bg(go)

    def _press(self, b, now):
        """A button let go on (Home's touch table); a Picture value ("off", "on", "zoom", "full") when the menu chose
        one."""
        h = self.home
        h.pressed = (b, time.monotonic() + self.PRESS_S)
        v = h.view
        if h.confirm:   # the question before an off: only Turn off acts
            h.confirm = None
            if b == "yes" and self.asked:
                self._ctl(self.asked, cydhome.CMDS[self.asked][1])
            return None
        if h.menu:   # a tap outside the panel (b "outside") and "close" just close it
            h.menu = False
            fit = {k: val for k, val, _ in cydhome.FITS}.get(b)
            if b == "home" and v == "app":
                h.back_app = self.last_app or "App"
                self.show("home")
            elif b == "cyd":
                self._open_id("cydscreen")
            elif b == "custom":
                self.show("custom")
            elif b == "exit":   # Full screen's
                self._exit()
            return fit
        if b in RAIL_VIEWS:   # the big screen's rail, in every view: an app left this way runs on (Back to it)
            if v == "app":
                h.back_app = self.last_app or "App"
            if RAIL_VIEWS[b] == "grid":
                h.page, self.sel = 0, 0
            self.show(RAIL_VIEWS[b])
            return None
        if v == "maze":
            if b == "fps":
                h.maze_cap = (h.maze_cap + 1) % len(cydhome.MAZE_CAPS)
            else:
                self.show("home")
        elif v == "home":
            if b == "apps":
                h.page, self.sel = 0, 0
                self.show("grid")   # the apps, in the grid's order (refresh_home)
            elif b == "back":
                self.show("app")
            elif b == "menu":
                h.menu = True
            elif b == "clock":
                if self.clock_taps and self.clock_taps.tap(now) and not (h.back_app or self.last_app):
                    self.show("maze")
            elif b.startswith("act"):
                self._action(int(b[3:]), now)
            elif b == "net":   # the big Home's Connections card
                self.show("net")
        elif v == "tools":
            self._tool(b, now)
        elif v in ("cast", "cast_add", "cast_allowed"):
            self._cast_press(b, now)
        elif v == "custom":
            self._custom(b)
        elif v == "grid":
            g = h.layout()
            if b.startswith("cell"):
                self._open_app(g[b][1], now)
            elif b in ("prev", "next"):
                h.page = max(0, min(h.page + (1 if b == "next" else -1), g["pages"] - 1))
                self.sel = h.page * getattr(h, "PER_PAGE", 8)   # the keyboard follows: the page's first app
                if h.pressed and h.pressed[1] == float("inf"):   # a keyboard highlight moves with it
                    h.pressed = ("cell0", float("inf"))
            elif b == "home":
                self.show("home")
        elif v == "detail" and b == "back":
            self.show("home")
        elif v == "app":
            if b == "exit":
                self._exit()
            elif b == "keys":
                h.strip = True
            elif b == "menu":
                h.menu = True
            elif b == "back":
                h.strip = False
            elif b in cydhome.STRIP_KEYS:
                self.slot.key(cydhome.STRIP_KEYS[b], 1)
                self.slot.key(cydhome.STRIP_KEYS[b], 0)

    def _pin(self, cell, now):
        """A grid tile held: pinned (first in the grid, in the order pinned) or unpinned."""
        h = self.home
        g = h.layout()
        if cell not in g:
            return
        id_ = h.apps[g[cell][1]]["id"]
        pins = self.prefs["pins"]
        self._keep(app_pins=",".join([i for i in pins if i != id_] + ([] if id_ in pins else [id_])))
        self.refresh_home()
        self.label("Unpinned" if id_ in pins else "Pinned", now)

    def _tool(self, b, now):
        """The big screen's Tools: the service's Wi-Fi and Bluetooth scans; ping and the reach test are LinkProbe's."""
        if b == "tool_cast" and self.cast:
            if self._cast_scan(now) == cydcast.NO_CAST:
                self.src.label, self.label_until = NO_CAST, now + self.OPEN_LABEL_S
            else:
                self.show("cast")
        elif b == "tool_scan" and self.scan:
            self.scan()
            self.src.label, self.label_until = "Wi-Fi scan…", now + self.OPEN_LABEL_S
        elif b == "tool_ble" and self.ble_scan:
            self.home.ble, self.ble_deadline = None, now + cydbig.BLE_TOOL_S + 5   # scanning
            self.show("ble")
            self.ble_scan()
        elif b in ("tool_ping", "tool_reach"):
            if any(e["id"] == "linkprobe" for e in self.home.installed):
                self._open_id("linkprobe")
            else:
                self.src.label, self.label_until = "LinkProbe isn't installed", now + self.OPEN_LABEL_S

    def ble_done(self, result):
        """The Bluetooth scan's devices (strongest first), or why it failed: the big screen's Bluetooth page."""
        self.ble_deadline = None
        if isinstance(self.home, cydbig.BigSource):
            self.home.ble = result

    def ble_failed(self):
        """The scan won't answer (the link went, or its time passed): "scan failed" instead of Scanning…."""
        if self.ble_deadline is not None:
            self.ble_done("scan failed")

    # ---- Cast (big screens, CAPS vnc): the page shows; the service and the board do the work ----
    def _cast_page(self, **kw):
        """BigSource.cast from what Top knows: the scan's sources, then saved ones it didn't find; the last source
        marked; kw (network, msg) as given."""
        h = self.home
        if not isinstance(h, cydbig.BigSource):
            return
        st = self.cast_now or {}
        last = (st["host"], st["port"]) if st.get("host") else None
        rows = None
        if self.cast_found is not None:
            rows, seen = [], set()
            for s in self.cast_found:   # started by address: the board needn't resolve the mDNS name
                ks = {(s["ip"], s["port"]), (s["host"], s["port"])}
                seen |= ks
                where = "%s:%d" % (s["ip"], s["port"])
                rows.append(((s["ip"], s["port"]), s["name"] or s["host"] or s["ip"],
                             "%s · %s" % (s["host"], where) if s["host"] else where, ks))
            for s in cydcast.load_saved(cydcast.CAST_PATH):
                k = (s["host"], s["port"])
                if k not in seen:
                    rows.append((k, s["name"] or s["host"], "saved · %s:%d" % k, {k}))
            rows = [(k, t, "last · " + sub if last in ks else sub) for k, t, sub, ks in rows]
        h.cast = dict(h.cast, rows=rows, last=last,
                      wifi_off=self.cfg.get("wifi_radio") == "off" or st.get("why") == "wifi_off",
                      accept=self.cfg.get("cast_accept") == "on" if self.cast_listen else None,
                      listening=bool(st.get("listening")),
                      allowed=[(d["addr"], d["name"]) for d in self.cast_allowed_now], **kw)

    def _cast_scan(self, now):
        self.cast_found, self.cast_deadline = None, now + CAST_SCAN_S + 5
        why = self.cast("scan")
        if why:
            self.cast_found, self.cast_deadline = [], None
        self._cast_page(msg=why or "")
        return why

    def _cast_start(self, host, port, password="", save=False):
        why = self.cast("start", host=host, port=port, password=password, save=save)
        self._cast_page(msg=why or "Connecting to %s…" % host)

    def _cast_press(self, b, now):
        h = self.home
        a = h.cast_add
        if b.startswith("cast_row"):
            rows = h.cast["rows"] or []
            if int(b[8:]) < len(rows):
                self.cast_tried = rows[int(b[8:])][0]
                self._cast_start(*self.cast_tried)   # no password typed: the board's saved one, if any
        elif b == "cast_accept":   # the service sends the setting to the board (cast_tick)
            on = self.cfg.get("cast_accept") != "on"
            self._keep(cast_accept="on" if on else "off")
            self._cast_page(msg="Accepting casts on port 5500 while the board's Wi-Fi is on: the PC or phone connects "
                                "to the board" if on else "Not accepting casts")
        elif b == "cast_allowed":
            self.show("cast_allowed")
            self._cast_page(msg="")
        elif b.startswith("cast_forget") or b == "cast_forget_all":
            i = None if b == "cast_forget_all" else int(b[11:])
            if i is None or i < len(self.cast_allowed_now):   # the device shown there, whatever the board's list is now
                self._cast_page(msg=self.cast("forget", device=None if i is None else self.cast_allowed_now[i]) or
                                "Forgotten")
        elif b == "cast_back":
            self.show("cast")
        elif b == "cast_scan":
            self._cast_scan(now)
        elif b == "cast_wifi":   # the user's choice, never automatic: the service's radio_tick sends RADIO
            self._keep(wifi_radio="on")
            if self.cast_now:
                self.cast_now = dict(self.cast_now, why="")
            self._cast_page(msg="Turning the board's Wi-Fi on: Scan in a moment")
        elif b == "cast_resume":
            self._cast_page(msg=self.cast("resume") or "Resuming…")
        elif b == "cast_add":   # the keyboard comes here until Add is left; a hand-back still pending is who gets it back
            pre, self.cast_prefill = self.cast_prefill, ""
            h.cast_add = dict(host=pre, pass_len=0, focus="pass" if pre else "host", save=False)
            self.cast_pw, self.cast_back = "", self.kb_return or self.keys.holder
            self.show("cast_add")
            self._cast_page(msg="")
            self.keys.give("cyd")
        elif b in ("cast_host", "cast_pass"):
            h.cast_add = dict(a, focus=b[5:])
        elif b == "cast_save":
            h.cast_add = dict(a, save=not a["save"])
        elif b == "cast_go":
            self._cast_go()
        elif b == "cast_cancel":
            self.show("cast")

    def _cast_type(self, code):
        """A key on Add (pressed or repeating): a character into the focused field, Tab, BackSpace, Enter, Esc."""
        a = self.home.cast_add
        host, focus = a["host"], a["focus"]
        if code == 15:
            focus = "pass" if focus == "host" else "host"
        elif code == 14:
            if focus == "pass":
                self.cast_pw = self.cast_pw[:-1]
            else:
                host = host[:-1]
        elif code in (28, 96):
            return self._cast_go()
        elif code == 1:
            return self.show("cast")
        else:
            c = cydcast.char_for(code, bool(self.keys.down & {42, 54}))
            if c and focus == "pass" and len(self.cast_pw) < cydcast.PASS_MAX:
                self.cast_pw += c
            elif c and focus == "host" and len(host) < 70:   # a host (63) and :port
                host += c
        self.home.cast_add = dict(a, host=host, focus=focus, pass_len=len(self.cast_pw))

    def _cast_go(self):
        """Add's Connect: the target and password checked here (why not: the message line), then Add left and the
        cast asked for."""
        a = self.home.cast_add
        try:
            host, port = cydcast.parse_target(a["host"])
            cydcast.check_password(self.cast_pw)
        except ValueError as e:
            self._cast_page(msg=str(e))
            return
        pw, self.cast_tried = self.cast_pw, None
        self.show("cast")   # the keyboard back first: a cast takes it from its rightful holder
        self._cast_start(host, port, pw, a["save"])

    def _cast_leave(self):
        """Add left: the password forgotten, the keyboard back to who had it."""
        h, back = self.home, self.cast_back
        self.cast_pw, self.cast_back, self.kb_return = "", None, back
        h.cast_add = dict(h.cast_add, pass_len=0)
        # off this thread: route_key (Esc, Enter) runs under the KeyRouter's lock, which give() takes
        self._bg(self._kb_settle)

    def _kb_settle(self):
        """The keyboard to whom it should have now: "cyd" if Add was opened again meanwhile, else who Add got it from."""
        want = "cyd" if self.cast_back is not None else self.kb_return
        if want:
            self.keys.give(want)
        if self.cast_back is None and self.kb_return == want:
            self.kb_return = None

    def cast_state(self, state):
        """Every VNC_STATE (the service's loop): the last source, and why a cast failed on the message line. A Cast
        row's cast that wants a password: Add opens next with that row's address (its saved password may be under
        another name: rows are started by address)."""
        self.cast_now = state
        msg = state["reason"] or state["why"] if state["state"] == "failed" else ""
        t = self.cast_tried
        if state["state"] == "failed" and state["why"] == "password" and t and (state["host"], state["port"]) == t:
            self.cast_prefill = "%s:%d" % t
            msg = "%s needs its password: Add has its address" % t[0]
        elif state["state"] == "asking" and state.get("needs_password"):
            msg = "%s asks to cast with its VNC password: type it now (Enter allows, Esc denies)" % state["host"]
        elif state["state"] == "asking":
            msg = "%s (%s) asks to cast: answer on the board" % (state["name"] or "A device", state["host"])
        if state["state"] != "connecting":
            self.cast_tried = None if state["state"] != "failed" else t
        self._cast_page(msg=msg)

    def cast_allowed(self, devices):
        """The board's devices allowed always ([{addr, name}]; None: this board can't Accept casts)."""
        self.cast_listen = devices is not None
        self.cast_allowed_now = list(devices or [])
        self._cast_page()

    def cast_network(self, net):
        """The board's Wi-Fi as a Cast page scan found it (WIFI_GET: state, ssid, ip; radio: its Wi-Fi switch)."""
        self._cast_page(network=cast_network_words(net))

    def cast_scanned(self, sources):
        """A scan's sources ([{ip, port, name, host}]): the Cast page's rows."""
        self.cast_found, self.cast_deadline = list(sources), None
        self._cast_page()

    def cast_refused(self, why):
        """The board refused an op the page asked for (a cast is on, nothing to resume...): the message line."""
        self._cast_page(msg=why)

    def _exit(self):
        """The frame's Exit (Full screen: the Menu's): the app closes, Home."""
        self._bg(self.launcher.close)   # up to 3 s
        self.home.back_app = None
        self.show("home")

    def _hud_tick(self, now):
        """The HUD read off the loop (hud_read runs subprocesses): each second on Home, every 5 s under an app (its
        status line)."""
        big = isinstance(self.home, cydbig.BigSource)   # its grid and Settings too: the battery frame cap follows
        every = {"home": 1.0, "net": 1.0, "app": 5.0, "grid": big and 1.0, "custom": big and 1.0}.get(self.home.view)
        if every and not self.hud_busy and now - self.hud_at >= every:
            self.hud_at, self.hud_busy = now, True
            self._bg(self._hud)

    def _hud(self):
        h = self.home   # set_screen may swap it meanwhile
        try:
            try:
                hud = dict(cydhome.hud_read(), **self.cyd)
                h.hud, h.warn = hud, cydhome.warn_level(hud)
                h.hist.add(hud, time.monotonic())
                if isinstance(h, cydbig.BigSource):   # the big Home's events and the Net page
                    h.events.feed(hud, time.time())
                    h.rates = cydhome.net_rates()
                    if h.view == "net":   # the addresses are for the Net page only (ip_addrs runs a process)
                        h.addrs = cydhome.ip_addrs()
            except Exception as e:   # noqa: BLE001: show "–", not the last good values
                h.hud, h.warn = {}, {}
                h.hist.add({}, time.monotonic())
                if repr(e) != self.hud_err:   # once per distinct error, not every second
                    self.hud_err = repr(e)
                    log.exception("mode Apps: HUD")
        finally:
            self.hud_busy = False

    def _home_hit(self, sx, sy):
        """What a touch on our own screens is on: a button, outside the open menu, or the maze (its counter aside)."""
        return cydhome.hit(self.home.layout(), sx, sy) or (
            "outside" if self.home.menu or self.home.confirm else "maze" if self.home.view == "maze" else None)

    def tick(self, taps, now, m):
        """taps: (x, y, down) on the CYD's screen since the last pass; m maps them (Mirror). "next" (the
        double tap, the top bar's Scale) or a Picture value: the service sets the Picture and calls label()."""
        scale = None
        if self.ble_deadline is not None and now >= self.ble_deadline:
            self.ble_failed()
        if self.cast_deadline is not None and now >= self.cast_deadline:   # the scan won't answer now
            self.cast_found, self.cast_deadline = [], None
            self._cast_page(msg="The board didn't answer the scan")
        if self.wanted and self.slot.proc is not None and not self.slot.alive() and not self.error:   # it ended
            self.error = self.slot.err or "the top screen stopped"
            self.src.label, self.label_until = self.error, float("inf")
        if self.wanted:
            self._fit_mode()
        self.home.any_size, self.home.full = self.any_size, self.fb_wh == (CYD_W, CYD_H)
        filled = m.src is self.src   # else our own screens (Home), drawn 1:1
        ev = []
        for x, y, down in taps:
            sx, sy = m.screen_to_source(x, y)
            if down and not self.touching:
                self.touching = True
                if filled:
                    self.bar_press = cydbar.hit(self.src.bar[0], sx, sy) if self.src.bar else None
                    self.on_app = self.bar_press is None
                else:   # a touch acts on what it went down on: the app, a button, the maze
                    ax, ay = self._small_xy(sx, sy)
                    self.on_app = (self.home.view == "app" and 0 <= ax < cydhome.W
                                   and cydhome.APP_Y <= ay < cydhome.BAR_Y and not self.home.menu)
                    self.bar_press = None if self.on_app else self._home_hit(sx, sy)
                    self.down_at = now
            if self.on_app:
                ev += self.gest.feed(x, y, down, now)
            elif filled and self.bar_press:   # the top bar: a button acts when let go on it, as the video's tap bar
                self.bar_until = now + self.BAR_HIDE_S
                b = None if down else cydbar.hit(self.src.bar[0], sx, sy)
                if b == self.bar_press and (b != self.bar_last[0] or now - self.bar_last[1] >= 0.1):
                    self.bar_last = (b, now)
                    if b == "close":
                        threading.Thread(target=self.launcher.close, daemon=True).start()   # up to 3 s
                        self.bar_until = 0.0
                    elif b == "keyboard":
                        self.give_keyboard("cyd")
                    else:
                        scale = "next"
            elif not filled and self.bar_press and not down:   # released on the button it went down on
                b = self._home_hit(sx, sy)
                if b == self.bar_press and (b != self.bar_last[0] or now - self.bar_last[1] >= 0.1):
                    self.bar_last = (b, now)
                    scale = self._press(b, now) or scale
            if not down:
                self.touching, self.bar_press, self.on_app = False, None, False
        if (self.touching and not filled and (self.bar_press or "").startswith("cell") and self.home.view == "grid"
                and now - self.down_at >= self.PIN_S):
            self._pin(self.bar_press, now)
            self.bar_press = None   # the release doesn't open it
        ev += self.gest.tick(now)
        for e in ev:
            if e[0] == "tap":
                sx, sy = m.screen_to_source(e[1], e[2])
                if filled and self.home.full and sx >= CYD_W - 40 and sy < 40:   # Full screen's corner: the Menu
                    self.home.menu = True
                    continue
                self.give_keyboard("cyd")
                if filled:   # shortcut: the slot's touchscreen stays 320x170 in Full screen, until apps use touch
                    sy = sy * H // self.src.h
                else:
                    sx, sy = self._small_xy(sx, sy)
                    sy -= cydhome.APP_Y   # the app's own pixels
                self.slot.touch(sx, sy, True)
                self.slot.touch(sx, sy, False)
            elif e[0] == "double":
                scale = "next"
            elif e[0] == "hold" and filled:
                self.bar_until, self.src.progress = now + self.BAR_HIDE_S, None
            elif e[0] == "progress" and filled:
                self.src.progress = e[1]
            else:
                self.src.progress = None
        if now >= self.bar_until or not filled:
            self.src.bar = None
        elif self.src.bar is None:
            lay = cydbar.layout(self.src.w, self.src.h, m.info["bar_y"] / m.view_h if m.view_h else 1.0,
                                cydbar.TOP_BUTTONS)
            self.src.bar = (lay, cydbar.draw(self.src.w, lay, {"text": self.last_app or "App"}))
        self._kb_frame(now, m)
        if now >= self.label_until:
            self.src.label = None
        self.home.label = self.src.label
        if not filled:
            self._hud_tick(now)
        return scale

    def _small_xy(self, sx, sy):
        """A point on our own screens in HomeSource's 320x240: BigSource draws the app view 2x, centred."""
        if isinstance(self.home, cydbig.BigSource):
            return (sx - cydbig.SMALL_X) // 2, sy // 2
        return sx, sy

    def _kb_frame(self, now, m):
        """Who has the keyboard, on the picture: a green frame while the CYD has it, white for LABEL_S when it goes
        back, each hand-over named by a label (Fill screen and Zoom have no status line). Lost or ended: none."""
        active = self.active()
        on = active and self.keys.holder == "cyd"
        if on != self.kb_on and active:
            self.label("Keyboard: here" if on else "Keyboard: cp0", now)
            self.kb_flash = 0.0 if on else now + self.LABEL_S
        self.kb_on = on
        colour = self.KB_ON if on else self.KB_BACK if active and now < self.kb_flash else None
        x0, x1 = 0, self.src.w - 1
        if m.view_h and m.zoom:   # the CYD crops the sides: the frame goes on the columns it shows
            x0 = max(0, m.screen_to_source(0, 0)[0])
            x1 = min(x1, m.screen_to_source(m.info["w"] - 1, 0)[0])
        self.src.frame = colour is not None and (colour, x0, x1, min(self.src.h, m.vh) - 1) or None
        self.home.frame, self.home.kb = colour, "cyd" if on else "cp0"   # around the app at 1:1, else the screen


def screens(top, apps_mode):
    """The Screens section's state (app socket command screens)."""
    on = bool(top and top.wanted and top.slot.alive())
    st = (None if top.lost else top.launcher.status()) if on else None
    c = cp0_app()
    return {"apps_mode": apps_mode, "keyboard": top.keys.holder if top else "cp0",
            "top": {"app": st.get("app") if st else top.last_app if on else None,
                    "id": st.get("id") if st else None, "frozen": bool(on and top.lost)},
            "cp0": {"app": c[1] if c else None}, "apps": [{"id": e["id"], "name": e["name"]} for e in desktop_apps()],
            "error": top and (top.error or top.msg) or ""}
