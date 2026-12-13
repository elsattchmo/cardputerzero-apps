"""The I/O page's Cap card: what is on the EXT header. Detect runs the root helper's cap-detect verb, which powers
ext_5v_out for a moment (every EXT signal goes through level translators fed by it), runs main() below as root,
restores the power and writes the result to CAP_FILE, which jumpboxd's Ports tab (jumpbox >= 0.3.8) also reads.
jbweb keeps a copy in its store. The 5 V is never left on to show the card.

GET  /api/io/cap          {cap: {...} or null, power: 0|1|null, busy: bool, stale: bool}
                          stale: the result is from before this boot, so the Cap may have been swapped since: never shown as fitted
Detect also runs once per boot, BOOT_DELAY after start (retried every BOOT_RETRY while Sub-GHz has the radio);
the marker MARKER says it ran (/run/jbweb is a RuntimeDirectory: gone at reboot; kept over a jbweb restart only because
jbwebd.service has RuntimeDirectoryPreserve=restart).
POST /api/io/cap_detect   {cap: {...}}  (409 while a Sub-GHz tool has the radio)
"""
import asyncio
import os
import sys
import time

from .http import Response

CAP_FILE = "/var/lib/jbweb-cap/cap"
MARKER = "/run/jbweb/cap-detected"
BOOT_DELAY, BOOT_RETRY = 20, 60
POWER = "/sys/class/leds/ext_5v_out/brightness"
CES = (("ce1", "/dev/spidev0.1"), ("ce2", "/dev/spidev0.2"))


def _cc1101(spi):
    from .cc1101 import CC1101
    c = CC1101(spi)
    part, ver = c.ident()
    return "cc1101 0x%02x" % ver if c.present() else None


def _st25(spi):
    from .nfc import is_st25r3916
    v = spi.xfer([0x7F, 0])[1]
    return "st25r3916 0x%02x" % v if is_st25r3916(v) else None


def _sx1262(spi):
    r = spi.xfer([0x1D, 0x07, 0x40, 0, 0, 0])   # ReadRegister 0x0740: the LoRa sync word, 0x14 0x24 after reset
    return "sx1262" if bytes(r[4:6]) == b"\x14\x24" else None


def probe(exists=os.path.exists, open_spi=None, now=time.time):
    """The cap file's text: key=value lines. Tries each chip on each chip select, the expected one first."""
    if open_spi is None:
        from .cc1101 import SpiDev
        open_spi = lambda path, mode: SpiDev(path, mode, 1_000_000)
    found = {}
    for ce, path in CES:
        if not exists(path):
            found[ce] = "absent"
            continue
        order = (_cc1101, _st25, _sx1262) if ce == "ce1" else (_st25, _cc1101, _sx1262)
        found[ce] = "none"
        for fn in order:
            spi = open_spi(path, 1 if fn is _st25 else 0)
            try:
                hit = fn(spi)
            finally:
                spi.close()
            if hit:
                found[ce] = hit
                break
    chips = " ".join(found.values())
    if "cc1101" in chips:
        name = "Sub-GHz CC1101" + (" + NFC" if "st25r3916" in chips else "")   # NFC only when it answered
    elif "sx1262" in chips:
        name = "LoRa SX1262"
    elif "st25r3916" in chips:
        name = "NFC (ST25R3916)"
    else:
        name = "none detected"
    lines = ["name=" + name, "time=%d" % now()] + ["%s=%s" % kv for kv in found.items()]
    if "cc1101" in chips:
        lines.append("nfc=" + ("found" if "st25r3916" in chips else
                               "not checked: needs /dev/spidev0.2 (dtoverlay=spi0-spidev2-gpio22-overlay)"
                               if found.get("ce2") == "absent" else "not answering"))
    return "\n".join(lines) + "\n"


def parse(text):
    """The cap file (or the helper's output) as a dict; None if it has no name."""
    d = {}
    for line in (text or "").splitlines():
        k, sep, v = line.partition("=")
        if sep and k in ("name", "time", "ce1", "ce2", "nfc"):
            d[k] = v.strip()[:96]
    if "name" not in d:
        return None
    try:
        d["time"] = int(d.get("time", 0))
    except ValueError:
        d["time"] = 0
    return d


def boot_time():
    with open("/proc/uptime") as f:
        return time.time() - float(f.read().split()[0])


def main():   # run by the root helper (jbweb-script cap-detect), with the Cap powered
    sys.stdout.write(probe())


class CapCard:
    def __init__(self, app, path=CAP_FILE, power=POWER, marker=MARKER, boot=boot_time, delay=BOOT_DELAY, retry=BOOT_RETRY):
        self.app, self.path, self.power, self.marker, self.boot, self.delay, self.retry = app, path, power, marker, boot, delay, retry
        self.done = False   # in memory too, if /run/jbweb is not writable
        self.lock = asyncio.Lock()
        app.route("GET", "/api/io/cap", self._get)
        app.route("POST", "/api/io/cap_detect", self._detect)

    def busy(self):
        live = getattr(getattr(getattr(self.app, "system", None), "mods", None), "live", {}).get("subghz")
        return bool(live and live[0].busy())

    def read(self):
        try:
            with open(self.path) as f:
                cap = parse(f.read(4096))
        except OSError:
            cap = None
        cap = cap or self.app.store.get("cap.last")
        try:
            with open(self.power) as f:
                pw = int(f.read().strip())
        except (OSError, ValueError):
            pw = None
        try:
            stale = bool(cap) and cap["time"] < self.boot() - 5
        except (OSError, ValueError):
            stale = True   # boot time unknown: do not claim a hat
        return {"cap": cap, "power": pw, "busy": self.busy(), "stale": stale}

    async def _get(self, req):
        return Response.json(await asyncio.get_running_loop().run_in_executor(None, self.read))

    async def _run(self, who):
        """Detect through the root helper: (cap, None) or (None, error text)."""
        async with self.lock:
            code, out = await asyncio.get_running_loop().run_in_executor(None, self.app.system._root_verb, "cap-detect")
        cap = parse(out) if code == 0 else None
        if not cap:
            self.app.store.log("action", "web", who, "cap detect: failed")
            return None, (out or "detect failed").strip()[-300:]
        self.app.store.set("cap.last", cap)
        self.app.store.log("action", "web", who, "cap detect: " + cap["name"])
        self._mark()
        return cap, None

    def _mark(self):
        self.done = True
        try:
            os.makedirs(os.path.dirname(self.marker), exist_ok=True)
            open(self.marker, "w").close()
        except OSError:
            pass

    def start(self):   # once per boot, a little after jbweb starts
        self.app.loop.create_task(self._boot())

    async def _boot(self):
        await asyncio.sleep(self.delay)
        while not (self.done or os.path.exists(self.marker)):
            if self.busy() or self.lock.locked():   # a Sub-GHz tool has the radio: never power the header under it
                await asyncio.sleep(self.retry)
                continue
            _, err = await self._run("boot")
            if err:   # logged once; not retried until the next boot or the button
                self._mark()

    async def _detect(self, req):
        if self.busy():
            return Response.json({"err": "Sub-GHz is using the Cap: stop its tool first"}, 409)
        if self.lock.locked():
            return Response.json({"err": "already detecting"}, 409)
        cap, err = await self._run(req.peer[0] if req.peer else "?")
        return Response.json({"cap": cap} if cap else {"err": err}, 200 if cap else 502)
