"""A CC1101 behind a fake spidev: registers, PATABLE, strobes, status registers and the two FIFOs, enough for the driver
and the Sub-GHz tools. rssi(freq_hz) -> dBm is what the chip "hears"."""
import threading


class FakeCC1101:
    def __init__(self, rssi=lambda hz: -100.0, version=0x14):
        self.regs, self.pa, self.strobes, self.writes = [0] * 0x2F, [], [], []
        self.rx, self.tx, self.sent = bytearray(), bytearray(), bytearray()
        self.rssi, self.version, self.closed = rssi, version, False
        self.lock = threading.Lock()

    @property
    def freq(self):
        return (self.regs[0x0D] << 16 | self.regs[0x0E] << 8 | self.regs[0x0F]) * 26e6 / 65536

    def _status(self, a):
        if a == 0x30:
            return 0x00
        if a == 0x31:
            return self.version
        if a == 0x34:
            v = round((self.rssi(self.freq) + 74) * 2)
            return v + 256 if v < 0 else v
        if a == 0x33:
            return 0x80 | 40
        if a == 0x35:
            return 0x01
        if a == 0x3A:   # the radio drains 8 bytes per look
            self.sent += self.tx[:8]
            del self.tx[:8]
            return len(self.tx)
        if a == 0x3B:
            return min(len(self.rx), 64)
        return 0

    def xfer(self, data):
        with self.lock:
            data = list(data)
            h, a = data[0], data[0] & 0x3F
            read, burst = h & 0x80, h & 0x40
            if len(data) == 1 and 0x30 <= a <= 0x3D:
                self.strobes.append(a)
                if a == 0x3A:
                    self.rx.clear()
                if a == 0x3B:
                    self.tx.clear()
                if a == 0x35:   # STX: what is in the FIFO goes out
                    self.sent += self.tx
                    self.tx.clear()
                return bytes([0x0F])
            if a == 0x3E:
                if not read:
                    self.pa = data[1:]
                return bytes(len(data))
            if a == 0x3F:
                if read:
                    n = len(data) - 1
                    out = bytes(self.rx[:n]).ljust(n, b"\0")
                    del self.rx[:n]
                    return b"\0" + out
                self.tx += bytes(data[1:])
                return bytes(len(data))
            if read and burst and 0x30 <= a <= 0x3D and len(data) == 2:
                return bytes([0, self._status(a)])
            if read:
                return b"\0" + bytes(self.regs[a + i] for i in range(len(data) - 1))
            for i, v in enumerate(data[1:]):
                self.regs[a + i] = v
                self.writes.append((a + i, v))
            return bytes(len(data))

    def close(self):
        self.closed = True
