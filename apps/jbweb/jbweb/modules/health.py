"""Health module: battery, temperature, load, memory, zram, wifi signal, uptime, sampled into history."""
import math
import time

from . import Module, Setting

PATHS = {
    "battery": "/sys/class/power_supply/bq27220-0",
    "temp": "/sys/class/thermal/thermal_zone0/temp",
    "cpufreq": "/sys/devices/system/cpu/cpufreq/policy0/scaling_cur_freq",
    "loadavg": "/proc/loadavg",
    "meminfo": "/proc/meminfo",
    "mm_stat": "/sys/block/zram0/mm_stat",
    "swaps": "/proc/swaps",
    "wireless": "/proc/net/wireless",
    "uptime": "/proc/uptime",
}
RETAIN = 7 * 86400
SERIES = ("battery_pct", "current_ma", "tte_min", "temp_c", "load1", "cpu_mhz", "mem_pct", "zram_mb", "wifi_dbm")


def _num(s, scale=1.0):
    try:
        v = round(float(s) * scale, 2)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def read(path):
    """A small sysfs/proc file as stripped text, or None."""
    try:
        with open(path, encoding="ascii", errors="replace") as f:
            return f.read(4096).strip()
    except OSError:
        return None


def read_battery(base=PATHS["battery"]):
    """Raw power_supply fields (text or None), shared with the Power page."""
    return {k: read(base + "/" + k) for k in ("capacity", "current_now", "status", "time_to_empty_now", "charge_now", "charge_full")}


class Health(Module):
    id, title = "health", "Device health"
    settings = {"interval": Setting("int", 30, min=10, max=300, label="Sample every, seconds")}

    def __init__(self, paths=None, iface="wlan0"):
        super().__init__()
        self.paths, self.iface, self.last = dict(PATHS, **(paths or {})), iface, {}

    def start(self, hub):
        super().start(hub)
        hub.every(lambda: self.get_settings()["interval"], self.sample, always=True)  # history needs no browser

    def history(self):
        return {s: RETAIN for s in SERIES}

    def status(self):
        return dict(self.last)

    def _rd(self, key, sub=""):
        return read(self.paths[key] + sub)

    def _mem(self):
        try:
            kv = {l.split(":")[0]: int(l.split()[1]) for l in self._rd("meminfo").splitlines()}
            return round(100 * (1 - kv["MemAvailable"] / kv["MemTotal"]), 1), kv["MemTotal"] // 1024
        except (AttributeError, KeyError, ValueError, IndexError, ZeroDivisionError):
            return None, None

    def _zram_mb(self):
        try:
            return round(int(self._rd("mm_stat").split()[2]) / 1048576, 1)  # mem_used_total
        except (AttributeError, ValueError, IndexError):
            return None

    def _swap_mb(self):  # uncompressed, so status only, never charted as zram
        try:
            for l in self._rd("swaps").splitlines()[1:]:
                c = l.split()
                if "zram" in c[0]:
                    return round(int(c[3]) / 1024, 1)  # Used, KiB
        except (AttributeError, ValueError, IndexError):
            pass
        return None

    def _wifi(self):
        try:
            for l in self._rd("wireless").splitlines():
                if l.split(":")[0].strip() == self.iface:
                    return _num(l.split(":", 1)[1].split()[2].rstrip("."))  # level
        except (AttributeError, IndexError):
            pass
        return None

    def sample(self):
        r = self._rd
        up = r("uptime")
        mem, total = self._mem()
        v = {
            "battery_pct": _num(r("battery", "/capacity")),
            "current_ma": _num(r("battery", "/current_now"), 0.001),
            "tte_min": _num(r("battery", "/time_to_empty_now"), 1 / 60),
            "temp_c": _num(r("temp"), 0.001),
            "load1": _num((r("loadavg") or "").split(" ")[0]),
            "cpu_mhz": _num(r("cpufreq"), 0.001),
            "mem_pct": mem,
            "zram_mb": self._zram_mb(),
            "wifi_dbm": self._wifi(),
        }
        now = time.time()
        self.hub.store.hist_add_many([(s, now, x) for s, x in v.items() if x is not None])
        v["swap_used_mb"] = self._swap_mb()
        v["mem_total_mb"] = total
        v["uptime_s"] = _num(up.split()[0]) if up else None
        v["ts"] = now
        self.last = v
        self.hub.publish("health", v)


MODULE = Health
