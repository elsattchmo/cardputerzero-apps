"""Receive-only sensor decoders, rtl_433 style, for what the CC1101 can hand over without a GDO pin:

OOK (433 MHz): the radio runs in raw mode and the RX FIFO is a sample stream (one bit per 1/baud). Bursts become
(pulse us, gap us) pairs and go through:
  - fixed-code remotes and door/window contacts (EV1527 / PT2262 style, 24 bits): "fixed-code remote: id X"
  - Nexus-compatible temperature/humidity sensors (Nexus, Sencor, Rubicson-alikes; 36-bit PPM)
  - Acurite 592TXR / tower temperature/humidity (56-bit PWM, checksum)
FSK packet mode (868/915 MHz): Fine Offset WH24 / WH65B outdoor weather stations (sync 2DD4, 17 bytes, CRC-8 + sum).
"""

LONG_GAP = 3000   # us: ends a row (sync gap) in the PPM/PWM codes
BURST_GAP = 15000   # us: ends a burst


def runs(bits, baud):
    """Raw samples (bytes, MSB first) as [(level, us)]: run lengths of equal bits."""
    us = 1e6 / baud
    out, cur, n = [], None, 0
    for byte in bits:
        for k in range(7, -1, -1):
            b = byte >> k & 1
            if b == cur:
                n += 1
            else:
                if cur is not None:
                    out.append((cur, n * us))
                cur, n = b, 1
    if cur is not None:
        out.append((cur, n * us))
    return out


def pairs(rs, min_us=60):
    """[(pulse us, gap us)] from runs; leading low skipped, glitches shorter than min_us merged into their neighbours."""
    clean = []
    for lvl, d in rs:
        if clean and (d < min_us or clean[-1][0] == lvl):
            clean[-1] = (clean[-1][0], clean[-1][1] + d)
        else:
            clean.append((lvl, d))
    while clean and clean[0][0] == 0:
        clean.pop(0)
    out = []
    for i in range(0, len(clean), 2):
        out.append((clean[i][1], clean[i + 1][1] if i + 1 < len(clean) else BURST_GAP))
    return out


def rows(ps, gap=LONG_GAP):
    """Split pairs into rows, each ending with the pair whose gap is long (that pair stays in the row)."""
    out, row = [], []
    for p in ps:
        row.append(p)
        if p[1] >= gap:
            out.append(row)
            row = []
    if row:
        out.append(row)
    return out


def _repeated(codes):
    """Codes seen at least twice in one burst (one-off noise never makes it)."""
    seen, out = set(), []
    for c in codes:
        if c in seen and c not in out:
            out.append(c)
        seen.add(c)
    return out


def ev1527(ps):
    codes = []
    for r in rows(ps, 4000):
        if len(r) != 25:
            continue
        data, t = r[:24], min(min(p) for p in r[:24])
        if not 150 <= t <= 700 or r[24][1] < 15 * t:
            continue
        bits = 0
        for p, g in data:
            hi, lo = max(p, g), min(p, g)
            if not 2.0 <= hi / lo <= 4.5:
                break
            bits = bits << 1 | (p > g)
        else:
            codes.append(bits)
    return [{"proto": "ev1527", "model": "Fixed-code remote / contact", "id": "%05X" % (c >> 4),
             "values": {"code": c & 0xF, "raw": "%06X" % c}} for c in _repeated(codes)]


def nexus(ps):
    codes = []
    for r in rows(ps):
        if len(r) != 37 or not all(300 <= p <= 750 for p, _ in r):
            continue
        if not all(700 <= g <= 2600 for _, g in r[:36]):
            continue
        bits = 0
        for _, g in r[:36]:
            bits = bits << 1 | (g > 1500)
        codes.append(bits)
    out = []
    for c in _repeated(codes):
        b = (c << 4).to_bytes(5, "big")   # 36 bits, left aligned in 5 bytes
        if b[3] >> 4 != 0xF:
            continue
        temp = ((b[1] & 0x0F) << 12 | b[2] << 4)
        temp = (temp - 0x10000 if temp & 0x8000 else temp) >> 4
        hum = (b[3] & 0x0F) << 4 | b[4] >> 4
        if hum > 100 or not -500 <= temp <= 700:
            continue
        out.append({"proto": "nexus", "model": "Nexus-TH temperature/humidity", "id": "%02X" % b[0],
                    "values": {"channel": (b[1] >> 4 & 3) + 1, "battery_ok": bool(b[1] & 0x80),
                               "temperature_C": temp / 10, "humidity": hum}})
    return out


def acurite_tower(ps):
    out, seen = [], set()
    for i in range(len(ps) - 4 - 56 + 1):
        if not all(450 <= p <= 800 and 450 <= g <= 800 for p, g in ps[i:i + 4]):
            continue
        data = ps[i + 4:i + 60]
        if not all(120 <= p <= 550 for p, _ in data[:55]):
            continue
        v = 0
        for p, _ in data:
            v = v << 1 | (p > 300)
        b = v.to_bytes(7, "big")
        if sum(b[:6]) & 0xFF != b[6] or b[2] & 0x3F != 0x04 or b in seen:
            continue
        seen.add(b)
        temp = ((b[4] & 0x0F) << 7 | (b[5] & 0x7F)) - 1000
        out.append({"proto": "acurite_tower", "model": "Acurite 592TXR temperature/humidity",
                    "id": "%04X" % ((b[0] & 0x3F) << 8 | b[1]),
                    "values": {"channel": {3: "A", 2: "B", 0: "C"}.get(b[0] >> 6, "?"), "battery_ok": bool(b[2] & 0x40),
                               "temperature_C": temp / 10, "humidity": b[3] & 0x7F}})
    return out


OOK_DECODERS = (ev1527, nexus, acurite_tower)


def decode_ook(bits, baud):
    """Everything the OOK decoders find in one burst of raw samples."""
    ps = pairs(runs(bits, baud))
    out = []
    for dec in OOK_DECODERS:
        out += dec(ps)
    return out


def crc8(data, poly=0x31, init=0):
    c = init
    for x in data:
        c ^= x
        for _ in range(8):
            c = (c << 1 ^ poly if c & 0x80 else c << 1) & 0xFF
    return c


WH24_PROFILE = {"mod": "2fsk", "baud": 17241, "dev_hz": 38e3, "bw_hz": 203e3,
                "packet": {"sync": 0x2DD4, "length": 17, "crc": False, "status": True}}


def wh24(b):
    """A Fine Offset WH24/WH65B frame (the 17 bytes after the 2DD4 sync), else None."""
    if len(b) < 17 or b[0] != 0x24 or crc8(b[:15]) != b[15] or sum(b[:16]) & 0xFF != b[16]:
        return None
    temp_raw, hum = (b[3] & 0x07) << 8 | b[4], b[5]
    wind_raw, gust_raw = b[6] | (b[3] & 0x10) << 4, b[7]
    v = {"battery_ok": not b[3] & 0x08}
    if temp_raw != 0x7FF:
        v["temperature_C"] = round((temp_raw - 400) / 10, 1)
    if hum != 0xFF:
        v["humidity"] = hum
    wd = b[2] | (b[3] & 0x80) << 1
    if wd != 0x1FF:
        v["wind_dir_deg"] = wd
    if wind_raw != 0x1FF:
        v["wind_avg_m_s"] = round(wind_raw * 0.125 * 1.12, 1)
    if gust_raw != 0xFF:
        v["wind_max_m_s"] = round(gust_raw * 1.12, 1)
    v["rain_mm"] = round((b[8] << 8 | b[9]) * 0.3, 1)
    uv = b[10] << 8 | b[11]
    if uv != 0xFFFF:
        v["uv"] = uv
    light = b[12] << 16 | b[13] << 8 | b[14]
    if light != 0xFFFFFF:
        v["light_lux"] = round(light / 10, 1)
    return {"proto": "wh24", "model": "Fine Offset WH24/WH65B weather station", "id": "%02X" % b[1], "values": v}


SUPPORTED = [
    ("433 MHz OOK (raw)", "Fixed-code remotes and door/window contacts (EV1527/PT2262, 24-bit)"),
    ("433 MHz OOK (raw)", "Nexus-compatible temperature/humidity (Nexus, Sencor and similar)"),
    ("433 MHz OOK (raw)", "Acurite 592TXR tower temperature/humidity"),
    ("868/915 MHz FSK (packet)", "Fine Offset WH24/WH65B weather stations (sold as Ambient, Ecowitt, Froggit...)"),
]
