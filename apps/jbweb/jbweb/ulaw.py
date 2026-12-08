"""G.711 mu-law <-> 16-bit little-endian PCM, by table lookup (audioop is gone in Python 3.13)."""
import array
import sys

BIAS, CLIP = 0x84, 32635


def _enc(s):
    sign = 0x80 if s < 0 else 0
    s = min(-s if s < 0 else s, CLIP) + BIAS
    exp = max(0, s.bit_length() - 8)   # segment: position of the top bit above bit 7
    mant = (s >> (exp + 3)) & 0x0F
    return ~(sign | exp << 4 | mant) & 0xFF


def _dec(u):
    u = ~u & 0xFF
    exp, mant = (u >> 4) & 7, u & 0x0F
    s = (((mant << 3) + BIAS) << exp) - BIAS
    return -s if u & 0x80 else s


# the encoder ignores the 2 low bits (mantissa starts at bit 3), so a 16384-entry table indexed by s >> 2 is exact
_ENC = bytes(_enc(((i << 2) - 32768)) for i in range(16384))
_DEC = array.array("h", (_dec(u) for u in range(256)))
_SWAP = sys.byteorder != "little"


def encode(pcm):
    if len(pcm) % 2:
        raise ValueError("PCM must be whole 16-bit samples")
    a = array.array("h", pcm)
    if _SWAP:
        a.byteswap()
    return bytes(_ENC[(s + 32768) >> 2] for s in a)


def decode(ul):
    a = array.array("h", (_DEC[u] for u in ul))
    if _SWAP:
        a.byteswap()
    return a.tobytes()
