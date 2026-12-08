"""The one owner of the rpicam child: live (MJPEG or H.264), stills and the motion YUV feed share it (spec "One camera
owner").

Knows nothing about HTTP. Priority: live > still > motion. Commands and timings are the Task 0 device facts.
"""
import logging
import os
import selectors
import signal
import subprocess
import threading
import time
from collections import deque

log = logging.getLogger("jbweb")

SOI, EOI = b"\xff\xd8", b"\xff\xd9"
MAX_FRAME = 2 * 1024 * 1024
YUV_FRAME, Y_PLANE = 28800, 19200  # 160x120 yuv420, no stride padding (Task 0)
BUSY_SIGS = (b"Pipeline handler in use by another process", b"failed to acquire camera")
NO_TOOLS = "camera tools not installed"
MJPEG_MAX_FPS = 10  # software JPEG on the CM0's CPU; the hardware H.264 encoder takes up to 30
AU_KEEP = 32        # H.264 access units kept for the viewers (each takes every frame, unlike MJPEG's latest only)


class CameraBusy(Exception):
    pass


class CameraError(Exception):
    pass


class LiveMode(CameraBusy):
    """Live runs in the other codec for another viewer (one camera, one child)."""


def split_jpegs(buf):
    """Pop complete SOI..EOI frames off the front of buf; drop frames over MAX_FRAME and resync."""
    out = []
    while True:
        s = buf.find(SOI)
        if s < 0:
            del buf[:len(buf) - (buf[-1:] == b"\xff")]  # a trailing FF may be half an SOI
            return out
        del buf[:s]
        e = buf.find(EOI, 2)
        if e < 0:
            if len(buf) <= MAX_FRAME:
                return out
            del buf[:2]  # oversize partial: skip its SOI, resync on the next one
            continue
        if e + 2 <= MAX_FRAME:
            out.append(bytes(buf[:e + 2]))
        del buf[:e + 2]


def split_aus(buf):
    """Pop complete H.264 access units (Annex-B) off the front of buf: [(key, bytes)], key = holds an IDR slice.
    An AU ends where the next starts (AUD, SEI, SPS, PPS, or a slice with first_mb_in_slice 0 after a slice), so the
    newest one waits for its successor. Bytes before the first start code are dropped; an AU over MAX_FRAME too."""
    out, a, vcl, key, i = [], None, False, False, 0
    while True:
        j = buf.find(b"\x00\x00\x01", i)
        if j < 0 or j + 4 >= len(buf):  # need the NAL header and a slice's first byte
            break
        s, t, i = j - (j > 0 and buf[j - 1] == 0), buf[j + 3] & 0x1F, j + 3
        first = t in (6, 7, 8, 9) or (t in (1, 5) and buf[j + 4] & 0x80)  # ue(v) first_mb_in_slice == 0
        if a is None:
            a = s
        elif vcl and first:
            if s - a <= MAX_FRAME:
                out.append((key, bytes(buf[a:s])))
            a, vcl, key = s, False, False
        if t in (1, 5):
            vcl, key = True, key or t == 5
    if a is None:
        del buf[:max(0, len(buf) - 5)]  # keep what may be a start code and its header
    else:
        del buf[:a]
        if len(buf) > MAX_FRAME:  # an AU that never ends: drop it, resync on the next start code
            del buf[:len(buf) - 5]
    return out


def _flips(cfg):
    return (["--rotation", "180"] if int(cfg.get("rotation", 0)) == 180 else []) + \
        ["--hflip"] * bool(cfg.get("hflip")) + ["--vflip"] * bool(cfg.get("vflip"))


def _classify(rc, err):
    if rc == 255 and any(s in err for s in BUSY_SIGS):
        return CameraBusy("Camera in use by another app")
    last = err.strip().splitlines()[-1:] or [b""]
    return CameraError("camera exited (%s): %s" % (rc, last[0].decode(errors="replace")[:200]))


def _kill(p):
    """SIGTERM the child's process group, reap it; SIGKILL if it lingers."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if p.returncode is None:
            try:
                os.killpg(p.pid, sig)
            except ProcessLookupError:
                pass
        try:
            p.wait(2)
            return
        except subprocess.TimeoutExpired:
            pass


class CameraManager:
    h264_still_wait = 2  # s a still waits for H.264 live to stop (Snapshot stops Live, then asks)
    frame_timeout = 15  # no complete frame this long (startup ~7.6 s, Task 0) = hung child
    backoff_min, backoff_max, healthy_s = 5, 60, 60

    def __init__(self, cmd_vid="/usr/bin/rpicam-vid", cmd_still="/usr/bin/rpicam-still", spawn=subprocess.Popen,
                 clock=time.monotonic):
        self.cmd_vid, self.cmd_still, self._spawn, self.clock = cmd_vid, cmd_still, spawn, clock
        self._cv = threading.Condition()
        self._still_lock = threading.Lock()
        self._viewers, self._next_id = set(), 0
        self._live_cfg, self._yuv_cb = None, None
        self._child = self._kind = self._started = None
        self._still_proc, self._stilling = None, False
        self._latest, self._seq = None, 0
        self._aus = deque(maxlen=AU_KEEP)  # (seq, key, ts_ms, access unit) while live is H.264
        self._err, self._logged = None, None
        self._timer, self._retry_at, self._backoff = None, None, None
        self._closed = False
        self._cb_lock, self._yuv_gen = threading.RLock(), 0  # no yuv callback after yuv_stop returns

    # --- public interface ---

    @property
    def state(self):
        with self._cv:
            if self._stilling:
                return "still"
            if self._kind:
                return "live" if self._kind == "live" else "motion"
            if isinstance(self._err, CameraBusy) and (self._viewers or self._yuv_cb):
                return "busy"
            return "idle"

    @property
    def err(self):
        e = self._err
        return str(e) if e else None

    @property
    def retry_in(self):
        t = self._retry_at
        return max(0.0, t - self.clock()) if t is not None else 0.0

    @property
    def live_codec(self):
        """h264 or mjpeg while a live child runs, else None."""
        with self._cv:
            return self._live_cfg.get("codec", "mjpeg") if self._kind == "live" else None

    def live_start(self, cfg):
        """Join live; the first viewer sets the codec (cfg codec, default mjpeg). LiveMode if it runs in the other."""
        with self._cv:
            if self._closed:
                raise CameraError("camera closed")
            mode = (self._live_cfg or {}).get("codec", "mjpeg")
            if self._viewers and mode != cfg.get("codec", "mjpeg"):
                raise LiveMode("Live is H.264 for another viewer: this browser can't show it" if mode == "h264"
                               else "Live is MJPEG for another viewer")
            if not self._viewers:  # a user's request retries now, whatever background backoff is pending
                self._drop_retry()
            self._next_id += 1
            self._viewers.add(self._next_id)
            if self._kind != "live":  # a running child is shared as is
                self._live_cfg = dict(cfg)
            self._reconcile()
            return self._next_id

    def live_restart(self, cfg):
        """New live settings: a running live child restarts with cfg; its viewers keep waiting for frames."""
        with self._cv:
            if not self._viewers:
                return
            self._live_cfg = dict(cfg, codec=self._live_cfg.get("codec", "mjpeg"))  # its viewers keep their mode
            if self._kind == "live":
                self._stop_child()
            self._reconcile()

    def live_stop(self, vid):
        with self._cv:
            self._viewers.discard(vid)
            self._reconcile()

    def latest(self):
        return self._latest

    def wait_frame(self, after_seq, timeout):
        """Block until a live frame newer than after_seq: (seq, jpeg), or None on timeout. Raises the child's failure."""
        return self._wait(lambda: self._latest if self._latest and self._latest[0] > after_seq else None, timeout)

    def wait_aus(self, after_seq, timeout):
        """H.264 live: the kept access units newer than after_seq, oldest first: [(seq, key, ts_ms, au)], [] on
        timeout. A gap in seq means frames were lost (the ring moved on, or a new child)."""
        return self._wait(lambda: [a for a in self._aus if a[0] > after_seq], timeout) or []

    def _wait(self, ready, timeout):
        end = self.clock() + timeout
        with self._cv:
            while True:
                r = ready()
                if r:
                    return r
                if self._err and self._kind != "live":
                    raise type(self._err)(str(self._err))  # fresh instance: no traceback build-up
                if self._kind != "live" and not self._viewers:
                    raise CameraError("live stopped")
                rem = end - self.clock()
                if rem <= 0:
                    return None
                self._cv.wait(rem)

    def still(self, cfg, timeout=10):
        with self._still_lock:
            with self._cv:
                if self._closed:
                    raise CameraError("camera closed")
                h264 = lambda: self._kind == "live" and self._live_cfg.get("codec") == "h264"
                # no JPEG in H.264: the page's Snapshot stops Live just before asking, so give that a moment
                if h264() and not self._cv.wait_for(lambda: not h264(), self.h264_still_wait):
                    raise CameraBusy("Live view (H.264) is using the camera: stop Live to take a photo")
                live = self._kind == "live"
                if not live:
                    self._stilling = True
                    self._reconcile()  # pauses motion
            if live:
                r = self.wait_frame(0, timeout)
                if r is None:
                    raise CameraError("no frame from camera in %g s" % timeout)
                return r[1]
            try:
                return self._run_still(cfg, timeout)
            finally:
                with self._cv:
                    self._stilling, self._still_proc = False, None
                    self._reconcile()

    def yuv_start(self, cb):
        with self._cv:
            if self._closed:
                raise CameraError("camera closed")
            self._yuv_cb = cb
            self._reconcile()

    def yuv_stop(self):
        with self._cv:
            self._yuv_cb = None
            self._yuv_gen += 1
            self._reconcile()
        with self._cb_lock:  # wait out an in-flight callback (RLock: fine from inside the callback)
            pass

    def close(self):
        with self._cv:
            self._closed = True
            self._viewers.clear()
            self._yuv_cb = None
            self._yuv_gen += 1
            self._drop_retry()
            if self._child:
                self._stop_child()
            if self._still_proc:
                _kill(self._still_proc)
            self._cv.notify_all()

    # --- internals; _cv held unless noted ---

    def _want(self):
        if self._closed or self._stilling:
            return None
        return "live" if self._viewers else ("yuv" if self._yuv_cb else None)

    def _drop_retry(self):
        if self._timer:
            self._timer.cancel()
        self._timer = self._retry_at = self._err = self._logged = None

    def _reconcile(self):
        if not (self._viewers or self._yuv_cb):  # nobody wants the camera: no pending retry, no stale error
            self._drop_retry()
        want = self._want()
        if self._child and self._kind != want:
            self._stop_child()
        if want and not self._child and not self._timer:
            self._start(want)

    def _argv(self, kind):
        if kind == "yuv":
            return [self.cmd_vid, "-t", "0", "-n", "--codec", "yuv420", "--width", "160", "--height", "120",
                    "--framerate", "2", "-o", "-"]
        c = self._live_cfg
        size = ["--width", str(int(c["width"])), "--height", str(int(c["height"]))]
        if c.get("codec") == "h264":  # hardware encoder; a keyframe with SPS/PPS about every second
            fps = str(int(c["fps"]))
            return [self.cmd_vid, "-t", "0", "-n", "--codec", "h264", "--inline", "--intra", fps, "--profile",
                    "baseline", "--level", "4.1", "--flush", "--bitrate", str(int(c["kbps"]) * 1000), *size,
                    "--framerate", fps, *_flips(c), "-o", "-"]
        return [self.cmd_vid, "-t", "0", "-n", "--codec", "mjpeg", *size,
                "--framerate", str(min(int(c["fps"]), MJPEG_MAX_FPS)), "-q", str(int(c["quality"])),
                *_flips(c), "-o", "-"]

    def _popen(self, argv):
        try:
            return self._spawn(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               start_new_session=True)
        except FileNotFoundError:
            raise CameraError(NO_TOOLS) from None
        except OSError as e:
            raise CameraError("cannot start camera: %s" % e) from None

    def _run_still(self, cfg, timeout):
        """Runs without _cv held (~1.4-2.3 s on device)."""
        p = self._popen([self.cmd_still, "-n", "-t", "1", "--width", str(int(cfg["width"])),
                         "--height", str(int(cfg["height"])), "-q", str(int(cfg["quality"])), *_flips(cfg), "-o", "-"])
        with self._cv:
            self._still_proc = p
            closed = self._closed
        if closed:
            _kill(p)
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill(p)
            p.communicate()
            raise CameraError("no image from camera in %g s" % timeout) from None
        if p.returncode:
            raise _classify(p.returncode, err)
        if not out.startswith(SOI):
            raise CameraError("camera returned no JPEG")
        return out

    def _start(self, kind):
        try:
            p = self._popen(self._argv(kind))
        except CameraError as e:
            self._fail(e, 0)
            return
        self._child, self._kind, self._started = p, kind, self.clock()
        if kind == "live":
            self._latest = None
            self._aus.clear()
            kind = "h264" if self._live_cfg.get("codec") == "h264" else kind  # the reader's framing
        threading.Thread(target=self._read, args=(p, kind, self._yuv_gen), name="rpicam-" + kind, daemon=True).start()

    def _stop_child(self):
        p, self._child, self._kind = self._child, None, None
        self._latest = None
        self._aus.clear()
        _kill(p)  # ~0.03 s on device; must finish before the next child opens the camera
        self._cv.notify_all()

    def _next_delay(self, ran_for):
        if self._backoff is None or ran_for >= self.healthy_s:
            self._backoff = self.backoff_min
        else:
            self._backoff = min(self._backoff * 2, self.backoff_max)
        return self._backoff

    def _fail(self, exc, ran_for):
        self._err = exc
        self._cv.notify_all()
        if str(exc) != self._logged:  # log once per distinct failure
            self._logged = str(exc)
            log.warning("camera: %s", exc)
        if self._want():
            delay = self.backoff_max if isinstance(exc, CameraBusy) else self._next_delay(ran_for)
            self._retry_at = self.clock() + delay
            self._timer = threading.Timer(delay, self._retry)
            self._timer.daemon = True
            self._timer.start()

    def _retry(self):
        with self._cv:
            self._timer = self._retry_at = None
            self._reconcile()

    def _ok(self, p):
        with self._cv:
            if self._child is p:
                self._err = self._logged = None

    def _publish(self, p, jpg):
        with self._cv:
            if self._child is p:
                self._seq += 1
                self._latest = (self._seq, jpg)
                self._cv.notify_all()

    def _publish_aus(self, p, aus):
        with self._cv:
            if self._child is p:
                ts = int((self.clock() - self._started) * 1000) & 0xFFFFFFFF  # arrival time; rpicam's pts stay inside it
                for key, au in aus:
                    self._seq += 1
                    self._aus.append((self._seq, key, ts, au))
                self._cv.notify_all()

    def _read(self, p, kind, gen):
        """Reader thread (no lock): stdout in <=64 KB chunks into frames, stderr tail kept for the busy check."""
        sel = selectors.DefaultSelector()
        sel.register(p.stdout, selectors.EVENT_READ)
        sel.register(p.stderr, selectors.EVENT_READ)
        buf, tail, got, fail = bytearray(), b"", False, None
        last = self.clock()  # last complete frame; stderr chatter is not progress
        try:
            while sel.get_map():
                if self.clock() - last >= self.frame_timeout:
                    fail = CameraError("no frame from camera in %g s" % self.frame_timeout)
                    _kill(p)
                    break
                ev = sel.select(max(0.0, last + self.frame_timeout - self.clock()))
                for key, _ in ev:
                    data = os.read(key.fd, 65536)
                    if not data:
                        sel.unregister(key.fileobj)
                    elif key.fileobj is p.stderr:
                        tail = (tail + data)[-4096:]  # rpicam logs every frame: keep a bounded tail only
                    else:
                        buf += data
                        frames = split_jpegs(buf) if kind == "live" else split_aus(buf) if kind == "h264" else []
                        if frames and kind == "h264":
                            self._publish_aus(p, frames)  # every frame: a delta needs the ones before it
                        elif frames:
                            self._publish(p, frames[-1])  # latest only, never a backlog
                        while kind == "yuv" and len(buf) >= YUV_FRAME:
                            y = bytes(buf[:Y_PLANE])
                            del buf[:YUV_FRAME]
                            with self._cb_lock:
                                cb = self._yuv_cb
                                if cb and gen == self._yuv_gen and self._child is p:
                                    try:
                                        cb(y)
                                    except Exception:
                                        log.exception("camera: motion callback failed")
                            frames = True
                        if frames:
                            last = self.clock()
                        if frames and not got:
                            got = True
                            self._ok(p)  # clears a stale error from an earlier child
        except Exception as e:  # never leave the child unreaped
            fail = CameraError("camera read failed: %s" % e)
            _kill(p)
        finally:
            sel.close()
            rc = p.wait()
            p.stdout.close()
            p.stderr.close()
        with self._cv:
            if self._child is not p:
                return  # stopped on purpose
            self._child = self._kind = None
            self._fail(fail or _classify(rc, tail), self.clock() - self._started)
