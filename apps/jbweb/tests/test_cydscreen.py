"""The CYD screen module (cydscreen's app socket): the client against a fake server (absent, ok, error, timeout), the
actions' checks, and the capture download streamed in capture-read pieces."""
import base64
import json
import os
import socket
import tempfile
import threading
import unittest

from jbweb import cydsock
from jbweb.modules.cyd import Cyd, check_setting
from tests.test_modules import Base, call, jcall

CAP = "cyd-20261203-101500.pcap"
SCHEMA = {"brightness": {"type": "int", "min": 1, "max": 100, "label": "Brightness"},
          "rotate": {"type": "choice", "choices": ["0", "90", "180", "270"], "label": "Rotation"},
          "touch": {"type": "bool", "label": "Touch"}, "name": {"type": "str", "label": "Name"}}


class FakeCyd:
    """A unix socket speaking the contract: one JSON per line; handler(req) -> reply dict, or None for no reply."""

    def __init__(self, path, handler):
        self.path, self.handler, self.got = path, handler, []
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.bind(path)
        self.s.listen(8)
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            threading.Thread(target=self.conn, args=(c,), daemon=True).start()

    def conn(self, c):
        f = c.makefile("rwb")
        try:
            for line in f:
                req = json.loads(line)
                self.got.append(req)
                rep = self.handler(req)
                if rep is None:
                    threading.Event().wait(3)
                    return
                f.write(json.dumps(rep).encode() + b"\n")
                f.flush()
        except (OSError, ValueError):
            pass
        finally:
            c.close()

    def close(self):
        try:
            self.s.shutdown(socket.SHUT_RDWR)   # wakes the blocked accept()
        except OSError:
            pass
        self.s.close()
        os.unlink(self.path)


PCAP = bytes(range(256)) * 600   # 153,600 bytes: three pieces


def handler(req):
    cmd = req["cmd"]
    if cmd == "status":
        return {"ok": True, "version": "0.2.0", "link": "usb", "fw": "1.0", "fw_bundled": "1.1", "busy": "none"}
    if cmd == "settings":
        return {"ok": True, "values": {"brightness": 80}, "schema": SCHEMA}
    if cmd == "set":
        return {"ok": True, "values": {req["key"]: req["value"]}}
    if cmd == "capture-read":
        off, n = req["offset"], req["len"]
        piece = PCAP[off:off + n]
        return {"ok": True, "data": base64.b64encode(piece).decode(), "eof": off + n >= len(PCAP), "size": len(PCAP)}
    if cmd == "sinks":
        return {"ok": True, "default": "alsa_out", "sinks": ["alsa_out", "bt_speaker"]}
    if cmd == "videos":
        return {"ok": True, "files": ["a.mp4"]}
    if cmd in ("video", "video-pause", "video-mute", "video-volume", "screens", "screens-keyboard", "screens-close", "screens-open",
               "screens-move-up"):
        return {"ok": True}
    if cmd == "hang":
        return None
    if cmd == "monitor":
        return {"ok": True}
    return {"ok": False, "err": "busy: scan running"}


class Client(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.d.name, "app.sock")

    def tearDown(self):
        self.d.cleanup()

    def test_absent(self):
        with self.assertRaises(cydsock.CydDown) as c:
            cydsock.request({"cmd": "status"}, 1, self.path)
        self.assertEqual(str(c.exception), cydsock.DOWN)

    def test_refused(self):   # a stale socket file nobody listens on
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(self.path)
        s.close()
        with self.assertRaises(cydsock.CydDown):
            cydsock.request({"cmd": "status"}, 1, self.path)

    def test_ok_error_timeout(self):
        f = FakeCyd(self.path, handler)
        try:
            self.assertEqual(cydsock.request({"cmd": "status"}, 1, self.path)["link"], "usb")
            with self.assertRaises(cydsock.CydError) as c:
                cydsock.request({"cmd": "scan"}, 1, self.path)
            self.assertEqual(str(c.exception), "busy: scan running")
            with self.assertRaises(cydsock.CydDown):
                cydsock.request({"cmd": "hang"}, 0.3, self.path)
            with self.assertRaises(cydsock.CydError):
                cydsock.request({"cmd": "x" * 5000}, 1, self.path)
        finally:
            f.close()

    def test_check_setting(self):
        self.assertEqual(check_setting(SCHEMA, "brightness", 50), 50)
        self.assertEqual(check_setting(SCHEMA, "rotate", "90"), "90")
        self.assertIs(check_setting(SCHEMA, "touch", False), False)
        for k, v in [("brightness", 0), ("brightness", 101), ("brightness", True), ("brightness", "5"), ("rotate", "45"),
                     ("touch", 1), ("name", "a\nb"), ("name", "x" * 65), ("nope", 1), ("bad key!", 1)]:
            with self.assertRaises(ValueError, msg=(k, v)):
                check_setting(SCHEMA, k, v)


class BorrowWaits(unittest.TestCase):
    """On grove_wifi cydscreen answers a borrowed op only once Grove is linked (up to GROVE_WAIT_S 15 s, then a 5 s job
    wait; a scan then up to 8 s for its result; a Wi-Fi setup's join check 20 s plus its jobs): jbweb must wait that
    long. The service's delay is injected: a request whose timeout is shorter than it fails as the real socket would."""
    WORST = {"monitor": 15 + 5, "firmware-update": 15 + 5, "scan": 15 + 5 + 8, "set": 20 + 5 + 5}

    def setUp(self):
        self.saved = cydsock.request

        def request(obj, timeout=2.0, path=None):
            if obj["cmd"] == "settings":
                return {"ok": True, "schema": {"setup": {"type": "choice", "choices": ["grove", "wifi"]}}}
            if timeout < self.WORST[obj["cmd"]]:
                raise cydsock.CydDown("CYD Screen didn't answer in time")
            return {"ok": True}
        cydsock.request = request

    def tearDown(self):
        cydsock.request = self.saved

    def run_(self, name, body):
        self.assertEqual(Cyd(path="/nonexistent").actions()[name](body), {"ok": True})

    def test_monitor_waits_for_grove(self):
        self.run_("monitor", {"channel": 6, "seconds": 60})

    def test_firmware_update_waits_for_grove(self):
        self.run_("firmware-update", {})

    def test_scan_waits_for_grove_and_its_result(self):
        self.run_("scan", {})

    def test_setup_switch_waits_for_the_join_check(self):
        self.run_("set", {"key": "setup", "value": "wifi"})


class Module(Base):
    known = {"cyd": ("CYD screen", False)}

    def loader(self, mid):
        return Cyd(path=self.sock)

    def reply(self, line):
        return b"OK\n"

    async def asyncSetUp(self):
        self.sd = tempfile.TemporaryDirectory()
        self.sock = os.path.join(self.sd.name, "app.sock")
        await super().asyncSetUp()
        self.mods.load()

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.sd.cleanup()

    async def test_not_running(self):
        st, j = await jcall(self.port, "POST", "/api/m/cyd/state", {})
        self.assertEqual((st, j), (200, {"running": False, "msg": cydsock.DOWN}))
        st, j = await jcall(self.port, "POST", "/api/m/cyd/scan", {})
        self.assertEqual((st, j["err"], j["down"]), (503, cydsock.DOWN, True))
        self.assertEqual(self.mods.live["cyd"][0].status(), {"running": False})

    async def test_actions_and_checks(self):
        f = FakeCyd(self.sock, handler)
        try:
            st, j = await jcall(self.port, "POST", "/api/m/cyd/state", {})
            self.assertEqual((st, j["running"], j["fw_bundled"]), (200, True, "1.1"))
            st, j = await jcall(self.port, "POST", "/api/m/cyd/set", {"key": "brightness", "value": 40})
            self.assertEqual((st, j["values"]), (200, {"brightness": 40}))
            st, j = await jcall(self.port, "POST", "/api/m/cyd/set", {"key": "brightness", "value": 400})
            self.assertEqual(st, 400)
            st, j = await jcall(self.port, "POST", "/api/m/cyd/scan", {})
            self.assertEqual((st, j["err"]), (409, "busy: scan running"))
            for body in ({"channel": 0, "seconds": 60}, {"channel": 6, "seconds": 5}, {"channel": 6, "seconds": 60, "hop": "yes"},
                         {"channel": 6, "seconds": 4000}):
                st, _ = await jcall(self.port, "POST", "/api/m/cyd/monitor", body)
                self.assertEqual(st, 400, body)
            st, _ = await jcall(self.port, "POST", "/api/m/cyd/monitor", {"channel": 6, "seconds": 60, "hop": False, "full": True})
            self.assertEqual(st, 200)
            self.assertEqual(f.got[-1], {"cmd": "monitor", "hop": False, "channel": 6, "seconds": 60, "full": True})
            for name in ("../etc/passwd", "cyd-2026-1.pcap", "cyd-20261203-101500.pcap.x"):
                st, _ = await jcall(self.port, "POST", "/api/m/cyd/capture-delete", {"name": name})
                self.assertEqual(st, 400, name)
            n = len(f.got)
            st, _ = await jcall(self.port, "POST", "/api/m/cyd/bench", {"seconds": 11})
            self.assertEqual((st, len(f.got)), (400, n))   # never sent
            logged = [r["text"] for r in self.store.log_get(kind="action")]
            self.assertFalse([t for t in logged if "cyd/state" in t])   # polled reads stay out of the action log
            self.assertIn("cyd/monitor: ok", logged)
        finally:
            f.close()

    async def test_video_controls_pass_through(self):
        f = FakeCyd(self.sock, handler)
        try:
            n = len(f.got)
            for a, body in (("video-volume", {"step": 5}), ("video-volume", {"step": 0}), ("video-volume", {"step": True}), ("video-volume", {"step": "1"}),
                            ("video-volume", {"percent": 151}), ("video-volume", {"percent": -1}), ("video-volume", {"percent": 5.0}),
                            ("video-volume", {"percent": True}), ("video-volume", {}), ("video-pause", {"paused": 1}), ("video-pause", {"paused": "yes"}),
                            ("video-mute", {"muted": 0})):
                st, _ = await jcall(self.port, "POST", "/api/m/cyd/" + a, body)
                self.assertEqual(st, 400, (a, body))
            self.assertEqual(len(f.got), n)   # none reached the service
            for a, body, want in (("video-volume", {"step": 1}, {"cmd": "video-volume", "step": 1}),
                                  ("video-volume", {"step": -1}, {"cmd": "video-volume", "step": -1}),
                                  ("video-volume", {"percent": 150}, {"cmd": "video-volume", "percent": 150}),
                                  ("video-volume", {"percent": 0}, {"cmd": "video-volume", "percent": 0}),
                                  ("video-pause", {}, {"cmd": "video-pause"}), ("video-pause", {"paused": False}, {"cmd": "video-pause", "paused": False}),
                                  ("video-mute", {}, {"cmd": "video-mute"}), ("video-mute", {"muted": True}, {"cmd": "video-mute", "muted": True}),
                                  ("videos", {}, {"cmd": "videos"})):
                st, j = await jcall(self.port, "POST", "/api/m/cyd/" + a, body)
                self.assertEqual(st, 200, (a, body))
                self.assertEqual(f.got[-1], want)
            self.assertEqual(j["files"], ["a.mp4"])
        finally:
            f.close()

    async def test_screens_commands_validate_and_pass_through(self):
        f = FakeCyd(self.sock, handler)
        try:
            n = len(f.got)
            for a, body in (("screens-keyboard", {}), ("screens-keyboard", {"to": "both"}), ("screens-keyboard", {"to": 1}),
                            ("screens-close", {}), ("screens-close", {"which": "top"}), ("screens-close", {"which": ["cp0"]}),
                            ("screens-open", {}), ("screens-open", {"id": "../x"}), ("screens-open", {"id": "a b"}), ("screens-open", {"id": ""}),
                            ("screens-open", {"id": "a" * 64}), ("screens-open", {"id": 5})):
                st, _ = await jcall(self.port, "POST", "/api/m/cyd/" + a, body)
                self.assertEqual(st, 400, (a, body))
            self.assertEqual(len(f.got), n)   # none reached the service
            for a, body, want in (("screens", {}, {"cmd": "screens"}),
                                  ("screens-keyboard", {"to": "toggle"}, {"cmd": "screens-keyboard", "to": "toggle"}),
                                  ("screens-keyboard", {"to": "cp0"}, {"cmd": "screens-keyboard", "to": "cp0"}),
                                  ("screens-keyboard", {"to": "cyd"}, {"cmd": "screens-keyboard", "to": "cyd"}),
                                  ("screens-close", {"which": "both"}, {"cmd": "screens-close", "which": "both"}),
                                  ("screens-close", {"which": "cp0"}, {"cmd": "screens-close", "which": "cp0"}),
                                  ("screens-close", {"which": "cyd"}, {"cmd": "screens-close", "which": "cyd"}),
                                  ("screens-open", {"id": "my.app-1_x"}, {"cmd": "screens-open", "id": "my.app-1_x"}),
                                  ("screens-open", {"id": "a" * 63}, {"cmd": "screens-open", "id": "a" * 63}),
                                  ("screens-move-up", {}, {"cmd": "screens-move-up"}),):
                st, _ = await jcall(self.port, "POST", "/api/m/cyd/" + a, body)
                self.assertEqual(st, 200, (a, body))
                self.assertEqual(f.got[-1], want)
            logged = [r["text"] for r in self.store.log_get(kind="action")]
            self.assertFalse([t for t in logged if "cyd/screens:" in t])   # the polled read stays out of the action log
            self.assertTrue([t for t in logged if "screens-close" in t])    # a close is logged
        finally:
            f.close()

    async def test_no_top_key_action(self):   # keys reach the CYD only through the controlled screen mirror
        f = FakeCyd(self.sock, handler)
        try:
            n = len(f.got)
            for body in ({"code": 30, "value": 1}, {}):
                st, _ = await jcall(self.port, "POST", "/api/m/cyd/top-key", body)
                self.assertTrue(400 <= st < 500, (st, body))
            self.assertEqual(len(f.got), n)   # nothing reached the service
        finally:
            f.close()

    async def test_video_action_validates_source(self):
        f = FakeCyd(self.sock, handler)
        try:
            n = len(f.got)
            for body in ({}, {"source": "movie"}, {"source": "file:"}, {"source": "file:../x"}, {"source": "file:a/b.mp4"}, {"source": "file:" + "a" * 81},
                         {"source": "file:.hidden"}, {"source": "url:ftp://x"}, {"source": "url:https://x/" + "a" * 500}, {"source": "url:https://a b"},
                         {"source": "pattern", "seconds": 3601}, {"source": "pattern", "seconds": -1}, {"source": "pattern", "seconds": True},
                         {"source": "pattern", "sink": "nope"}, {"source": "pattern", "sink": 5},
                         {"source": "pattern", "picture": "quarter"}, {"source": "pattern", "quality": 65},
                         {"source": "pattern", "quality": "50"}, {"source": "pattern", "quality": 50.0}):
                st, _ = await jcall(self.port, "POST", "/api/m/cyd/video", body)
                self.assertEqual(st, 400, body)
            self.assertEqual([g["cmd"] for g in f.got[n:]].count("video"), 0)   # none reached the service
            st, r = await jcall(self.port, "POST", "/api/m/cyd/video", {"source": "pattern", "quality": 65})
            self.assertIn("30, 40, 50, 60, 70, 80, 90 or 95", json.dumps(r))   # the real choices
            d = {"picture": "half", "quality": 50}   # the defaults: half size, q50
            for body, want in (({"source": "pattern"}, dict(d, cmd="video", source="pattern", seconds=0)),
                               ({"source": "file:My Clip-1.mp4", "seconds": 60, "picture": "full", "quality": 70},
                                {"cmd": "video", "source": "file:My Clip-1.mp4", "seconds": 60, "picture": "full", "quality": 70}),
                               ({"source": "url:https://youtu.be/x?t=1", "sink": "bt_speaker", "quality": 40},
                                {"cmd": "video", "source": "url:https://youtu.be/x?t=1", "sink": "bt_speaker", "seconds": 0,
                                 "picture": "half", "quality": 40})):
                st, _ = await jcall(self.port, "POST", "/api/m/cyd/video", body)
                self.assertEqual(st, 200, body)
                self.assertEqual(f.got[-1], want)
            for a, cmd in (("video-stop", "video-stop"), ("video-state", "video-state"), ("sinks", "sinks")):
                await jcall(self.port, "POST", "/api/m/cyd/" + a, {})
                self.assertEqual(f.got[-1]["cmd"], cmd)
            logged = [r["text"] for r in self.store.log_get(kind="action")]
            self.assertFalse([t for t in logged if "video-state" in t or "sinks" in t])   # polled reads stay out of the log
        finally:
            f.close()

    async def test_capture_download(self):
        f = FakeCyd(self.sock, handler)
        try:
            st, hdrs, body = await call(self.port, "GET", "/api/m/cyd/capture?name=" + CAP)
            self.assertEqual(st, 200)
            self.assertEqual(hdrs["content-type"], "application/vnd.tcpdump.pcap")
            self.assertEqual(hdrs["content-length"], str(len(PCAP)))
            self.assertIn(CAP, hdrs["content-disposition"])
            self.assertEqual(body, PCAP)
            self.assertEqual([g["offset"] for g in f.got if g["cmd"] == "capture-read"], [0, 65536, 131072])
            st, _, _ = await call(self.port, "GET", "/api/m/cyd/capture?name=../x.pcap")
            self.assertEqual(st, 400)
        finally:
            f.close()
        st, _, _ = await call(self.port, "GET", "/api/m/cyd/capture?name=" + CAP)
        self.assertEqual(st, 503)

    async def test_download_needs_login(self):
        self.app.authenticate = lambda req: None
        st, _, _ = await call(self.port, "GET", "/api/m/cyd/capture?name=" + CAP)
        self.assertEqual(st, 401)


if __name__ == "__main__":
    unittest.main()
