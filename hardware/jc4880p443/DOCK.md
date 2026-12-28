# P4 compact dock and GPIO bring-up

Working design for JC4880P443C_I_W. No board measurements yet. Keep CN4 empty throughout.

## CN2 data cable

### Bench results on 15 December 2026

The CP0 and JC4880P443 exchanged display data and ten GPIO readings at
1.5 Mbaud with firmware 1.3.3. P4 Auto preferred USB bulk. With the
JumpBox hotspot running, a test service simulated cable loss and return
while maintaining power. Actual traffic went from USB to CN2 to Wi-Fi
and back through CN2 to USB. The hotspot was switched off afterwards.

On CYD Screen 0.33.0, the 45-second Auto pattern finished at 10.7 player
FPS with 408 drops out of 900 source frames. Playback resumed across
two interruptions. A 512-byte pacing trial gave only 4.7 FPS and was
discarded. A partial UART packet on 1.3.3 can block subsequent small
commands. The 0.33.1 player uses bounded, CRC-checked PING packets to
finish a truncated packet and recover without rebooting the display.

The 1.3.4 app compiled, but transfers over USB disconnected before
OTA_END, including with a replacement cable. The board stayed on 1.3.3.
The 2, 2.5 and 3 Mbaud settings need a separate hardware trial. Capture
the board's reset reason before another update attempt.

### Connection settings

For CYD Screen 0.33.1 and P4 1.3.3 or newer, use **P4 CN2 data only** on the
CP0. This is the same p4_uart profile starting at 1.5 Mbaud, 8N1. The P4 routes
the UART through CN2 with CONFIG_P4_GROVE_UART=y, CONFIG_P4_GROVE_CN2=y
and CONFIG_P4_JP1_INPUTS=y. Use the USB Serial/JTAG console. Firmware
startup may produce serial noise before the application starts. The link
requires a valid CRC-framed HELLO and PING. No UART firmware updates.

Use a Grove HY2.0-4P lead and an MX1.25-4P mating plug on socket 7,
directly below the USB sockets in the manufacturer photo. Connector
contact numbers refer to the [V1.0 schematic](https://github.com/wegi1/ESP32P4-JC4880P443C-I-W/blob/main/5-Schematic/JC4880P443_V1.0.pdf).
The [CP0 Grove pinout](https://docs.m5stack.com/en/CardputerZero)
gives the standard colours. Check continuity and pin numbering on the
actual lead, since the mating face and wire entry views are mirrored.

| CN2 contact | P4 function | CP0 side Grove |
| --- | --- | --- |
| 1 | VIN | Empty. Remove and insulate Grove red separately. |
| 2 | GPIO37 TX | White, G15 RX |
| 3 | GPIO38 RX | Yellow, G14 TX |
| 4 | GND | Black, GND |

Keep the existing P4 supply. Verify compatible UART logic levels with
the boards separate before fitting the cable with both powered down.
Avoid driving a powered-off board. Confirm CN2-4 has continuity to ground.
Do not use the RS485 or UART1 socket. Do not connect the old JP1 lead.
The new build returns GPIO30 and GPIO31 to the ten-input JP1 monitor.

First verify the version and ten input rows over USB or Wi-Fi. Then
select the CN2 setup on the CP0. Look for link=grove, baud=1500000,
fw=1.3.3 or newer and errors=0. Confirm touch in both directions and a full
redraw. Return to Own power + Wi-Fi on the CP0 to restore wireless.
The physical link and throughput still require a cable test.

## Earlier JP1 UART cable (1.3.1 only)

0.32.0 adds **P4 Grove data only** to Connection > Setup. The matching
1.3.1 test application requires CONFIG_P4_GROVE_UART=y and
CONFIG_P4_JP1_INPUTS=y with CONFIG_P4_SPI_VIDEO off. Standard builds
leave the header untouched. The UART build enables TX at boot. Clear
JP1 before flashing. Only update the P4 app over USB with stable power.
Keep the C6, partition table and bootloader in place.

The side port carries UART2 traffic at the P4 end. The CP0 uses
/dev/serial0 at 1,500,000 baud, 8N1, with CRC and one packet in flight.
The theoretical ceiling is 150,000 bytes/s before overhead, so a
15,000-byte picture would top out at 10 fps before processing and ACKs.
Use Wi-Fi for faster video. No HAT, EXT or SPI configuration is needed.

### Cable proposal, pending electrical verification

Confirm actual connector orientation against the square JP1 pin 1 and
the schematic for the exact board. Check the idle TX levels on both
devices separately and verify compatible 3.3 V logic before connecting.
Do not rely on cable colours alone. If levels are uncertain, stop.
Power both boards down and disconnect power before fitting or changing
the lead. Avoid driving an unpowered board. Use a short cable with
independent, regulated USB power to the P4 and CN4 empty.

| CP0 side HY2.0 | P4 JP1 contact | Role |
| --- | --- | --- |
| GND (black) | 6 | common reference |
| G14 TX (yellow) | 12, GPIO30 RX | picture and commands |
| G15 RX (white) | 10, GPIO31 TX | ACKs and touch |
| 5V (red) | no connection | remove from lead and insulate |

The CP0 [port specification](https://docs.m5stack.com/en/CardputerZero)
limits the output to below 500 mA. Keep the power conductor physically
out of this cable even when the software switch reads off. Do not feed
the 5V header, battery socket or UART signals from it.

### Bring-up

1. First verify Wi-Fi with the new receiver. Advanced > GPIO polls only
   while open. Each row shows a connector contact, SoC number and logic
   level. With no accessories attached the eight weak pull-ups should
   read HIGH. The app socket command {"cmd":"jp1"} returns the same rows.
   GPIO30 and 31 are reserved. No GPIO writes are implemented.
2. After electrical verification, fit the unpowered data cable as above.
   Start both boards. On CP0 select **P4 Grove data only**. Avoid both
   legacy Grove choices, which enable 5 V. Verify link=grove,
   baud=1500000, panel=JC4880P443, errors=0 and Grove power off.
3. Check touch navigation, idle wake and a low-bandwidth video profile.
   Record delivered FPS and errors. Select Own power + Wi-Fi on the CP0
   to restore wireless if the link fails. This is a manual test mode.

## Wireless video queue, 0.30.2 and P4 1.3.0

On the 800x480 P4, the player appends a single byte with value 30 to
the existing five-byte cydproto VIEW for 30 FPS Wi-Fi video. Legacy
VIEW packets and other transports keep immediate presentation. The
queue allocates four RGB565 slots in PSRAM during playback (3,072,000
bytes). A failed allocation leaves the receiver on the direct path.

Each complete JPEG keeps its own view geometry, including the expanded
480x288 canvas. Presentation starts 100 ms after the first decoded
frame. An independent task advances the clock in thirds of a microsecond,
discards the oldest queued picture when full, and holds the panel if
empty. The first new picture after an extended pause primes it again.
Switching out of video, losing the link and handing off to a cast cancel
queued pictures. The receiver does not offset CP0 audio.

The P4 log reports consecutive blocks of up to 200 draws. Span measures
first to last completion. Delay is mean milliseconds from decoded canvas
to completed panel write, including queue time. Peak is maximum delay.
Max is the longest gap between writes. Over50 counts intervals of 51 ms
or more after truncating to whole milliseconds. Drop counts full-queue
evictions. Player drops are counted separately. Initial blocks can
include FFmpeg startup, including a gap after the first black frame.

### Native resolution with a frame rate cap

In CYD Screen Picture settings, set P4 video to Sharp and P4 video FPS
to 20 (0.30.3+), 30, 45 or 60. Select Full in Video and start playback. Sharp fixes
the JPEG canvas at 800x480. If the link falls behind the player skips
frames while preserving resolution. Half explicitly requests 400x240.
The FPS choice targets the output rate and cannot guarantee delivery.
Wi-Fi at 30 FPS also enables the P4 clock with firmware 1.3.0.
Restart playback after changing a fixed profile or rate.

Two Sharp runs used quality 50 and 40-second windows at 800x480 with
firmware 1.3.0. At 30 FPS the installed 0.30.2 player averaged 18.73 FPS
with 453 source drops. At 20 FPS the staged 0.30.3 player averaged 19.78
with 10 drops. All eight samples per run retained 800x480. The 20 FPS
run used immediate presentation. Four P4 blocks of 200 updates took
10478, 9997, 10002 and 10003 ms with a maximum interval of 335 ms.
Both the rate and the presentation path changed between runs.

### Direct Wi-Fi results on 15 December 2026

The staged 0.30.2 player ran the Full test pattern with overlay. Each
player window lasted about 60 seconds. The receiver statistics exclude
the first 200 updates of each clip, which included initial gaps of 5.26,
2.20 and 4.00 seconds respectively. The remaining windows cover different
frame counts from the player. Max gap measures completed P4 screen writes.

| Profile | JPEG quality | Player FPS | P4 updates/s | Over 50 ms | Max gap | Mean decode-to-write delay |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Performance 30 | 50 | 29.11 | 29.49 | 16 of 1547 | 368 ms | 104 ms |
| Auto 30 | 75 | 29.02 | 29.01 | 29 of 1602 | 174 ms | 100 ms |
| Performance 30 repeat | 50 | 29.66 | 29.60 | 13 of 1695 | 237 ms | 113 ms |

No reported link or JPEG hardware failures. Four consecutive 200-frame
blocks in the repeat had no interval over 50 ms. A few longer gaps
persisted, including one longer than the 153 ms peak in the earlier
unbuffered test. The queue is useful for short bursts of jitter. It
cannot cover sustained gaps in delivery or compensate for audio sync.

Run the deterministic clock test in the firmware folder with

```sh
cc -Wall -Wextra -Werror -fsanitize=undefined test/pace_test.c -o /tmp/test-pace
/tmp/test-pace
```

## CYD Screen 0.30.1 pacing tests, 15 December 2026

The CP0 service and hardware JPEG library matched the installed 0.30.1
package. Its test pattern includes the player timing overlay. The P4 logs
elapsed milliseconds and the longest interval for groups of 200 completed
canvas updates. These timings exclude physical LCD scanout. Blocks that
cross clip boundaries can include idle periods. A 30 FPS source alternates
33 and 34 ms even when perfectly paced, so over33 counts alone cannot
identify stutters.

Firmware 1.2.9 stops partial network reads consuming display intervals,
skips the quiet wait after a whole JPEG and requests Wi-Fi power save off
during bulk traffic. The C6 task restores the prior mode on idle traffic
or disconnect. These changes apply to the P4 application only. The
0.30.1 installer still bundles 1.2.8.

Direct Wi-Fi, Full pattern, hardware JPEG, measured after warm-up.
Rates below are player FPS. Link conditions varied across runs.

| Firmware | Profile | Target | JPEG quality | Seconds | FPS | Dropped |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1.2.8 | Auto | 45 | 75 | 60 | 39.07 | 372 |
| 1.2.8 | Performance | 30 | 75 | 40 | 27.71 | 93 |
| 1.2.8 | Auto | 30 | 75 | 40 | 14.13 | 635 |
| 1.2.9 | Performance | 30 | 75 | 40 | 17.46 | 503 |
| 1.2.9 | Smooth | 30 | 75 | 40 | 28.25 | 70 |
| 1.2.9 | Auto | 30 | 75 | 40 | 29.45 | 27 |
| 1.2.9 | Performance | 30 | 50 | 60 | 29.80 | 12 |
| 1.2.9 | Auto | 45 | 75 | 60 | 43.12 | 114 |

The final two clips shared one direct TCP connection without link or
encoder errors. Nine 200-update blocks at fixed 30 averaged 28.70 P4
updates/s with a worst gap of 153 ms. Twelve blocks at Auto 45 averaged
38.87 updates/s with a worst gap of 141 ms. Block boundaries differ
from the player sampling window. Auto switched from 480x288 to 400x240
early in the clip. Gaps persisted at a fixed size. No physical LCD
scanout measurement was made. A future pacing test should timestamp
receive, decode and presentation separately before adding buffering.

The first 1.2.9 Performance run lost and recovered the link. The fixed
resolution excludes profile switching as the only cause of interruptions.
The Auto 30 run stayed at 640x384 at all eight samples. Its complete
in-playback P4 blocks still included a gap of 291 ms.

## CYD Screen 0.30.0 wireless retest, 15 December 2026

The CP0 hotspot served the P4 directly over ap0. The HAT stayed fitted.
USB supplied power and diagnostics. Firmware 1.2.7 reported 480x288
expanding to 800x480 at (0,0). The previous view was 780x468 at (10,6).
The P4 expands 3 pixels into 5 on each axis before 1:1 rotation.
Run the standalone pixel test from firmware with

```sh
cc -Wall -Wextra -Werror -fsanitize=address,undefined -Imain test/smooth_test.c -o /tmp/test-smooth
/tmp/test-smooth
```

CYD Screen Full video used an 800x480 FFmpeg testsrc2 pattern, JPEG quality
75 and the CM0 hardware encoder. Fixed modes scale in FFmpeg. Auto fits the
decoded YUV frame to the selected JPEG size in the reader thread. Rates
below count source frames and frames read by the player after warm-up.
They do not measure physical panel refresh. Auto sizes are endpoint samples.

| Mode | Target FPS | JPEG | Source FPS | Playback FPS | Seconds |
| --- | ---: | --- | ---: | ---: | ---: |
| Sharp | 60 | 800x480 | 59.8 | 29.8 | 9 |
| Balanced | 60 | 640x384 | 60.1 | 42.0 | 9 |
| Smooth | 60 | 480x288 | 60.0 | 41.1 | 14 |
| Performance | 60 | 400x240 | 60.0 | 54.5 | 14 |
| Auto | 60 | 400x240 | 53.6 | 47.2 | 14 |
| Auto | 45 | 400x240 | 45.3 | 41.5 | 14 |

Sharp and Balanced used the first build, before the Auto reader change.
The first Smooth and Performance samples were 41.4 and 53.0 FPS.
The final run logged 2,976 hardware JPEG frames, zero encoder failures
and zero link errors. The service returned to the saved Auto 45 settings.
Source throughput limited Auto 60. Recheck with representative media
before assuming a gain over the previous Auto implementation.

## Initial video bench, 15 December 2026

The HAT occupies EXT. Leave the HAT, mux, EXT rail and installed firmware alone.
SPI is an opt-in experiment. No SPI clocks, throughput or physical pin assignments
have been verified. USB is the working baseline.

The live cp0 exposes bcm2835-codec-encode_image at /dev/video31. It accepts RGBP
and returns baseline JPEG. The bench sender uses persistent V4L2 MMAP buffers and
the existing cydproto JPEG command. Normal cydscreen service behaviour is unchanged.
From apps/cydscreen/host on the Cardputer, build and run an encoder-only check with

```sh
gcc -Wall -Wextra -Werror -O3 -shared -fPIC -o p4jpeg.so p4jpeg.c
python3 p4spi.py --count 120 --dump bars.jpg
```

For live display tests the sender needs exclusive use of the display. Pause the
user service for the test and restore it on exit. Only use this if it is already active.

```sh
(
  set -e
  systemctl --user is-active --quiet cydscreen
  trap 'systemctl --user start cydscreen' EXIT
  systemctl --user stop cydscreen
  timeout 15 python3 p4spi.py --usb --count 90
)
```

Use --source lcd for the padded 320×170 mirror or --source - for 800×480 RGB565LE
stdin. The default is moving bars. Quality defaults to 75. Images above 65531
bytes fall back to separately encoded software JPEG bands. --window 1 overlaps
encoding with the previous frame's acknowledgement. No application install required.

| Trial on P4 1.2.4 | Result |
|---|---|
| Encoder only, moving bars | 5.79 ms per 800×480 frame, 9424 bytes average |
| USB CDC, bars, 50 frames per window | 25.3 ACK/s at each of 1, 2 and 3 in flight |
| USB CDC, repeated FFmpeg testsrc2 frame, window 2 | 24.8 ACK/s, 26188 bytes per frame |
| USB bulk, bars | 7.5 ACK/s. Larger-frame follow-up timed out |
| USB CDC, LCD mirror, initial test | 89.8 ACK/s at padded 320×176 |

These count decoded requests. Display refresh, dropped panel frames and motion-to-glass
latency need separate measurement. Keep the existing raw USB service as the default.

### Direct Wi-Fi bench, 15 December 2026

P4 1.2.4 joined the Cardputer's own 2.4 GHz JumpBox hotspot. The TCP link ran
from 10.77.0.1 to 10.77.0.159 on ap0, signal about −34 dBm. USB remained attached
for power with the display service paused. Tailscale was off. The bench uses the
existing pairing through Service.open_wifi and has no USB fallback in Wi-Fi mode.

Each run repeatedly encoded 30 cached FFmpeg testsrc2 frames in RGB565 at quality 75.
Resizing took place before timing. The P4 scaled smaller JPEGs with VIEW. Timings
include V4L2 encoding, transmission and the last JPEG ACK. They exclude source
generation and resizing on cp0, and cannot measure distinct panel refreshes.

| Source | Outstanding packets | Frames | ACK/s | Encode ms | Mean JPEG bytes |
|---|---:|---:|---:|---:|---:|
| 800×480 | 2 | 360 | 21.97 | 6.23 | 26687 |
| 640×384 | 3 | 180 | 31.33 | 4.26 | 17577 |
| 640×384 repeat | 3 | 600 | 30.87 | 4.25 | 17577 |
| 480×288 | 3 | 180 | 49.11 | 3.05 | 11492 |
| 400×240 | 3 | 180 | 63.84 | 2.42 | 9920 |

The live LCD mirror, 320×170 padded to 320×176, reached 98.95 ACK/s over 300
samples averaging 1697 bytes. It can send identical frames, so this result is a
throughput check only. Use 640×384 at window 3 for the next 30 fps video tests.

The first wireless attempt reset during a JPEG wait. Subsequent independent trials
completed. At 800×480, short runs at windows 1, 2 and 4 gave 17.97, 22.18 and
22.08 ACK/s. Quality 60 and 85 gave 22.61 and 20.84 ACK/s at window 4.

With the P4 paired and joined, run bash p4-wifi-bench.sh alongside the sender,
compiled helper and host modules on cp0. This pauses and restores the display service.
For scaled input use --wifi --size 640x384 --repeat-raw clip.rgb --window 3
with up to 32 pre-scaled RGB565LE frames, or --wifi --source lcd for live mirroring.
### Integrated service test, CYD Screen 0.28.0

The Cardputer and P4 were close together. The P4 used the onboard antenna with no
external lead. The test used the paired hotspot directly, about −34 dBm, and P4
firmware 1.2.4. USB supplied power. The host ran the integrated CYD Screen service
in Apps mode with Setup set to Wi-Fi, and played the built-in 30 fps test pattern
at full size and JPEG quality 75. No pre-scaled input files were used.

After startup each mode had three seconds to settle. For the next five seconds
the rate was calculated from source frames produced minus frames dropped by the
player, divided by elapsed time. These are application rates, not panel measurements.

| P4 Wi-Fi video | Encoded size | Application fps | Dropped in 5 s |
|---|---|---:|---:|
| Sharp | 800×480 | 20.6 | 48 |
| Balanced | 640×384 | 27.2 | 12 |
| Smooth | 480×288 | 28.7 | 6 |
| Performance | 400×240 | 28.6 | 8 |
| Auto | 640×384 during motion | 28.2 | 9 |

Auto returned to native detail after playback. The test recorded 1,071 hardware
encodes by then, no hardware failures and no link recoveries. The 30 fps source
caps these numbers. Earlier cached-input results measure a different workload.
For an antenna comparison repeat at the same distance, orientation, quality and
hotspot channel, then repeat at the intended working distance.

### Installed CYD Screen 0.28.0, 15 December 2026

Repeated the same pattern and timing with the installed service. The first
switch from USB failed while asleep. Wait for a live USB link before selecting
Wi-Fi. The active TCP connection ran from 10.77.0.1 on ap0 to 10.77.0.159
port 23456. Signal ranged from −35 to −33 dBm during the samples.

| Mode | Encoded size | Application fps | Dropped in 5 s |
|---|---|---:|---:|
| Sharp | 800×480 | 21.4 | 43 |
| Balanced | 640×384 | 28.6 | 7 |
| Smooth | 480×288 | 30.0 | 0 |
| Performance | 400×240 | 29.2 | 4 |
| Auto | 640×384 during motion | 28.8 | 6 |

Auto returned to native detail at idle. The service reported 1,122 hardware
encodes, zero encoder failures and zero link errors. USB and Auto were restored.

### Onboard antenna, 60 fps source, 15 December 2026

A temporary copy of 0.28.0 raised both FFmpeg testsrc2 rate and output -r
from 30 to 60. The installed package retains its 30 fps cap. Direct ap0 Wi-Fi
to firmware 1.2.4 measured −34 dBm in every sample. Full pattern, JPEG quality
75, three seconds settling and eight seconds measured per mode. Application
fps uses the player frame delta minus dropped frames divided by elapsed time.

| Mode | Encoded size | Source fps | Application fps | Dropped in 8 s |
|---|---|---:|---:|---:|
| Sharp | 800×480 | 60.1 | 21.2 | 311 |
| Balanced | 640×384 | 60.0 | 28.9 | 249 |
| Smooth | 480×288 | 60.0 | 45.4 | 117 |
| Performance | 400×240 | 60.1 | 52.8 | 58 |
| Auto | 640×384 during motion | 60.1 | 30.0 | 241 |

Auto returned to native detail at idle after 2,003 hardware encodes. No
encoder failures or link errors were reported. The installed USB service
resumed after the run. Repeat this workload for the external antenna comparison.

### CYD Screen 0.29.0 Auto, 15 December 2026

Ran the extracted ARM64 package on the CP0 with temporary settings. A setup
change woke the sleeping USB session and joined the paired P4 over ap0. The
P4 ran 1.2.4 and reported −22 to −20 dBm. Full test pattern at quality 75,
three seconds to settle and eight seconds measured for each FPS setting.

| P4 Wi-Fi FPS | Sampled motion size | Source fps | Application fps | Dropped in 8 s |
|---|---|---:|---:|---:|
| 30 | 640×384 | 30.1 | 29.2 | 7 |
| 45 | 480×288 | 45.1 | 44.3 | 6 |
| 60 | 400×240 | 60.1 | 55.5 | 37 |

The idle view returned to native size after all three clips. The service
counted 1,604 hardware encodes and reported zero hardware failures and link
errors. Restored the installed 0.28.0 service on USB. The test covered a
Wi-Fi service start and wake handoff. Cold boot and panel refresh remain
unmeasured.

### Installed 0.29.0, Auto at 45 fps, 15 December 2026

Package verification passed and the user service was enabled. With the paired
hotspot active, changed Setup from USB to Wi-Fi and saved 45 fps. The installed
player produced 904 frames in 20.06 seconds at quality 75. It dropped 33,
giving 43.41 application fps. Auto moved from 400×240 back to 480×288 and
returned to native detail after playback. The service recorded 939 hardware
encodes including warm-up, no encoder failures and no link errors.

After both boards were powered off and back on, JumpBox restored ap0 and the
saved Wi-Fi, Auto and 45 fps choices persisted. The CP0 service started at
32.3 s uptime and linked to the P4 at 75.2 s without intervention. The first
post-boot playback failed. A JPEG acknowledgement timed out at 104.5 s uptime
and the player stopped. The service linked again at 105.8 s, then WIFI_GET
timed out at 126.9 s. The P4 still answered pings, but the display protocol
did not respond over Wi-Fi or USB. Restarting the host service alone did not
restore the session. Exclude the interrupted clip from FPS comparisons.

The user reported a frozen picture and reset only the P4. It reconnected
automatically. Over 40.12 seconds the player produced 1,805 frames and dropped
349, averaging 36.29 application fps. Auto sampled at 480×288 and 400×240
and restored native detail at idle. The same TCP connection survived the run.
No encoder failure was reported. The cause of the freeze remains unknown.

### Recovery changes in host 0.29.1 and P4 1.2.5

JPEG and WIFI_GET both run under the board's protocol mutex. Wi-Fi status
now uses the address from the IP event and a signal sample collected by the
C6 task. The host skips this poll during P4 video. The board watches for a
wireless picture, view, ping or Wi-Fi status command stuck for ten seconds.
It can restart once per power cycle. Idle time and firmware writes do not
arm that guard. For a missing hotspot, rapid association attempts continue
through the first 75 seconds of P4 uptime.

On P4 1.2.4, a temporary 0.29.1 host closed its own TCP socket once after
221 player frames. It reconnected and resumed the same running video without
a second play command. Auto at 45 fps averaged 39.07 application fps across
30.12 seconds including that interruption. This exercises host recovery only.

The installed 0.29.1 package and 1.2.5 P4 application linked 6.6 seconds
after the host service restarted with the hotspot already available. The
P4 reported C6 firmware 2.13.1 before the USB app update. At Auto 45 and
quality 75 the full test pattern produced 2,706 frames over 60.12 seconds
with 226 drops, averaging 41.25 application fps. The TCP connection stayed
open through playback and idle, with zero reported link or encoder errors.

On the next cold boot, CP0's ap0 first appeared at 39.4 s, disappeared at
42.4 s, and activated at 74.4 s on the second attempt. DHCP assigned the
address at 101.3 s and CYD Screen linked at 103.0 s. The P4 logged its join
at 109.2 s of its own uptime. Its 75-second fast retry period had expired.
The 60.15-second playback sample ran to completion at 41.35 application fps
with 219 drops out of 2,706 frames, no link or hardware encoder errors and
the original TCP connection still open after the return to native detail.

P4 1.2.6 extends missing-hotspot retries to 150 seconds of P4 uptime and
uses three-second retries for transient beacon and association failures in
that period. The 0.29.2 package bundles that image. The installed 0.29.1
player has the same playback and recovery code.

Final cold boot with 0.29.1 and P4 1.2.6, measured from CP0 kernel start.
JumpBox started at 27.9 s, CYD Screen at 31.3 s, DHCP at 37.8 s, address
assignment at 40.3 s and the P4 handshake at 41.35 s. This time the hotspot
started on its first attempt, so the effect of the extended retry period on a
late hotspot remains unmeasured. Auto 45 averaged 41.0 application fps over
60.17 s (2,708 produced, 241 dropped). One status sample showed zero fps,
but hardware frame counts advanced between every sample. The same TCP session
remained active, with no logged link errors, encoder failures or resets. Auto
returned to native detail after playback. Panel refresh was not measured.

### Video scaling

For Full video, FFmpeg fits the picture within 800×480 and pads unused space
with black. The CP0 downsamples the composed RGB565 buffer for the selected
wireless size before hardware JPEG encoding. The P4 decodes it, then rotates
and scales the canvas with the PPA. All four sizes are 5:3. The hardware uses
1/16 scale steps. 640×384 at 1.25× and 400×240 at 2× fill the panel. 480×288
at 1.625× gives 780×468 centred, leaving 10 pixels on either side and 6 at
top and bottom. Sharp sends native dimensions.

### SPI bench design for a future HAT-free session

Build ESP-IDF 5.5.4 with CONFIG_P4_SPI_VIDEO=y. The P4 JP1 input diagnostic
is mutually exclusive. This app image retains the base firmware version string.
Keep experimental binaries out of releases. Confirm the board revision and
power down before changing any wiring. Verify the EXT mux and level translators,
MISO sharing with the LCD, and JP1 orientation before attempting a bus test.
The proposed signals are G11 to GPIO28 (SCLK), G10 to GPIO29 (MOSI),
G9 from GPIO30 (MISO), G7 to GPIO31 (CE1), G26 from GPIO32 (READY), and ground.
Use one power source per device, with no additional supply over the signal harness.

The Linux --spi transport defaults to 2 MHz, mode 1. It checks EXT translation
power and GPIO mode without changing either. The sender clocks a 256–4096 byte
multiple of four only when READY is high. Both directions carry ASCII P4,
a two-byte little-endian count and a slice of the existing CRC-protected stream.
Replies fit the minimum transaction. Empty polls collect delayed ACKs and touch.
First verify HELLO, CAPS, bar colours and touch, then measure ACKs and CRC failures
at each clock before raising speed. The SPI transport is a bench CLI only.

## A compact wired build

Use a thin Cap interposer at the CardputerZero EXT header. Select HAT USB in host mode.
Route the USB 2.0 pair and ground to a short shielded high-speed flex with a low-profile
right-angle USB-C plug at the P4 HS socket. Keep the debug socket accessible. This
eliminates the protruding Cardputer plug and retains the existing display, touch,
update and storage protocols. JP1 does not expose the HS pair.

For a completely flush build, identify the HS receptacle pads on the exact PCB revision
and design a strain-relieved flex termination with controlled differential impedance.
Do not create a branch to a second live socket. Confirm orientation, CC termination,
ESD protection and VBUS sensing before any board modification. Ordinary jumpers or
an arbitrary ribbon cable are unsuitable for the HS pair.

## Power options in test order

1. Baseline with the Cardputer on its own battery and a reputable, enclosed 5 V power
   bank powering only the P4 over its normal USB input. Pair over USB first, shut down,
   remove the link, then cold boot on the same 2.4 GHz LAN. Check discovery, touch,
   redraw and reconnection in both boot orders. No simultaneous powered USB sources.
2. For a thin power-only lead, verify CN2 VIN and ground against the actual board
   schematic, silkscreen and continuity first. The repo lists contacts 1 and 4.
   Leave UART disconnected. Check whether VIN energises either USB VBUS.
   Treat JP1 5 V as an unknown rail until traced. Never feed the battery connector 5 V.
3. Test the wired link with a single downstream VBUS source and no CN2 feed.
   For initial trials a compliant self-powered USB 2.0 HS hub with upstream backfeed
   protection can power the P4 from the bank while the Cardputer hosts it.
   Check the hub's per-port limit against measured startup and peak current.
4. To extend both runtimes, evaluate a bank with two simultaneous regulated 5 V
   outputs. One feeds the Cardputer charging input in host mode, the other powers
   the hub. Verify combined rating with the Cardputer charging and P4 at peak load.
   For a slim custom Cap investigate EXT 5V IN after confirming the board revision.
   Never tie EXT OUT to bank output. Do not assume pass-through charging is supported.

Record voltage minima and peak current during boot, full backlight, wireless activity
and SD access. Check both power-up orders and unplug sequences for reverse current,
resets and unintended powering of an off board. Verify 480 Mbit/s enumeration with
lsusb -t and sustain display traffic with touch before choosing enclosure dimensions.
Keep the pack removable, clear of heat and free of compression. Charge separately
according to its manufacturer. Stop use if hot, swollen, damaged or emitting odour.

## Phase G bench check

In the existing ESP-IDF project enable P4 bench diagnostics > Log JP1 digital inputs
in menuconfig, then build and flash as in firmware/README.md. This option defaults off.
Disconnect accessories first. Use the debug USB cable alone for power during this test.
Check the ten startup levels in the log. After verifying orientation, test a momentary
switch with a 1 kΩ series resistor between JP1-21 (GPIO28) and JP1-5 (GND).
Expect HIGH idle, LOW pressed, HIGH released. Hold each state for at least 0.5 s.
The 100 ms poll is for slow switches. It cannot capture short pulses.

The diagnostic enables weak pull-ups and never drives an output. Exclude GPIO34
pending a silicon revision check, BOOT, shared I2C, C6 and power pins.
Next add a capability-gated read command and an 800×480 JP1 touch page. Before
adding output mode require explicit arming, a local timeout and input mode on link loss.

References: [M5Stack USB modes](https://docs.m5stack.com/en/compute/cardputerzero/usage),
[ESP32-P4 GPIO](https://docs.espressif.com/projects/esp-idf/en/stable/esp32p4/api-reference/peripherals/gpio.html),
[power bank care](https://www.productsafety.gov.au/consumers/be-safe-around-the-home/safely-use-batteries-and-technology/power-banks-guide)
and [battery notes](docs/GUIDE.md#battery).
