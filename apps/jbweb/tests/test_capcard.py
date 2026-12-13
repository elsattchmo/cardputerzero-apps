"""The I/O page's Cap card: the probe on fake chips, the cap file, Detect through a fake root helper (refused while
Sub-GHz has the radio), CSRF, and the helper's cap verbs themselves (5 V on only for the probe, file written, RF_SW0)."""
import asyncio
import os
import subprocess
import tempfile
import types
import unittest

from jbweb.capcard import CapCard, parse, probe
from tests.fake_cc1101 import FakeCC1101
from tests.test_modules import Base, jcall

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packaging", "jbweb-script")


def rd(p):
    with open(p) as f:
        return f.read()


DETECTED = "name=Sub-GHz CC1101 + NFC\ntime=1764320000\nce1=cc1101 0x14\nce2=st25r3916 0x2a\nnfc=found\n"


class Chip:
    """A chip select with nothing but answers to what the probe sends: st25 (IC identity) or sx1262 (sync word)."""

    def __init__(self, kind):
        self.kind = kind

    def xfer(self, d):
        if self.kind == "st25" and d[0] == 0x7F:
            return bytes([0, 0x2A])
        if self.kind == "sx1262" and d[0] == 0x1D:
            return bytes([0, 0, 0, 0, 0x14, 0x24])
        return bytes(len(d))

    def close(self):
        pass


class Probe(unittest.TestCase):
    def run_probe(self, chips):
        return parse(probe(exists=lambda p: p in chips, open_spi=lambda p, mode: chips[p](), now=lambda: 1764320000))

    def test_cc1101_and_nfc(self):
        cap = self.run_probe({"/dev/spidev0.1": FakeCC1101, "/dev/spidev0.2": lambda: Chip("st25")})
        self.assertEqual(cap, {"name": "Sub-GHz CC1101 + NFC", "time": 1764320000, "ce1": "cc1101 0x14",
                               "ce2": "st25r3916 0x2a", "nfc": "found"})

    def test_no_overlay_lora_and_nothing(self):
        cap = self.run_probe({"/dev/spidev0.1": lambda: FakeCC1101(version=0x04)})
        self.assertEqual((cap["ce1"], cap["ce2"], cap["name"]), ("cc1101 0x04", "absent", "Sub-GHz CC1101"))   # NFC unchecked: not named
        self.assertIn("needs /dev/spidev0.2", cap["nfc"])
        self.assertEqual(self.run_probe({"/dev/spidev0.1": lambda: Chip("sx1262")})["name"], "LoRa SX1262")
        none = self.run_probe({"/dev/spidev0.1": lambda: Chip("-"), "/dev/spidev0.2": lambda: Chip("-")})
        self.assertEqual((none["name"], none["ce1"], none["ce2"]), ("none detected", "none", "none"))
        self.assertNotIn("nfc", none)

    def test_parse(self):
        self.assertIsNone(parse("garbage\n"))
        self.assertEqual(parse("name=X\ntime=bad\nevil=1\n"), {"name": "X", "time": 0})


class CardTest(Base):
    known = {}

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.file, self.led = os.path.join(self.d.name, "cap"), os.path.join(self.d.name, "led")
        with open(self.led, "w") as f:
            f.write("0\n")
        self.answer, self.verbs, self.busy = (0, DETECTED), [], False
        sub = types.SimpleNamespace(busy=lambda: self.busy)
        self.app.system = types.SimpleNamespace(_root_verb=self.verb, mods=types.SimpleNamespace(live={"subghz": (sub,)}))
        self.marker = os.path.join(self.d.name, "cap-detected")
        self.boot = 1764320000 - 100   # booted 100 s before DETECTED's time
        self.card = CapCard(self.app, self.file, self.led, self.marker, lambda: self.boot, 0.01, 0.01)

    def verb(self, v):
        self.verbs.append(v)
        if self.answer[0] == 0:
            with open(self.file, "w") as f:
                f.write(self.answer[1])
        return self.answer

    async def test_detect_get_and_refusals(self):
        st, j = await jcall(self.port, "GET", "/api/io/cap")
        self.assertEqual((st, j), (200, {"cap": None, "power": 0, "busy": False, "stale": False}))
        st, j = await jcall(self.port, "POST", "/api/io/cap_detect", {})
        self.assertEqual((st, j["cap"]["name"], self.verbs), (200, "Sub-GHz CC1101 + NFC", ["cap-detect"]))
        self.assertEqual(self.store.get("cap.last")["ce1"], "cc1101 0x14")
        st, j = await jcall(self.port, "GET", "/api/io/cap")
        self.assertEqual((j["cap"]["time"], j["power"]), (1764320000, 0))
        os.unlink(self.file)   # the cap file gone (a reinstall): jbweb's own copy
        self.assertEqual((await jcall(self.port, "GET", "/api/io/cap"))[1]["cap"]["nfc"], "found")
        self.busy = True
        st, j = await jcall(self.port, "POST", "/api/io/cap_detect", {})
        self.assertEqual((st, j["err"], len(self.verbs)), (409, "Sub-GHz is using the Cap: stop its tool first", 1))
        self.busy, self.answer = False, (1, "refused: no ext_5v_out (not a CardputerZero?)")
        st, j = await jcall(self.port, "POST", "/api/io/cap_detect", {})
        self.assertEqual((st, j["err"]), (502, "refused: no ext_5v_out (not a CardputerZero?)"))
        st, _ = await jcall(self.port, "POST", "/api/io/cap_detect", {}, csrf="wrong")
        self.assertEqual((st, len(self.verbs)), (403, 2))


    async def test_older_than_boot_is_stale_and_boot_detect_runs_once(self):
        with open(self.file, "w") as f:
            f.write(DETECTED)
        self.boot = 1764320000 + 1000   # the file is from before this boot
        j = (await jcall(self.port, "GET", "/api/io/cap"))[1]
        self.assertEqual((j["stale"], j["cap"]["name"]), (True, "Sub-GHz CC1101 + NFC"))
        self.busy = True   # a Sub-GHz tool has the radio: no detect, however long we wait
        self.app.loop = asyncio.get_running_loop()
        self.card.start()
        await asyncio.sleep(0.15)
        self.assertEqual(self.verbs, [])
        self.busy = False
        await asyncio.sleep(0.15)
        self.assertEqual(self.verbs, ["cap-detect"])
        self.assertTrue(os.path.exists(self.marker))
        self.card.start()   # a second start in the same boot
        await asyncio.sleep(0.1)
        self.assertEqual(self.verbs, ["cap-detect"])
        self.boot = 1764320000 - 100   # the fresh result is this boot's
        self.assertFalse((await jcall(self.port, "GET", "/api/io/cap"))[1]["stale"])

    async def test_boot_detect_failure_is_not_retried(self):
        self.answer = (1, "refused")
        self.app.loop = asyncio.get_running_loop()
        self.card.start()
        await asyncio.sleep(0.15)
        self.assertEqual(self.verbs, ["cap-detect"])


class HelperVerbs(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        b = self.t.name
        self.out, self.leds, self.capdir = (os.path.join(b, x) for x in ("out", "leds", "capdir"))
        os.makedirs(os.path.join(self.leds, "ext_5v_out"))
        self.led = os.path.join(self.leds, "ext_5v_out", "brightness")
        with open(self.led, "w") as f:
            f.write("0\n")
        self.log = os.path.join(b, "log")
        self.probe = os.path.join(b, "probe")
        with open(self.probe, "w") as f:   # what the probe saw of the 5 V goes into the file too
            f.write('#!/bin/sh\necho "name=Sub-GHz CC1101 + NFC"\necho "time=1"\necho "power=$(cat %s)"\n' % self.led)
        self.pinctrl = os.path.join(b, "pinctrl")
        with open(self.pinctrl, "w") as f:
            f.write('#!/bin/sh\necho "$*" >>%s\n[ "$1" = get ] && echo " 14: a5    -- | hi // GPIO14 = TXD1"\nexit 0\n' % self.log)
        for p in (self.probe, self.pinctrl):
            os.chmod(p, 0o755)

    def tearDown(self):
        self.t.cleanup()

    def run_verb(self, verb):
        env = dict(os.environ, JBW_TEST="1", JBW_OUT=self.out, JBW_LEDS=self.leds, JBW_CAPDIR=self.capdir,
                   JBW_CAPPROBE=self.probe, JBW_PINCTRL=self.pinctrl)
        r = subprocess.run(["sh", SCRIPT, verb], env=env, capture_output=True, text=True)
        p = os.path.join(self.out, verb + ".out")
        return r.returncode, rd(p) if os.path.exists(p) else r.stderr

    def led_now(self):
        return rd(self.led).strip()

    def test_detect_powers_only_for_the_probe(self):
        code, out = self.run_verb("cap-detect")
        self.assertEqual(code, 0)
        self.assertIn("power=1", out)   # on while probing
        self.assertEqual(self.led_now(), "0")   # and back off
        cap = os.path.join(self.capdir, "cap")
        self.assertEqual(rd(cap), "name=Sub-GHz CC1101 + NFC\ntime=1\npower=1\n")
        self.assertEqual(os.stat(cap).st_mode & 0o777, 0o644)
        with open(self.led, "w") as f:
            f.write("1\n")
        self.assertEqual(self.run_verb("cap-detect")[0], 0)
        self.assertEqual(self.led_now(), "1")   # it was on (a tool running): left on

    def test_power_and_rf_sw0(self):
        self.assertEqual(self.run_verb("cap-on"), (0, "Cap 5V on\n"))
        self.assertEqual(self.led_now(), "1")
        self.assertEqual(self.run_verb("cap-sw0-low")[0], 0)
        self.assertEqual(self.run_verb("cap-sw0-low")[0], 0)   # twice: the first function is kept
        self.assertEqual(self.run_verb("cap-off"), (0, "Cap 5V off\n"))
        self.assertEqual(self.led_now(), "0")
        self.assertEqual(rd(self.log).splitlines(), ["get 14", "set 14 op dl", "set 14 op dl", "set 14 a5"])
        self.assertEqual(self.run_verb("cap-sw0-uart")[0], 0)   # nothing to give back
        self.assertEqual(len(rd(self.log).splitlines()), 4)
        self.assertEqual(self.run_verb("cap-hack")[0], 2)
        os.unlink(self.led)
        os.rmdir(os.path.dirname(self.led))
        self.assertEqual(self.run_verb("cap-detect"), (3, "refused: no ext_5v_out (not a CardputerZero?)\n"))
