"""Fragmented MP4 for Media Source Extensions: one H.264 track, an init segment, then one moof+mdat per access unit.

Pure functions, stdlib only. Input is the camera's Annex-B access units; samples are AVCC (4-byte lengths) without
AUD/SPS/PPS, which live in the init segment's avcC. Times are on TIMESCALE (90 kHz)."""
import struct

TIMESCALE = 90000
KEY_FLAGS = 0x02000000    # sample_depends_on 2: an IDR
DELTA_FLAGS = 0x01010000  # sample_depends_on 1, sample_is_non_sync_sample
_DROP = (7, 8, 9)         # SPS, PPS, AUD: not samples
_MATRIX = struct.pack(">9I", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)


def box(kind, *parts):
    body = b"".join(parts)
    return struct.pack(">I4s", 8 + len(body), kind) + body


def full(kind, version, flags, *parts):
    return box(kind, struct.pack(">I", version << 24 | flags), *parts)


def nals(au):
    """Annex-B access unit -> its NAL units (start codes and trailing zero bytes removed)."""
    out, i = [], au.find(b"\x00\x00\x01")
    while i >= 0:
        j = au.find(b"\x00\x00\x01", i + 3)
        n = au[i + 3:j if j >= 0 else len(au)].rstrip(b"\x00")
        if n:
            out.append(n)
        i = j
    return out


def params(au):
    """(sps, pps) of an access unit, either None when it carries none."""
    sps = pps = None
    for n in nals(au):
        t = n[0] & 0x1F
        sps = n if t == 7 and sps is None else sps
        pps = n if t == 8 and pps is None else pps
    return sps, pps


def sample(au):
    """Annex-B access unit -> AVCC sample: each kept NAL prefixed with its 4-byte length."""
    return b"".join(struct.pack(">I", len(n)) + n for n in nals(au) if n[0] & 0x1F not in _DROP)


def avcc(sps, pps):
    return box(b"avcC", bytes([1, sps[1], sps[2], sps[3], 0xFF, 0xE1]), struct.pack(">H", len(sps)), sps,
               b"\x01", struct.pack(">H", len(pps)), pps)


def init_segment(sps, pps, width, height, timescale=TIMESCALE):
    """ftyp + moov for one video track (id 1) whose samples all come in fragments."""
    ftyp = box(b"ftyp", b"isom", struct.pack(">I", 0x200), b"isomiso6avc1mp41")
    mvhd = full(b"mvhd", 0, 0, struct.pack(">IIIIIH10x", 0, 0, 1000, 0, 0x10000, 0x100), _MATRIX, bytes(24),
                struct.pack(">I", 2))
    tkhd = full(b"tkhd", 0, 3, struct.pack(">IIIII8xHHHH", 0, 0, 1, 0, 0, 0, 0, 0, 0), _MATRIX,
                struct.pack(">II", width << 16, height << 16))
    mdhd = full(b"mdhd", 0, 0, struct.pack(">IIIIHH", 0, 0, timescale, 0, 0x55C4, 0))  # language "und"
    hdlr = full(b"hdlr", 0, 0, struct.pack(">I4s12x", 0, b"vide"), b"VideoHandler\x00")
    avc1 = box(b"avc1", struct.pack(">6xHHH12xHHIII", 1, 0, 0, width, height, 0x480000, 0x480000, 0),
               struct.pack(">H32sHh", 1, b"", 0x18, -1), avcc(sps, pps))
    stbl = box(b"stbl", full(b"stsd", 0, 0, struct.pack(">I", 1), avc1),
               full(b"stts", 0, 0, bytes(4)), full(b"stsc", 0, 0, bytes(4)),
               full(b"stsz", 0, 0, bytes(8)), full(b"stco", 0, 0, bytes(4)))
    minf = box(b"minf", full(b"vmhd", 0, 1, bytes(8)),
               box(b"dinf", full(b"dref", 0, 0, struct.pack(">I", 1), full(b"url ", 0, 1))), stbl)
    trak = box(b"trak", tkhd, box(b"mdia", mdhd, hdlr, minf))
    mvex = box(b"mvex", full(b"trex", 0, 0, struct.pack(">IIIII", 1, 1, 0, 0, 0)))
    return ftyp + box(b"moov", mvhd, trak, mvex)


def fragment(seq, dts, duration, key, data):
    """moof + mdat holding one sample (data: AVCC) decoded at dts for duration, both in the init's timescale."""
    def moof(offset):
        trun = full(b"trun", 0, 0x701, struct.pack(">IiIII", 1, offset, duration, len(data),
                                                   KEY_FLAGS if key else DELTA_FLAGS))
        traf = box(b"traf", full(b"tfhd", 0, 0x20000, struct.pack(">I", 1)),  # default-base-is-moof
                   full(b"tfdt", 1, 0, struct.pack(">Q", dts)), trun)
        return box(b"moof", full(b"mfhd", 0, 0, struct.pack(">I", seq)), traf)
    m = moof(0)
    return moof(len(m) + 8) + box(b"mdat", data)  # data_offset: from the moof's start to the sample in mdat
