import array
import asyncio
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from jbweb.intercom import link as linkmod
from jbweb.intercom.link import HelperLink, HelperGone
from tests.util import until

HERE = os.path.dirname(os.path.abspath(__file__))
HELPER = os.path.join(os.path.dirname(HERE), "packaging", "jbweb-audio")


class LinkTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.d = tempfile.mkdtemp()
        self.sock = os.path.join(self.d, "audio")
        self.log = os.path.join(self.d, "pw.log")
        for name in ("pw-record", "pw-play", "pactl"):   # the fake dispatches on argv[0]
            p = os.path.join(self.d, name)
            shutil.copy(os.path.join(HERE, "fake_pw.py"), p)
            os.chmod(p, 0o755)
        self.link = HelperLink(self.sock, os.getuid(), group=None)
        await self.link.start()
        self.helper = None

    def spawn(self, **env):
        e = dict(os.environ, JBW_TEST="1", JBW_AUDIO_SOCK=self.sock, FAKE_PW_LOG=self.log,
                 JBW_PW_RECORD=os.path.join(self.d, "pw-record"), JBW_PW_PLAY=os.path.join(self.d, "pw-play"),
                 JBW_PACTL=os.path.join(self.d, "pactl"), JBW_RETRY="0.2", **env)
        self.helper = subprocess.Popen([sys.executable, HELPER], env=e)

    async def asyncTearDown(self):
        self.link.close()
        if self.helper:
            self.helper.terminate()
            self.helper.wait(5)
        shutil.rmtree(self.d, ignore_errors=True)

    async def wait_calls(self, role, n=1):
        await until(lambda: len(self.calls(role)) >= n, 5)
        return self.calls(role)

    def calls(self, role):
        if not os.path.exists(self.log):
            return []
        return [c for c in (json.loads(l) for l in open(self.log)) if c[0] == role]

    async def connected(self):
        self.spawn()
        await until(lambda: self.link.connected, 10)

    async def test_hello_and_open_close(self):
        await self.connected()
        self.assertEqual(await self.link.cmd("open 8000 0 70 70"), "ok")
        self.assertEqual(await self.link.cmd("chime open"), "ok")
        rec = (await self.wait_calls("pw-record"))[0]
        self.assertIn("--raw", rec)
        self.assertEqual(rec[rec.index("--rate") + 1], "8000")
        self.assertNotIn("--target", rec)
        self.assertEqual(await self.link.cmd("close"), "ok")

    async def test_open_with_aec_targets_ec_nodes_and_unloads(self):
        await self.connected()
        self.assertEqual(await self.link.cmd("open 16000 1 70 70"), "ok")
        self.assertEqual(self.calls("pactl")[0][1], "load-module")
        await self.link.cmd("chime open")
        self.assertIn("jbw_ec_src", (await self.wait_calls("pw-record"))[0])
        # the chime is a pw-play too and under load its process can log first: pick the call stream (--latency)
        await until(lambda: any("--latency" in c for c in self.calls("pw-play")), 5)
        self.assertIn("jbw_ec_sink", next(c for c in self.calls("pw-play") if "--latency" in c))
        await self.link.cmd("close")
        await until(lambda: any(c[1] == "unload-module" for c in self.calls("pactl")), 5)

    async def test_open_aec_unavailable_errs(self):
        self.spawn(FAKE_PACTL_FAIL="1")
        await until(lambda: self.link.connected, 10)
        self.assertTrue((await self.link.cmd("open 8000 1 70 70")).startswith("err"))

    async def test_audio_both_ways(self):
        await self.connected()
        await self.link.cmd("open 8000 0 100 100")
        await self.link.cmd("chime open")
        mic = await asyncio.wait_for(self.link.recv_audio(), 5)
        self.assertEqual(len(mic), 320)                      # 20 ms at 8 kHz, s16le
        await self.link.send_audio(array.array("h", [1000] * 160).tobytes())
        await self.link.cmd("close")
        await until(lambda: os.path.exists(self.log + ".play") and os.path.getsize(self.log + ".play") >= 320, 5)
        self.assertEqual(array.array("h", open(self.log + ".play", "rb").read()[:320])[0], 1000)

    async def test_volume_and_gain_scale_samples_only(self):
        await self.connected()
        await self.link.cmd("open 8000 0 50 100")
        self.assertEqual(await self.link.cmd("volume 50"), "ok")
        await self.link.send_audio(array.array("h", [1000] * 160).tobytes())
        await self.link.cmd("close")
        await until(lambda: os.path.exists(self.log + ".play") and os.path.getsize(self.log + ".play") >= 320, 5)
        self.assertEqual(array.array("h", open(self.log + ".play", "rb").read()[:320])[0], 500)
        play = (await self.wait_calls("pw-play"))[0]
        self.assertEqual(play[play.index("--volume") + 1], "1.0")
        self.assertEqual(self.calls("pactl"), [])            # no sink/source volume ever touched

    async def test_aec_turns_off_webrtc_extras(self):
        await self.connected()
        self.assertEqual(await self.link.cmd("open 16000 1 70 70"), "ok")
        load = self.calls("pactl")[0]
        self.assertIn('aec_args="webrtc.noise_suppression=false webrtc.gain_control=false '
                      'webrtc.transient_suppression=false"', load)
        await self.link.cmd("close")

    async def test_aec_args_rejected_falls_back_to_plain(self):
        self.spawn(FAKE_PACTL_NOARGS="1")
        await until(lambda: self.link.connected, 10)
        self.assertEqual(await self.link.cmd("open 16000 1 70 70"), "ok")
        loads = [c for c in self.calls("pactl") if c[1] == "load-module"]
        self.assertEqual(len(loads), 2)
        self.assertFalse(any(a.startswith("aec_args") for a in loads[1]))
        await self.link.cmd("chime open")
        self.assertIn("jbw_ec_src", (await self.wait_calls("pw-record"))[0])
        await self.link.cmd("close")

    async def test_mic_goes_through_agc(self):
        await self.connected()
        await self.link.cmd("open 8000 0 70 0")
        await self.link.cmd("chime open")
        self.assertEqual(max(array.array("h", await asyncio.wait_for(self.link.recv_audio(), 5))), 0)   # gain 0: mute
        await self.link.cmd("close")

    async def test_open_mic_only_for_a_listen(self):
        await self.connected()
        self.assertEqual(await self.link.cmd("open 16000 1 70 70 mic"), "ok")   # aec asked: ignored, no speaker
        self.assertEqual(await self.link.cmd("chime open"), "ok")
        self.assertEqual(len(await asyncio.wait_for(self.link.recv_audio(), 5)), 640)
        await self.link.send_audio(array.array("h", [1000] * 320).tobytes())   # nowhere to go: dropped
        self.assertEqual(await self.link.cmd("beep"), "ok")
        self.assertEqual(await self.link.cmd("close"), "ok")
        self.assertEqual(self.calls("pactl"), [])
        self.assertFalse(any("--latency" in c for c in self.calls("pw-play")))   # only the chime and the beep
        self.assertEqual(len(self.calls("pw-play")), 2)
        self.assertTrue((await self.link.cmd("open 8000 0 70 70 spk")).startswith("err"))

    async def some_sound(self):
        for _ in range(100):
            if await asyncio.wait_for(self.link.recv_audio(), 5) != bytes(320):
                return
        self.fail("only silence")

    async def test_mute_sends_silence_and_open_resets_it(self):
        await self.connected()
        await self.link.cmd("open 8000 0 70 70")
        self.assertEqual(await self.link.cmd("mute 1"), "ok")
        self.assertTrue((await self.link.cmd("mute 2")).startswith("err"))
        await self.link.cmd("chime open")
        for _ in range(5):   # frames keep coming, full size, all zeros: the page's buffer stays fed
            pcm = await asyncio.wait_for(self.link.recv_audio(), 5)
            self.assertEqual(pcm, bytes(320))
        self.assertEqual(await self.link.cmd("mute 0"), "ok")
        await self.some_sound()
        await self.link.cmd("mute 1")
        await self.link.cmd("open 8000 0 70 70")   # a new call starts with the mic open
        await self.link.cmd("chime open")
        await self.some_sound()
        await self.link.cmd("close")

    async def test_chime_and_beep_level_floor(self):
        await self.connected()
        await self.link.cmd("open 8000 0 0 70")
        await self.link.cmd("volume 0")
        self.assertEqual(await self.link.cmd("chime open"), "ok")
        self.assertEqual(await self.link.cmd("beep"), "ok")
        tones = [c for c in self.calls("pw-play") if "--latency" not in c]
        self.assertEqual(len(tones), 2)
        for t in tones:
            self.assertGreaterEqual(float(t[t.index("--volume") + 1]), 0.6)
        self.assertGreater(os.path.getsize(self.log + ".tone"), 4000)

    async def test_tone_failure_is_err(self):
        self.spawn(FAKE_PLAY_FAIL="1")
        await until(lambda: self.link.connected, 10)
        self.assertTrue((await self.link.cmd("chime open")).startswith("err"))

    async def test_peer_uid_rejected(self):
        self.link.close()
        self.link = HelperLink(self.sock, os.getuid() + 1, group=None)
        await self.link.start()
        self.spawn()
        await asyncio.sleep(1.0)
        self.assertFalse(self.link.connected)

    async def test_helper_lost_mid_call_ends_call(self):
        await self.connected()
        await self.link.cmd("open 8000 0 70 70")
        await self.link.cmd("chime open")
        self.helper.kill()
        self.helper.wait(5)
        with self.assertRaises(HelperGone):
            for _ in range(500):
                await asyncio.wait_for(self.link.recv_audio(), 5)
        self.assertFalse(self.link.connected)
        with self.assertRaises(HelperGone):
            await self.link.cmd("close")

    async def test_no_pw_processes_after_close(self):
        await self.connected()
        await self.link.cmd("open 8000 0 70 70")
        await self.link.cmd("chime open")
        await self.link.cmd("close")
        out = subprocess.run(["pgrep", "-f", os.path.join(self.d, "pw-")], capture_output=True, text=True).stdout
        self.assertEqual(out.strip(), "")

    async def test_sinks_and_set_default_sink(self):
        await self.connected()
        r = await self.link.cmd("sinks")
        self.assertTrue(r.startswith("ok "), r)
        self.assertEqual(json.loads(r[3:]), {"default": "alsa_output.platform-sound.analog-stereo",
                                             "sinks": ["alsa_output.platform-sound.analog-stereo", "bluez_output.AA_BB_CC_DD_EE_01.1"]})
        self.assertEqual(await self.link.cmd("sink bluez_output.AA_BB_CC_DD_EE_01.1"), "ok")
        self.assertIn(["pactl", "set-default-sink", "bluez_output.AA_BB_CC_DD_EE_01.1"], self.calls("pactl"))
        self.assertTrue((await self.link.cmd("sink jbw_ec_sink")).startswith("err"))   # the echo-cancel sink is not an output
        self.assertTrue((await self.link.cmd("sink nope")).startswith("err"))

    async def test_soundboard_clips_and_play(self):
        board = os.path.join(self.d, "board")
        self.spawn(JBW_SOUNDBOARD=board, FAKE_CLIP_SLEEP="2")
        await until(lambda: self.link.connected, 10)
        r = await self.link.cmd("clips")
        self.assertEqual((r, os.path.isdir(board)), ("ok []", True))   # made, so Files shows it for uploads
        with open(os.path.join(board, "horn.wav"), "wb") as f:
            f.write(b"RIFF....")
        with open(os.path.join(board, "big.wav"), "wb") as f:
            f.truncate(6 * 1024 * 1024)
        os.symlink("/etc/passwd", os.path.join(board, "link.wav"))
        with open(os.path.join(board, "notes.txt"), "w") as f:
            f.write("x")
        self.assertEqual(json.loads((await self.link.cmd("clips"))[3:]), [{"name": "horn.wav", "size": 8}])
        for bad in ("play link.wav 70", "play big.wav 70", "play ../x.wav 70", "play missing.wav 70", "play horn.wav 101"):
            self.assertTrue((await self.link.cmd(bad)).startswith("err"), bad)
        self.assertEqual(await self.link.cmd("play horn.wav 50"), "ok")
        await until(lambda: any(c[-1].endswith("horn.wav") for c in self.calls("pw-play")), 5)
        self.assertEqual(await self.link.cmd("play horn.wav 50"), "err a clip is playing")
        self.assertEqual(await self.link.cmd("open 8000 0 70 70"), "ok")   # a call stops the clip and takes the line
        self.assertEqual(await self.link.cmd("play horn.wav 50"), "err line busy")
        await self.link.cmd("close")
        play = next(c for c in self.calls("pw-play") if c[-1].endswith("horn.wav"))
        self.assertEqual(play[play.index("--volume") + 1], "0.50")

    async def test_unknown_command_err(self):
        await self.connected()
        self.assertTrue((await self.link.cmd("rm -rf /")).startswith("err"))
        self.assertTrue((await self.link.cmd("open 44100 0 70 70")).startswith("err"))
        self.assertTrue((await self.link.cmd("open 8000 0 999 70")).startswith("err"))   # M4: 0-100 only
        self.assertTrue((await self.link.cmd("open 8000 0 70 101")).startswith("err"))

    async def test_mic_starts_only_after_the_chime(self):               # M1: nothing heard before the chime
        await self.connected()
        self.assertEqual(await self.link.cmd("open 8000 0 70 70"), "ok")
        await asyncio.sleep(0.3)
        self.assertEqual(self.calls("pw-record"), [])
        self.assertTrue(self.link.audio.empty())
        self.assertEqual(await self.link.cmd("chime open"), "ok")
        await self.wait_calls("pw-record")
        await asyncio.wait_for(self.link.recv_audio(), 5)

    async def test_command_timeout_drops_the_helper(self):              # I2: a late reply never answers the next command
        old, linkmod.CMD_TIMEOUT = linkmod.CMD_TIMEOUT, 0.5
        try:
            self.spawn(FAKE_PACTL_SLOW="1.5")
            await until(lambda: self.link.connected, 10)
            with self.assertRaises(HelperGone):
                await self.link.cmd("open 8000 1 70 70")
            self.assertFalse(self.link.connected)
            await until(lambda: self.link.connected, 10)               # the helper comes back, in step
            self.assertEqual(await self.link.cmd("beep"), "ok")
            self.assertEqual(await self.link.cmd("close"), "ok")
        finally:
            linkmod.CMD_TIMEOUT = old

    async def test_helper_step_timeout_is_err(self):                    # I2: TimeoutExpired is caught
        self.spawn(FAKE_PACTL_SLOW="3", JBW_STEP="0.5")
        await until(lambda: self.link.connected, 10)
        self.assertTrue((await self.link.cmd("open 8000 1 70 70")).startswith("err"))
        self.assertEqual(await self.link.cmd("open 8000 0 70 70"), "ok")

    def test_timeouts_agree(self):                                      # I2: jbweb waits longer than any helper step
        with open(HELPER) as f:
            step = float(re.search(r"^STEP = ([0-9.]+)", f.read(), re.M).group(1))
        self.assertLessEqual(1 + 2 + 2 + step, 10)                      # close, the longest: drain, 2 terminates, unload
        self.assertGreater(linkmod.CMD_TIMEOUT, 10)



def load_helper():
    from importlib.machinery import SourceFileLoader
    from importlib.util import module_from_spec, spec_from_loader
    spec = spec_from_loader("jbweb_audio", SourceFileLoader("jbweb_audio", HELPER))
    m = module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class AgcTest(unittest.TestCase):
    """The device's analog mic peaks near 900 for speech: lift it to a steady level, never clip or crackle."""
    RATE = 16000

    @classmethod
    def setUpClass(cls):
        cls.h = load_helper()

    def run_frames(self, agc, frames, gain=70):
        return [array.array("h", agc.process(f, self.h.mic(gain), self.RATE)) for f in frames]

    def frames(self, fn, seconds):
        n = self.RATE // 50
        return [array.array("h", (fn(i * n + k) for k in range(n))).tobytes() for i in range(seconds * 50)]

    @staticmethod
    def rms(a):
        return math.sqrt(sum(s * s for s in a) / len(a))

    def test_quiet_ramp_lifted_to_target(self):
        ramp = lambda t: t % 200 * 9 - 900                     # sawtooth, peak 900
        out = self.run_frames(self.h.Agc(), self.frames(ramp, 4))
        self.assertAlmostEqual(self.rms(sum(out[-50:], array.array("h"))), 3000, delta=300)
        self.assertLess(self.rms(out[0]), 1000)                # rises slowly: no blast at the start

    def test_loud_sine_soft_limited(self):
        sine = lambda t: int(32767 * math.sin(2 * math.pi * 1000 * t / self.RATE))
        agc = self.h.Agc()
        agc.g = self.h.mic(100)                                # worst case: gain at its ceiling after quiet speech
        out = self.run_frames(agc, self.frames(sine, 1), gain=100)
        self.assertTrue(all(-32767 < s < 32767 for f in out for s in f))
        src = array.array("h", self.frames(sine, 1)[0])
        self.assertTrue(all((s > 0) == (o > 0) for s, o in zip(src, out[0]) if abs(s) > 100))   # never wraps
        self.assertLess(agc.g, 0.2)                            # attack pulled the gain down within 1 s

    def test_silence_stays_silent(self):
        self.assertEqual(max(max(f) for f in self.run_frames(self.h.Agc(), self.frames(lambda t: 0, 1))), 0)
        hiss = lambda t: (t * 7919) % 41 - 20                  # rms about 12: under the gate
        out = self.run_frames(self.h.Agc(), self.frames(hiss, 3), gain=100)
        self.assertLessEqual(max(max(abs(s) for s in f) for f in out), 20)   # gain held at 1, not pumped up

    def test_gain_setting_is_the_ceiling(self):
        ramp = lambda t: t % 200 * 9 - 900
        out = self.run_frames(self.h.Agc(), self.frames(ramp, 4), gain=10)   # ceiling x1.6
        self.assertLess(self.rms(out[-1]), 600 * 1.7)
        self.assertEqual(max(self.run_frames(self.h.Agc(), self.frames(ramp, 1), gain=0)[-1]), 0)

    def test_fast_enough(self):
        agc, f = self.h.Agc(), self.frames(lambda t: (t * 37) % 60000 - 30000, 1)
        t0 = time.perf_counter()
        for x in f:
            agc.process(x, self.h.mic(100), self.RATE)
        self.assertLess((time.perf_counter() - t0) / len(f), 0.002)   # per 20 ms frame at 16 kHz


class DiscardTest(unittest.IsolatedAsyncioTestCase):
    async def test_discard_keeps_gone_signal(self):
        link = HelperLink("/nonexistent", 0, group=None)
        for _ in range(3):
            link.audio.put_nowait(b"\x00\x00")
        link.discard_audio()
        self.assertTrue(link.audio.empty())
        link.audio.put_nowait(b"\x01\x00")
        link.audio.put_nowait(None)
        link.discard_audio()
        self.assertIsNone(link.audio.get_nowait())


if __name__ == "__main__":
    unittest.main()
