#!/usr/bin/env python3
"""Stand-in for pw-record, pw-play and pactl in the intercom tests.

Every call appends its argv (one JSON list per line) to $FAKE_PW_LOG.
  pw-record: writes a ramp of s16le samples to stdout in 20 ms chunks until killed.
  pw-play:   copies stdin to $FAKE_PW_LOG.play (or .tone when it is a tone: no --target and short input).
  pactl:     `load-module ...` prints 536870916; `unload-module N` succeeds. FAKE_PACTL_FAIL=1 fails load;
           FAKE_PACTL_SLOW=<s> sleeps that long before loading. FAKE_PACTL_NOARGS=1 fails a load that has aec_args.
FAKE_PLAY_FAIL=1 makes pw-play exit 1 without reading. pw-play with a file (a soundboard clip) sleeps
$FAKE_CLIP_SLEEP s (default 0). pactl: `list short sinks` gives two outputs and the echo-cancel one, `get-default-sink`
the first, `set-default-sink` succeeds.
"""
import json
import os
import struct
import sys
import time

log = os.environ["FAKE_PW_LOG"]
role = os.path.basename(sys.argv[0])
with open(log, "a") as f:
    f.write(json.dumps([role] + sys.argv[1:]) + "\n")

if role == "pw-record":
    rate = int(sys.argv[sys.argv.index("--rate") + 1])
    n = rate // 50
    i = 0
    try:
        while True:
            sys.stdout.buffer.write(struct.pack("<%dh" % n, *((i + k) % 1000 for k in range(n))))
            sys.stdout.buffer.flush()
            i += n
            time.sleep(0.02)
    except (BrokenPipeError, KeyboardInterrupt):
        pass
elif role == "pw-play":
    if os.environ.get("FAKE_PLAY_FAIL") == "1":
        sys.exit(1)
    if sys.argv[-1] != "-":   # a file: a soundboard clip
        time.sleep(float(os.environ.get("FAKE_CLIP_SLEEP", "0")))
        sys.exit(0)
    kind = "play" if "--target" in sys.argv or "--latency" in sys.argv else "tone"
    with open(log + "." + kind, "ab") as f:
        while True:
            data = sys.stdin.buffer.read1(4096)
            if not data:
                break
            f.write(data)
            f.flush()
elif role == "pactl":
    if sys.argv[1:4] == ["list", "short", "sinks"]:
        for row in (("47", "alsa_output.platform-sound.analog-stereo", "SUSPENDED"), ("61", "bluez_output.AA_BB_CC_DD_EE_01.1", "IDLE"),
                    ("70", "jbw_ec_sink", "IDLE")):
            print("\t".join((row[0], row[1], "PipeWire", "s16le 2ch 48000Hz", row[2])))
    elif sys.argv[1] == "get-default-sink":
        print("alsa_output.platform-sound.analog-stereo")
    elif sys.argv[1] == "load-module":
        time.sleep(float(os.environ.get("FAKE_PACTL_SLOW", "0")))
        if os.environ.get("FAKE_PACTL_FAIL") == "1" or (
                os.environ.get("FAKE_PACTL_NOARGS") == "1" and any(a.startswith("aec_args=") for a in sys.argv)):
            sys.exit(1)
        print(536870916)
