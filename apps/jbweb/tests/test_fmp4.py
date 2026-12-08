import os
import shutil
import struct
import subprocess
import tempfile
import unittest

from jbweb.cam import fmp4
from jbweb.cam.manager import split_aus

# from the device's encoder: rpicam-vid --codec h264 --profile baseline --level 4.1, 640x360
SPS = bytes.fromhex("2742802995a0280bfe58400000030040000005393000098960001dcd7bdee01e244d40")
PPS = bytes.fromhex("28ce010f20")
SC = b"\x00\x00\x00\x01"
KEY_AU = SC + b"\x09\xf0" + SC + SPS + SC + PPS + b"\x00\x00\x01\x25\x88\x80\x4f" + b"\x00\x00"

CONTAINERS = {b"moov": 0, b"trak": 0, b"mdia": 0, b"minf": 0, b"dinf": 0, b"stbl": 0, b"mvex": 0, b"moof": 0,
              b"traf": 0, b"stsd": 8, b"dref": 8, b"avc1": 78}  # where the child boxes start in the payload


def parse(b):
    """[(type, payload, children)]; asserts every size is exact and nothing is left over."""
    out, i = [], 0
    while i < len(b):
        assert len(b) - i >= 8, "short box header"
        n, kind = struct.unpack(">I4s", b[i:i + 8])
        assert 8 <= n <= len(b) - i, (kind, n, len(b) - i)
        body = b[i + 8:i + n]
        kids = parse(body[CONTAINERS[kind]:]) if kind in CONTAINERS else []
        out.append((kind, body, kids))
        i += n
    return out


def find(tree, path):
    head, _, rest = path.partition("/")
    for kind, body, kids in tree:
        if kind == head.encode():
            return find(kids, rest) if rest else (body, kids)
    raise AssertionError("no " + path)


def shape(tree):
    return [(k.decode(), shape(c)) if c else k.decode() for k, _, c in tree]


class NalTest(unittest.TestCase):
    def test_split_and_samples(self):
        self.assertEqual(fmp4.nals(KEY_AU), [b"\x09\xf0", SPS, PPS, b"\x25\x88\x80\x4f"])
        self.assertEqual(fmp4.params(KEY_AU), (SPS, PPS))
        self.assertEqual(fmp4.params(SC + b"\x21\x9a"), (None, None))
        # AUD, SPS and PPS are not samples; 4-byte big-endian lengths
        self.assertEqual(fmp4.sample(KEY_AU), b"\x00\x00\x00\x04\x25\x88\x80\x4f")
        self.assertEqual(fmp4.sample(SC + b"\x21\x9a" + b"\x00\x00\x01\x21\x9b"),
                         b"\x00\x00\x00\x02\x21\x9a\x00\x00\x00\x02\x21\x9b")


class InitTest(unittest.TestCase):
    def test_boxes_and_avcc(self):
        seg = fmp4.init_segment(SPS, PPS, 640, 360)
        tree = parse(seg)
        self.assertEqual(shape(tree), ["ftyp", ("moov", ["mvhd", ("trak", ["tkhd", ("mdia", ["mdhd", "hdlr", ("minf", [
            "vmhd", ("dinf", [("dref", ["url "])]), ("stbl", [("stsd", [("avc1", ["avcC"])]), "stts", "stsc", "stsz",
                                                              "stco"])])])]), ("mvex", ["trex"])])])
        ftyp, _ = find(tree, "ftyp")
        self.assertEqual(ftyp[:4], b"isom")
        self.assertEqual(len(find(tree, "moov/mvhd")[0]), 100)
        tkhd = find(tree, "moov/trak/tkhd")[0]
        self.assertEqual((len(tkhd), tkhd[:4], struct.unpack(">I", tkhd[12:16])[0]), (84, b"\x00\x00\x00\x03", 1))
        self.assertEqual(struct.unpack(">II", tkhd[-8:]), (640 << 16, 360 << 16))
        mdhd = find(tree, "moov/trak/mdia/mdhd")[0]
        self.assertEqual(struct.unpack(">I", mdhd[12:16])[0], 90000)
        self.assertEqual(find(tree, "moov/trak/mdia/hdlr")[0][8:12], b"vide")
        stsd = find(tree, "moov/trak/mdia/minf/stbl/stsd")[0]
        self.assertEqual(struct.unpack(">I", stsd[4:8])[0], 1)
        avc1 = find(tree, "moov/trak/mdia/minf/stbl/stsd/avc1")[0]
        self.assertEqual(struct.unpack(">H", avc1[6:8])[0], 1)  # data_reference_index
        self.assertEqual(struct.unpack(">HH", avc1[24:28]), (640, 360))
        self.assertEqual(struct.unpack(">Hh", avc1[74:78]), (0x18, -1))
        c = find(tree, "moov/trak/mdia/minf/stbl/stsd/avc1/avcC")[0]
        self.assertEqual(c[:6], bytes([1, 0x42, 0x80, 0x29, 0xFF, 0xE1]))  # avc1.428029, 4-byte lengths, one SPS
        n = struct.unpack(">H", c[6:8])[0]
        self.assertEqual(c[8:8 + n], SPS)
        rest = c[8 + n:]
        self.assertEqual((rest[0], struct.unpack(">H", rest[1:3])[0], rest[3:]), (1, len(PPS), PPS))
        self.assertEqual(find(tree, "moov/mvex/trex")[0], struct.pack(">IIIIII", 0, 1, 1, 0, 0, 0))


class FragmentTest(unittest.TestCase):
    def check(self, seq, dts, key):
        data = fmp4.sample(KEY_AU if key else SC + b"\x21\x9a\x00\x01")
        frag = fmp4.fragment(seq, dts, 9000, key, data)
        tree = parse(frag)
        self.assertEqual(shape(tree), [("moof", ["mfhd", ("traf", ["tfhd", "tfdt", "trun"])]), "mdat"])
        self.assertEqual(find(tree, "moof/mfhd")[0], struct.pack(">II", 0, seq))
        self.assertEqual(find(tree, "moof/traf/tfhd")[0], struct.pack(">II", 0x20000, 1))
        tfdt = find(tree, "moof/traf/tfdt")[0]
        self.assertEqual((tfdt[0], struct.unpack(">Q", tfdt[4:])[0]), (1, dts))
        flags, count, off, dur, size, sflags = struct.unpack(">IIiIII", find(tree, "moof/traf/trun")[0])
        self.assertEqual((flags, count, dur, size), (0x701, 1, 9000, len(data)))
        self.assertEqual(sflags, 0x02000000 if key else 0x01010000)
        self.assertEqual(frag[off:off + size], data)  # data_offset counts from the moof (default-base-is-moof)
        self.assertEqual(find(tree, "mdat")[0], data)

    def test_key_and_delta(self):
        self.check(1, 0, True)
        self.check(2, 9000, False)
        self.check(70000, 2 ** 33, False)  # past 32 bits: tfdt is version 1


class RealStreamTest(unittest.TestCase):
    """JBW_H264_SAMPLE=<rpicam-vid capture>: mux it to an .mp4 (and let ffprobe read it, when installed)."""
    def test_mux_capture(self):
        path = os.environ.get("JBW_H264_SAMPLE")
        if not path:
            self.skipTest("JBW_H264_SAMPLE not set")
        with open(path, "rb") as f:
            buf = bytearray(f.read())
        aus = split_aus(buf)
        self.assertGreater(len(aus), 10)
        self.assertTrue(aus[0][0])
        sps, pps = fmp4.params(aus[0][1])
        self.assertEqual(sps[:4], bytes.fromhex("27428029"))
        out = [fmp4.init_segment(sps, pps, 640, 360)]
        out += [fmp4.fragment(i + 1, i * 9000, 9000, k, fmp4.sample(a)) for i, (k, a) in enumerate(aus)]
        mp4 = b"".join(out)
        tree = parse(mp4)
        self.assertEqual(sum(k == b"moof" for k, _, _ in tree), len(aus))
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            return
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "cap.mp4")
            with open(p, "wb") as f:
                f.write(mp4)
            r = subprocess.run([ffprobe, "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                                "stream=codec_name,width,height,nb_read_frames", "-of", "csv=p=0", p],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.strip(), "h264,640,360,%d" % len(aus), r.stderr)
