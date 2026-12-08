"""TI CC1101 sub-GHz transceiver over Linux spidev: plain ioctls, no extra packages.

The M5Stack Cap CC1101 (schematic SCH_Cap_CC1101 V0.3) on cp0's EXT header: CC1101 CSn on CE1 (/dev/spidev0.1),
GDO0 to G15 (the UART's RX: left high-Z here, the radio is polled over SPI), GDO2 drives RF_SW1 of the band switch and
G14 (the UART's TX, idle high) drives RF_SW0: 315 MHz path = SW0 0 / SW1 1, 433 = 1 / 0, 868/915 = 1 / 1.
"""
import ctypes
import fcntl
import os
import struct
import time

XOSC = 26_000_000
RANGES = ((300e6, 348e6), (387e6, 464e6), (779e6, 928e6))   # what the CC1101 synthesiser can tune

# config registers used here
IOCFG2, IOCFG0, FIFOTHR, SYNC1, SYNC0, PKTLEN, PKTCTRL1, PKTCTRL0 = 0x00, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08
FSCTRL1, FREQ2, FREQ1, FREQ0 = 0x0B, 0x0D, 0x0E, 0x0F
MDMCFG4, MDMCFG3, MDMCFG2, MDMCFG1, MDMCFG0, DEVIATN = 0x10, 0x11, 0x12, 0x13, 0x14, 0x15
MCSM1, MCSM0, FOCCFG, BSCFG, AGCCTRL2, AGCCTRL1, AGCCTRL0 = 0x17, 0x18, 0x19, 0x1A, 0x1B, 0x1C, 0x1D
FREND1, FREND0, FSCAL3, FSCAL2, FSCAL1, FSCAL0, TEST2, TEST1, TEST0 = 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x2C, 0x2D, 0x2E
PATABLE, FIFO = 0x3E, 0x3F
# command strobes
SRES, SCAL, SRX, STX, SIDLE, SPWD, SFRX, SFTX = 0x30, 0x33, 0x34, 0x35, 0x36, 0x39, 0x3A, 0x3B
# status registers (read with the burst bit)
PARTNUM, VERSION, LQI, RSSI, MARCSTATE, TXBYTES, RXBYTES = 0x30, 0x31, 0x33, 0x34, 0x35, 0x3A, 0x3B
VERSIONS = (0x03, 0x04, 0x14, 0x17)   # chip revisions seen in the wild; PARTNUM is always 0x00

MOD = {"2fsk": 0, "gfsk": 1, "ook": 3}
POWERS = (-30, -20, -15, -10, 0, 5, 7, 10)   # dBm, the PATABLE steps below
PA = {  # TI DN013 tables per band: one byte per entry of POWERS
    "315": (0x12, 0x0D, 0x1C, 0x34, 0x51, 0x85, 0xCB, 0xC2),
    "433": (0x12, 0x0E, 0x1D, 0x34, 0x60, 0x84, 0xC8, 0xC0),
    "868": (0x03, 0x0F, 0x1E, 0x27, 0x50, 0x81, 0xCB, 0xC2),
    "915": (0x03, 0x0E, 0x1E, 0x27, 0x8E, 0xCD, 0xC7, 0xC0),
}

# spidev ioctls (linux/spi/spidev.h): SPI_IOC_MESSAGE(1), SPI_IOC_WR_MODE, SPI_IOC_WR_MAX_SPEED_HZ
SPI_IOC_MESSAGE_1, SPI_IOC_WR_MODE, SPI_IOC_WR_MAX_SPEED_HZ = 0x40206B00, 0x40016B01, 0x40046B04


class SpiDev:
    """One /dev/spidevB.C: xfer(bytes) -> the bytes clocked back, chip select held for the whole transfer."""

    def __init__(self, path, mode=0, hz=4_000_000):
        self.fd, self.hz = os.open(path, os.O_RDWR), hz
        try:
            fcntl.ioctl(self.fd, SPI_IOC_WR_MODE, struct.pack("B", mode))
            fcntl.ioctl(self.fd, SPI_IOC_WR_MAX_SPEED_HZ, struct.pack("I", hz))
        except OSError:
            os.close(self.fd)
            raise

    def xfer(self, data):
        n = len(data)
        tx, rx = ctypes.create_string_buffer(bytes(data), n), ctypes.create_string_buffer(n)
        # struct spi_ioc_transfer: tx_buf, rx_buf, len, speed_hz, delay_usecs, bits_per_word, cs_change, tx/rx_nbits, word_delay, pad
        fcntl.ioctl(self.fd, SPI_IOC_MESSAGE_1,
                    struct.pack("=QQIIHBBBBBB", ctypes.addressof(tx), ctypes.addressof(rx), n, self.hz, 0, 8, 0, 0, 0, 0, 0))
        return rx.raw[:n]

    def close(self):
        os.close(self.fd)


# ---- pure math (unit tested) ----
def in_range(hz):
    return any(lo <= hz <= hi for lo, hi in RANGES)


def freq_word(hz):
    """FREQ2:FREQ1:FREQ0 for a carrier: f = FREQ * XOSC / 2^16."""
    if not in_range(hz):
        raise ValueError("%.3f MHz is outside the CC1101's 300-348, 387-464 and 779-928 MHz" % (hz / 1e6))
    return round(hz * 65536 / XOSC)


def drate(baud):
    """(DRATE_E, DRATE_M) for a data rate: R = (256 + M) * 2^E * XOSC / 2^28."""
    if not 600 <= baud <= 500_000:
        raise ValueError("data rate must be 600 to 500000 baud")
    e = 0
    while e < 15 and (256 + 255) * 2 ** e * XOSC / 2 ** 28 < baud:
        e += 1
    m = round(baud * 2 ** 28 / (XOSC * 2 ** e) - 256)
    if m > 255:
        e, m = e + 1, 0
    return e, max(0, m)


def drate_hz(e, m):
    return (256 + m) * 2 ** e * XOSC / 2 ** 28


def chanbw(hz):
    """(CHANBW_E, CHANBW_M, actual Hz): the narrowest receive filter at least hz wide (58 to 812 kHz)."""
    opts = sorted((XOSC / (8 * (4 + m) * 2 ** e), e, m) for e in range(4) for m in range(4))
    for bw, e, m in opts:
        if bw >= hz:
            return e, m, bw
    bw, e, m = opts[-1]
    return e, m, bw


def deviatn(hz):
    """DEVIATN byte for an FSK deviation: f = XOSC / 2^17 * (8 + M) * 2^E; the nearest one."""
    best = min(((abs(XOSC / 2 ** 17 * (8 + m) * 2 ** e - hz), e, m) for e in range(8) for m in range(8)))
    return best[1] << 4 | best[2]


def rssi_dbm(raw):
    """RSSI register (two's complement, 0.5 dB steps) in dBm; 74 dB is TI's offset at 433/868 MHz."""
    return (raw - 256 if raw >= 128 else raw) / 2 - 74


def band(hz):
    """The PATABLE column and the Cap's RF switch (sw0, sw1) for a frequency."""
    if hz <= 348e6:
        return "315", (0, 1)
    if hz <= 464e6:
        return "433", (1, 0)
    return ("868" if hz < 900e6 else "915"), (1, 1)


def pa(hz, dbm):
    """(PATABLE byte, dBm it gives): the highest step not above dbm."""
    steps = [i for i, p in enumerate(POWERS) if p <= dbm]
    if not steps:
        raise ValueError("power below %d dBm" % POWERS[0])
    return PA[band(hz)[0]][steps[-1]], POWERS[steps[-1]]


class CC1101:
    """Register-level access plus the few modes the Sub-GHz tools use; spi is anything with xfer(bytes) -> bytes."""

    def __init__(self, spi):
        self.spi = spi

    def strobe(self, s):
        return self.spi.xfer([s])[0]

    def write(self, reg, val):
        self.spi.xfer([reg, val])

    def write_burst(self, reg, data):
        self.spi.xfer([reg | 0x40] + list(data))

    def read(self, reg):
        return self.spi.xfer([reg | 0x80, 0])[1]

    def status(self, reg):
        return self.spi.xfer([reg | 0xC0, 0])[1]

    def read_burst(self, reg, n):
        return bytes(self.spi.xfer([reg | 0xC0] + [0] * n)[1:])

    def ident(self):
        return self.status(PARTNUM), self.status(VERSION)

    def present(self):
        part, ver = self.ident()
        return part == 0 and ver in VERSIONS

    def reset(self):
        self.strobe(SRES)
        time.sleep(0.002)

    def _count(self, reg):   # errata: RXBYTES/TXBYTES may be read mid-update; read until two reads agree
        a = self.status(reg)
        for _ in range(4):
            b = self.status(reg)
            if a == b:
                break
            a = b
        return a

    def rx_bytes(self):
        """(bytes in the RX FIFO, overflowed)"""
        v = self._count(RXBYTES)
        return v & 0x7F, bool(v & 0x80)

    def tx_bytes(self):
        """(bytes in the TX FIFO, underflowed)"""
        v = self._count(TXBYTES)
        return v & 0x7F, bool(v & 0x80)

    def rssi(self):
        return rssi_dbm(self.status(RSSI))

    def lqi(self):
        return self.status(LQI) & 0x7F

    def marcstate(self):
        return self.status(MARCSTATE) & 0x1F

    def set_freq(self, hz):
        w = freq_word(hz)
        self.write_burst(FREQ2, [(w >> 16) & 0xFF, (w >> 8) & 0xFF, w & 0xFF])

    def configure(self, freq_hz, mod="ook", baud=20000, bw_hz=200e3, dev_hz=20e3, packet=None, dbm=None):
        """Idle, then every register one mode needs. packet: None = raw (no preamble or sync, endless: the FIFO holds
        the demodulated samples, one bit per 1/baud), else {sync: 16-bit word, length: fixed bytes or None (variable),
        crc: bool, status: append RSSI/LQI}. dbm: the transmit power (PATABLE), None = receive only (PA off)."""
        self.strobe(SIDLE)
        bwe, bwm, _ = chanbw(bw_hz)
        de, dm = drate(baud)
        ook = mod == "ook"
        _, (_, sw1) = band(freq_hz)
        regs = {
            IOCFG2: 0x6F if sw1 else 0x2F,   # GDO2 held high/low: it is RF_SW1
            IOCFG0: 0x2E,   # GDO0 high-Z: it only reaches the UART's RX pin
            FIFOTHR: 0x47, FSCTRL1: 0x06, MCSM1: 0x3C, MCSM0: 0x18,   # stay in RX after a packet; calibrate on IDLE->RX/TX
            FOCCFG: 0x16, BSCFG: 0x6C, FREND1: 0x56, FREND0: 0x11 if ook else 0x10,
            AGCCTRL2: 0x03 if ook else 0x43, AGCCTRL1: 0x00 if ook else 0x40, AGCCTRL0: 0x91,
            FSCAL3: 0xE9, FSCAL2: 0x2A, FSCAL1: 0x00, FSCAL0: 0x1F, TEST2: 0x81, TEST1: 0x35, TEST0: 0x09,
            MDMCFG4: bwe << 6 | bwm << 4 | de, MDMCFG3: dm, MDMCFG1: 0x22, MDMCFG0: 0xF8,
            DEVIATN: 0 if ook else deviatn(dev_hz),
        }
        if packet is None:
            regs.update({MDMCFG2: (0x80 if ook else 0) | MOD[mod] << 4, PKTCTRL1: 0x00, PKTCTRL0: 0x02, PKTLEN: 0xFF})
        else:
            sync = packet.get("sync", 0xD391)
            fixed = packet.get("length")
            regs.update({MDMCFG2: (0x80 if ook else 0) | MOD[mod] << 4 | 0x02, SYNC1: sync >> 8 & 0xFF, SYNC0: sync & 0xFF,
                         PKTCTRL1: 0x04 if packet.get("status", True) else 0x00,
                         PKTCTRL0: (0x04 if packet.get("crc", True) else 0) | (0 if fixed else 1), PKTLEN: fixed or 61})
        for r, v in sorted(regs.items()):
            self.write(r, v)
        self.set_freq(freq_hz)
        if dbm is None:
            table = [0x00]
        else:
            b, _ = pa(freq_hz, dbm)
            table = [0x00, b] if ook else [b]
        self.write_burst(PATABLE, table)
        self.strobe(SFRX)
        self.strobe(SFTX)

    def rx(self):
        self.strobe(SIDLE)
        self.strobe(SFRX)
        self.strobe(SRX)

    def tx(self):
        self.strobe(STX)

    def idle(self):
        self.strobe(SIDLE)
        self.strobe(SFRX)
        self.strobe(SFTX)

    def read_fifo(self, n):
        return self.read_burst(FIFO, n) if n else b""

    def write_fifo(self, data):
        if data:
            self.write_burst(FIFO, data)

    def sleep(self):
        self.strobe(SIDLE)
        self.strobe(SPWD)
