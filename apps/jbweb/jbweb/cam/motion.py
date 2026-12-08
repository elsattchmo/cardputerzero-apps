"""Motion on the 160x120 Y plane at 2 fps: changed fraction against an EMA background (spec "Motion alert")."""
import time

SENS = {"low": 0.08, "med": 0.04, "high": 0.02}  # changed fraction that counts as motion
ALPHA, THRESH = 0.05, 25  # background EMA weight; per-pixel difference that counts as changed
GAP = 2.0  # s without a frame = the camera paused or restarted: settle again


class MotionDetector:
    def __init__(self, sens, w=160, h=120, warmup_s=10, clock=time.monotonic):
        self.frac, self.n, self.warmup, self.clock = SENS[sens], w * h, warmup_s, clock  # no stride padding (Task 0)
        self.bg, self.t0, self.last, self.hits = None, None, None, 0

    def feed(self, y):
        """True on motion: the changed fraction reached the preset on 2 consecutive frames."""
        now = self.clock()
        if self.last is None or now - self.last > GAP:
            self.bg, self.t0, self.hits = None, now, 0
        self.last = now
        y = y[:self.n]
        bg = self.bg
        if bg is None:
            self.bg = [float(p) for p in y]
            return False
        if now - self.t0 < self.warmup:  # settling (auto-exposure, the trigger's cause still in view): follow the scene
            self.bg, self.hits = [float(p) for p in y], 0
            return False
        changed = sum(1 for p, b in zip(y, bg) if p - b > THRESH or b - p > THRESH)
        self.bg = [b + (p - b) * ALPHA for p, b in zip(y, bg)]
        self.hits = self.hits + 1 if changed >= self.frac * self.n else 0
        if self.hits >= 2:
            self.hits = 0
            return True
        return False
