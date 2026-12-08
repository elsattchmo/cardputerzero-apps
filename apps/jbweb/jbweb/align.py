"""Antenna alignment math: peak hold, best so far, a short trend, and the bar and tone a receive power maps to."""
import collections

PEAK_HOLD = 3.0        # s the peak marker stays before it falls back to the live value
TREND = 150            # samples kept for the graph (30 s at 5 Hz)
FLOOR, TOP = -95.0, -45.0   # dBm at an empty and a full bar (PMP 450: about -90 is the edge, -50s is strong)
TONE_LO, TONE_HI = 300, 1800   # Hz at FLOOR and TOP


def bar_pct(rx):
    if rx is None:
        return 0
    return int(round(100 * min(1.0, max(0.0, (rx - FLOOR) / (TOP - FLOOR)))))


def tone_hz(rx):
    """Higher signal, higher pitch; None when there is no signal (no tone)."""
    if rx is None:
        return None
    return int(TONE_LO + (TONE_HI - TONE_LO) * bar_pct(rx) / 100)


class Align:
    def __init__(self):
        self.reset()

    def reset(self):
        self.last = None   # the latest sample dict
        self.peak = self.peak_at = self.best = self.best_at = None
        self.trend = collections.deque(maxlen=TREND)
        self.n = self.misses = 0

    def add(self, t, rx=None, snr_v=None, snr_h=None, jitter=None, state=None):
        """One poll: rx (dBm, None = no reading), SNR per polarisation (dB), jitter, the link state word."""
        self.n += 1
        self.last = {"t": t, "rx": rx, "snr_v": snr_v, "snr_h": snr_h, "jitter": jitter, "state": state}
        if rx is None:
            self.misses += 1
            return
        if self.peak is None or rx >= self.peak or t - self.peak_at > PEAK_HOLD:
            self.peak, self.peak_at = rx, t
        if self.best is None or rx > self.best:
            self.best, self.best_at = rx, t
        self.trend.append((round(t, 2), rx))

    def snapshot(self, now):
        s = self.last or {}
        rx = s.get("rx")
        return {"rx": rx, "snr_v": s.get("snr_v"), "snr_h": s.get("snr_h"), "jitter": s.get("jitter"),
                "state": s.get("state"), "age_s": None if not s else round(now - s["t"], 1),
                "peak": self.peak, "best": self.best, "best_ago_s": None if self.best_at is None else round(now - self.best_at, 1),
                "bar": bar_pct(rx), "tone_hz": tone_hz(rx), "samples": self.n, "misses": self.misses,
                "trend": [v for _, v in self.trend]}
