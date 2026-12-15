"""The video test: ffmpeg (and yt-dlp for links) produce raw RGB565 frames that the mirror shows as the CYD's picture.

Imported by cydscreen.py; installed next to it. No shell anywhere: every value that reaches a command line is checked."""
import json
import p4stream
import os
import re
import signal
import shutil
import subprocess
import tempfile
import threading
import time

VIDEOS = "/home/pi/Videos"
NAME_RE = re.compile(r"[\w .-]+")           # a file name: no slash, so never outside VIDEOS
SINK_RE = re.compile(r"[\w.:+-]{1,200}")    # a PipeWire/Pulse sink name
URL_RE = re.compile(r"https?://[^\s\x00-\x1f]{1,2000}")
YTDLP_WAIT_S = 60
TAIL_BYTES = 4096


def video_why(which="pattern"):
    """None, or why the video test (or, for a "url:..." source, links) can't run here."""
    if not shutil.which("ffmpeg"):
        return "sudo apt install ffmpeg"
    if which.startswith("url:") and not shutil.which("yt-dlp"):
        return "yt-dlp isn't installed"
    return None


def audio_sinks(run=subprocess.run):
    """{"default": name, "sinks": [names]} from PipeWire/Pulse (pactl, as the user the service runs as)."""
    def pactl(*a):
        try:
            r = run(("pactl",) + a, capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return ""
        return r.stdout if r.returncode == 0 else ""
    sinks = [p[1] for p in (ln.split("\t") for ln in pactl("list", "short", "sinks").splitlines()) if len(p) > 1]
    return {"default": pactl("get-default-sink").strip(), "sinks": sinks}


class VideoSource:
    """A source for Mirror: read() the newest frame. state: playing, done, error, idle (stopped)."""

    def __init__(self, w, h, steps, run=subprocess.Popen, seconds=0, adaptive=None):
        """steps: how to build the ffmpeg command line once its input is known (see start_video)."""
        self.w, self.h, self.run, self.seconds = w, h, run, seconds
        self.state, self.msg = "playing", ""
        self.made = self.shown = 0     # frames ffmpeg made, frames the mirror took
        self.t0, self.t1 = time.monotonic(), None
        self.adaptive, self.last_scaled = adaptive, None
        self.target = (480, 288) if adaptive and adaptive.policy.fps > 30 else (640, 384)
        self.direct_mode = None
        self.rendered = self.black = bytes(2 * w * h)
        self.latest, self.fresh = None, False
        self.procs, self.lock = [], threading.Lock()
        self.stopped = False
        self.ff = None                 # the running ffmpeg
        self.sound, self.seekable = False, False   # the sound goes to a sink; a file or link: can restart at a position
        self.paused, self.muted, self.volume, self.length_s = False, False, 100, None
        self.hold = None               # the frame shown while a pattern is paused
        self.parked = False            # paused with ffmpeg ended, waiting to restart at self.pos
        self.resumed = threading.Event()
        self.plock = threading.Lock()  # pause() against the reader thread starting ffmpeg
        self.pos, self.since = 0.0, None   # media seconds before self.since, when the running ffmpeg started
        self.applied = {}              # what pactl was last told: {"m"|"v": (sink-input, value)}
        self.err = tempfile.TemporaryFile()
        threading.Thread(target=self._go, args=(steps,), daemon=True).start()

    # ---- the mirror's side ----
    def read(self):
        if self.adaptive:
            f = self.latest
            if self.paused or f is None or f is self.last_scaled:
                return self.rendered
            self.fresh = False
            # Let the reader prepare the next frame while the encoder and Wi-Fi send this one.
            self.target = self.adaptive.policy.choose(time.monotonic(), True)
            (self.w, self.h), self.rendered = f
            self.last_scaled = f
            self.shown += 1
            return self.rendered
        if self.paused:
            return self.hold or self.black
        f = self.latest
        if f is None:
            return self.black
        if self.fresh:
            self.fresh = False
            self.shown += 1
        return f

    def stats(self):
        secs = max((self.t1 or time.monotonic()) - self.t0, 0.001)
        return {"fps": round(self.shown / secs, 1), "frames": self.made,
                "dropped": max(self.made - self.shown - (1 if self.fresh else 0), 0)}

    def close(self):
        """Stops it: no ffmpeg or yt-dlp is left running."""
        with self.lock:
            self.stopped = True
            procs = list(self.procs)
        self.resumed.set()
        for p in procs:
            if p.poll() is None:
                p.kill()
            try:
                p.wait(5)
            except subprocess.SubprocessError:
                pass
        if self.state == "playing":
            self.state = "idle"
        self.t1 = self.t1 or time.monotonic()
        self.err.close()

    # ---- controls ----
    def position_s(self):
        """Seconds of the video played so far: pauses are not counted."""
        since = self.since
        return self.pos + (time.monotonic() - since if since else 0.0)

    def _freeze(self, p):
        """Holds a running ffmpeg while paused (plock held): stopped when its sound output paces it, else (a file or
        link) ended, to be started again at self.pos. A pattern with no sound just stops being shown."""
        try:
            if self.sound:
                p.send_signal(signal.SIGSTOP)
            elif self.seekable:
                self.parked = True
                self.resumed.clear()
                p.kill()
        except OSError:
            pass

    def pause(self, on):
        on = bool(on)
        with self.plock:
            if on == self.paused or self.stopped:
                return
            if on:
                self.pos, self.since = self.position_s(), None
                self.hold = self.latest
                self.paused = True
                p = self.ff
                if p is not None and p.poll() is None:   # not started yet: the reader thread freezes it when it is
                    self._freeze(p)
            else:
                self.paused = False
                if self.parked:
                    self.resumed.set()   # the reader thread starts ffmpeg again at self.pos
                else:
                    self.since = time.monotonic()
                    if self.sound and self.ff is not None:
                        try:
                            self.ff.send_signal(signal.SIGCONT)
                        except OSError:
                            pass

    def set_mute(self, on):
        self.muted = bool(on)

    def set_volume(self, percent):
        self.volume = max(0, min(150, int(percent)))

    def apply_sound(self):
        """Gives this ffmpeg's sink-input the mute and volume asked for (called about once a second)."""
        p = self.ff
        if not self.sound or p is None or p.poll() is not None:
            return
        try:
            r = subprocess.run(["pactl", "-f", "json", "list", "sink-inputs"], capture_output=True, text=True,
                               timeout=5, stdin=subprocess.DEVNULL)
            ins = json.loads(r.stdout) if r.returncode == 0 else []
            idx = next(i["index"] for i in ins if str(i.get("properties", {}).get("application.process.id")) == str(p.pid))
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, StopIteration):
            return   # no such stream yet: the next call tries again
        for k, verb, val, arg in (("m", "mute", self.muted, "1" if self.muted else "0"),
                                  ("v", "volume", self.volume, "%d%%" % self.volume)):
            if self.applied.get(k) != (idx, val):
                try:
                    subprocess.run(["pactl", "set-sink-input-" + verb, str(idx), arg], capture_output=True,
                                   timeout=5, stdin=subprocess.DEVNULL)
                    self.applied[k] = (idx, val)
                except (OSError, subprocess.SubprocessError):
                    pass

    # ---- the reader thread ----
    def _spawn(self, cmd, **kw):
        with self.lock:
            if self.stopped:
                raise OSError("stopped")
            p = self.run(cmd, stdin=subprocess.DEVNULL, **kw)
            self.procs.append(p)
        return p

    def _fail(self, text):
        if not self.stopped:
            self.state, self.msg = "error", text

    def _tail(self):
        try:
            self.err.seek(0, os.SEEK_END)
            self.err.seek(max(self.err.tell() - TAIL_BYTES, 0))   # the end of it is what says why
            lines = self.err.read().decode("utf-8", "replace").strip().splitlines()
            return lines[-1][:200] if lines else ""
        except (OSError, ValueError):
            return ""

    def _go(self, steps):
        try:
            at = 0.0
            while True:
                cmd = steps(self, at)
                with self.plock:
                    p = self.ff = self._spawn(cmd, stdout=subprocess.PIPE, stderr=self.err)
                    self.since = None if self.paused else time.monotonic()
                    if self.paused:   # paused while it was being found or restarted
                        self.hold = self.latest
                        self._freeze(p)
                if self.adaptive:
                    header = p.stdout.readline(512)
                    if header:
                        geometry = p4stream.yuv_header(header)
                        w,h = geometry[:2]
                        n = w*h + 2*((w+1)//2)*((h+1)//2)
                else:
                    n = 2 * self.w * self.h
                while not self.stopped:
                    if self.adaptive:
                        marker = p.stdout.readline(512)
                        if not marker:
                            break
                        if not marker.startswith(b"FRAME") or not marker.endswith(b"\n"):
                            raise ValueError("invalid video frame header")
                    buf = p.stdout.read(n)
                    if len(buf) < n:
                        break
                    if self.adaptive:
                        target = self.target
                        buf = (target, self.adaptive.convert((geometry, buf), target))
                    self.latest, self.fresh = buf, True
                    self.made += 1
                    if self.made == 1 and self.msg.endswith("…"):   # a progress message ("starting…"): it has started
                        self.msg = ""
                rc = p.wait()
                p.stdout.close()
                if self.stopped:
                    return
                if not self.parked:
                    break
                self.resumed.wait()   # paused: ended on purpose, started again at the paused position
                if self.stopped:
                    return
                with self.plock:
                    self.parked, at = False, self.pos
                    self.resumed.clear()
            if rc != 0 or self.made == 0:
                self._fail(self._tail() or "ffmpeg stopped (exit %s)" % rc)
            else:
                self.state = "done"
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            self._fail(str(e) or "could not start")
        finally:
            if self.adaptive:
                self.adaptive.close()
            self.t1 = time.monotonic()


# YouTube serves picture and sound apart (0.15.10), and without a JavaScript runtime for yt-dlp it throttles cp0 to
# ~67 KB/s. Picture: H.264 (cheap for cp0 to decode), 240p first (0.15.12: more than the CYD's 320x170 needs, half
# 360p's bytes), then up to 360p, then any; sound: the smallest stream. A site with combined files still gets one.
LINK_FORMATS = ("bv*[vcodec^=avc1][height<=240]+wa/bv*[vcodec^=avc1][height<=360]+wa/bv*[height<=360]+wa/"
                "b[height<=360]/wv*+wa/w")
# a link's inputs come over the network: a dropped connection is picked up again instead of ending the video
RECONNECT = ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]


def _links(src, self_):
    """(direct stream URLs, has sound, length in seconds or None) for a link, from yt-dlp (blocks: this runs in the
    reader thread). The sound is what yt-dlp says the chosen format's audio codec is: "none" for a picture only."""
    p = self_._spawn(["yt-dlp", "--no-playlist", "-f", LINK_FORMATS, "--print", "acodec", "--print", "duration",
                      "--print", "urls", "--", src], stdout=subprocess.PIPE, stderr=self_.err)
    try:
        out, _ = p.communicate(timeout=YTDLP_WAIT_S)
    except subprocess.TimeoutExpired:
        p.kill()
        raise OSError("yt-dlp took over %d s" % YTDLP_WAIT_S)
    lines = out.decode("utf-8", "replace").split()   # acodec, duration, then the URLs (none of them has a space)
    urls = [u for u in lines[2:] if URL_RE.fullmatch(u)][:2]
    codecs = lines[:1]   # "A+B" for a merged pick
    try:
        length = float(lines[1])
    except (IndexError, ValueError):
        length = None   # "NA": a live stream
    if p.returncode != 0 or not urls:
        raise OSError(self_._tail() or "yt-dlp found no video at that link")
    silent = bool(codecs) and all(t in ("none", "NA") for c in codecs for t in c.split("+"))
    return urls, not silent, length


def _has_audio(path):
    """True when ffprobe finds a sound track; False when there is none or ffprobe isn't installed."""
    if not shutil.which("ffprobe"):
        return False
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                            "-of", "csv=p=0", path], capture_output=True, text=True, timeout=20,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and bool(r.stdout.strip())


def _file_length(path):
    """Seconds, from ffprobe; None when it can't say."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                           capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
        return float(r.stdout.strip()) if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def start_video(source, w, h, sink=None, run=subprocess.Popen, seconds=0, fps=30, adaptive=None, pattern_size=None):
    """A VideoSource playing source ("pattern", "file:<name>" in VIDEOS, "url:<link>") at w x h; the sound goes to
    sink (a PipeWire sink name) when given. ValueError says what is wrong with the arguments."""
    if sink is not None and not SINK_RE.fullmatch(sink):
        raise ValueError("sink: not an audio output name")
    W, H = int(w), int(h)
    vf = "scale=%d:%d:force_original_aspect_ratio=decrease,pad=%d:%d:(ow-iw)/2:(oh-ih)/2" % (W, H, W, H)
    if pattern_size and pattern_size != (W, H):
        vf = vf.replace(",pad=", ":flags=fast_bilinear,pad=")
    t = ["-t", str(int(seconds))] if seconds else []   # on each output: the tone and the sound end with the picture
    head = ["ffmpeg", "-nostdin", "-loglevel", "error"]
    if fps not in (20, 30, 45, 60):
        raise ValueError("fps: choose 20, 30, 45 or 60")
    # the picture, the whole picture inside the CYD's area (black bars, not stretched)
    video = ["-map", "0:v:0"] + t + ["-vf", vf, "-r", str(fps), "-f", "rawvideo", "-pix_fmt", "rgb565le", "pipe:1"]

    if adaptive:
        # Leave geometry untouched until the mirror knows the size needed for this frame.
        video = ["-map", "0:v:0"] + t + ["-r", str(fps), "-pix_fmt", "yuv420p", "-f", "yuv4mpegpipe", "pipe:1"]

    def audio(n):   # the sound to the sink only, a second output: only for a source that has sound
        return ["-map", "%d:a:0" % n] + t + ["-f", "pulse", "-device", sink, "cydscreen video test"] if sink else []

    def re_i(at, *ins):   # read at the video's own pace: for a picture alone
        return [a for i in ins for a in ss(at) + ["-re", "-i", i]]

    def ss(at):   # start at this many seconds in (after a pause without a sound output)
        return ["-ss", "%.2f" % at] if at > 0 else []
    # 0.15.12: with a sound output there is no -re: the sound device's clock paces ffmpeg, and the picture comes out of
    # the same loop, so a stalled input pauses both (with -re on each input the sound ran on and drifted apart)

    if source == "pattern":
        def steps(v, at=0.0):   # a test tone with the picture, when there is somewhere to play it
            v.sound = bool(sink)
            ins = ["-re", "-f", "lavfi", "-i", "testsrc2=size=%dx%d:rate=%d" % (*(pattern_size or (W, H)), fps)]
            if sink:
                ins += ["-re", "-f", "lavfi", "-i", "sine=frequency=440"]
            return head + ins + video + audio(1)
    elif source.startswith("file:"):
        name = source[5:]
        path = os.path.join(VIDEOS, name)
        if not NAME_RE.fullmatch(name) or name.startswith("."):
            raise ValueError("file: a name from the Videos folder")
        if not os.path.isfile(path):
            raise ValueError("file: %s is not in the Videos folder" % name)

        known = {}

        def steps(v, at=0.0):
            if not known:   # a restart keeps what the first start found
                known["sound"] = sink and _has_audio(path)
                v.length_s = known["length"] = _file_length(path)
                if sink and not known["sound"]:
                    v.msg = "no sound in this file"
            sound = known["sound"]
            v.sound, v.seekable, v.length_s = bool(sound), True, known["length"]
            return head + (ss(at) + ["-i", path] if sound else re_i(at, path)) + video + (audio(0) if sound else [])
    elif source.startswith("url:"):
        link = source[4:]
        if not URL_RE.fullmatch(link):
            raise ValueError("url: an http or https link")

        found = []

        def steps(v, at=0.0):   # what it is doing shows on the page: a link takes ~15-20 s to start on cp0
            if not found:   # a restart does not ask yt-dlp again
                v.msg = "finding the video (about 15 s)…"
                found.extend(_links(link, v))
                v.msg = "no sound in this link" if sink and not found[1] else "starting…"
            urls, sound, v.length_s = found
            v.sound, v.seekable = bool(sink and sound), True
            # one URL carries picture and sound; two: the picture from the first, the sound from the second
            pace = [] if sink and sound else ["-re"]
            ins = [a for u in urls for a in ss(at) + pace + RECONNECT + ["-i", u]]
            return head + ins + video + (audio(len(urls) - 1) if sink and sound else [])
    else:
        raise ValueError("source: pattern, file:<name> or url:<link>")
    return VideoSource(w, h, steps, run, seconds, adaptive)
