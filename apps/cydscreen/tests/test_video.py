"""The video test: fake ffmpeg / yt-dlp / pactl on PATH, a fake CYD link.

    python -m unittest discover -s apps/cydscreen/tests -v
"""
import json
import os
import stat
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_cydscreen import Source, cz, frame, linked_cyd  # noqa: E402

import cydbar  # noqa: E402
import cydvideo  # noqa: E402

FFMPEG = """#!/usr/bin/env python3
import os, sys, time
a = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write(" ".join(a) + "\\n")
w, h = (int(v) for v in a[a.index("-vf") + 1][len("scale="):].split(":")[:2])
if os.environ.get("FAKE_NEED_T") and a.count("-t") < (2 if "pulse" in a else 1):
    time.sleep(600)   # the tone is endless without -t on each output
if os.environ.get("FAKE_NOAUDIO_FAIL") and "pulse" in a:
    sys.stderr.write("Output file does not contain any stream" + chr(10))
    sys.exit(1)
if os.environ.get("FAKE_HANG"):
    open(os.environ["FAKE_PID"], "w").write(str(os.getpid()))
    time.sleep(600)
if os.environ.get("FAKE_FFMPEG_FAIL"):
    sys.stderr.write("Error opening input: No such file\\n")
    sys.exit(1)
for i in range(8):
    sys.stdout.buffer.write(bytes([i + 1]) * (2 * w * h))
    sys.stdout.buffer.flush()
    time.sleep(0.03)
"""
YTDLP = """#!/usr/bin/env python3
import os, sys
open(os.environ["FAKE_LOG"], "a").write("yt-dlp " + " ".join(sys.argv[1:]) + "\\n")
if os.environ.get("FAKE_YTDLP_FAIL"):
    sys.stderr.write("ERROR: Video unavailable\\n")
    sys.exit(1)
import time
time.sleep(float(os.environ.get("FAKE_YTDLP_DELAY", "0")))
print(os.environ.get("FAKE_ACODEC", "mp4a.40.2"))
print(os.environ.get("FAKE_DURATION", "NA"))
print("http://example.invalid/v.mp4")
if os.environ.get("FAKE_TWO_URLS"):
    print("http://example.invalid/a.m4a")
"""
PACTL = """#!/usr/bin/env python3
import os, sys
if os.environ.get("FAKE_PACTL_LOG"):
    open(os.environ["FAKE_PACTL_LOG"], "a").write("pactl " + " ".join(sys.argv[1:]) + "\\n")
if sys.argv[1:] == ["-f", "json", "list", "sink-inputs"]:
    print(os.environ.get("FAKE_SINK_INPUTS", "[]"))
elif sys.argv[1:] == ["get-default-sink"]:
    print("alsa_output.speaker")
else:
    print("0\\talsa_output.speaker\\tmodule-alsa-card.c\\ts16le 2ch 48000Hz\\tRUNNING")
    print("1\\tbluez_output.AA_BB\\tmodule-bluez5-device.c\\ts16le 2ch 44100Hz\\tIDLE")
"""


def tool(d, name, text):
    p = os.path.join(d, name)
    with open(p, "w") as f:
        f.write(text)
    os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)


def wait_for(cond, secs=30.0):   # the fake tools are python scripts: slow to start when the whole suite loads the machine
    deadline = time.monotonic() + secs
    while not cond() and time.monotonic() < deadline:
        time.sleep(0.02)
    return cond()


@unittest.skipUnless(os.name == "posix", "fake tools are scripts")
class Video(unittest.TestCase):
    def setUp(self):
        d = self.d = tempfile.mkdtemp()
        self.bin = os.path.join(d, "bin")
        os.mkdir(self.bin)
        for n, t in (("ffmpeg", FFMPEG), ("yt-dlp", YTDLP), ("pactl", PACTL)):
            tool(self.bin, n, t)
        self.log = os.path.join(d, "calls.log")
        self.env = {k: os.environ.get(k) for k in ("PATH", "FAKE_LOG", "FAKE_PID", "FAKE_HANG", "FAKE_YTDLP_FAIL",
                                                  "FAKE_FFMPEG_FAIL")}
        self.pactl_log = os.path.join(d, "pactl.log")
        os.environ.update(PATH=self.bin + os.pathsep + os.environ["PATH"], FAKE_LOG=self.log, FAKE_PACTL_LOG=self.pactl_log,
                          FAKE_PID=os.path.join(d, "pid"))
        for k in ("FAKE_HANG", "FAKE_YTDLP_FAIL", "FAKE_FFMPEG_FAIL", "FAKE_NEED_T", "FAKE_NOAUDIO_FAIL", "FAKE_ACODEC",
                  "FAKE_TWO_URLS", "FAKE_DURATION", "FAKE_SINK_INPUTS", "FAKE_YTDLP_DELAY"):
            os.environ.pop(k, None)
        self.videos, cydvideo.VIDEOS = cydvideo.VIDEOS, os.path.join(d, "Videos")
        os.mkdir(cydvideo.VIDEOS)
        self.battery, cz.battery = cz.battery, lambda: None
        svc = self.svc = cz.Service.__new__(cz.Service)
        svc.cfg = cz.Settings(os.path.join(d, "settings.conf"))
        svc.status, svc.mode = {"state": "linked"}, "mirror"
        svc.set_status = lambda **kw: None
        svc.dash, svc.blank, svc.fb = cz.Dashboard(), cz.Blank(), Source([frame(320, 170)])
        svc.bl_sent = None
        svc.ctl = cz.Control(svc)
        self.stop, self.errors = False, []

    def tearDown(self):
        self.stop = True
        self.svc.ctl.video_close()
        self.thread.join(5) if hasattr(self, "thread") else None
        cz.battery = self.battery
        cydvideo.VIDEOS = self.videos
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def link(self, fw="0.11.0"):
        svc = self.svc
        cyd, link, info = linked_cyd(fw)
        m = self.m = cz.Mirror(link, svc.fb, info, follow_backlight=False, status=False)
        svc.info, svc.kind, svc.live = info, "usb", m

        def loop():
            while not self.stop:
                try:
                    svc.ctl.tick(m)
                    m.src.read()   # what Mirror.run does each pass
                    link.pump(0.02)
                except Exception as e:   # noqa: BLE001: the test reports it
                    self.errors.append(e)
                    time.sleep(0.05)
        self.thread = threading.Thread(target=loop, daemon=True)
        self.thread.start()

    def ask(self, **req):
        return self.svc.ctl.handle_line(json.dumps(req))

    def state(self):
        return self.ask(cmd="video-state")

    def calls(self):
        try:
            with open(self.log) as f:
                return f.read().splitlines()
        except OSError:
            return []

    # ---- playing ----
    def test_pattern_plays_and_reports_fps(self):
        self.link()
        self.assertEqual(self.ask(cmd="video", source="pattern"), {"ok": True})
        self.assertTrue(wait_for(lambda: self.state()["state"] == "done"), self.state())
        s = self.state()
        self.assertGreater(s["fps"], 0)
        self.assertEqual((s["source"], s["errors"], s["frames"]), ("pattern", 0, 8))
        self.assertIn("testsrc2=size=160x96:rate=30", self.calls()[0])   # half size by default
        self.assertIn("-r 30 -f rawvideo -pix_fmt rgb565le pipe:1", self.calls()[0])
        self.assertEqual(self.errors, [])

    def test_pattern_rates(self):
        for count, rate in enumerate((20, 45, 60), 1):
            v = cydvideo.start_video("pattern", 160, 96, fps=rate)
            try:
                self.assertTrue(wait_for(lambda: len(self.calls()) >= count))
                self.assertIn("testsrc2=size=160x96:rate=%d" % rate, self.calls()[-1])
                self.assertIn("-r %d -f rawvideo" % rate, self.calls()[-1])
            finally:
                v.close()
        with self.assertRaises(ValueError):
            cydvideo.start_video("pattern", 160, 96, fps=120)

    def test_the_mirror_shows_the_video_then_goes_back(self):
        self.link()
        os.environ["FAKE_HANG"] = "1"
        self.ask(cmd="video", source="pattern")
        self.assertTrue(wait_for(lambda: isinstance(self.m.src, cydvideo.VideoSource)))
        self.assertEqual((self.m.src.w, self.m.src.h), (160, 96))   # half the CYD's picture area, drawn 2x2
        self.assertEqual((self.m.half, self.m.video_q, self.m.view_h, self.m.zoom), (True, 50, 96, True))
        s = self.state()
        self.assertEqual((s["state"], s["half"], s["quality"]), ("playing", True, 50))
        for k in ("frame_bytes", "frame_ms", "cyd_ms", "worker_ms"):
            self.assertIn(k, s)
        self.assertIn("busy: video", self.ask(cmd="video", source="pattern")["err"])
        self.assertEqual(self.ask(cmd="video-stop"), {"ok": True})
        self.assertTrue(wait_for(lambda: self.m.src is self.svc.fb))
        self.assertEqual(self.state()["state"], "idle")
        self.assertEqual(self.state()["half"], True)   # the last video's numbers stay
        self.assertEqual((self.m.half, self.m.video_q, self.m.view_h), (False, None, 0))   # normal mirroring again
        self.assertEqual(self.svc.ctl.busy(), "none")

    def test_full_picture_and_quality(self):
        self.link()
        os.environ["FAKE_HANG"] = "1"
        self.assertEqual(self.ask(cmd="video", source="pattern", picture="full", quality=70), {"ok": True})
        self.assertTrue(wait_for(lambda: isinstance(self.m.src, cydvideo.VideoSource)))
        self.assertEqual((self.m.src.w, self.m.src.h, self.m.half, self.m.video_q), (320, 192, False, 70))

    def test_old_firmware_gets_full_size(self):
        self.link("0.7.1")   # no VIEW zoom before 0.7.2
        os.environ["FAKE_HANG"] = "1"
        self.ask(cmd="video", source="pattern", picture="half")
        self.assertTrue(wait_for(lambda: isinstance(self.m.src, cydvideo.VideoSource)))
        self.assertEqual((self.m.src.w, self.m.src.h, self.m.half), (320, 192, False))

    def test_a_new_mode_stops_the_video(self):
        self.link()
        os.environ["FAKE_HANG"] = "1"
        self.ask(cmd="video", source="pattern")
        self.assertTrue(wait_for(lambda: isinstance(self.m.src, cydvideo.VideoSource)))
        self.svc.apply_mode(self.m, "extend")   # the hook, when Mode changes
        s = self.state()
        self.assertEqual((s["state"], s["msg"]), ("idle", "stopped: mode changed"))
        self.assertIs(self.m.src, self.svc.dash)
        self.assertEqual(self.svc.ctl.busy(), "none")

    def test_stop_kills_ffmpeg(self):
        self.link()
        os.environ["FAKE_HANG"] = "1"
        self.ask(cmd="video", source="pattern")
        self.assertTrue(wait_for(lambda: os.path.exists(os.environ["FAKE_PID"])))
        time.sleep(0.2)
        with open(os.environ["FAKE_PID"]) as f:
            pid = int(f.read())
        self.ask(cmd="video-stop")
        self.assertTrue(wait_for(lambda: self.m.src is self.svc.fb))
        self.assertTrue(wait_for(lambda: not os.path.exists("/proc/%d" % pid)
))

    def test_link_loss_kills_it(self):
        self.link()
        os.environ["FAKE_HANG"] = "1"
        self.ask(cmd="video", source="pattern")
        self.assertTrue(wait_for(lambda: os.path.exists(os.environ["FAKE_PID"])))
        time.sleep(0.2)
        pid = int(open(os.environ["FAKE_PID"]).read())
        self.svc.ctl.drain("no CYD link")
        self.assertEqual(self.state()["state"], "error")
        self.assertIn("no CYD link", self.state()["msg"])
        self.assertTrue(wait_for(lambda: not os.path.exists("/proc/%d" % pid)
))
        self.assertEqual(self.svc.ctl.busy(), "none")

    # ---- what is refused ----
    def test_file_name_outside_videos_refused(self):
        self.link()
        for src in ("file:../x", "file:..", "file:a/b", "file:", "file:missing.mp4", "url:--exec=x", "url:file:///etc",
                    "nonsense"):
            r = self.ask(cmd="video", source=src)
            self.assertFalse(r["ok"], src)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.svc.ctl.busy(), "none")

    def test_a_file_in_videos_plays(self):
        self.link()
        with open(os.path.join(cydvideo.VIDEOS, "a b.mp4"), "wb") as f:
            f.write(b"x")
        self.assertTrue(self.ask(cmd="video", source="file:a b.mp4")["ok"])
        self.assertTrue(wait_for(lambda: self.state()["state"] == "done"))
        self.assertIn(os.path.join(cydvideo.VIDEOS, "a b.mp4"), self.calls()[0].replace("-i ", "-i|").split("|")[1])

    def test_video_refused_while_monitor(self):
        self.link()
        self.svc.mon_running = True
        self.assertEqual(self.ask(cmd="video", source="pattern"), {"ok": False, "err": "busy: monitor"})
        self.svc.mon_running = False
        self.svc.ctl.op = "firmware"
        self.assertEqual(self.ask(cmd="video", source="pattern")["err"], "busy: firmware")

    def test_video_needs_a_link(self):
        r = self.ask(cmd="video", source="pattern")
        self.assertEqual(r, {"ok": False, "err": "no CYD link"})
        self.assertEqual(self.svc.ctl.busy(), "none")

    def test_bad_arguments(self):
        self.link()
        for req in ({"source": 3}, {"source": "pattern", "seconds": 4000}, {"source": "pattern", "sink": "a b; rm"},
                    {"source": "pattern", "sink": 5}, {"source": "pattern", "picture": "quarter"},
                    {"source": "pattern", "quality": 20}, {"source": "pattern", "quality": "50"}):
            self.assertFalse(self.ask(cmd="video", **req)["ok"], req)

    # ---- links ----
    def test_video_link_failure_restores_mirror(self):
        self.link()
        os.environ["FAKE_YTDLP_FAIL"] = "1"
        self.assertTrue(self.ask(cmd="video", source="url:https://example.invalid/watch?v=1")["ok"])
        self.assertTrue(wait_for(lambda: self.state()["state"] == "error"), self.state())
        self.assertIn("Video unavailable", self.state()["msg"])
        self.assertTrue(wait_for(lambda: self.m.src is self.svc.fb))
        self.assertEqual(self.svc.ctl.busy(), "none")
        self.assertIn("-- https://example.invalid/watch?v=1", self.calls()[0])   # never read as an option

    def test_a_link_plays_through_yt_dlp(self):
        self.link()
        self.ask(cmd="video", source="url:https://example.invalid/watch?v=1")
        self.assertTrue(wait_for(lambda: self.state()["state"] == "done"), self.state())
        self.assertIn("-i http://example.invalid/v.mp4", self.calls()[1])
        self.assertEqual(self.state()["msg"], "")   # "finding the video…", "starting…": gone once frames came
        # 0.15.10: separate small picture + sound streams (YouTube has no combined small format any more)
        self.assertIn("-f " + cydvideo.LINK_FORMATS + " ", self.calls()[0])
        self.assertTrue(cydvideo.LINK_FORMATS.startswith("bv*[vcodec^=avc1][height<=240]+wa/"))
        self.assertIn("-re -reconnect 1", self.calls()[1])   # a picture alone: at its own pace, reconnecting

    def test_ffmpeg_failure_shows_its_message(self):
        self.link()
        os.environ["FAKE_FFMPEG_FAIL"] = "1"
        self.ask(cmd="video", source="pattern")
        self.assertTrue(wait_for(lambda: self.state()["state"] == "error"))
        self.assertIn("No such file", self.state()["msg"])
        self.assertTrue(wait_for(lambda: self.m.src is self.svc.fb))

    # ---- sound ----
    def test_sink_passed_to_ffmpeg(self):
        self.link()
        self.ask(cmd="video", source="pattern", sink="bluez_output.AA_BB")
        self.assertTrue(wait_for(lambda: self.state()["state"] == "done"))
        self.assertIn("-f pulse -device bluez_output.AA_BB cydscreen video test", self.calls()[0])
        self.assertTrue(wait_for(lambda: self.svc.ctl.busy() == "none"))
        self.ask(cmd="video", source="pattern")   # no sink: no sound output
        self.assertTrue(wait_for(lambda: self.state()["state"] == "done" and len(self.calls()) == 2))
        self.assertNotIn("pulse", self.calls()[1])

    def test_sinks(self):
        self.assertEqual(self.ask(cmd="sinks"), {"ok": True, "default": "alsa_output.speaker",
                                                 "sinks": ["alsa_output.speaker", "bluez_output.AA_BB"]})

    def test_seconds_applies_to_the_sound_output_too(self):
        self.link()
        os.environ["FAKE_NEED_T"] = "1"
        self.ask(cmd="video", source="pattern", sink="alsa_output.speaker", seconds=5)
        self.assertTrue(wait_for(lambda: self.state()["state"] == "done"), self.state())
        c = self.calls()[0]
        self.assertEqual(c.count("-t 5"), 2)
        self.assertLess(c.index("-t 5"), c.index("pipe:1"))

    def test_unknown_sink_refused(self):
        self.link()
        self.assertEqual(self.ask(cmd="video", source="pattern", sink="nope"),
                         {"ok": False, "err": "no such sound output: nope"})
        self.assertEqual(self.svc.ctl.busy(), "none")

    def test_letterboxed_and_capped(self):
        self.link()
        self.ask(cmd="video", source="pattern")
        self.assertTrue(wait_for(lambda: self.calls()))
        self.assertIn("scale=160:96:force_original_aspect_ratio=decrease,pad=160:96:(ow-iw)/2:(oh-ih)/2",
                      self.calls()[0])
        self.assertNotIn(" -s ", self.calls()[0])

    def test_a_file_without_sound_plays_without_the_sound_output(self):
        self.link()
        os.environ["FAKE_NOAUDIO_FAIL"] = "1"   # as real ffmpeg, if the pulse output got no stream
        with open(os.path.join(cydvideo.VIDEOS, "q.mp4"), "wb") as f:
            f.write(b"x")
        self.ask(cmd="video", source="file:q.mp4", sink="alsa_output.speaker")   # no ffprobe in the fake PATH
        self.assertTrue(wait_for(lambda: self.state()["state"] == "done"), self.state())
        self.assertEqual(self.state()["msg"], "no sound in this file")
        self.assertNotIn("pulse", self.calls()[0])

    def test_a_combined_link_with_audio_gets_the_sound_output(self):
        self.link()
        self.ask(cmd="video", source="url:https://example.invalid/w", sink="alsa_output.speaker")
        self.assertTrue(wait_for(lambda: self.state()["state"] == "done"), self.state())
        self.assertIn("--no-playlist", self.calls()[0])
        self.assertIn("--print acodec --print duration --print urls -- https://example.invalid/w", self.calls()[0])
        self.assertIn("-map 0:a:0", self.calls()[1])
        self.assertIn("-f pulse -device alsa_output.speaker", self.calls()[1])
        self.assertEqual(self.state()["msg"], "")
        # 0.15.12: the sound device paces it all (no -re), so picture and sound stay together
        self.assertNotIn("-re ", self.calls()[1])
        self.assertIn("-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -i ", self.calls()[1])

    def test_a_link_with_two_urls_takes_its_sound_from_the_second(self):
        self.link()
        os.environ["FAKE_TWO_URLS"] = "1"
        os.environ["FAKE_ACODEC"] = "none+opus"
        self.ask(cmd="video", source="url:https://example.invalid/w", sink="alsa_output.speaker")
        self.assertTrue(wait_for(lambda: self.state()["state"] == "done"), self.state())
        c = self.calls()[1]
        self.assertIn("-map 0:v:0", c)
        self.assertIn("-map 1:a:0", c)

    def test_a_link_without_audio_is_silent_and_says_so(self):
        self.link()
        os.environ["FAKE_ACODEC"] = "none"
        self.ask(cmd="video", source="url:https://example.invalid/w", sink="alsa_output.speaker")
        self.assertTrue(wait_for(lambda: self.state()["state"] == "done"), self.state())
        self.assertNotIn("pulse", self.calls()[1])
        self.assertEqual(self.state()["msg"], "no sound in this link")

    def test_late_job_plays_nothing(self):
        self.link()
        ctl = self.svc.ctl

        def late(fn, wait, on_fail=None):   # the request timed out, the job still runs
            ctl.jobs.put(cz.Job(fn))
            return {"ok": False, "err": "the service did not get to it in time"}
        ctl.run = late
        self.assertFalse(self.ask(cmd="video", source="pattern")["ok"])
        self.assertEqual(ctl.busy(), "none")
        time.sleep(0.5)   # the loop ran the job
        self.assertIsNone(ctl.vsrc)
        self.assertEqual(self.calls(), [])

    def test_sources_listed_in_video_state(self):
        os.remove(os.path.join(self.bin, "yt-dlp"))
        os.environ["PATH"] = self.bin
        src = self.state()["sources"]
        self.assertEqual(src["pattern"], {"ok": True})
        self.assertEqual(src["url"], {"ok": False, "why": "yt-dlp isn't installed"})

    # ---- caps ----
    def test_no_ffmpeg_greys_out_video(self):
        self.link()
        os.environ["PATH"] = os.path.join(self.d, "empty")
        self.assertEqual(self.svc.summary()["caps"]["video"], {"ok": False, "why": "sudo apt install ffmpeg"})
        self.assertEqual(cydvideo.video_why("url:https://x.invalid/"), "sudo apt install ffmpeg")

    def test_no_yt_dlp_greys_out_links_only(self):
        os.remove(os.path.join(self.bin, "yt-dlp"))
        os.environ["PATH"] = self.bin
        self.assertIsNone(cydvideo.video_why("pattern"))
        self.assertEqual(cydvideo.video_why("url:https://x.invalid/"), "yt-dlp isn't installed")
        self.link()
        self.assertEqual(self.ask(cmd="video", source="url:https://x.invalid/"),
                         {"ok": False, "err": "yt-dlp isn't installed"})
        self.assertEqual(self.svc.ctl.busy(), "none")

    # ---- pause, mute, volume, position, length ----
    def pactl_calls(self):
        try:
            with open(self.pactl_log) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def start(self, source, sink=None):
        os.environ["FAKE_HANG"] = "1"
        v = cydvideo.start_video(source, 160, 96, sink)
        self.addCleanup(v.close)
        self.assertTrue(wait_for(lambda: v.ff is not None and os.path.exists(os.environ["FAKE_PID"])))
        time.sleep(0.2)
        return v

    def clip(self):
        with open(os.path.join(cydvideo.VIDEOS, "clip.mp4"), "wb") as f:
            f.write(b"x")
        return "file:clip.mp4"

    def proc_state(self, pid):
        with open("/proc/%d/stat" % pid) as f:
            return f.read().rsplit(")", 1)[1].split()[0]

    def test_pause_with_sound_stops_and_continues_ffmpeg(self):
        v = self.start("pattern", "alsa_output.speaker")
        pid = v.ff.pid
        v.pause(True)
        self.assertTrue(v.paused)
        self.assertTrue(wait_for(lambda: self.proc_state(pid) == "T"))
        v.pause(False)
        self.assertFalse(v.paused)
        self.assertTrue(wait_for(lambda: self.proc_state(pid) != "T"))
        self.assertEqual(len(self.calls()), 1)

    def test_pause_without_sound_restarts_a_file_at_the_position(self):
        v = self.start(self.clip())
        time.sleep(0.5)
        v.pause(True)
        self.assertTrue(wait_for(lambda: v.ff.poll() is not None))
        self.assertEqual(len(self.calls()), 1)   # parked, not restarted yet
        os.remove(os.environ["FAKE_PID"])
        v.pause(False)
        self.assertTrue(wait_for(lambda: len(self.calls()) == 2))
        self.assertRegex(self.calls()[-1], r"-ss \d+(\.\d+)? -re -i .*clip\.mp4")

    def test_pause_during_a_slow_link_lookup_holds_ffmpeg(self):
        os.environ.update(FAKE_YTDLP_DELAY="1", FAKE_HANG="1")
        v = cydvideo.start_video("url:https://example.invalid/w", 160, 96, "alsa_output.speaker")
        self.addCleanup(v.close)
        v.pause(True)
        self.assertTrue(wait_for(lambda: v.ff is not None and self.proc_state(v.ff.pid) == "T"))
        v2 = cydvideo.start_video("url:https://example.invalid/w", 160, 96)   # no sound output: ended, parked
        self.addCleanup(v2.close)
        v2.pause(True)
        self.assertTrue(wait_for(lambda: v2.ff is not None and v2.ff.poll() is not None and v2.parked))

    def test_pause_resume_pause_quickly_ends_paused(self):
        v = self.start(self.clip())
        v.pause(True)
        v.pause(False)
        v.pause(True)
        time.sleep(1.0)
        self.assertTrue(wait_for(lambda: v.ff.poll() is not None))
        time.sleep(0.5)
        self.assertTrue(v.paused and v.parked and v.ff.poll() is not None)
        w = self.start("pattern", "alsa_output.speaker")
        w.pause(True)
        w.pause(False)
        w.pause(True)
        self.assertTrue(wait_for(lambda: self.proc_state(w.ff.pid) == "T"))

    def test_a_foreign_sink_input_does_not_stop_the_volume(self):
        v = self.start("pattern", "alsa_output.speaker")
        os.environ["FAKE_SINK_INPUTS"] = json.dumps([
            {"index": 3},
            {"index": 4, "properties": {"media.name": "bell"}},
            {"index": 7, "properties": {"application.process.id": str(v.ff.pid)}}])
        v.set_volume(60)
        v.apply_sound()
        self.assertIn("pactl set-sink-input-volume 7 60%", self.pactl_calls())

    def test_pattern_pause_freezes_the_picture(self):
        v = self.start("pattern")
        v.pause(True)
        self.assertIs(v.read(), v.read())
        self.assertIsNone(v.ff.poll())
        self.assertEqual(len(self.calls()), 1)

    def test_resume_after_restart_keeps_position(self):
        v = self.start(self.clip())
        time.sleep(1.0)
        v.pause(True)
        p = v.position_s()
        self.assertTrue(0.5 < p < 3, p)
        time.sleep(0.6)
        self.assertAlmostEqual(v.position_s(), p, delta=0.01)   # paused time is not counted
        v.pause(False)
        self.assertTrue(wait_for(lambda: len(self.calls()) == 2))
        self.assertAlmostEqual(v.position_s(), p, delta=0.5)

    def test_mute_and_volume_apply_to_this_stream_only(self):
        v = self.start("pattern", "alsa_output.speaker")
        os.environ["FAKE_SINK_INPUTS"] = json.dumps([
            {"index": 7, "properties": {"application.process.id": str(v.ff.pid)}},
            {"index": 9, "properties": {"application.process.id": "1"}}])
        v.set_mute(True)
        v.set_volume(60)
        v.apply_sound()
        self.assertIn("pactl set-sink-input-mute 7 1", self.pactl_calls())
        self.assertIn("pactl set-sink-input-volume 7 60%", self.pactl_calls())
        self.assertFalse(any(" 9 " in c for c in self.pactl_calls()))
        n = len(self.pactl_calls())
        v.apply_sound()
        self.assertEqual(len(self.pactl_calls()), n + 1)   # only the list: nothing changed

    def test_volume_clamps(self):
        v = self.start("pattern")
        v.set_volume(200)
        self.assertEqual(v.volume, 150)
        v.set_volume(-5)
        self.assertEqual(v.volume, 0)

    def test_volume_waits_for_the_stream(self):
        v = self.start("pattern", "alsa_output.speaker")
        v.set_volume(60)
        v.apply_sound()
        self.assertFalse(any("set-sink-input" in c for c in self.pactl_calls()))
        os.environ["FAKE_SINK_INPUTS"] = json.dumps([{"index": 7, "properties": {"application.process.id": str(v.ff.pid)}}])
        v.apply_sound()
        self.assertIn("pactl set-sink-input-volume 7 60%", self.pactl_calls())

    def test_no_sink_no_pactl(self):
        v = self.start("pattern")
        v.set_volume(60)
        v.apply_sound()
        self.assertEqual(self.pactl_calls(), [])

    def test_link_length_from_yt_dlp(self):
        os.environ["FAKE_DURATION"] = "596"
        v = cydvideo.start_video("url:https://example.invalid/w", 160, 96)
        self.addCleanup(v.close)
        self.assertTrue(wait_for(lambda: v.length_s == 596.0))
        os.environ["FAKE_DURATION"] = "NA"
        w = cydvideo.start_video("url:https://example.invalid/w", 160, 96)
        self.addCleanup(w.close)
        self.assertTrue(wait_for(lambda: w.made > 0))
        self.assertIsNone(w.length_s)

    def test_file_length_from_ffprobe(self):
        tool(self.bin, "ffprobe", "#!/bin/sh\ncase \"$*\" in *format=duration*) echo 12.5;; esac\n")
        v = cydvideo.start_video(self.clip(), 160, 96)
        self.addCleanup(v.close)
        self.assertTrue(wait_for(lambda: v.length_s == 12.5))

    # ---- pause, mute, volume ----
    def test_pause_mute_volume_commands(self):
        self.link()
        os.environ["FAKE_HANG"] = "1"
        self.ask(cmd="video", source="pattern", sink="alsa_output.speaker")
        self.assertEqual(self.ask(cmd="video-pause"), {"ok": True, "paused": True})
        self.assertEqual(self.ask(cmd="video-mute", muted=True), {"ok": True, "muted": True})
        self.assertEqual(self.ask(cmd="video-volume", step=-1), {"ok": True, "volume": 90})
        self.assertEqual(self.ask(cmd="video-volume", percent=40), {"ok": True, "volume": 40})
        st = self.state()
        self.assertEqual((st["paused"], st["muted"], st["volume"], st["length_s"]), (True, True, 40, None))
        self.assertIsInstance(st["position_s"], float)
        self.assertEqual(self.ask(cmd="video-pause", paused=False), {"ok": True, "paused": False})

    def test_controls_without_a_video(self):
        for c in ("video-pause", "video-mute", "video-volume"):
            self.assertEqual(self.ask(cmd=c), {"ok": False, "err": "no video playing"})
        self.assertFalse(self.svc.ctl.video_playing())

    def test_mute_without_sound_output(self):
        self.link()
        os.environ["FAKE_HANG"] = "1"
        self.ask(cmd="video", source="pattern")
        self.assertEqual(self.ask(cmd="video-mute")["err"], "no sound output for this video")
        self.assertEqual(self.ask(cmd="video-volume", step=1)["err"], "no sound output for this video")
        self.assertTrue(self.ask(cmd="video-pause")["ok"])

    def test_videos_lists_playable_files(self):
        for n in ("b.mp4", "a.mkv", ".hidden.mp4", "bad name;.mp4"):
            open(os.path.join(cydvideo.VIDEOS, n), "w").close()
        os.mkdir(os.path.join(cydvideo.VIDEOS, "dir.mp4"))
        self.assertEqual(self.ask(cmd="videos"), {"ok": True, "files": ["a.mkv", "b.mp4"]})
        cydvideo.VIDEOS = os.path.join(self.d, "nowhere")
        self.assertEqual(self.ask(cmd="videos"), {"ok": True, "files": []})

    def test_tick_applies_the_sound_once_a_second_off_the_tick_thread(self):
        ctl, calls, gate = self.svc.ctl, [], threading.Event()
        self.addCleanup(setattr, ctl, "vsrc", None)
        ctl.vsrc = types.SimpleNamespace(state="playing", paused=False, apply_sound=lambda: (calls.append(1), gate.wait(5)))
        m = types.SimpleNamespace()
        t = [100.0]
        with mock.patch.object(cz, "time", types.SimpleNamespace(monotonic=lambda: t[0])):
            ctl.tick(m)
            self.assertTrue(wait_for(lambda: calls))
            t[0] += 1.5
            ctl.tick(m)   # a second on, but the first call is still running: skipped
            self.assertEqual(len(calls), 1)
            gate.set()
            self.assertTrue(wait_for(lambda: not ctl.sound_thread.is_alive()))
            t[0] = 101.5   # the last start was at 100
            ctl.tick(m)
            self.assertTrue(wait_for(lambda: len(calls) == 2))
            self.assertTrue(wait_for(lambda: not ctl.sound_thread.is_alive()))
            t[0] = 102.0   # half a second after the last start
            ctl.tick(m)
            self.assertEqual(len(calls), 2)
        ctl.vsrc = None

    # ---- the CYD's sleep and the CardputerZero's screen ----
    def hook_service(self, mode="off", after=1):
        svc, ctl = self.svc, self.svc.ctl
        svc.cfg.values.update(mode=mode, sleep_after=str(after))
        svc.cfg.load = lambda: False
        svc.mode, svc.bat, svc.bat_at, svc.kind = mode, None, 0, "usb"
        svc.info = {"fw": "0.12.0"}
        svc.dark_since, svc.key_at, svc.stats = None, 0, (10 ** 9, 0, 0)
        for n in ("wifi_tick", "scan_tick", "monitor_tick"):
            setattr(svc, n, lambda m, now=None: None)
        svc.touch_tick = lambda m: None
        self.lcds = []
        svc.lcd = lambda level: self.lcds.append(level)
        ctl.used_at = -cz.IN_USE_S
        self.vid = ctl.vsrc = types.SimpleNamespace(state="playing", paused=False, msg="", stats=dict, close=lambda: None,
                                                  apply_sound=lambda: None)
        return types.SimpleNamespace(last_change=0, period=0.1, fast_period=0.03,
                                     link=types.SimpleNamespace(request=lambda *a: None))

    def run_hook(self, m, t0, t1):
        """svc.hook over the fake clock t0..t1 in 0.5 s steps: True when it raised CydSleep."""
        t = t0
        with mock.patch.object(cz, "time", types.SimpleNamespace(monotonic=lambda: t)), mock.patch.object(cz, "backlight_level", lambda: 0):
            while t <= t1:
                try:
                    self.svc.hook(m)
                except cz.CydSleep:
                    return True
                t += 0.5
        return False

    def test_playing_video_keeps_the_cyd_awake(self):
        m = self.hook_service()
        self.assertFalse(self.run_hook(m, 1000, 1003))
        self.svc.ctl.vsrc = None   # it ended
        self.assertTrue(self.run_hook(m, 1003.5, 1006))

    def test_playing_video_keeps_the_cyd_backlit_on_a_dark_cp0(self):
        m = self.hook_service("mirror")
        sent = []
        m.link.request = lambda cmd, data=b"": sent.append((cmd, data))
        self.svc.bl_sent = None
        self.run_hook(m, 1000, 1000)   # follow_backlight is on, cp0's LCD is 0, a video plays
        self.assertEqual([d for c, d in sent if c == cz.BACKLIGHT][-1][0], 255 * self.svc.cfg.num("brightness", 5, 100) // 100)
        self.vid.paused = True   # paused: the normal rules, the CYD follows cp0's dark LCD
        self.run_hook(m, 1001, 1001)
        self.assertEqual([d for c, d in sent if c == cz.BACKLIGHT][-1], bytes([0]))

    def test_a_touch_during_a_video_is_activity(self):
        self.hook_service()
        self.svc.key_at = 0
        with mock.patch.object(cz, "time", types.SimpleNamespace(monotonic=lambda: 77.0)):
            self.svc.on_touch(5, 6, True)
        self.assertEqual(self.svc.key_at, 77.0)

    def test_video_state_says_whether_there_is_sound(self):
        self.hook_service()
        self.vid.length_s, self.vid.muted, self.vid.volume = None, False, 100
        self.vid.position_s = lambda: 0.0
        for sink in (True, False):
            self.vid.sound = sink
            self.assertIs(self.svc.ctl.cmd_video_state({})["sound"], sink)

    def test_paused_video_lets_the_cyd_sleep(self):
        m = self.hook_service()
        self.assertFalse(self.run_hook(m, 1000, 1003))
        self.vid.paused = True   # at 1003.5
        self.assertFalse(self.run_hook(m, 1003.5, 1004.0))   # sleep_after has not passed since the pause
        self.assertTrue(self.run_hook(m, 1004.5, 1008))

    def test_on_battery_the_cyd_sleeps_sooner(self):
        m = self.hook_service(after=300)
        self.svc.ctl.vsrc = None
        self.svc.cfg.values.update(battery_sleep_after="30")
        with mock.patch.object(cz, "battery", lambda: (80, True)):   # on battery: battery_sleep_after
            self.assertFalse(self.run_hook(m, 1000, 1029))
            self.assertTrue(self.run_hook(m, 1029.5, 1031))
        self.svc.dark_since, self.svc.bat = None, None
        with mock.patch.object(cz, "battery", lambda: (80, False)):   # plugged in: sleep_after
            self.assertFalse(self.run_hook(m, 2000, 2299))
            self.assertTrue(self.run_hook(m, 2299.5, 2301))

    # ---- the tap bar ----
    def fake_video(self, sound=True):
        frames = [frame(160, 96, i) for i in range(3)]
        n, calls = [0], []
        self.vcalls = calls

        def read():
            n[0] += 1
            return frames[0] if v.paused else frames[n[0] % 3]

        def pause(on):
            calls.append(("pause", on))
            v.paused = on
        v = types.SimpleNamespace(w=160, h=96, state="playing", paused=False, muted=False, volume=100, sound=sound,
                                  length_s=596.0, msg="", read=read, position_s=lambda: 42.0, stats=dict,
                                  close=lambda: None, apply_sound=lambda: None, pause=pause,
                                  set_mute=lambda on: setattr(v, "muted", on),
                                  set_volume=lambda p: setattr(v, "volume", p))
        return v

    def bar_rig(self, sound=True):
        """A mirror showing a (fake) half-size video, its CYD's packets logged in order; no loop thread."""
        svc = self.svc
        cyd, link, info = linked_cyd("0.11.0")
        m = self.m = cz.Mirror(link, svc.fb, info, follow_backlight=False, status=False)
        m.jpeg = lambda pix, w, h, q: b"J" + cz.struct.pack("<2H", w, h)   # a stand-in: its size, not a picture
        svc.info, svc.kind, svc.live, svc.touch_sent = info, "usb", m, None
        self.ev, handle = [], cyd.handle

        def logged(t, s, p):
            if t == cz.JPEG:
                self.ev.append(("jpeg", cz.struct.unpack_from("<H", p, 2)[0], cz.struct.unpack_from("<H", p, 7)[0]))
            elif t in (cz.FILL, cz.ZRECT, cz.RECT):
                self.ev.append(("rect", cz.struct.unpack_from("<H", p, 2)[0], cz.struct.unpack_from("<H", p, 6)[0]))
            handle(t, s, p)
        cyd.handle = logged
        v = svc.ctl.vsrc = self.fake_video(sound)
        svc.ctl.op = "video"
        m.set_source(v, 50, True)
        self.t = 1000.0
        return cyd, m, v

    def passes(self, *steps):
        """Mirror.run, one pass per step: the step, then the hook's bar, control and touch work (fake clock self.t)."""
        it, svc = iter(steps), self.svc

        def hook(m):
            step = next(it, None)
            if step is None:
                self.done = True
                return
            self.ev.append(("pass",))
            step()
            svc.bar_tick(m, self.t)
            svc.ctl.tick(m)
            svc.touch_tick(m)
        self.done = False
        self.m.run(stop=lambda: self.done, hook=hook)

    def tap(self, x, y):
        self.svc.on_touch(x, y, True)
        self.svc.on_touch(x, y, False)

    def later(self, secs):
        def step():
            self.t += secs
        return step

    def test_tap_shows_bar_then_hides(self):
        cyd, m, v = self.bar_rig()
        nothing = self.later(0.05)
        self.passes(nothing, nothing, lambda: self.tap(160, 50), nothing, nothing, nothing)
        top = m.bar["top"]
        shown = next(i for i, e in enumerate(self.ev) if e == ("rect", top, 32))   # the bar, under the picture
        self.assertEqual(cz.crop(bytes(cyd.canvas), 320, 80, top, 160, 32), m.bar_pix)   # lossless, as drawn
        later = [e for e in self.ev[shown:] if e[0] == "jpeg"]
        self.assertTrue(later)
        self.assertTrue(all(y + h <= top for _, y, h in later), later)
        self.assertTrue(all(y + h <= 96 for e, y, h in (e for e in self.ev if e[0] == "jpeg")))
        self.ev = []
        self.passes(self.later(cz.Service.BAR_HIDE_S - 0.3), nothing)
        self.assertIsNotNone(m.bar)   # a tap 4 s ago: not yet
        self.passes(self.later(0.5), nothing, nothing)
        self.assertIsNone(m.bar)
        self.assertIn(96, [y + h for e, y, h in (e for e in self.ev if e[0] == "jpeg")])   # its rows: video again
        self.assertEqual(self.errors, [])

    def test_tap_acts_once(self):
        cyd, m, v = self.bar_rig()
        svc = self.svc
        self.tap(160, 50)   # shows the bar; acts on nothing
        svc.bar_tick(m, 1000.0)
        self.assertIsNotNone(m.bar)
        self.assertEqual(self.vcalls, [])
        _, x0, x1 = m.bar["buttons"][0]
        x, y = x0 + x1, m.bar["top"] + m.bar["text_y"]   # its centre on the screen (2x2)
        svc.on_touch(x, y, True)
        svc.bar_tick(m, 1000.1)
        self.assertEqual(self.vcalls, [])   # on release, not press
        svc.on_touch(x + 3, y + 1, True)   # a move (jitter) inside the button
        svc.bar_tick(m, 1000.12)
        self.assertEqual(self.vcalls, [])
        svc.on_touch(x + 3, y + 1, False)
        svc.bar_tick(m, 1000.15)
        self.assertEqual(self.vcalls, [("pause", True)])
        self.tap(x, y)
        svc.bar_tick(m, 1000.2)   # the same button within 100 ms: a bounce
        self.assertEqual(self.vcalls, [("pause", True)])
        self.tap(x, y)
        svc.bar_tick(m, 1000.4)
        self.assertEqual(self.vcalls, [("pause", True), ("pause", False)])
        svc.on_touch(x, y, True)   # pressed on pause, let go on stop: nothing
        svc.on_touch(300, y, False)
        svc.bar_tick(m, 1001.0)
        self.assertEqual(len(self.vcalls), 2)
        svc.on_touch(x, y, True)   # pressed on pause, slid to stop (moves), let go there: nothing
        svc.bar_tick(m, 1001.1)
        svc.on_touch(300, y, True)
        svc.bar_tick(m, 1001.15)
        svc.on_touch(300, y, False)
        svc.bar_tick(m, 1001.2)
        self.assertEqual(len(self.vcalls), 2)
        self.assertFalse(svc.ctl.vstop)
        for i, (name, step) in enumerate((("up", 10), ("down", -10))):
            b = next(b for b in m.bar["buttons"] if b[0] == name)
            self.tap(b[1] + b[2], y)
            before = v.volume
            svc.bar_tick(m, 1002.0 + i)
            self.assertEqual(v.volume, before + step)
        b = m.bar["buttons"][1]
        self.tap(b[1] + b[2], y)
        svc.bar_tick(m, 1030.0)
        self.assertTrue(v.muted)
        self.assertIn("muted", cydbar.status_text(m.bar_state))

    def test_a_tap_that_shows_the_bar_never_acts(self):
        cyd, m, v = self.bar_rig()
        svc = self.svc
        y = 2 * cydbar.layout(160, 96, 2.0)["top"] + 4   # where stop will be
        svc.on_touch(300, y, True)   # the bar hidden: this touch only shows it
        svc.bar_tick(m, 1000.0)
        self.assertIsNotNone(m.bar)
        svc.on_touch(301, y + 1, True)   # a jitter move once it shows, on stop
        svc.bar_tick(m, 1000.06)
        svc.on_touch(301, y + 1, False)
        svc.bar_tick(m, 1000.1)
        self.assertFalse(svc.ctl.vstop)
        self.assertEqual(self.vcalls, [])
        self.tap(300, y)   # the next tap does
        svc.bar_tick(m, 1000.5)
        self.assertTrue(svc.ctl.vstop)

    def test_bar_gone_after_stop(self):
        cyd, m, v = self.bar_rig()
        nothing = self.later(0.05)
        lay = cydbar.layout(160, 96, 2.0)
        _, x0, x1 = lay["buttons"][-1]
        y = 2 * lay["top"] + 4
        self.passes(nothing, lambda: self.tap(160, 50), nothing, lambda: self.tap(x0 + x1, y))
        self.assertIsNone(self.svc.ctl.vsrc)
        self.assertIsNone(m.bar)
        self.assertIs(m.src, self.svc.fb)
        stop = len(self.ev) - 1 - self.ev[::-1].index(("pass",))
        self.assertIn(("rect", 0, 192), self.ev[stop:])   # the whole area cleared, the normal picture sent whole
        self.assertEqual(self.errors, [])

    def test_touch_mode_follows_the_video(self):
        cyd, m, v = self.bar_rig()
        svc = self.svc
        svc.cfg.values["touch"] = "off"
        svc.touch_tick(m)
        self.assertEqual(cyd.touch_mode, 1)   # a video: taps show its bar, whatever the setting
        svc.ctl.video_close(m=m)
        svc.touch_tick(m)
        self.assertEqual(cyd.touch_mode, 0)
        svc.cfg.values["touch"] = "on"
        svc.touch_tick(m)
        self.assertEqual(cyd.touch_mode, 1)

    def test_swap_lights_cp0_during_a_video(self):
        m = self.hook_service("swap", after=0)
        self.svc.ctl.vsrc = None
        self.run_hook(m, 1000, 1000)
        self.svc.ctl.vsrc = self.vid
        self.run_hook(m, 1001, 1001)
        self.svc.ctl.vsrc = None
        self.run_hook(m, 1002, 1002)
        self.assertEqual(self.lcds, [0, None, 0])

    def test_swap_pause_keeps_cp0_lit_until_the_video_ends(self):
        m = self.hook_service("swap", after=0)
        self.run_hook(m, 1000, 1000)
        self.vid.paused = True
        self.run_hook(m, 1001, 1001)
        self.svc.ctl.vsrc = None
        self.run_hook(m, 1002, 1002)
        self.assertEqual(self.lcds, [None, None, 0])


if __name__ == "__main__":
    unittest.main()
