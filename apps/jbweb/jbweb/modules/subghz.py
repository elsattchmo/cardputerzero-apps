"""Sub-GHz (heavy): the M5Stack Cap CC1101 (CC1101 + ST25R3916 NFC) on the EXT header. One tool at a time (one radio):

  sweep     RSSI per step over a band (current, peak hold, average, quietest channels; the page draws a waterfall)
  monitor   one frequency: bursts above a threshold (start, length, peak, LQI in packet mode), optional recording
            (raw OOK samples, for replay as "your recordings"), optional ntfy alert, CSV export
  sensors   receive-only decoders (rfdecode.py: what is supported is listed there and on the page)
  range     CC1101-to-CC1101 link test: beacon (numbered packets) or listen (received/lost, RSSI, LQI per packet)
  tx        test transmit: carrier, test packets or a replay of your recording, only through rflogic.TxGuard
            (region band table, power, at most 10 s, duty cycle, confirm, every transmit logged with who)
  nfc       tag UID/type and NDEF; write a text or URL record (confirm), or an asset tag pointing at this cp0

The Cap is powered (ext_5v_out, root helper verb cap-on) when a tool starts and off after idle_min with no tool, or
by Power off, the module stopping or the battery saver (heavy). 315 MHz needs RF_SW0 (G14, the EXT UART's TX) low:
verbs cap-sw0-low / cap-sw0-uart; cap-off puts the pin back. The radio loop runs in one worker thread, polls the chip
over SPI (no GDO interrupts) and sends the page at most 20 updates/s (SSE event "subghz").
"""
import csv
import io
import logging
import os
import threading
import time
from collections import deque

from . import ActionError, Module, Setting
from .. import nfc, rfdecode, rflogic
from ..auth import client_ip
from ..cc1101 import CC1101, SIDLE, SRX, SpiDev, band, freq_word
from ..http import Response

log = logging.getLogger("jbweb.subghz")
CE = {"ce1": "/dev/spidev0.1", "ce2": "/dev/spidev0.2"}
NFC_DEV = "/dev/spidev0.2"
NFC_OVERLAY = "NFC needs /dev/spidev0.2: add dtoverlay=spi0-spidev2-gpio22-overlay to /boot/firmware/config.txt and reboot"
RAW_BAUD = 20000   # raw OOK samples: 50 us each
EMIT_GAP = 0.05   # 20 updates/s at most
MAX_RECS, MAX_REC_BYTES = 20, 5000   # recordings: 20, up to 2 s each at RAW_BAUD
TOOLS = ("sweep", "monitor", "sensors", "range", "tx")


def _num(body, key, lo, hi, default=None, cast=float):
    v = body.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise ValueError("%s: expected a number from %g to %g" % (key, lo, hi))
    return cast(v)


def _mhz(body, key="freq_mhz", default=None):
    hz = _num(body, key, 300, 928, default) * 1e6
    freq_word(hz)   # ValueError outside the CC1101's ranges
    return hz


class SubGHz(Module):
    id, title, heavy = "subghz", "Sub-GHz", True
    settings = {
        "region": Setting("choice", "AE", choices=sorted(rflogic.REGIONS), label="Transmit region (band table)"),
        "idle_min": Setting("int", 5, 1, 60, label="Power the Cap off after this many idle minutes"),
        "cs": Setting("choice", "auto", choices=["auto", "ce1", "ce2"], label="CC1101 chip select"),
    }

    def __init__(self, open_spi=None, root_verb=None, clock=time.time, exists=os.path.exists, sleep=time.sleep):
        super().__init__()
        self.open_spi = open_spi or (lambda path, mode=0: SpiDev(path, mode))
        self.root_verb, self.clock, self.exists, self.sleep = root_verb, clock, exists, sleep
        self.slot = threading.Lock()   # start/stop/one-shots: one radio
        self.tool = self.thread = self.spi = self.radio = None
        self.stop_ev = threading.Event()
        self.powered, self.sw0_low, self.err, self.chip = False, False, None, None
        self.idle_since = clock()
        self.last_emit = 0.0
        self.data = {}

    # ---- module ----
    def start(self, hub):
        super().start(hub)
        if self.root_verb is None:
            self.root_verb = lambda verb: hub.app.system._root_verb(verb)
        self.guard = rflogic.TxGuard(hub.store, clock=self.clock)
        self.recs = hub.store.get("mod.subghz.recs", [])[-MAX_RECS:]
        hub.every(lambda: 20, self._idle_check, always=True)

    def stop(self):
        self._halt()
        if self.powered:
            threading.Thread(target=self._power_off, daemon=True).start()

    def busy(self):
        return self.tool is not None

    def status(self):
        return {"tool": self.tool, "powered": self.powered, "err": self.err, "chip": self.chip,
                "region": self.get_settings()["region"] if self.hub else "AE"}

    def actions(self):
        return {"stop": self.act_stop, "power_off": self.act_power_off, "rec_delete": self.act_rec_delete}

    def routes(self):
        return [("GET", "data", self._get_data), ("GET", "bursts.csv", self._csv),
                ("POST", "start", self._post(self.do_start)), ("POST", "tx_check", self._post(self.do_tx_check, quiet=True)),
                ("POST", "nfc_read", self._post(self.do_nfc_read)), ("POST", "nfc_write", self._post(self.do_nfc_write))]

    def _post(self, fn, quiet=False):
        """A POST route that knows who asked: fn(body, who) in the executor, errors as {err} with a status."""
        import asyncio

        async def handler(req):
            body = req.json() if req.body else {}
            if not isinstance(body, dict):
                return Response.error(400)
            who = client_ip(req)
            try:
                res, st = await asyncio.get_running_loop().run_in_executor(None, fn, body, who), 200
            except ActionError as e:
                res, st = dict(e.extra, err=e.err), e.status
            except rflogic.TxRefused as e:
                res, st = {"err": str(e), "refused": True}, 403
            except ValueError as e:
                res, st = {"err": str(e)}, 400
            if not quiet:
                self.hub.store.log("action", "web", who, "subghz/%s: %s" % (fn.__name__[3:], "ok" if st == 200 else res["err"]))
            return Response.json(res, st)
        return handler

    # ---- power and the radio ----
    def _verb(self, verb):
        code, out = self.root_verb(verb)
        if code != 0:
            raise ActionError(502, "%s failed: %s" % (verb, (out or "").strip()[-200:]))

    def _power_on(self, hz=None):
        if not self.powered:
            self._verb("cap-on")
            self.powered = True
            self.sleep(0.3)   # the Cap's buck and the CC1101's oscillator
        low = hz is not None and band(hz)[1][0] == 0
        if low != self.sw0_low:
            self._verb("cap-sw0-low" if low else "cap-sw0-uart")
            self.sw0_low = low

    def _power_off(self):
        try:
            self._verb("cap-off")
        except ActionError as e:
            log.warning("%s", e.err)
        self.powered = self.sw0_low = False
        self.chip = None

    def _open_radio(self):
        cs = self.get_settings()["cs"]
        for name in (("ce1", "ce2") if cs == "auto" else (cs,)):
            if not self.exists(CE[name]):
                continue
            spi = self.open_spi(CE[name], 0)
            r = CC1101(spi)
            if r.present():
                r.reset()
                self.spi, self.radio, self.chip = spi, r, "CC1101 v0x%02x on %s" % (r.ident()[1], name.upper())
                return r
            spi.close()
        raise ActionError(503, "no CC1101 answered on %s: is the Cap seated? (Detect on the I/O page)" %
                          ("CE1 or CE2" if cs == "auto" else cs.upper()))

    def _close_radio(self):
        if self.radio:
            try:
                self.radio.sleep()
            except OSError:
                pass
        if self.spi:
            self.spi.close()
        self.spi = self.radio = None

    def _serial_on_uart(self):
        mods = getattr(getattr(self.hub.app, "system", None), "mods", None)
        live = mods.live.get("serial") if mods else None
        try:
            return bool(live) and "ttyS0" in (live[0].status() or {}).get("open", [])
        except Exception:
            return False

    def _idle_check(self):
        mins = self.get_settings()["idle_min"]
        if self.powered and self.tool is None and self.clock() - self.idle_since >= mins * 60:
            with self.slot:
                if self.tool is None and self.powered:
                    self._power_off()
                    self.hub.log("subghz", "Cap powered off after %d idle min" % mins)
                    self._emit({"t": "state", "tool": None, "powered": False}, True)

    def _emit(self, d, force=False):
        now = time.monotonic()
        if force or now - self.last_emit >= EMIT_GAP:
            self.last_emit = now
            self.hub.publish("subghz", d)
            return True
        return False

    # ---- start / stop ----
    def do_start(self, body, who):
        tool = body.get("tool")
        if tool not in TOOLS:
            raise ValueError("unknown tool")
        prep = getattr(self, "_prep_" + tool)(body, who)   # validates (and, for transmits, checks the guard) first
        with self.slot:
            if self.tool:
                raise ActionError(409, "%s is running: stop it first (one radio)" % self.tool)
            if self._serial_on_uart():
                raise ActionError(409, "the Serial console has the EXT UART (ttyS0) open: its TX pin is the Cap's band switch")
            self._power_on(prep["hz"])
            try:
                self._open_radio()
            except ActionError:
                self._power_off()
                raise
            if prep.get("tx"):   # logged (and counted for the duty cycle) once the radio is really there
                e = self.guard.record(*prep["tx"])
                self.hub.log("subghz", "TX by %s: %.3f MHz, %d dBm, %.1f s, %s" % (who, e["freq_hz"] / 1e6, e["dbm"], e["seconds"], e["kind"]))
            self.err, self.tool = None, tool
            self.stop_ev.clear()
            self.data = prep["data"]
            self.thread = threading.Thread(target=self._run, args=(tool, prep), name="subghz", daemon=True)
            self.thread.start()
        self.hub.log("subghz", "%s started by %s: %s" % (tool, who, prep["what"]))
        return {"ok": True, "tool": tool, "chip": self.chip}

    def _run(self, tool, prep):
        try:
            prep["run"](self.radio)
        except Exception as e:   # a radio or SPI failure ends the tool, never jbweb
            log.exception("subghz %s failed", tool)
            self.err = "%s: %s" % (type(e).__name__, e)
        finally:
            try:
                if self.radio:
                    self.radio.idle()
            except OSError:
                pass
            self._close_radio()
            self.tool, self.idle_since = None, self.clock()
            self._emit({"t": "state", "tool": None, "powered": self.powered, "err": self.err}, True)

    def _halt(self):
        self.stop_ev.set()
        t = self.thread
        if t and t is not threading.current_thread():
            t.join(3)

    def act_stop(self, body):
        self._halt()
        return {"ok": True}

    def act_power_off(self, body):
        self._halt()
        with self.slot:
            if self.powered:
                self._power_off()
        self._emit({"t": "state", "tool": None, "powered": False}, True)
        return {"ok": True}

    # ---- sweep ----
    def _prep_sweep(self, body, who):
        if body.get("preset") in rflogic.PRESETS:
            lo, hi = rflogic.PRESETS[body["preset"]]
        else:
            lo, hi = _num(body, "start_mhz", 300, 928) * 1e6, _num(body, "stop_mhz", 300, 928) * 1e6
        step = _num(body, "step_khz", 5, 5000, 100) * 1e3
        dwell = _num(body, "dwell_ms", 1, 50, 3) / 1e3
        freqs = rflogic.plan_sweep(lo, hi, step)
        st = rflogic.SweepStats(len(freqs))
        data = {"tool": "sweep", "freqs": [round(f / 1e6, 4) for f in freqs], "stats": st, "step_khz": step / 1e3}
        return {"hz": lo, "data": data, "what": "%.3f-%.3f MHz by %g kHz" % (lo / 1e6, hi / 1e6, step / 1e3),
                "run": lambda r: self._sweep(r, freqs, step, dwell, st)}

    def _sweep(self, r, freqs, step, dwell, st):
        r.configure(freqs[0], "2fsk", 4800, max(58e3, step))
        last_full = 0.0
        while not self.stop_ev.is_set():
            for i, f in enumerate(freqs):
                r.strobe(SIDLE)   # retune in IDLE; entering RX recalibrates (MCSM0)
                r.set_freq(f)
                r.strobe(SRX)
                self.sleep(dwell)
                st.add(i, r.rssi())
                if self.stop_ev.is_set():
                    return
            st.done()
            now = time.monotonic()
            frame = {"t": "sweep", "cur": [round(x, 1) for x in st.cur], "n": st.sweeps}
            if now - last_full >= 1.0:   # peak, average and marks once a second: the big part of the frame
                frame.update(self._sweep_summary(st))
            if self._emit(frame) and "peak" in frame:
                last_full = now

    @staticmethod
    def _sweep_summary(st):
        avg = [round(x, 1) for x in st.avg]
        return {"peak": [round(x, 1) for x in st.peak], "avg": avg, "quiet": rflogic.quietest(avg)}

    # ---- the raw OOK receive loop (monitor and sensors) ----
    def _raw_rx(self, r, hz, thr, on_burst, rssi_ring):
        r.configure(hz, "ook", RAW_BAUD, 203e3)
        r.rx()
        bursts = rflogic.Bursts(thr, hang=0.02)
        chunks = deque(maxlen=400)   # (read time, samples): about 2 s
        fresh = []
        while not self.stop_ev.is_set():
            n, ovf = r.rx_bytes()
            if ovf:
                r.rx()
                continue
            t = self.clock()
            if n > 1:
                chunks.append((t, r.read_fifo(n - 1)))   # errata: leave the byte being written
            dbm = r.rssi()
            rssi_ring.append(round(dbm, 1))
            fresh.append(round(dbm, 1))
            b = bursts.feed(t, dbm)
            if b:
                lo, hi = b["start"] - 0.03, b["start"] + b["duration"] + 0.03
                b["samples"] = b"".join(c for ts, c in chunks if lo <= ts <= hi)[:MAX_REC_BYTES]
                on_burst(b)
            if self._emit({"t": "rssi", "v": fresh}):
                fresh = []
            self.sleep(0.005)

    # ---- monitor ----
    def _prep_monitor(self, body, who):
        hz = _mhz(body, default=433.92)
        thr = _num(body, "threshold_dbm", -110, -20, -75)
        mode = body.get("mode", "raw")
        if mode not in ("raw", "packet"):
            raise ValueError("mode: raw or packet")
        link = body.get("link", "4.8k-2fsk")
        if mode == "packet" and link not in rflogic.LINKS:
            raise ValueError("unknown link profile")
        rec, alert = bool(body.get("record")), bool(body.get("alert"))
        data = {"tool": "monitor", "freq_mhz": hz / 1e6, "thr": thr, "mode": mode, "rssi": deque(maxlen=300),
                "bursts": deque(maxlen=200)}

        def burst(b):
            samples = b.pop("samples", b"")
            b.update(freq_mhz=round(hz / 1e6, 4), t=round(b["start"], 3))
            if rec and samples and mode == "raw":
                b["rec"] = self._save_rec(hz, samples, b)
            data["bursts"].append(b)
            self._emit({"t": "burst", "b": b}, True)
            if alert:
                self.hub.alert("activity", "Sub-GHz: activity on %.3f MHz, peak %.0f dBm, %d ms" %
                               (hz / 1e6, b["peak"], b["duration"] * 1000))

        run = (lambda r: self._raw_rx(r, hz, thr, burst, data["rssi"])) if mode == "raw" else \
            (lambda r: self._packet_rx(r, hz, link, data["rssi"], lambda p: burst(
                {"start": p["t"], "duration": round(rflogic.airtime(p["len"], rflogic.LINKS[link][1]), 4),
                 "peak": p["rssi"], "lqi": p["lqi"], "crc_ok": p["crc_ok"]})))
        return {"hz": hz, "data": data, "what": "%.3f MHz, %s, %g dBm" % (hz / 1e6, mode, thr), "run": run}

    def _save_rec(self, hz, samples, b):
        rid = "r%d" % int(self.clock() * 1000)
        self.recs.append({"id": rid, "ts": round(b["start"], 1), "freq_hz": hz, "baud": RAW_BAUD, "hex": samples.hex(),
                          "seconds": round(len(samples) * 8 / RAW_BAUD, 3), "peak": b["peak"]})
        del self.recs[:-MAX_RECS]
        self.hub.store.set("mod.subghz.recs", self.recs)
        return rid

    def act_rec_delete(self, body):
        n = len(self.recs)
        self.recs[:] = [x for x in self.recs if x["id"] != body.get("id")]
        if len(self.recs) == n:
            raise ValueError("no such recording")
        self.hub.store.set("mod.subghz.recs", self.recs)
        return {"ok": True}

    # ---- packet receive (monitor packet mode, range listen, FSK sensors) ----
    def _packet_rx(self, r, hz, link, rssi_ring, on_packet, profile=None):
        if profile is None:
            mod, baud, dev, bw = rflogic.LINKS[link]
            profile = {"mod": mod, "baud": baud, "dev_hz": dev, "bw_hz": bw, "packet": {"sync": rflogic.SYNC}}
        fixed = profile["packet"].get("length")
        r.configure(hz, profile["mod"], profile["baud"], profile["bw_hz"], profile["dev_hz"], packet=profile["packet"])
        r.rx()
        fresh = []
        while not self.stop_ev.is_set():
            n, ovf = r.rx_bytes()
            if ovf:
                r.rx()
                continue
            if n:
                ln = fixed or r.read_fifo(1)[0]
                need, end = ln + 2, time.monotonic() + 0.2
                while r.rx_bytes()[0] < need and time.monotonic() < end and not self.stop_ev.is_set():
                    self.sleep(0.002)
                if ln > 61 or r.rx_bytes()[0] < need:
                    r.rx()   # garbage length or a cut packet: flush
                    continue
                buf = r.read_fifo(need)
                st = buf[-2]
                on_packet({"t": round(self.clock(), 3), "len": ln, "payload": bytes(buf[:ln]),
                           "rssi": round((st - 256 if st >= 128 else st) / 2 - 74, 1), "lqi": buf[-1] & 0x7F,
                           "crc_ok": bool(buf[-1] & 0x80)})
            dbm = round(r.rssi(), 1)
            rssi_ring.append(dbm)
            fresh.append(dbm)
            if self._emit({"t": "rssi", "v": fresh}):
                fresh = []
            self.sleep(0.005)

    # ---- sensors ----
    def _prep_sensors(self, body, who):
        prof = body.get("profile", "ook433")
        if prof not in ("ook433", "fsk868", "fsk915"):
            raise ValueError("profile: ook433, fsk868 or fsk915")
        hz = _mhz(body, default={"ook433": 433.92, "fsk868": 868.3, "fsk915": 915.0}[prof])
        thr = _num(body, "threshold_dbm", -110, -20, -80)
        devs = {}
        data = {"tool": "sensors", "profile": prof, "freq_mhz": hz / 1e6, "devices": devs, "rssi": deque(maxlen=300),
                "supported": rfdecode.SUPPORTED}

        def seen(found, dbm):
            for d in found:
                k = d["proto"] + ":" + d["id"]
                e = devs.setdefault(k, dict(d, count=0))
                e.update(values=d["values"], rssi=dbm, last=round(self.clock(), 1), count=e["count"] + 1)
                self._emit({"t": "sensor", "d": dict(e)}, True)

        if prof == "ook433":
            run = lambda r: self._raw_rx(r, hz, thr, lambda b: seen(rfdecode.decode_ook(b.pop("samples", b""), RAW_BAUD),
                                                                    b["peak"]), data["rssi"])
        else:
            run = lambda r: self._packet_rx(r, hz, None, data["rssi"],
                                            lambda p: seen([x for x in [rfdecode.wh24(p["payload"])] if x], p["rssi"]),
                                            profile=rfdecode.WH24_PROFILE)
        return {"hz": hz, "data": data, "what": "%s at %.3f MHz" % (prof, hz / 1e6), "run": run}

    # ---- range test ----
    def _prep_range(self, body, who):
        hz = _mhz(body, default=433.92)
        link = body.get("link", "4.8k-2fsk")
        if link not in rflogic.LINKS:
            raise ValueError("unknown link profile")
        mode = body.get("mode", "listen")
        data = {"tool": "range", "mode": mode, "freq_mhz": hz / 1e6, "link": link, "rssi": deque(maxlen=300),
                "packets": deque(maxlen=300), "stats": {}}
        if mode == "listen":
            loss = rflogic.LossStats()

            def pkt(p):
                m = rflogic.decode(p["payload"]) if p["crc_ok"] else None
                if not m:
                    return
                loss.add(m["session"], m["seq"])
                row = {"t": p["t"], "seq": m["seq"], "session": m["session"], "rssi": p["rssi"], "lqi": p["lqi"]}
                data["packets"].append(row)
                data["stats"] = dict(loss.stats(m["session"]), session=m["session"])
                self._emit({"t": "pkt", "p": row, "stats": data["stats"]}, True)

            return {"hz": hz, "data": data, "what": "listen %.3f MHz %s" % (hz / 1e6, link),
                    "run": lambda r: self._packet_rx(r, hz, link, data["rssi"], pkt)}
        if mode != "beacon":
            raise ValueError("mode: beacon or listen")
        dbm = int(_num(body, "dbm", -30, 10, 0))
        count = int(_num(body, "count", 1, 1000, 50))
        gap = _num(body, "interval_ms", 100, 10000, 1000) / 1e3
        if count * gap > 600:
            raise ValueError("a beacon run lasts at most 10 minutes (count x interval)")
        air = rflogic.airtime(rflogic.PKT_LEN, rflogic.LINKS[link][1])
        b = self.guard.check(self.get_settings()["region"], hz, dbm, count * air, body.get("confirm"))
        return {"hz": hz, "data": data, "tx": (b, who, hz, dbm, count * air, "range beacon x%d" % count), "what": "beacon %.3f MHz %s %d dBm x%d" % (hz / 1e6, link, dbm, count),
                "run": lambda r: self._beacon(r, hz, link, dbm, count, gap, data)}

    def _tx_packet(self, r, payload):
        r.write_fifo(bytes([len(payload)]) + payload)
        r.tx()
        end = time.monotonic() + 1.0
        while time.monotonic() < end and r.marcstate() not in (0x01, 0x16):   # back in IDLE, or TX underflow
            self.sleep(0.002)
        r.idle()

    def _beacon(self, r, hz, link, dbm, count, gap, data):
        mod, baud, dev, bw = rflogic.LINKS[link]
        r.configure(hz, mod, baud, bw, dev, packet={"sync": rflogic.SYNC}, dbm=dbm)
        session = int(self.clock()) & 0xFFFF
        for seq in range(count):
            if self.stop_ev.is_set():
                break
            self._tx_packet(r, rflogic.encode(seq, session, dbm))
            data["stats"] = {"sent": seq + 1, "of": count, "session": session}
            self._emit({"t": "beacon", "stats": data["stats"]}, seq == count - 1)
            self.stop_ev.wait(gap)

    # ---- test transmit ----
    def _tx_plan(self, body):
        kind = body.get("kind", "carrier")
        if kind == "replay":
            rec = next((x for x in self.recs if x["id"] == body.get("rec")), None)
            if not rec:
                raise ValueError("no such recording (your recordings come from the activity monitor)")
            return kind, rec["freq_hz"], int(_num(body, "dbm", -30, 10, 0)), rec["seconds"], rec
        if kind not in ("carrier", "packet"):
            raise ValueError("kind: carrier, packet or replay")
        return kind, _mhz(body), int(_num(body, "dbm", -30, 10, 0)), _num(body, "seconds", 0.1, 3600, 2), None

    def do_tx_check(self, body, who):
        """What a transmit would be allowed, for the confirm dialog (confirm itself is not asked here)."""
        kind, hz, dbm, secs, _ = self._tx_plan(body)
        b = self.guard.check(self.get_settings()["region"], hz, dbm, secs, True)
        return {"ok": True, "band": b[4], "max_dbm": b[2], "seconds": secs, "duty_left_s": round(b[3] * 3600 - self.guard.used(b), 1)}

    def _prep_tx(self, body, who):
        kind, hz, dbm, secs, rec = self._tx_plan(body)
        b = self.guard.check(self.get_settings()["region"], hz, dbm, secs, body.get("confirm"))
        data = {"tool": "tx", "kind": kind, "freq_mhz": hz / 1e6, "dbm": dbm, "seconds": secs}
        return {"hz": hz, "data": data, "tx": (b, who, hz, dbm, secs, kind + (" of your recording " + rec["id"] if rec else "")), "what": "%s %.3f MHz %d dBm %.1f s" % (kind, hz / 1e6, dbm, secs),
                "run": lambda r: self._tx(r, kind, hz, dbm, secs, rec)}

    def _tx(self, r, kind, hz, dbm, secs, rec):
        end = time.monotonic() + secs
        if kind == "packet":
            mod, baud, dev, bw = rflogic.LINKS["4.8k-2fsk"]
            r.configure(hz, mod, baud, bw, dev, packet={"sync": rflogic.SYNC}, dbm=dbm)
            seq = 0
            while time.monotonic() < end and not self.stop_ev.is_set():
                self._tx_packet(r, rflogic.encode(seq, 0xFFFF, dbm, flags=1))
                seq += 1
                self.stop_ev.wait(0.1)
            return
        if kind == "carrier":   # 2-FSK at the smallest deviation, all ones: a steady tone
            r.configure(hz, "2fsk", 4800, 101e3, 0, dbm=dbm)
            feed = lambda n: b"\xFF" * n
        else:   # replay: the recorded samples at their own rate, OOK
            r.configure(hz, "ook", rec["baud"], 203e3, dbm=dbm)
            raw = bytes.fromhex(rec["hex"])
            pos = [0]

            def feed(n):
                chunk = raw[pos[0]:pos[0] + n]
                pos[0] += len(chunk)
                return chunk
        r.write_fifo(feed(60))
        r.tx()
        while time.monotonic() < end and not self.stop_ev.is_set():
            n, under = r.tx_bytes()
            if under:
                break   # a replay ran out of samples
            if n < 32:
                more = feed(60 - n)
                if not more and n == 0:
                    break
                r.write_fifo(more)
            self.sleep(0.005)
        r.idle()

    # ---- NFC ----
    def _nfc(self, fn):
        if not self.exists(NFC_DEV):
            raise ActionError(503, NFC_OVERLAY)
        with self.slot:
            if self.tool:
                raise ActionError(409, "%s is running: stop it first (one Cap)" % self.tool)
            self.tool = "nfc"
            try:
                self._power_on()
                spi = self.open_spi(NFC_DEV, 1)
                try:
                    chip = nfc.ST25R3916(spi, sleep=self.sleep)
                    if not nfc.is_st25r3916(chip.ident()):
                        raise ActionError(503, "no ST25R3916 answered on CE2")
                    chip.field_on()
                    try:
                        return fn(chip)
                    except nfc.NoTag as e:
                        raise ActionError(404, "No tag: %s. Hold a tag flat on the Cap and try again." % e)
                    finally:
                        chip.field_off()
                finally:
                    spi.close()
            finally:
                self.tool, self.idle_since = None, self.clock()

    def do_nfc_read(self, body, who):
        def read(chip):
            t = chip.select()
            out = {"uid": t["uid"].hex(":").upper(), "type": nfc.tag_type(t["sak"]), "atqa": t["atqa"].hex(), "records": []}
            if t["sak"] == 0x00:
                try:
                    cc, out["records"], out["size"] = nfc.t2_read_all(chip)
                except ValueError as e:
                    out["note"] = str(e)
            else:
                out["note"] = "only NFC Forum Type 2 tags (NTAG, Ultralight) are read here"
            return out
        res = self._nfc(read)
        self.data = {"tool": "nfc", "tag": res}
        return res

    def do_nfc_write(self, body, who):
        kind = body.get("kind")
        if kind == "text":
            recs = [nfc.text_record(self._text(body, "text", 200))]
        elif kind == "uri":
            uri = self._text(body, "uri", 200)
            if not uri.startswith(("http://", "https://", "tel:", "mailto:")):
                raise ValueError("uri must start with http://, https://, tel: or mailto:")
            recs = [nfc.uri_record(uri)]
        elif kind == "asset":
            name = self._text(body, "name", 60)
            base = self._text(body, "base", 120)
            if not base.startswith(("http://", "https://")):
                raise ValueError("base must be this cp0's jbweb address")
            uri = base.rstrip("/") + "/?asset=" + "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
            recs = [nfc.uri_record(uri), nfc.text_record("Asset: " + name)]
        else:
            raise ValueError("kind: text, uri or asset")
        if body.get("confirm") is not True:
            raise ActionError(400, "confirm required")

        def write(chip):
            t = chip.select()
            if t["sak"] != 0x00:
                raise ActionError(409, "only NFC Forum Type 2 tags (NTAG, Ultralight) are written here")
            try:
                n = nfc.t2_write(chip, recs)
            except ValueError as e:
                raise ActionError(409, str(e))
            return {"ok": True, "uid": t["uid"].hex(":").upper(), "bytes": n}
        res = self._nfc(write)
        self.hub.log("subghz", "NFC write by %s: tag %s, %s" % (who, res["uid"], kind))
        return res

    @staticmethod
    def _text(body, key, n):
        v = body.get(key)
        if not isinstance(v, str) or not v.strip() or len(v) > n or any(ord(c) < 32 for c in v):
            raise ValueError("%s: 1-%d characters, no control characters" % (key, n))
        return v.strip()

    # ---- data for the page ----
    def snapshot(self):
        d = dict(self.data)
        st = d.pop("stats", None)
        if isinstance(st, rflogic.SweepStats):
            d.update(cur=[None if x is None else round(x, 1) for x in st.cur], n=st.sweeps)
            if st.sweeps:
                d.update(self._sweep_summary(st))
        elif st is not None:
            d["stats"] = st
        for k in ("rssi", "bursts", "packets"):
            if k in d:
                d[k] = list(d[k])
        if "devices" in d:
            d["devices"] = sorted(d["devices"].values(), key=lambda x: -x["last"])
        d["recordings"] = [{k: v for k, v in r.items() if k != "hex"} for r in self.recs]
        d["txlog"] = list(self.guard.log)[-50:]
        d["regions"] = {k: [b[4] for b in v] for k, v in rflogic.REGIONS.items()}
        d["region"] = self.get_settings()["region"]
        d["nfc_dev"] = self.exists(NFC_DEV)
        return d

    async def _get_data(self, req):
        import asyncio
        return Response.json(await asyncio.get_running_loop().run_in_executor(None, self.snapshot))

    async def _csv(self, req):
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["start_utc", "freq_mhz", "duration_ms", "peak_dbm", "lqi", "recording"])
        for b in list(self.data.get("bursts", [])):
            w.writerow([time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(b["start"])) + ".%03d" % (b["start"] % 1 * 1000),
                        b.get("freq_mhz"), round(b["duration"] * 1000), b["peak"], b.get("lqi", ""), b.get("rec", "")])
        return Response(200, out.getvalue().encode(), "text/csv; charset=utf-8",
                        [("Content-Disposition", 'attachment; filename="subghz-bursts.csv"')])


MODULE = SubGHz
