import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from jbweb.cam.manager import CameraBusy, CameraError, CameraManager, LiveMode, split_aus, split_jpegs

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_rpicam.py")
CFG = {"width": 640, "height": 360, "fps": 20, "quality": 60, "rotation": 0, "hflip": False, "vflip": False}
H264 = dict(CFG, codec="h264", fps=10, kbps=1000)
SC3, SC4 = b"\x00\x00\x01", b"\x00\x00\x00\x01"


def until(pred, timeout=5, step=0.02):
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("timed out waiting for condition")
        time.sleep(step)


def gone(pid):
    """True once pid is reaped (no /proc entry) or is not ours any more."""
    try:
        with open("/proc/%d/stat" % pid) as f:
            return f.read().split(") ")[1][0] == "X"
    except FileNotFoundError:
        return True


def dead(pid):
    """Gone or a zombie (an orphaned grandchild waits for init to reap it)."""
    try:
        with open("/proc/%d/stat" % pid) as f:
            return f.read().split(") ")[1][0] in "ZX"
    except FileNotFoundError:
        return True


def jpeg(n, size=10):
    return b"\xff\xd8" + bytes([n]) * size + b"\xff\xd9"


class SplitTest(unittest.TestCase):
    def test_split_jpegs_across_chunks(self):
        data = b"junk" + jpeg(1) + jpeg(2, 30) + jpeg(3)
        for cut in range(len(data) + 1):
            buf, got = bytearray(), []
            for chunk in (data[:cut], data[cut:]):
                buf += chunk
                got += split_jpegs(buf)
            self.assertEqual(got, [jpeg(1), jpeg(2, 30), jpeg(3)], cut)
            self.assertEqual(buf, b"")

    def test_split_drops_oversize(self):
        big = 2 * 1024 * 1024 + 10
        buf = bytearray(b"\xff\xd8" + b"\x00" * big)
        self.assertEqual(split_jpegs(buf), [])
        self.assertLess(len(buf), 2 * 1024 * 1024)  # resynced, not accumulated
        buf += b"\x00" * 100 + b"\xff\xd9" + jpeg(5)
        self.assertEqual(split_jpegs(buf), [jpeg(5)])
        buf = bytearray(b"\xff\xd8" + b"\x00" * big + b"\xff\xd9" + jpeg(6))  # complete but oversize
        self.assertEqual(split_jpegs(buf), [jpeg(6)])


class SplitAuTest(unittest.TestCase):
    KEY = SC4 + b"\x09\xf0" + SC4 + b"\x67sps\x00" + SC3 + b"\x68pps" + SC4 + b"\x65\x88idr"  # AUD, SPS (trailing 0), PPS, IDR
    MULTI = SC4 + b"\x41\x88top" + SC3 + b"\x41\x20bottom"  # two slices of one picture (second: first_mb != 0)
    DELTA = SC3 + b"\x01\x9adelta"  # a non-reference P slice, 3-byte start code
    NEXT = SC4 + b"\x41\x88next"

    def test_splits_access_units_across_chunks(self):
        data = b"junk" + self.KEY + self.MULTI + self.DELTA + self.NEXT
        for cut in range(len(data) + 1):
            buf, got = bytearray(), []
            for chunk in (data[:cut], data[cut:]):
                buf += chunk
                got += split_aus(buf)
            # each AU is complete once the next one starts: NEXT is still waiting for its successor
            self.assertEqual(got, [(True, self.KEY), (False, self.MULTI), (False, self.DELTA)], cut)
            self.assertEqual(bytes(buf), self.NEXT, cut)

    def test_byte_by_byte(self):
        data = self.KEY + self.DELTA + self.KEY + self.MULTI
        buf, got = bytearray(), []
        for b in data:
            buf.append(b)
            got += split_aus(buf)
        self.assertEqual([k for k, _ in got], [True, False, True])
        self.assertEqual(b"".join(a for _, a in got) + bytes(buf), data)

    def test_oversize_resyncs(self):
        buf = bytearray(SC4 + b"\x65\x88" + b"\xaa" * (2 * 1024 * 1024 + 10))
        self.assertEqual(split_aus(buf), [])
        self.assertLess(len(buf), 16)  # dropped, not accumulated
        buf += self.KEY + self.DELTA
        self.assertEqual(split_aus(buf), [(True, self.KEY)])


class ManagerTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        for name in ("rpicam-vid", "rpicam-still"):
            shutil.copy(FAKE, os.path.join(self.d, name))
            os.chmod(os.path.join(self.d, name), 0o755)
        self.env = mock.patch.dict(os.environ, {})
        self.env.start()
        self.addCleanup(self.env.stop)
        for k in [k for k in os.environ if k.startswith("FAKE_")]:
            del os.environ[k]
        self.procs = []
        self.m = self.make()

    def make(self, vid=None, still=None):
        def spawn(argv, **kw):
            p = subprocess.Popen(argv, **kw)
            self.procs.append((argv, kw, p))
            return p
        m = CameraManager(cmd_vid=vid or os.path.join(self.d, "rpicam-vid"),
                          cmd_still=still or os.path.join(self.d, "rpicam-still"), spawn=spawn)
        self.addCleanup(m.close)
        return m

    def frame(self, timeout=5):
        until(lambda: self.m.latest() is not None, timeout)
        return self.m.latest()

    def test_live_shares_one_child(self):
        a = self.m.live_start(CFG)
        b = self.m.live_start(CFG)
        self.assertNotEqual(a, b)
        self.assertEqual(self.m.state, "live")
        seq, jpg = self.frame()
        self.assertTrue(jpg.startswith(b"\xff\xd8") and jpg.endswith(b"\xff\xd9"))
        until(lambda: self.m.latest()[0] > seq)
        self.assertEqual(len(self.procs), 1)
        argv, kw, _ = self.procs[0]
        self.assertEqual(argv, [os.path.join(self.d, "rpicam-vid"), "-t", "0", "-n", "--codec", "mjpeg", "--width", "640",
                                "--height", "360", "--framerate", "10", "-q", "60", "-o", "-"])  # MJPEG fps capped at 10
        self.assertTrue(kw["start_new_session"])

    def test_wait_frame(self):
        self.m.live_start(CFG)
        seq, jpg = self.m.wait_frame(0, timeout=5)
        nseq, _ = self.m.wait_frame(seq, timeout=5)
        self.assertGreater(nseq, seq)

    def test_last_viewer_stops_child(self):
        a = self.m.live_start(CFG)
        b = self.m.live_start(CFG)
        self.frame()
        p = self.procs[0][2]
        self.m.live_stop(a)
        time.sleep(0.2)
        self.assertTrue(p.returncode is None and not gone(p.pid))
        t = time.monotonic()
        self.m.live_stop(b)
        until(lambda: gone(p.pid), 5)
        self.assertLess(time.monotonic() - t, 5)
        self.assertEqual(self.m.state, "idle")
        self.assertIsNone(self.m.latest())
        self.m.live_stop(b)  # unknown id is harmless

    def test_still_uses_live_frame_when_live(self):
        self.m.live_start(CFG)
        self.frame()
        jpg = self.m.still({"width": 1640, "height": 1232, "quality": 80})
        self.assertTrue(jpg.startswith(b"\xff\xd8frame"))
        self.assertEqual(len(self.procs), 1)

    def test_h264_command_line_and_access_units(self):
        self.m.live_start(dict(H264, rotation=180))
        aus = []
        while len(aus) < 12:
            aus += self.m.wait_aus(aus[-1][0] if aus else 0, timeout=5)
        argv = self.procs[0][0]
        self.assertEqual(argv, [os.path.join(self.d, "rpicam-vid"), "-t", "0", "-n", "--codec", "h264", "--inline",
                                "--intra", "10", "--profile", "baseline", "--level", "4.1", "--flush",
                                "--bitrate", "1000000", "--width", "640", "--height", "360", "--framerate", "10",
                                "--rotation", "180", "-o", "-"])
        seqs = [a[0] for a in aus]
        self.assertEqual(seqs, list(range(seqs[0], seqs[0] + len(seqs))))
        nums = [int(a[3].split(b"\x88f")[1].split(b" ")[0]) for a in aus]
        self.assertEqual(nums, list(range(1, len(aus) + 1)))
        self.assertEqual([a[1] for a in aus], [n % 10 == 1 for n in nums])  # keyframe every --intra frames
        self.assertTrue(aus[0][3].startswith(SC4 + b"\x67sps"))  # SPS/PPS ride with the IDR
        ts = [a[2] for a in aus]
        self.assertEqual(ts, sorted(ts))
        self.assertIsNone(self.m.latest())  # no JPEG while live is H.264
        self.assertEqual(self.m.live_codec, "h264")

    def test_still_waits_for_h264_live_to_stop(self):
        vid = self.m.live_start(H264)  # the page's Snapshot closes live.ws, then asks for a still at once
        self.m.wait_aus(0, timeout=5)
        threading.Timer(0.3, self.m.live_stop, (vid,)).start()
        jpg = self.m.still({"width": 1640, "height": 1232, "quality": 80})
        self.assertTrue(jpg.startswith(b"\xff\xd8still"))

    def test_mjpeg_fps_capped(self):
        self.m.live_start(dict(CFG, fps=30))
        argv = self.procs[0][0]
        self.assertEqual(argv[argv.index("--framerate") + 1], "10")

    def test_live_mode_set_by_first_viewer(self):
        a = self.m.live_start(H264)
        with self.assertRaisesRegex(LiveMode, "H.264"):
            self.m.live_start(CFG)
        self.assertIsInstance(LiveMode("x"), CameraBusy)  # routes answer 409
        b = self.m.live_start(H264)
        self.m.live_restart(dict(H264, codec="mjpeg", fps=5))  # new settings keep the running mode
        until(lambda: self.m._child is not None and "--framerate" in self.m._child.args
              and self.m._child.args[self.m._child.args.index("--framerate") + 1] == "5")
        self.assertIn("h264", self.m._child.args)
        with self.assertRaisesRegex(CameraBusy, "H.264"):  # no JPEG to hand out: stop Live for a photo
            self.m.still(CFG, timeout=1)
        self.m.live_stop(a)
        self.m.live_stop(b)
        self.m.live_start(CFG)  # nobody left: the next viewer sets the mode
        self.assertEqual(self.m.live_codec, "mjpeg")

    def test_still_runs_rpicam_still_when_idle(self):
        cfg = {"width": 1640, "height": 1232, "quality": 80, "rotation": 180, "hflip": True, "vflip": True}
        jpg = self.m.still(cfg)
        argv = [os.path.join(self.d, "rpicam-still"), "-n", "-t", "1", "--width", "1640", "--height", "1232", "-q", "80",
                "--rotation", "180", "--hflip", "--vflip", "-o", "-"]
        self.assertEqual(self.procs[0][0], argv)
        self.assertTrue(self.procs[0][1]["start_new_session"])
        self.assertTrue(jpg.startswith(b"\xff\xd8still") and jpg.endswith(b"\xff\xd9"))
        self.assertTrue(gone(self.procs[0][2].pid))
        self.assertEqual(self.m.state, "idle")

    def test_busy(self):
        os.environ["FAKE_BUSY"] = "1"
        with self.assertRaises(CameraBusy):
            self.m.still(CFG)
        self.m.live_start(CFG)
        until(lambda: self.m.state == "busy")
        self.assertIn("in use", self.m.err)
        with self.assertRaises(CameraBusy):
            self.m.wait_frame(0, timeout=5)
        self.assertTrue(all(gone(p.pid) for _, _, p in self.procs))

    def test_missing_tool(self):
        m = self.make(vid="/nonexistent/rpicam-vid", still="/nonexistent/rpicam-still")
        with self.assertRaisesRegex(CameraError, "camera tools not installed"):
            m.still(CFG)
        m.live_start(CFG)
        with self.assertRaisesRegex(CameraError, "camera tools not installed"):
            m.wait_frame(0, timeout=5)
        self.assertEqual(m.err, "camera tools not installed")

    def test_child_exit_mid_stream(self):
        os.environ["FAKE_FRAMES"] = "3"
        self.m.live_start(CFG)
        p = self.procs[0][2]
        until(lambda: self.m.err is not None)
        with self.assertRaises(CameraError):
            self.m.wait_frame(self.m.latest()[0], timeout=5)
        until(lambda: gone(p.pid))  # reaped: no zombie
        time.sleep(1)
        self.assertEqual(len(self.procs), 1)  # backoff is >= 5 s
        self.assertGreater(self.m.retry_in, 3)  # 5 s minus the 1 s slept

    def test_respawn_after_backoff(self):
        os.environ["FAKE_FRAMES"] = "2"
        self.m.backoff_min = 0.2
        self.m.live_start(CFG)
        until(lambda: len(self.procs) >= 2, 5)
        until(lambda: all(gone(p.pid) for _, _, p in self.procs[:1]))

    def test_backoff_schedule(self):
        m = self.m
        self.assertEqual((m.backoff_min, m.backoff_max, m.healthy_s), (5, 60, 60))
        self.assertEqual([m._next_delay(1) for _ in range(6)], [5, 10, 20, 40, 60, 60])
        self.assertEqual(m._next_delay(61), 5)  # healthy run resets
        self.assertEqual(m._next_delay(1), 10)

    def test_first_frame_timeout(self):
        os.environ["FAKE_DELAY"] = "10"
        self.assertEqual(self.m.frame_timeout, 15)
        self.m.frame_timeout = 0.3
        self.m.live_start(CFG)
        with self.assertRaisesRegex(CameraError, "no frame"):
            self.m.wait_frame(0, timeout=5)
        until(lambda: gone(self.procs[0][2].pid))

    def test_stall_watchdog(self):
        os.environ["FAKE_STALL"] = "2"  # frames stop, stderr chatter goes on: chatter is not progress
        self.m.frame_timeout = 0.5
        self.m.live_start(CFG)
        until(lambda: (self.m.latest() or (0,))[0] == 2)
        with self.assertRaisesRegex(CameraError, "no frame"):
            self.m.wait_frame(2, timeout=5)
        until(lambda: gone(self.procs[0][2].pid))
        self.assertGreater(self.m.retry_in, 3)  # usual backoff, no fast respawn
        self.assertEqual(len(self.procs), 1)

    def test_user_retry_not_blocked_by_busy_backoff(self):
        os.environ["FAKE_BUSY"] = "1"
        v = self.m.live_start(CFG)
        until(lambda: self.m.state == "busy")
        self.m.live_stop(v)
        self.assertIsNone(self.m.err)  # nobody wants the camera: stale error and retry timer dropped
        del os.environ["FAKE_BUSY"]  # the other app let go
        t = time.monotonic()
        self.m.live_start(CFG)
        self.assertIsNotNone(self.m.wait_frame(0, timeout=5))
        self.assertLess(time.monotonic() - t, 5)
        self.assertEqual(len(self.procs), 2)

    def test_still_on_live_path_fails_fast_when_live_stops(self):
        os.environ["FAKE_DELAY"] = "5"  # live is still starting, no frame yet
        v = self.m.live_start(CFG)
        res = []

        def snap():
            t = time.monotonic()
            try:
                self.m.still(CFG, timeout=10)
            except CameraError as e:
                res.append((e, time.monotonic() - t))
        th = threading.Thread(target=snap)
        th.start()
        time.sleep(0.3)
        self.m.live_stop(v)
        th.join(5)
        self.assertEqual(len(res), 1)
        self.assertLess(res[0][1], 2)

    def test_no_yuv_callback_after_stop(self):
        log, started = [], threading.Event()

        def cb(y):
            log.append("start")
            started.set()
            time.sleep(0.3)
            log.append("end")
        self.m.yuv_start(cb)
        started.wait(5)
        self.m.yuv_stop()
        self.assertEqual(log[-1], "end")  # an in-flight callback finished before yuv_stop returned
        n = len(log)
        time.sleep(1)
        self.assertEqual(len(log), n)

    def test_still_timeout(self):
        os.environ["FAKE_DELAY"] = "10"
        t = time.monotonic()
        with self.assertRaises(CameraError):
            self.m.still(CFG, timeout=0.3)
        self.assertLess(time.monotonic() - t, 3)
        until(lambda: gone(self.procs[0][2].pid))

    def test_yuv_frames(self):
        got = []
        self.m.yuv_start(got.append)
        self.assertEqual(self.m.state, "motion")
        until(lambda: len(got) >= 2, 5)
        self.assertEqual(len(got[0]), 19200)
        self.assertEqual(got[0], bytes([1]) * 19200)
        self.assertEqual(self.procs[0][0], [os.path.join(self.d, "rpicam-vid"), "-t", "0", "-n", "--codec", "yuv420",
                                            "--width", "160", "--height", "120", "--framerate", "2", "-o", "-"])
        self.m.yuv_stop()
        until(lambda: gone(self.procs[0][2].pid))
        self.assertEqual(self.m.state, "idle")

    def test_yuv_paused_during_live(self):
        got = []
        self.m.yuv_start(got.append)
        until(lambda: got)
        yp = self.procs[0][2]
        v = self.m.live_start(CFG)
        until(lambda: gone(yp.pid))
        self.assertEqual(self.m.state, "live")
        self.frame()
        n = len(got)
        time.sleep(0.7)
        self.assertEqual(len(got), n)
        self.m.live_stop(v)
        until(lambda: self.m.state == "motion")
        until(lambda: len(got) > n)
        self.assertEqual(len(self.procs), 3)

    def test_still_pauses_yuv(self):
        got = []
        self.m.yuv_start(got.append)
        until(lambda: got)
        jpg = self.m.still(CFG)
        self.assertTrue(jpg.startswith(b"\xff\xd8still"))
        self.assertTrue(gone(self.procs[0][2].pid))
        until(lambda: self.m.state == "motion" and len(self.procs) == 3)

    def test_close_kills_group(self):
        pidf = os.path.join(self.d, "gc")
        os.environ["FAKE_GRANDCHILD"] = pidf
        self.m.live_start(CFG)
        self.frame()
        with open(pidf) as f:
            gc = int(f.read())
        p = self.procs[0][2]
        self.m.close()
        self.assertTrue(gone(p.pid))
        until(lambda: dead(gc))
        self.m.close()  # idempotent
        with self.assertRaises(CameraError):
            self.m.live_start(CFG)


if __name__ == "__main__":
    unittest.main()
