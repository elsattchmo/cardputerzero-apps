"""Sub-GHz tool logic with no hardware in it: sweep plans and channel marks, burst detection, the range-test packet,
loss statistics and the transmit guard (region band table, power, duration, duty cycle, confirm, log)."""
import struct
import time
from collections import deque

from .cc1101 import RANGES, in_range

PRESETS = {"915": (902e6, 928e6), "433": (433.05e6, 434.79e6), "868": (868e6, 870e6)}
MAX_POINTS = 600


# ---- spectrum sweep ----
def plan_sweep(start_hz, stop_hz, step_hz):
    """The frequencies of one sweep: start..stop by step, inside one CC1101 range, at most MAX_POINTS."""
    if not (5e3 <= step_hz <= 5e6):
        raise ValueError("step must be 5 kHz to 5 MHz")
    if stop_hz <= start_hz:
        raise ValueError("the stop frequency must be above the start")
    if not any(lo <= start_hz and stop_hz <= hi for lo, hi in RANGES):
        raise ValueError("a sweep must stay inside one CC1101 range: 300-348, 387-464 or 779-928 MHz")
    n = int((stop_hz - start_hz) / step_hz + 1e-9) + 1
    if n > MAX_POINTS:
        raise ValueError("%d steps: at most %d (use a bigger step)" % (n, MAX_POINTS))
    return [start_hz + i * step_hz for i in range(n)]


def quietest(avg, n=3, spread=2):
    """Indices of the n channels with the lowest average, at least spread steps apart (so not one dip three times)."""
    out = []
    for i in sorted(range(len(avg)), key=lambda i: (avg[i], i)):
        if all(abs(i - j) > spread for j in out):
            out.append(i)
            if len(out) == n:
                break
    return sorted(out)


class SweepStats:
    """Current, peak hold and running average per channel."""

    def __init__(self, n):
        self.cur, self.peak, self.avg, self.sweeps = [None] * n, [None] * n, [None] * n, 0

    def add(self, i, dbm):
        self.cur[i] = dbm
        self.peak[i] = dbm if self.peak[i] is None else max(self.peak[i], dbm)
        k = min(self.sweeps, 19)   # average of the last ~20 sweeps (exponential)
        self.avg[i] = dbm if self.avg[i] is None else (self.avg[i] * k + dbm) / (k + 1)

    def done(self):
        self.sweeps += 1


# ---- activity monitor ----
class Bursts:
    """Bursts above a threshold in a stream of (t, dBm) samples. A burst ends after `hang` s below the threshold."""

    def __init__(self, threshold, hang=0.02, min_len=0.0):
        self.thr, self.hang, self.min_len = threshold, hang, min_len
        self.start = self.last_above = None
        self.peak = -200.0

    def feed(self, t, dbm, lqi=None):
        """A finished burst {start, duration, peak} or None."""
        if dbm >= self.thr:
            if self.start is None:
                self.start, self.peak = t, dbm
            self.peak, self.last_above = max(self.peak, dbm), t
            return None
        if self.start is not None and t - self.last_above >= self.hang:
            b = {"start": self.start, "duration": round(self.last_above - self.start, 4), "peak": round(self.peak, 1)}
            self.start = None
            return b if b["duration"] >= self.min_len else None
        return None


# ---- range test ----
MAGIC, PKT_VER, PKT_LEN = b"RT", 1, 12
LINKS = {   # the profiles both ends must share: name -> (modulation, baud, deviation Hz, receive bandwidth Hz)
    "1.2k-2fsk": ("2fsk", 1200, 5200, 58e3),
    "4.8k-2fsk": ("2fsk", 4800, 25400, 101e3),
    "38.4k-gfsk": ("gfsk", 38400, 20600, 101e3),
    "4.8k-ook": ("ook", 4800, 0, 203e3),
}
SYNC = 0xD391


def encode(seq, session, dbm=0, flags=0):
    """The range-test payload (12 bytes; the CC1101 adds the length byte, sync, CRC):
    'R' 'T' | version 1 | flags | session u16 BE | seq u32 BE | tx dBm i8 | 0."""
    return MAGIC + struct.pack(">BBHIbB", PKT_VER, flags & 0xFF, session & 0xFFFF, seq & 0xFFFFFFFF, int(dbm), 0)


def decode(payload):
    if len(payload) != PKT_LEN or payload[:2] != MAGIC:
        return None
    ver, flags, session, seq, dbm, _ = struct.unpack(">BBHIbB", payload[2:])
    if ver != PKT_VER:
        return None
    return {"session": session, "seq": seq, "dbm": dbm, "flags": flags}


def airtime(nbytes, baud, preamble=4, sync=2, crc=2, length=1):
    return (preamble + sync + length + nbytes + crc) * 8 / baud


class LossStats:
    """Received and lost per session from the sequence numbers (duplicates and late packets don't count twice)."""

    def __init__(self):
        self.sessions = {}

    def add(self, session, seq):
        s = self.sessions.setdefault(session, {"first": seq, "last": seq, "seen": set()})
        s["first"], s["last"] = min(s["first"], seq), max(s["last"], seq)
        dup = seq in s["seen"]
        s["seen"].add(seq)
        return dup

    def stats(self, session):
        s = self.sessions.get(session)
        if not s:
            return {"received": 0, "lost": 0, "loss_pct": 0.0}
        exp = s["last"] - s["first"] + 1
        got = len(s["seen"])
        return {"received": got, "lost": exp - got, "loss_pct": round(100.0 * (exp - got) / exp, 1),
                "first": s["first"], "last": s["last"]}


# ---- transmit guard ----
MAX_TX_S = 10.0
DUTY_WINDOW = 3600.0
# region -> bands where cp0 may transmit: (low Hz, high Hz, max dBm, max duty cycle, label). AE follows the UAE TDRA's
# SRD table, which matches CEPT ERC/REC 70-03 for these two bands. US: 902-928 MHz under FCC 15.249 (about 1 mW).
REGIONS = {
    "AE": ((433.05e6, 434.79e6, 10, 0.10, "433.05-434.79 MHz SRD, 10 mW, 10% duty"),
           (868.0e6, 868.6e6, 14, 0.01, "868.0-868.6 MHz SRD, 25 mW, 1% duty")),
    "EU": ((433.05e6, 434.79e6, 10, 0.10, "433.05-434.79 MHz SRD, 10 mW, 10% duty"),
           (868.0e6, 868.6e6, 14, 0.01, "868.0-868.6 MHz SRD, 25 mW, 1% duty")),
    "US": ((902.0e6, 928.0e6, 0, 1.0, "902-928 MHz ISM (FCC 15.249), 1 mW"),),
}
EDGE = 25e3   # the signal's half width kept inside the band


class TxRefused(Exception):
    pass


class TxGuard:
    """Every transmit asks check() first and record()s what it sent. The log and duty use are kept in store."""

    def __init__(self, store=None, clock=time.time, key="mod.subghz.txlog"):
        self.store, self.clock, self.key = store, clock, key
        self.log = deque((store.get(key, []) if store is not None else [])[-200:], maxlen=200)

    def band(self, region, hz):
        if region not in REGIONS:
            raise TxRefused("unknown region " + str(region)[:8])
        for b in REGIONS[region]:
            if b[0] + EDGE <= hz <= b[1] - EDGE:
                return b
        allowed = "; ".join(b[4] for b in REGIONS[region])
        raise TxRefused("%.3f MHz is not a transmit band in region %s. Allowed: %s" % (hz / 1e6, region, allowed))

    def used(self, b, now=None):
        now = self.clock() if now is None else now
        return sum(e["seconds"] for e in self.log if e["band"] == b[4] and now - e["ts"] < DUTY_WINDOW)

    def check(self, region, hz, dbm, seconds, confirm):
        """The band entry if this transmit may go; TxRefused with the reason if not."""
        if not in_range(hz):
            raise TxRefused("%.3f MHz is outside what the CC1101 can tune" % (hz / 1e6))
        b = self.band(region, hz)
        if dbm > b[2]:
            raise TxRefused("%d dBm is above this band's limit of %d dBm (%s)" % (dbm, b[2], b[4]))
        if not 0 < seconds <= MAX_TX_S:
            raise TxRefused("a transmit lasts at most %g s" % MAX_TX_S)
        left = b[3] * DUTY_WINDOW - self.used(b)
        if seconds > left:
            raise TxRefused("duty cycle: %s allows %g s per hour, %.1f s left now" % (b[4], b[3] * DUTY_WINDOW, max(0.0, left)))
        if confirm is not True:
            raise TxRefused("confirm required")
        return b

    def record(self, b, who, hz, dbm, seconds, kind):
        e = {"ts": round(self.clock(), 1), "who": who, "freq_hz": hz, "dbm": dbm, "seconds": round(seconds, 3),
             "kind": kind, "band": b[4]}
        self.log.append(e)
        if self.store is not None:
            self.store.set(self.key, list(self.log))
        return e
