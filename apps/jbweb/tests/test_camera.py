import asyncio
import base64
import os
import re
import shutil
import socket
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from jbweb.modules.camera import Camera
from jbweb.power import Power
from tests.test_cam_manager import FAKE, gone
from tests.test_fmp4 import find, parse
from tests.test_intercom import Client
from tests.test_modules import Base, call, jcall
from tests.util import until

DAY = "2026-11-27"


class CamBase(Base):
    known = {"camera": ("Camera", True)}

    def loader(self, mid):
        return Camera(cmd_vid=os.path.join(self.bin, "rpicam-vid"), cmd_still=os.path.join(self.bin, "rpicam-still"),
                      clock=lambda: self.now)

    def reply(self, line):
        return b"OK\n"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.bin = os.path.join(self.d.name, "bin")
        os.makedirs(self.bin)
        for name in ("rpicam-vid", "rpicam-still"):
            shutil.copy(FAKE, os.path.join(self.bin, name))
            os.chmod(os.path.join(self.bin, name), 0o755)
        env = mock.patch.dict(os.environ, {})
        env.start()
        self.addCleanup(env.stop)
        for k in [k for k in os.environ if k.startswith("FAKE_")]:
            del os.environ[k]
        self.now = 1000.0
        self.store.set("mod.camera.s.live_fps", 10)
        self.mods.load()

    async def asyncTearDown(self):
        mod = self.mod
        await super().asyncTearDown()
        if mod:
            await asyncio.get_running_loop().run_in_executor(None, mod.cam.close)

    @property
    def mod(self):
        e = self.mods.live.get("camera")
        return e[0] if e else None

    async def live(self, sock=None):
        """GET live: (status, head, reader, writer)."""
        if sock:
            r, w = await asyncio.open_connection(sock=sock)
        else:
            r, w = await asyncio.open_connection("127.0.0.1", self.port)
        self.addCleanup(w.close)
        w.write(b"GET /api/m/camera/live HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 20)
        return int(head.split()[1]), head.decode(), r, w

    @staticmethod
    async def part(r, timeout=20):
        hdr = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), timeout)
        assert hdr.startswith(b"--jbwframe\r\nContent-Type: image/jpeg\r\n"), hdr
        n = int(re.search(rb"Content-Length: ([0-9]+)", hdr).group(1))
        body = await asyncio.wait_for(r.readexactly(n + 2), timeout)
        assert body.endswith(b"\r\n")
        return body[:-2]

    async def ws(self, protocol="jbw.x", sock=None, path="live.ws"):
        """Open live.ws: a Client (status set) with .hello, the first control message, when it upgraded."""
        if sock:
            r, w = await asyncio.open_connection(sock=sock)
        else:
            r, w = await asyncio.open_connection("127.0.0.1", self.port)
        self.addCleanup(w.close)
        key = base64.b64encode(os.urandom(16)).decode()
        w.write(("GET /api/m/camera/%s HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\n"
                 "Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: %s\r\n"
                 "Sec-WebSocket-Protocol: %s\r\n\r\n" % (path, key, protocol)).encode())
        head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 20)
        c = Client(r, w)
        c.status = int(head.split()[1])
        c.hello = await c.recv_ctrl(20) if c.status == 101 else None
        return c

    @staticmethod
    async def au(c, timeout=20):
        """Next video message: (key, ts_ms, frame number, access unit)."""
        while True:
            m = await c.recv(timeout)
            assert m is not None, "closed"
            if m[:1] == b"\x01":
                key, ts = m[1] & 1, int.from_bytes(m[2:6], "big")
                return bool(key), ts, int(re.search(rb"\x88f([0-9]+) ", m[6:]).group(1)), m[6:]

    async def small_sock(self):
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16384)
        s.setblocking(False)
        await asyncio.get_running_loop().sock_connect(s, ("127.0.0.1", self.port))
        return s

    @staticmethod
    def num(jpg):
        return int(re.match(rb"\xff\xd8frame([0-9]+)", jpg).group(1))


class CameraTest(CamBase):
    async def test_snapshot_jpeg(self):
        st, h, body = await call(self.port, "GET", "/api/m/camera/snapshot.jpg")
        self.assertEqual(st, 200)
        self.assertEqual(h["content-type"], "image/jpeg")
        self.assertEqual(h["cache-control"], "no-store")
        self.assertTrue(body.startswith(b"\xff\xd8still ") and body.endswith(b"\xff\xd9"))
        self.assertIn(b"--width 1640 --height 1232 -q 80", body)

    async def test_snapshot_busy_409(self):
        os.environ["FAKE_BUSY"] = "1"
        st, b = await jcall(self.port, "GET", "/api/m/camera/snapshot.jpg")
        self.assertEqual((st, b["err"]), (409, "Camera in use by another app"))
        st, s = await jcall(self.port, "GET", "/api/m/camera/status")
        self.assertEqual((s["state"], s["err"]), ("busy", "Camera in use by another app"))

    async def test_status_fields(self):
        st, s = await jcall(self.port, "GET", "/api/m/camera/status")
        self.assertEqual(st, 200)
        self.assertEqual(set(s), {"state", "codec", "viewers", "fps", "kbps", "stalled_s", "next_timelapse", "motion",
                                  "err"})
        self.assertEqual((s["state"], s["viewers"], s["err"]), ("idle", 0, None))

    async def test_live_multipart_frames(self):
        st, head, r, w = await self.live()
        self.assertEqual(st, 200)
        self.assertIn("Content-Type: multipart/x-mixed-replace; boundary=jbwframe", head)
        self.assertIn("Cache-Control: no-store", head)
        self.assertIn("Connection: close", head)
        nums = [self.num(await self.part(r)) for _ in range(3)]
        self.assertEqual(nums, sorted(set(nums)))
        st, s = await jcall(self.port, "GET", "/api/m/camera/status")
        self.assertEqual((s["state"], s["viewers"]), ("live", 1))
        w.close()
        await until(lambda: self.mod.viewers == 0 and self.mod.cam.state == "idle")

    async def test_live_third_viewer_409(self):
        a = await self.live()
        b = await self.live()
        await self.part(a[2])
        await self.part(b[2])
        st, b3 = await jcall(self.port, "GET", "/api/m/camera/live")
        self.assertEqual((st, b3["err"]), (409, "Too many viewers"))
        self.assertEqual(len(self.mod.cam._viewers), 2)

    async def test_live_timeout_ends_stream(self):
        self.mod.MINUTE = 1  # live_timeout_min 5 -> 5 s: room for a slow first frame under load
        t = time.monotonic()
        st, _, r, w = await self.live()
        await self.part(r)
        rest = await asyncio.wait_for(r.read(), 15)  # EOF: the server ended the stream
        self.assertLess(time.monotonic() - t, 8)
        self.assertTrue(rest.endswith(b"--jbwframe--\r\n"))
        await until(lambda: self.mod.viewers == 0 and self.mod.cam.state == "idle")

    async def test_live_busy_ends_stream(self):
        os.environ["FAKE_BUSY"] = "1"
        st, _, r, w = await self.live()
        if st == 200:
            await asyncio.wait_for(r.read(), 10)
        else:
            self.assertEqual(st, 409)
        await until(lambda: self.mod.viewers == 0)
        st, s = await jcall(self.port, "GET", "/api/m/camera/status")
        self.assertEqual((s["state"], s["err"]), ("busy", "Camera in use by another app"))  # wait_frame's exception kept

    async def test_slow_viewer_gets_latest_only(self):
        os.environ["FAKE_PAD"] = "400000"
        os.environ["FAKE_STALL"] = "40"  # a fixed last frame (4 s at 10 fps, inside the 15 s watchdog): no rate race
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16384)
        s.setblocking(False)
        await asyncio.get_running_loop().sock_connect(s, ("127.0.0.1", self.port))
        st, _, r, w = await self.live(sock=s)
        nums = [self.num(await self.part(r))]
        await until(lambda: (l := self.mod.cam.latest()) and self.num(l[1]) == 40)  # paused reader meanwhile
        while nums[-1] != 40:
            nums.append(self.num(await self.part(r)))
        self.assertLess(len(nums), 20)  # a few in flight in socket buffers, not a backlog of every frame
        self.assertTrue(any(b - a > 1 for a, b in zip(nums, nums[1:])), nums)  # stale frames were skipped

    async def test_save_stores_viewed_snapshot(self):
        st, _, shown = await call(self.port, "GET", "/api/m/camera/snapshot.jpg")
        self.assertEqual(st, 200)
        self.assertIn(b"-q 80", shown)
        st, _ = await jcall(self.port, "POST", "/api/m/camera/settings", {"snap_quality": 50})
        self.assertEqual(st, 200)
        st, b = await jcall(self.port, "POST", "/api/m/camera/snapshot", {})
        self.assertEqual(st, 200)
        self.assertRegex(b["name"], r"^[0-9]{4}-[0-9]{2}-[0-9]{2}/[0-9]{6}-snap\.jpg$")
        with open(os.path.join(self.d.name, "camera", b["name"]), "rb") as f:
            self.assertEqual(f.read(), shown)  # exactly what the user saw
        self.now += 121  # held bytes expire after 2 min: a fresh still at the new settings
        st, b = await jcall(self.port, "POST", "/api/m/camera/snapshot", {})
        with open(os.path.join(self.d.name, "camera", b["name"]), "rb") as f:
            self.assertIn(b"-q 50", f.read())
        st, d = await jcall(self.port, "POST", "/api/m/camera/days", {})
        self.assertEqual(len(d["days"]), 1)
        st, p = await jcall(self.port, "POST", "/api/m/camera/photos", {"day": d["days"][0]})
        self.assertEqual([x["tag"] for x in p["photos"]], ["snap", "snap"])

    async def test_save_during_live_is_live_frame(self):
        st, _, r, w = await self.live()
        await self.part(r)
        st, b = await jcall(self.port, "POST", "/api/m/camera/snapshot", {})
        with open(os.path.join(self.d.name, "camera", b["name"]), "rb") as f:
            self.assertTrue(f.read().startswith(b"\xff\xd8frame"))

    async def test_photo_route_rejects_traversal(self):
        ddir = os.path.join(self.d.name, "camera", DAY)
        os.makedirs(ddir)
        with open(os.path.join(ddir, "120000-snap.jpg"), "wb") as f:
            f.write(b"\xff\xd8ok\xff\xd9")
        secret = os.path.join(self.d.name, "secret")
        with open(secret, "wb") as f:
            f.write(b"secret")
        os.symlink(secret, os.path.join(ddir, "120001-snap.jpg"))
        st, h, body = await call(self.port, "GET", "/api/m/camera/photo?day=%s&name=120000-snap.jpg" % DAY)
        self.assertEqual((st, h["content-type"], body), (200, "image/jpeg", b"\xff\xd8ok\xff\xd9"))
        for q in ("day=..&name=120000-snap.jpg", "day=%s&name=..%%2F..%%2Fsecret" % DAY,
                  "day=%s&name=120001-snap.jpg" % DAY, "day=%s" % DAY, ""):
            st, _, body = await call(self.port, "GET", "/api/m/camera/photo?" + q)
            self.assertEqual(st, 400, q)
            self.assertNotIn(b"secret", body)
        st, _, _ = await call(self.port, "GET", "/api/m/camera/photo?day=%s&name=130000.jpg" % DAY)
        self.assertEqual(st, 404)
        st, _ = await jcall(self.port, "POST", "/api/m/camera/delete", {"day": DAY, "name": "120000-snap.jpg"})
        self.assertEqual(st, 200)
        st, _ = await jcall(self.port, "POST", "/api/m/camera/delete", {"day": DAY, "name": "120000-snap.jpg"})
        self.assertEqual(st, 404)

    async def test_photo_route_needs_auth(self):
        self.app.authenticate = lambda req: None
        for path in ("photo?day=%s&name=120000.jpg" % DAY, "snapshot.jpg", "live"):
            st, _, _ = await call(self.port, "GET", "/api/m/camera/" + path)
            self.assertEqual(st, 401, path)

    async def test_live_settings_restart_child(self):
        st, _, r, w = await self.live()
        await self.part(r)
        old = self.mod.cam._child
        st, _ = await jcall(self.port, "POST", "/api/m/camera/settings", {"live_fps": 5, "live_quality": 40})
        self.assertEqual(st, 200)
        await until(lambda: self.mod.cam._child is not None and self.mod.cam._child is not old)
        args = self.mod.cam._child.args
        self.assertEqual(args[args.index("--framerate") + 1], "5")
        self.assertEqual(args[args.index("-q") + 1], "40")
        await until(lambda: gone(old.pid))
        await self.part(r)  # the viewer keeps streaming from the new child

    async def test_module_off_kills_child(self):
        st, _, r, w = await self.live()
        await self.part(r)
        pid = self.mod.cam._child.pid
        st, _ = await jcall(self.port, "POST", "/api/modules/camera/enabled", {"on": False})
        self.assertEqual(st, 200)
        await until(lambda: gone(pid))
        await asyncio.wait_for(r.read(), 10)  # the stream ends too


class CameraFixTest(CamBase):
    async def test_live_viewers_do_not_starve_default_executor(self):
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(2))  # small, like the device's pool
        os.environ["FAKE_DELAY"] = "4"  # both viewers wait in the start phase
        await self.live()
        await self.live()
        worst = 0
        for _ in range(8):  # probes spread over the viewers' wait slices
            await asyncio.sleep(0.15)
            t = time.monotonic()
            await asyncio.wait_for(loop.run_in_executor(None, lambda: 1), 3)
            worst = max(worst, time.monotonic() - t)
        self.assertLess(worst, 0.2)

    async def test_concurrent_snapshots_share_one_still(self):
        os.environ["FAKE_DELAY"] = "0.5"
        calls, real = [], self.mod.cam.still
        self.mod.cam.still = lambda *a, **k: calls.append(1) or real(*a, **k)
        res = await asyncio.gather(*[call(self.port, "GET", "/api/m/camera/snapshot.jpg") for _ in range(4)])
        self.assertEqual([r[0] for r in res], [200] * 4)
        self.assertEqual(len({r[2] for r in res}), 1)
        self.assertEqual(len(calls), 1)

    async def test_close_during_start_stops_child(self):
        os.environ["FAKE_DELAY"] = "8"  # device startup ~8 s: no frame written yet
        st, _, r, w = await self.live()
        await until(lambda: self.mod.cam._child is not None)
        pid = self.mod.cam._child.pid
        t = time.monotonic()
        w.close()
        await until(lambda: gone(pid), 5)
        self.assertLess(time.monotonic() - t, 5)
        await until(lambda: self.mod.viewers == 0)

    async def test_stalled_client_is_dropped(self):
        self.mod.DRAIN = 1  # 15 s on the device
        os.environ["FAKE_PAD"] = "400000"
        st, _, r, w = await self.live(sock=await self.small_sock())
        await self.part(r)
        pid = self.mod.cam._child.pid
        await until(lambda: self.mod.viewers == 0, 10)  # never reads again: slot freed
        await until(lambda: gone(pid), 5)

    async def test_paused_reader_skips_to_current_frames(self):
        # jittery link: a reader that stops for 3 s must resume near the newest frame, not play out a backlog
        os.environ["FAKE_PAD"] = "200000"  # client-side buffers (reader 128 KB, kernel 16 KB) hold under a frame
        st, _, r, w = await self.live(sock=await self.small_sock())  # the server's buffers autotune as on the device
        await self.part(r)
        await asyncio.sleep(3)  # ~30 frames made meanwhile
        newest = self.num(self.mod.cam.latest()[1])
        nums = [self.num(await self.part(r))]
        while nums[-1] < newest:
            nums.append(self.num(await self.part(r)))
        self.assertLessEqual(len(nums), 4, nums)  # about one frame queued, the rest skipped
        self.assertTrue(any(b - a > 1 for a, b in zip(nums, nums[1:])) or nums[0] > 2, nums)  # seq gaps

    async def test_stalled_reader_counts_delivered_and_shows_stall(self):
        os.environ["FAKE_PAD"] = "400000"
        self.mod._rate[0] = time.monotonic() + 1000  # no window reset during the test
        st, _, r, w = await self.live(sock=await self.small_sock())
        await self.part(r)
        self.assertEqual((await jcall(self.port, "GET", "/api/m/camera/status"))[1]["stalled_s"], 0)
        await asyncio.sleep(1.5)  # frame 2 written, its drain blocked: the reader never reads again
        self.assertEqual(self.mod._rate[1], 1)  # only the delivered frame counts
        await until(lambda: self.mod.status()["stalled_s"] >= 2, 10)

    async def test_live_no_tools_503_before_head(self):
        os.remove(os.path.join(self.bin, "rpicam-vid"))
        st, b = await jcall(self.port, "GET", "/api/m/camera/live")
        self.assertEqual((st, b["err"]), (503, "camera tools not installed"))
        self.assertEqual(self.mod.viewers, 0)

    async def test_busy_status_expires(self):
        os.environ["FAKE_BUSY"] = "1"
        await call(self.port, "GET", "/api/m/camera/snapshot.jpg")
        self.assertEqual((await jcall(self.port, "GET", "/api/m/camera/status"))[1]["state"], "busy")
        self.now += 61  # the Camera app may be gone: don't claim busy forever
        s = (await jcall(self.port, "GET", "/api/m/camera/status"))[1]
        self.assertEqual((s["state"], s["err"]), ("idle", None))

    async def test_photo_read_capped(self):
        ddir = os.path.join(self.d.name, "camera", DAY)
        os.makedirs(ddir)
        with open(os.path.join(ddir, "120000.jpg"), "wb") as f:
            f.write(bytes(4 * 1024 * 1024 + 1))
        st, _, _ = await call(self.port, "GET", "/api/m/camera/photo?day=%s&name=120000.jpg" % DAY)
        self.assertEqual(st, 404)

    async def test_save_runs_in_camera_pool(self):
        seen, real = [], self.mod.photos.save
        self.mod.photos.save = lambda *a: seen.append(threading.current_thread().name) or real(*a)
        st, b = await jcall(self.port, "POST", "/api/m/camera/snapshot", {})  # no held frame: a fresh still
        self.assertEqual(st, 200, b)
        self.assertTrue(seen[0].startswith("jbw-cam"), seen)  # not a default-executor thread (only 4 of them)

    async def test_timelapse_tick_keeps_manager_lock_off_loop(self):
        loop, held = asyncio.get_running_loop(), threading.Event()

        def hold():  # the manager lock is held across kill and fork
            with self.mod.cam._cv:
                held.set()
                time.sleep(1)
        loop.run_in_executor(None, hold)
        await loop.run_in_executor(None, held.wait)
        t = time.monotonic()
        tick = asyncio.ensure_future(self.mod._tl_tick())
        await asyncio.sleep(0.05)
        self.assertLess(time.monotonic() - t, 0.5)  # the loop was not blocked on the lock
        await tick

    async def test_stop_waits_for_close(self):
        st, _, r, w = await self.live()
        await self.part(r)
        pid = self.mod.cam._child.pid
        self.mods.disable("camera", user=True)
        self.assertTrue(gone(pid))  # killed before disable returns: a quick re-enable finds the camera free


class CameraH264Test(CamBase):
    async def test_ws_control_then_frames(self):
        c = await self.ws()
        self.assertEqual(c.status, 101)
        self.assertEqual(c.hello, {"codec": "avc1.428029", "width": 640, "height": 360, "fps": 10})
        args = self.mod.cam._child.args
        self.assertEqual(args[args.index("--codec") + 1], "h264")
        self.assertEqual(args[args.index("--bitrate") + 1], "1000000")
        got = [await self.au(c) for _ in range(14)]
        self.assertTrue(got[0][0], "starts at a keyframe")
        self.assertTrue(got[0][3].startswith(b"\x00\x00\x00\x01\x67sps"))
        nums = [g[2] for g in got]
        self.assertEqual(nums, list(range(nums[0], nums[0] + 14)))
        self.assertEqual([g[0] for g in got], [n % 10 == 1 for n in nums])
        self.assertEqual([g[1] for g in got], sorted(g[1] for g in got))
        st, s = await jcall(self.port, "GET", "/api/m/camera/status")
        self.assertEqual((s["state"], s["codec"], s["viewers"]), ("live", "h264", 1))
        c.close()
        await until(lambda: self.mod.viewers == 0 and self.mod.cam.state == "idle")

    async def test_ws_needs_csrf_protocol(self):
        c = await self.ws(protocol="jbw.wrong")
        self.assertEqual(c.status, 403)
        self.assertEqual(self.mod.viewers, 0)

    async def test_ws_viewer_limit(self):
        a, b = await self.ws(), await self.ws()
        await self.au(a)
        await self.au(b)
        c = await self.ws()
        self.assertEqual(c.status, 409)
        self.assertEqual(len(self.mod.cam._viewers), 2)

    async def test_modes_do_not_mix(self):
        st, _, r, w = await self.live()  # MJPEG first: an H.264 viewer is refused (its page falls back to MJPEG)
        await self.part(r)
        c = await self.ws()
        self.assertEqual(c.status, 409)
        st, s = await jcall(self.port, "GET", "/api/m/camera/status")
        self.assertEqual(s["codec"], "mjpeg")
        w.close()
        await until(lambda: self.mod.cam.state == "idle")
        c = await self.ws()
        await self.au(c)
        st, b = await jcall(self.port, "GET", "/api/m/camera/live")
        self.assertEqual((st, b["err"]), (409, "Live is H.264 for another viewer: this browser can't show it"))

    async def test_forced_mjpeg_refuses_ws(self):
        self.store.set("mod.camera.s.live_codec", "mjpeg")
        c = await self.ws()
        self.assertEqual(c.status, 409)
        self.assertIsNone(self.mod.cam._child)

    async def test_fps_30_and_kbps_settings(self):
        st, b = await jcall(self.port, "POST", "/api/m/camera/settings", {"live_fps": 30, "live_kbps": 4000})
        self.assertEqual(st, 200, b)
        st, b = await jcall(self.port, "POST", "/api/m/camera/settings", {"live_kbps": 99})
        self.assertEqual(st, 400)
        c = await self.ws()
        self.assertEqual(c.hello["fps"], 30)
        args = self.mod.cam._child.args
        self.assertEqual([args[args.index(k) + 1] for k in ("--framerate", "--intra", "--bitrate")],
                         ["30", "30", "4000000"])
        c.close()
        await until(lambda: self.mod.cam.state == "idle")
        st, _, r, w = await self.live()
        await self.part(r)
        args = self.mod.cam._child.args
        self.assertEqual(args[args.index("--framerate") + 1], "10")  # MJPEG keeps its cap

    async def test_save_during_h264_live_is_409(self):
        c = await self.ws()
        await self.au(c)
        st, b = await jcall(self.port, "POST", "/api/m/camera/snapshot", {})
        self.assertEqual(st, 409)
        self.assertIn("H.264", b["err"])

    async def test_paused_reader_resumes_at_a_keyframe(self):
        # jittery link: while the last frame can't leave, every frame is skipped up to the next keyframe
        os.environ["FAKE_PAD"] = "200000"
        c = await self.ws(sock=await self.small_sock())
        got = [await self.au(c)]
        await asyncio.sleep(3)  # ~30 frames made meanwhile; the server's buffers autotune as on the device
        while len(got) < 25:
            got.append(await self.au(c))
        nums = [g[2] for g in got]
        gaps = [i for i in range(1, len(got)) if nums[i] != nums[i - 1] + 1]
        self.assertTrue(gaps, nums)
        for i in gaps:
            self.assertTrue(got[i][0], "frame %d after a gap is a delta: %s" % (nums[i], nums))
        self.assertGreater(nums[-1], 30)  # caught up with the camera, no replay of the backlog

    async def test_stalled_reader_counts_delivered_and_shows_stall(self):
        os.environ["FAKE_PAD"] = "400000"
        self.mod._rate[0] = time.monotonic() + 1000  # no window reset during the test
        c = await self.ws(sock=await self.small_sock())
        await self.au(c)
        await asyncio.sleep(1.5)  # the next frame's bytes never leave: the reader never reads again
        self.assertLessEqual(self.mod._rate[1], 1)  # only a delivered frame counts
        await until(lambda: self.mod.status()["stalled_s"] >= 2, 10)


class CameraFmp4Test(CamBase):
    """live.ws?fmt=fmp4: the same H.264 frames as fragmented MP4 for Media Source."""
    PATH = "live.ws?fmt=fmp4"

    @staticmethod
    async def media(c, timeout=20):
        """Next fmp4 message: ("init", avcC payload) or ("frag", key, tfdt, frame number, moof seq)."""
        while True:
            m = await c.recv(timeout)
            assert m is not None, "closed"
            if m[:1] == b"\x02":
                return ("init", find(parse(m[1:]), "moov/trak/mdia/minf/stbl/stsd/avc1/avcC")[0])
            if m[:1] == b"\x03":
                tree = parse(m[1:])
                trun = find(tree, "moof/traf/trun")[0]
                mdat = find(tree, "mdat")[0]
                assert int.from_bytes(mdat[:4], "big") == len(mdat) - 4  # AVCC, one NAL: the slice, no SPS/PPS
                assert mdat[4] & 0x1F in (1, 5), mdat[:8]
                return ("frag", trun[-4:] == b"\x02\x00\x00\x00", int.from_bytes(find(tree, "moof/traf/tfdt")[0][4:], "big"),
                        int(re.search(rb"\x88f([0-9]+) ", mdat).group(1)), int.from_bytes(find(tree, "moof/mfhd")[0][4:], "big"))

    async def test_hello_init_then_fragments(self):
        c = await self.ws(path=self.PATH)
        self.assertEqual(c.status, 101)
        self.assertEqual(c.hello, {"codec": "avc1.428029", "width": 640, "height": 360, "fps": 10,
                                   "mime": 'video/mp4; codecs="avc1.428029"'})
        kind, avcc = await self.media(c)
        self.assertEqual(kind, "init")
        self.assertEqual(avcc[8:12], b"\x67sps")  # the stream's own SPS (the fake's), then its PPS
        self.assertTrue(avcc.endswith(b"\x01\x00\x04\x68pps"))
        got = [await self.media(c) for _ in range(14)]
        self.assertEqual({g[0] for g in got}, {"frag"})  # same SPS/PPS on each keyframe: no new init
        nums = [g[3] for g in got]
        self.assertEqual(nums, list(range(nums[0], nums[0] + 14)))
        self.assertTrue(got[0][1], "starts at a keyframe")
        self.assertEqual([g[1] for g in got], [n % 10 == 1 for n in nums])
        self.assertEqual([g[2] for g in got], [i * 9000 for i in range(14)])  # 90 kHz, one frame at 10 fps each
        self.assertEqual([g[4] for g in got], list(range(1, 15)))
        st, s = await jcall(self.port, "GET", "/api/m/camera/status")
        self.assertEqual((s["state"], s["codec"], s["viewers"]), ("live", "h264", 1))
        c.close()
        await until(lambda: self.mod.viewers == 0 and self.mod.cam.state == "idle")

    async def test_init_resent_after_a_skip_with_continuous_tfdt(self):
        os.environ["FAKE_PAD"] = "200000"
        c = await self.ws(sock=await self.small_sock(), path=self.PATH)
        got = [await self.media(c), await self.media(c)]
        await asyncio.sleep(3)  # frames made meanwhile are skipped up to a keyframe
        while sum(g[0] == "frag" for g in got) < 25:
            got.append(await self.media(c))
        frags = [g for g in got if g[0] == "frag"]
        nums = [g[3] for g in frags]
        gaps = [i for i in range(1, len(frags)) if nums[i] != nums[i - 1] + 1]
        self.assertTrue(gaps, nums)
        for i in gaps:
            self.assertTrue(frags[i][1], "frame %d after a gap is a delta" % nums[i])
            self.assertEqual(got[got.index(frags[i]) - 1][0], "init", "no init before the keyframe after a skip")
        self.assertEqual(sum(g[0] == "init" for g in got), 1 + len(gaps))  # only the first and one per skip
        self.assertEqual([g[2] for g in frags], [i * 9000 for i in range(len(frags))])  # no hole in the timeline

    async def test_needs_csrf_protocol(self):
        c = await self.ws(protocol="jbw.wrong", path=self.PATH)
        self.assertEqual(c.status, 403)
        self.assertEqual(self.mod.viewers, 0)

    async def test_counts_as_h264(self):
        st, _, r, w = await self.live()  # MJPEG first: refused like any H.264 viewer
        await self.part(r)
        c = await self.ws(path=self.PATH)
        self.assertEqual(c.status, 409)
        w.close()
        await until(lambda: self.mod.cam.state == "idle")
        a, b = await self.ws(path=self.PATH), await self.ws()  # an fmp4 and a WebCodecs viewer share one child
        await self.media(a)
        await self.au(b)
        self.assertEqual(len(self.mod.cam._viewers), 2)
        self.assertEqual(self.mod.cam.live_codec, "h264")


class CameraSaverTest(CamBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.bat = os.path.join(self.d.name, "bat")
        os.makedirs(self.bat)
        self.power = Power(self.app, self.mods, battery_path=self.bat, exit_fn=lambda c: None)
        for k, v in (("capacity", 50), ("current_now", -300000)):
            with open(os.path.join(self.bat, k), "w") as f:
                f.write(str(v))

    async def test_heavy_paused_by_saver(self):
        st, _, r, w = await self.live()
        await self.part(r)
        pid = self.mod.cam._child.pid
        with open(os.path.join(self.bat, "capacity"), "w") as f:
            f.write("10")
        await self.power.evaluate()
        self.assertNotIn("camera", self.mods.live)
        await until(lambda: gone(pid))
        st, mods = await jcall(self.port, "GET", "/api/modules")
        cam = next(m for m in mods if m["id"] == "camera")
        self.assertEqual((cam["enabled"], cam["status"]), (False, {"state": "paused"}))
        by = {m["id"]: m for m in (await jcall(self.port, "GET", "/api/power"))[1]["modules"]}
        self.assertEqual(by["camera"]["paused"], "saver")
        with open(os.path.join(self.bat, "capacity"), "w") as f:
            f.write("40")
        await self.power.evaluate()
        self.assertIn("camera", self.mods.live)
        st, mods = await jcall(self.port, "GET", "/api/modules")
        self.assertEqual(next(m for m in mods if m["id"] == "camera")["status"]["state"], "idle")


if __name__ == "__main__":
    unittest.main()
