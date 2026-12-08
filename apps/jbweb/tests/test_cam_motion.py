import asyncio
import os
import time
import unittest

from jbweb.cam.motion import MotionDetector
from tests.test_camera import CamBase
from tests.test_modules import jcall
from tests.util import until

N = 160 * 120


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def frame(lit=0, base=100, hi=200):
    """A Y plane at `base` with the first `lit` pixels at `hi`."""
    return bytes([hi]) * lit + bytes([base]) * (N - lit)


class DetectorTest(unittest.TestCase):
    def det(self, sens="med"):
        self.clock = Clock()
        d = MotionDetector(sens, clock=self.clock)
        for _ in range(25):  # 12.5 s at 2 fps: past the 10 s warm-up
            self.clock.t += 0.5
            self.assertFalse(d.feed(frame()))
        return d

    def feed(self, d, y):
        self.clock.t += 0.5
        return d.feed(y)

    def test_static_scene_no_motion(self):
        d = self.det()
        self.assertFalse(any(self.feed(d, frame()) for _ in range(20)))

    def test_change_triggers_after_two_frames(self):
        d = self.det()
        self.assertFalse(self.feed(d, frame(N // 10)))
        self.assertTrue(self.feed(d, frame(N // 10)))

    def test_single_frame_flash_ignored(self):
        d = self.det()
        self.assertFalse(self.feed(d, frame(N // 2)))
        self.assertFalse(self.feed(d, frame()))
        self.assertFalse(self.feed(d, frame(N // 2)))
        self.assertFalse(self.feed(d, frame()))

    def test_warmup_ignored(self):
        clock = Clock()
        d = MotionDetector("high", clock=clock)
        for i in range(19):  # 0..9 s: big changes every frame, never a trigger
            clock.t = i * 0.5
            self.assertFalse(d.feed(frame(N // 2 if i % 2 else 0)))
        d = self.det("high")
        self.clock.t += 30  # a gap (camera paused or restarted): warm up again
        self.assertFalse(d.feed(frame(N // 2)))
        self.assertFalse(self.feed(d, frame(N // 2)))

    def test_warmup_settles_on_steady_offset(self):
        for sens in ("low", "med", "high"):
            clock = Clock()
            d = MotionDetector(sens, clock=clock)
            self.assertFalse(d.feed(frame(base=100)))  # auto-exposure still converging on the first frame
            for i in range(1, 60):
                clock.t = i * 0.5
                self.assertFalse(d.feed(frame(base=170)), (sens, clock.t))
            self.assertFalse(d.feed(frame(N // 10, base=170, hi=250)))  # real motion after warm-up still triggers
            clock.t += 0.5
            self.assertTrue(d.feed(frame(N // 10, base=170, hi=250)), sens)

    def test_sensitivity_presets(self):
        for sens, frac, want in (("low", 0.06, False), ("low", 0.09, True), ("med", 0.03, False),
                                 ("med", 0.05, True), ("high", 0.01, False), ("high", 0.03, True)):
            d = self.det(sens)
            y = frame(int(N * frac))
            self.assertEqual(self.feed(d, y) or self.feed(d, y), want, (sens, frac))
        with self.assertRaises(KeyError):
            MotionDetector("max")

    def test_small_difference_below_pixel_threshold(self):
        d = self.det("high")
        y = frame(N, hi=120)  # every pixel moved by 20: under the per-pixel threshold of 25
        self.assertFalse(self.feed(d, y) or self.feed(d, y))

    def test_speed(self):
        d = self.det()
        ys = [frame(N // 50 * (i % 3)) for i in range(20)]
        t = time.perf_counter()
        for y in ys:
            self.feed(d, y)
        per = (time.perf_counter() - t) / len(ys)
        self.assertLess(per, 0.020, "%.1f ms per frame" % (per * 1000))


class FakeDet:
    def __init__(self, hits=()):
        self.fed, self.hits = 0, set(hits)

    def feed(self, y):
        self.fed += 1
        assert len(y) == 19200
        return self.fed in self.hits


class CamMotionTest(CamBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.alerts, self.dets, self.sent = [], [], True
        self.mod.hub.alert = self.fake_alert

    def fake_alert(self, rule, text, every=None, attach=None):
        self.alerts.append((rule, text, every, attach))
        return self.sent

    def use_det(self, hits=()):
        def make(sens):
            d = FakeDet(() if self.dets else hits)  # only the first detector triggers
            d.sens = sens
            self.dets.append(d)
            return d
        self.mod.detector = make

    async def set(self, **kw):
        st, b = await jcall(self.port, "POST", "/api/m/camera/settings", kw)
        self.assertEqual(st, 200, b)

    def photos(self, tag):
        return [p for d in self.mod.photos.days() for p in self.mod.photos.list(d) if p["tag"] == tag]

    def linked(self):
        return [r[0] for r in self.store._q("SELECT text FROM log WHERE kind='photo'")]

    async def hit(self):
        await asyncio.get_running_loop().run_in_executor(None, self.mod._motion_hit)

    async def test_timelapse_saves_tl_without_job(self):
        self.store.job_start("site visit")
        await self.set(timelapse_min=1, timelapse=True)
        await until(lambda: self.photos("tl"), 20)
        self.assertEqual(self.linked(), [])
        st, s = await jcall(self.port, "GET", "/api/m/camera/status")
        self.assertRegex(s["next_timelapse"], r"^[0-9]{2}:[0-9]{2}$")
        await self.set(timelapse=False)
        await until(lambda: self.mod._tl is None)
        st, s = await jcall(self.port, "GET", "/api/m/camera/status")
        self.assertIsNone(s["next_timelapse"])

    async def test_timelapse_uses_live_frame(self):
        st, head, r, w = await self.live()
        await self.part(r)
        await self.set(timelapse=True)
        await until(lambda: self.photos("tl"), 20)
        name = self.photos("tl")[0]["name"]
        data = self.mod._read_photo(self.mod.photos.days()[0], name)
        self.assertTrue(data.startswith(b"\xff\xd8frame"), data[:20])

    async def test_motion_alert_cooldown_and_attach(self):
        job = self.store.job_start("site visit")
        self.use_det(hits={1})
        await self.set(motion=True, motion_cooldown_min=3)
        await until(lambda: self.alerts, 30)  # yuv frame -> detector -> trigger hand-off -> still -> alert
        rule, text, every, attach = self.alerts[0]
        self.assertEqual((rule, every, attach), ("motion", 180, None))
        self.assertRegex(text, r"^Motion at [0-9]{2}:[0-9]{2}: open the camera page$")
        self.assertEqual(len(self.photos("motion")), 1)
        self.assertEqual(len(self.linked()), 1)
        self.assertEqual(self.store.log_get(job, kind="photo")[0]["text"], self.linked()[0])
        await until(lambda: self.mod.cam.state == "motion", 20)  # watching again

        self.now += 60  # inside the cooldown: no alert, no photo
        await self.hit()
        self.assertEqual((len(self.alerts), len(self.photos("motion"))), (1, 1))
        await self.set(motion_save_all=True)
        await self.hit()
        self.assertEqual((len(self.alerts), len(self.photos("motion"))), (1, 2))

        self.now += 180
        await self.set(motion_attach=True)
        await self.hit()
        self.assertEqual(len(self.alerts), 2)
        rule, text, every, attach = self.alerts[1]
        self.assertRegex(text, r"^Motion at [0-9]{2}:[0-9]{2}$")
        self.assertEqual(attach[0], "motion.jpg")
        self.assertTrue(attach[1].startswith(b"\xff\xd8still "))
        await until(lambda: self.mod.cam.state == "motion", 20)

        await self.set(motion=False)
        await until(lambda: self.mod.cam.state == "idle", 20)
        st, s = await jcall(self.port, "GET", "/api/m/camera/status")
        self.assertIsNone(s["motion"])

    async def test_cooldown_starts_even_when_alert_rate_limited(self):
        self.use_det()
        await self.set(motion=True)
        self.sent = False  # the persisted alert rate limit held it back (e.g. right after a restart)
        await self.hit()
        await self.hit()
        # one went out recently: our cooldown runs too, so no still and photo on every trigger
        self.assertEqual((len(self.alerts), len(self.photos("motion"))), (1, 1))
        self.sent = True
        self.now += 600  # cooldown over
        await self.hit()
        self.assertEqual(len(self.alerts), 2)

    async def test_no_still_inside_cooldown_without_save_all(self):
        self.use_det()
        await self.set(motion=True)
        await self.hit()
        stills = []
        real = self.mod.cam.still
        self.mod.cam.still = lambda cfg: stills.append(cfg) or real(cfg)
        self.now += 60
        await self.hit()
        self.assertEqual((stills, len(self.alerts), len(self.photos("motion"))), ([], 1, 1))

    async def test_trigger_exception_logged(self):
        self.use_det()
        await self.set(motion=True)
        self.mod.hub.store.job_current = lambda: 1 / 0
        with self.assertLogs("jbweb", "ERROR") as cm:
            await self.hit()
        self.assertEqual(len([r for r in cm.output if "motion" in r]), 1)
        self.assertFalse(self.mod._hit)

    async def test_trigger_prologue_exception_resets(self):
        self.use_det()
        await self.set(motion=True)
        real, calls = self.mod.get_settings, []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("db gone")
            return real()
        self.mod.get_settings = flaky
        self.mod._hit = True
        with self.assertLogs("jbweb", "ERROR") as cm:
            await self.hit()
        self.assertEqual(len(cm.output), 1, cm.output)
        self.assertFalse(self.mod._hit)
        await until(lambda: self.mod.cam.state == "motion", 20)  # still watching
        await self.hit()  # a later trigger still runs
        self.assertEqual(len(self.alerts), 1)

    async def test_motion_waiting_for_camera_when_busy(self):
        os.environ["FAKE_BUSY"] = "1"
        self.use_det()
        await self.set(motion=True)
        await until(lambda: self.mod.cam.err, 20)
        st, s = await jcall(self.port, "GET", "/api/m/camera/status")
        self.assertEqual(s["motion"], "waiting for camera")

    def test_log_once_slots_separate(self):
        logged = []
        self.mod.hub.log = lambda kind, text: logged.append(text)
        busy = Exception("busy")
        for _ in range(2):
            self.mod._log_once("timelapse", busy)
            self.mod._log_once("motion photo", busy)
        self.mod._log_once("timelapse", None)
        self.mod._log_once("motion photo", busy)
        self.assertEqual(len(logged), 2, logged)

    async def test_motion_apply_serialised(self):
        import threading
        inside, worst, lock = [0], [0], threading.Lock()
        real = self.mod.cam.yuv_start

        def slow(cb):
            with lock:
                inside[0] += 1
                worst[0] = max(worst[0], inside[0])
            time.sleep(0.05)
            real(cb)
            with lock:
                inside[0] -= 1
        self.mod.cam.yuv_start = slow
        self.store.set("mod.camera.s.motion", True)
        loop = asyncio.get_running_loop()
        await asyncio.gather(*[loop.run_in_executor(None, self.mod._motion_apply) for _ in range(4)])
        self.assertEqual(worst[0], 1)

    async def test_motion_settings_apply_at_once(self):
        self.use_det()
        await self.set(motion=True)
        await until(lambda: self.dets and self.dets[-1].fed, 20)
        await self.set(motion_sens="high")
        self.assertEqual(self.dets[-1].sens, "high")
        await until(lambda: self.dets[-1].fed, 20)

    async def test_motion_paused_during_live(self):
        self.use_det()
        await self.set(motion=True)
        await until(lambda: self.mod.cam.state == "motion", 20)
        st, s = await jcall(self.port, "GET", "/api/m/camera/status")
        self.assertEqual(s["motion"], "watching")
        st, head, r, w = await self.live()
        await self.part(r)
        st, s = await jcall(self.port, "GET", "/api/m/camera/status")
        self.assertEqual((s["state"], s["motion"]), ("live", "paused (live)"))
        fed = self.dets[-1].fed
        await self.part(r)
        self.assertEqual(self.dets[-1].fed, fed)
        w.close()
        await until(lambda: self.mod.cam.state == "motion", 20)
        await until(lambda: self.dets[-1].fed > fed, 20)
        self.assertEqual(self.alerts, [])
