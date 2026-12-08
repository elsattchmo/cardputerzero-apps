#!/usr/bin/env python3
"""Test double for rpicam-vid / rpicam-still (argv as in Task 0). Behaviour via env:
FAKE_BUSY=1 busy signature + exit 255; FAKE_DELAY=s before the first byte; FAKE_FRAMES=n exit 1 after n frames;
FAKE_STALL=n stop sending frames after n but keep logging to stderr (a hung camera);
FAKE_GRANDCHILD=path spawn a `sleep 60` into our process group and write its pid there;
FAKE_PAD=n add n zero bytes to each MJPEG frame (big frames fill socket buffers; 0xAA bytes in H.264 slices).
--codec h264: Annex-B, one access unit per frame: SPS+PPS+IDR every --intra frames (the first too), else a P slice;
each slice is "\x88f<n> " + pad (0x88: first_mb_in_slice 0)."""
import os
import subprocess
import sys
import time

args = sys.argv[1:]


def opt(name, default):
    return args[args.index(name) + 1] if name in args else default


if os.environ.get("FAKE_GRANDCHILD"):
    g = subprocess.Popen(["sleep", "60"])
    with open(os.environ["FAKE_GRANDCHILD"], "w") as f:
        f.write(str(g.pid))
time.sleep(float(os.environ.get("FAKE_DELAY", "0")))
if os.environ.get("FAKE_BUSY"):
    sys.stderr.write("ERROR: *** failed to acquire camera /base/soc/i2c0mux/i2c@1/imx219@10 ***\n"
                     "Pipeline handler in use by another process\n")
    sys.exit(255)
out = sys.stdout.buffer
if "-t" in args and opt("-t", "0") != "0":  # rpicam-still -t 1: one JPEG and exit
    out.write(b"\xff\xd8still " + " ".join(args).encode() + b"\xff\xd9")
    sys.exit(0)
codec = opt("--codec", "mjpeg")
yuv = codec == "yuv420"
intra = int(opt("--intra", "0") or 0)
period = 1 / float(opt("--framerate", "30"))
limit = int(os.environ.get("FAKE_FRAMES", "0"))
stall = int(os.environ.get("FAKE_STALL", "0"))
pad = bytes(int(os.environ.get("FAKE_PAD", "0")))
SC = b"\x00\x00\x00\x01"


def h264(i):
    body = b"\x88f%d " % i + b"\xaa" * len(pad)
    if intra and (i - 1) % intra == 0:
        return SC + b"\x67sps" + SC + b"\x68pps" + SC + b"\x65" + body
    return SC + b"\x41" + body


i = 0
while not limit or i < limit:
    i += 1
    if not stall or i <= stall:
        out.write(bytes([i % 256]) * 28800 if yuv else h264(i) if codec == "h264"
                  else b"\xff\xd8frame%d " % i + pad + b"\xff\xd9")
        out.flush()
    sys.stderr.write("#%d (%.2f fps)\n" % (i, 1 / period))  # rpicam logs every frame; manager must drain it
    sys.stderr.flush()
    time.sleep(period)
sys.exit(1)
