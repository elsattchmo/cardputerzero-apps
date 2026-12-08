"""NFC on the Cap CC1101's ST25R3916 (SPI, mode 1; NFC_CS on G22 = CE2, so /dev/spidev0.2 from M5Stack's
spi0-spidev2-gpio22 overlay; IRQ on G23, unused: the chip is polled). Reader only, NFC-A, NFC Forum Type 2 tags
(NTAG21x, MIFARE Ultralight): UID, type, NDEF read, NDEF write of text and URL records. Plus the NDEF/TLV codec.

shortcut: the ST25R3916 sequence is the minimum from the datasheet (no antenna tuning, no AWS, no collision
resolution, one tag in the field); written without the hardware on the bench, so it is the part most likely to need work.
"""
import time

# ---- NDEF (NFC Forum) ----
URI_PREFIX = ("", "http://www.", "https://www.", "http://", "https://", "tel:", "mailto:")


def record(tnf, rtype, payload):
    return {"tnf": tnf, "type": rtype, "payload": payload}


def text_record(text, lang="en"):
    lb = lang.encode()
    return record(1, b"T", bytes([len(lb)]) + lb + text.encode())


def uri_record(uri):
    code = max((i for i, p in enumerate(URI_PREFIX) if p and uri.startswith(p)), key=lambda i: len(URI_PREFIX[i]), default=0)
    return record(1, b"U", bytes([code]) + uri[len(URI_PREFIX[code]):].encode())


def ndef_encode(recs):
    out = b""
    for i, r in enumerate(recs):
        p = r["payload"]
        hdr = (0x80 if i == 0 else 0) | (0x40 if i == len(recs) - 1 else 0) | r["tnf"]
        if len(p) < 256:
            out += bytes([hdr | 0x10, len(r["type"]), len(p)])
        else:
            out += bytes([hdr, len(r["type"])]) + len(p).to_bytes(4, "big")
        out += r["type"] + p
    return out


def ndef_decode(data):
    """[{tnf, type, kind: text|uri|other, text|uri, lang}]; ValueError on a malformed message."""
    out, i = [], 0
    while i < len(data):
        h = data[i]
        if i + 2 > len(data):
            raise ValueError("truncated NDEF record")
        tl, i = data[i + 1], i + 2
        if h & 0x10:
            pl, i = data[i], i + 1
        else:
            pl, i = int.from_bytes(data[i:i + 4], "big"), i + 4
        il = 0
        if h & 0x08:
            il, i = data[i], i + 1
        rtype = bytes(data[i:i + tl])
        i += tl + il
        p = bytes(data[i:i + pl])
        i += pl
        if len(p) != pl:
            raise ValueError("truncated NDEF payload")
        r = {"tnf": h & 7, "type": rtype.decode("latin-1"), "kind": "other"}
        if h & 7 == 1 and rtype == b"T" and p:
            n = p[0] & 0x3F
            r.update(kind="text", lang=p[1:1 + n].decode("ascii", "replace"),
                     text=p[1 + n:].decode("utf-16" if p[0] & 0x80 else "utf-8", "replace"))
        elif h & 7 == 1 and rtype == b"U" and p:
            r.update(kind="uri", uri=(URI_PREFIX[p[0]] if p[0] < len(URI_PREFIX) else "") + p[1:].decode("utf-8", "replace"))
        else:
            r["hex"] = p[:64].hex()
        out.append(r)
        if h & 0x40:
            break
    return out


def tlv_find_ndef(mem):
    """The NDEF message bytes in a Type 2 tag's data area (from page 4), None if there is none."""
    i = 0
    while i < len(mem):
        t = mem[i]
        if t == 0x00:
            i += 1
            continue
        if t == 0xFE:
            return None
        if i + 1 >= len(mem):
            return None
        n, j = mem[i + 1], i + 2
        if n == 0xFF:
            n, j = int.from_bytes(mem[i + 2:i + 4], "big"), i + 4
        if t == 0x03:
            return bytes(mem[j:j + n])
        i = j + n
    return None


def tlv_wrap(msg):
    n = len(msg)
    head = bytes([0x03, n]) if n < 0xFF else bytes([0x03, 0xFF]) + n.to_bytes(2, "big")
    data = head + msg + b"\xFE"
    return data + b"\x00" * (-len(data) % 4)


# ---- Type 2 tag over any transceive(data, crc, rx_crc, antcl) ----
def t2_read_all(tag):
    """(capability container, NDEF records or [], data area size) of a Type 2 tag."""
    head = tag.read4(0)   # pages 0-3: UID, lock, CC
    cc = head[12:16]
    if cc[0] != 0xE1:
        raise ValueError("not NDEF formatted (no capability container)")
    size = cc[2] * 8
    mem = b""
    for page in range(4, 4 + (size + 3) // 4, 4):
        mem += tag.read4(page)
        msg = tlv_find_ndef(mem)
        if msg is not None and len(mem) >= 4 + len(msg):
            break
    msg = tlv_find_ndef(mem[:size])
    return cc, ndef_decode(msg) if msg else [], size


def t2_write(tag, recs):
    cc = tag.read4(0)[12:16]
    if cc[0] != 0xE1:
        raise ValueError("not NDEF formatted (no capability container)")
    if cc[3] & 0x0F:   # CC byte 3: write access in the low nibble
        raise ValueError("the tag is write-protected")
    data = tlv_wrap(ndef_encode(recs))
    if len(data) > cc[2] * 8:
        raise ValueError("message is %d bytes, the tag holds %d" % (len(data), cc[2] * 8))
    for k in range(0, len(data), 4):
        tag.write_page(4 + k // 4, data[k:k + 4])
    return len(data)


# ---- ST25R3916 ----
OP_CONTROL, MODE, BIT_RATE, ISO14443A_NFC, AUX = 0x02, 0x03, 0x04, 0x05, 0x0A
IO_CONF2, IRQ_MASK_MAIN, IRQ_MAIN, FIFO_STATUS1, NUM_TX_BYTES1, IC_IDENTITY = 0x01, 0x16, 0x1A, 0x1E, 0x22, 0x3F
SET_DEFAULT, TX_WITH_CRC, TX_WITHOUT_CRC, TX_REQA, ADJUST_REGULATORS, CLEAR_FIFO = 0xC1, 0xC4, 0xC5, 0xC6, 0xD6, 0xDB
IRQ_RXE, ERR_MASK = 0x10, 0xF0   # IRQ_MAIN end of receive; IRQ_ERROR_WUP crc, parity, soft and hard framing
ST_TYPE = 0b00101   # IC_IDENTITY bits 7:3


def is_st25r3916(ident):
    return ident >> 3 == ST_TYPE


class NoTag(Exception):
    pass


class ST25R3916:
    def __init__(self, spi, sleep=time.sleep, clock=time.monotonic):
        self.spi, self.sleep, self.clock = spi, sleep, clock

    def wr(self, reg, val):
        self.spi.xfer([reg & 0x3F, val])

    def rd(self, reg, n=1):
        return bytes(self.spi.xfer([0x40 | reg] + [0] * n)[1:])

    def cmd(self, c):
        self.spi.xfer([c])

    def ident(self):
        return self.rd(IC_IDENTITY)[0]

    def field_on(self):
        self.cmd(SET_DEFAULT)
        self.wr(IO_CONF2, 0x80)   # sup3V: the Cap runs it from 3.3 V
        self.wr(OP_CONTROL, 0x80)   # oscillator on
        self.sleep(0.01)
        self.cmd(ADJUST_REGULATORS)
        self.sleep(0.005)
        for r in range(IRQ_MASK_MAIN, IRQ_MASK_MAIN + 4):
            self.wr(r, 0x00)   # every interrupt reported (polled; the IRQ pin is not used)
        self.wr(MODE, 0x08)   # initiator, ISO 14443A
        self.wr(BIT_RATE, 0x00)   # 106 kbit/s
        self.wr(OP_CONTROL, 0xC8)   # oscillator, receiver, transmitter: the field is on
        self.sleep(0.006)   # guard time before the first command

    def field_off(self):
        self.wr(OP_CONTROL, 0x00)

    def _irqs(self):
        return self.rd(IRQ_MAIN, 4)

    def transceive(self, data, crc=True, rx_crc=True, antcl=False, direct=None, timeout=0.03):
        self.cmd(CLEAR_FIFO)
        self.wr(ISO14443A_NFC, 0x01 if antcl else 0x00)
        self.wr(AUX, 0x00 if rx_crc else 0x80)
        self._irqs()
        if direct is None:
            n = len(data)
            self.wr(NUM_TX_BYTES1, n >> 5 & 0xFF)
            self.wr(NUM_TX_BYTES1 + 1, (n & 0x1F) << 3)
            self.spi.xfer([0x80] + list(data))
            self.cmd(TX_WITH_CRC if crc else TX_WITHOUT_CRC)
        else:
            self.cmd(direct)
        end = self.clock() + timeout
        while True:
            irq = self._irqs()
            if irq[2] & ERR_MASK and rx_crc:
                raise NoTag("receive error %02x" % irq[2])
            if irq[0] & IRQ_RXE:
                break
            if self.clock() > end:
                raise NoTag("no answer")
            self.sleep(0.001)
        s = self.rd(FIFO_STATUS1, 2)
        n = (s[1] & 0xC0) << 2 | s[0]
        return bytes(self.spi.xfer([0x9F] + [0] * n)[1:]) if n else b""

    def select(self):
        """{uid, atqa, sak}: REQA, anticollision and select through the cascade levels (one tag)."""
        atqa = self.transceive(b"", direct=TX_REQA, rx_crc=False)
        if len(atqa) < 2:
            raise NoTag("no tag in the field")
        uid = b""
        for sel in (0x93, 0x95, 0x97):
            r = self.transceive(bytes([sel, 0x20]), crc=False, rx_crc=False, antcl=True)
            if len(r) < 5 or r[0] ^ r[1] ^ r[2] ^ r[3] != r[4]:
                raise NoTag("anticollision failed (two tags?)")
            sak = self.transceive(bytes([sel, 0x70]) + r[:5])
            if not sak:
                raise NoTag("select failed")
            if sak[0] & 0x04:   # cascade bit: r[0] is the cascade tag 0x88
                uid += r[1:4]
                continue
            return {"uid": uid + r[:4], "atqa": atqa[:2], "sak": sak[0]}
        raise NoTag("UID too long")

    def read4(self, page):
        r = self.transceive(bytes([0x30, page]))
        if len(r) < 16:
            raise NoTag("read of page %d failed" % page)
        return r[:16]

    def write_page(self, page, data):
        r = self.transceive(bytes([0xA2, page]) + bytes(data), rx_crc=False)
        if not r or r[0] & 0x0F != 0x0A:
            raise NoTag("write of page %d not acknowledged" % page)


def tag_type(sak):
    return {0x00: "NFC Forum Type 2 (NTAG / Ultralight)", 0x08: "MIFARE Classic 1K", 0x18: "MIFARE Classic 4K",
            0x20: "ISO 14443-4 (Type 4)", 0x09: "MIFARE Mini"}.get(sak, "NFC-A, SAK %02X" % sak)
