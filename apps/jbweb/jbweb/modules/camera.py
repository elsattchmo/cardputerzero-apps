"""Camera module: snapshot, live view and the photo store (spec 2026-11-27-jbweb-camera).

Live is H.264 from the hardware encoder over a WebSocket (live.ws) when the page can decode it (WebCodecs, a secure
page), else MJPEG as multipart (live). One camera, one child: the first viewer sets the codec; a viewer wanting the
other gets 409 (an H.264-capable page then falls back to MJPEG). live.ws messages, site -> page: 0x00 + JSON control
({"codec", "width", "height", "fps"} first), 0x01 | flags u8 (bit0 keyframe) | ts_ms u32 BE | access unit (Annex-B).

live.ws?fmt=fmp4 is the same stream as fragmented MP4 for Media Source (browsers without WebCodecs): hello also has
"mime", then 0x02 + init segment, 0x03 + one moof+mdat per access unit. The init is sent before the first keyframe,
again before the keyframe that ends every skip, and when SPS/PPS change (new size). Decode times count frames at the
nominal fps (continuous across skips: no gap in the page's buffer), not ts_ms: ts_ms is arrival time, batched per pipe
read, and a decode-time jump of over two frames makes Media Source drop deltas up to the next keyframe.

The CameraManager owns the rpicam child; every manager call that can block runs in the camera's own small pool,
so live waits and stills never starve the shared default executor (pwsock's 1 s deadline, logins, jobs)."""
import asyncio
import json
import logging
import os
import socket
import stat
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl

from ..cam import fmp4
from ..cam.manager import CameraBusy, CameraError, CameraManager
from ..cam.motion import MotionDetector
from ..cam.photos import Photos
from .. import ws
from ..http import SECURITY, Response
from . import ActionError, Module, Setting

log = logging.getLogger("jbweb")

MAX_VIEWERS = 2
HOLD = 120  # s the last snapshot is kept for Save (spec call 4)
BOUNDARY = "jbwframe"
ERR_TTL = 60  # s a failure stays in status once nobody is using the camera (the Camera app may have closed)
MAX_PHOTO = 4 * 1024 * 1024
LIVE_KEYS = {"live_res", "live_fps", "live_quality", "live_kbps", "rotation", "hflip", "vflip"}
TL_KEYS = {"timelapse", "timelapse_min"}
MOTION_KEYS = {"motion", "motion_sens"}  # cooldown, save-all and attach are read at each trigger
LOWAT = 16384  # bytes a live link may hold unsent: about one frame queued, so a stalled link resumes current
CODEC = "avc1.428029"  # what the CM0 encoder actually puts in its SPS: baseline (constraint byte 0x80), level 4.1
CTRL, FRAME, INIT, FRAG = b"\x00", b"\x01", b"\x02", b"\x03"
MIME = 'video/mp4; codecs="%s"' % CODEC


def _err(status, msg):
    return Response.json({"err": msg}, status)


OFF = "Camera is off (System or Camera settings: Turn on)"


class Camera(Module):
    id, title, heavy = "camera", "Camera", True
    quiet = ("photos", "days")
    MINUTE = 60  # tests shorten the live timeout
    SLICE = 1.0  # s between checks for a closed client while waiting for a frame
    DRAIN = 15   # s one frame may take to leave; a client stalled longer is dropped
    detector = MotionDetector  # tests swap in a fake
    settings = {
        "live_res": Setting("choice", "640x360", choices=["640x360", "1280x720", "1920x1080"], label="Live resolution"),
        "live_codec": Setting("choice", "auto", choices=["auto", "mjpeg"], label="Live codec (auto: H.264 if the page can)"),
        "live_fps": Setting("int", 10, min=1, max=30, label="Live frames per second (MJPEG at most 10)"),
        "live_kbps": Setting("int", 1000, min=100, max=4000, label="Live H.264 bitrate, kbit/s"),
        "live_quality": Setting("int", 60, min=30, max=90, label="Live MJPEG quality"),
        "live_timeout_min": Setting("int", 5, min=1, max=30, label="Live timeout, min"),
        "snap_res": Setting("choice", "1640x1232", choices=["640x480", "1640x1232", "3280x2464"], label="Snapshot resolution"),
        "snap_quality": Setting("int", 80, min=30, max=95, label="Snapshot quality"),
        "rotation": Setting("choice", "0", choices=["0", "180"], label="Rotation"),
        "hflip": Setting("bool", False, label="Flip horizontally"),
        "vflip": Setting("bool", False, label="Flip vertically"),
        "timelapse": Setting("bool", False, label="Timelapse"),
        "timelapse_min": Setting("int", 15, min=1, max=60, label="Timelapse interval, min"),
        "motion": Setting("bool", False, label="Motion alert"),
        "motion_sens": Setting("choice", "med", choices=["low", "med", "high"], label="Motion sensitivity"),
        "motion_cooldown_min": Setting("int", 10, min=1, max=60, label="Motion cooldown, min"),
        "motion_save_all": Setting("bool", False, label="Save all motion photos"),
        "motion_attach": Setting("bool", False, label="Attach photo to ntfy"),
        "store_mb": Setting("int", 200, min=50, max=1000, label="Storage cap, MB"),
    }

    def __init__(self, cmd_vid="/usr/bin/rpicam-vid", cmd_still="/usr/bin/rpicam-still", clock=time.monotonic):
        super().__init__()
        self.cam = CameraManager(cmd_vid=cmd_vid, cmd_still=cmd_still)
        self._pool = ThreadPoolExecutor(MAX_VIEWERS + 1, thread_name_prefix="jbw-cam")
        self._snap = None    # the in-flight snapshot future: concurrent requests share it
        self.clock = clock
        self.photos = None
        self.viewers = 0     # live streams being served (loop thread)
        self._held = None    # (clock, jpeg): the last snapshot shown, for Save
        self._err = None     # (clock, text): last capture failure seen by a route (the manager clears its own when idle)
        self._rate = [time.monotonic(), 0, 0, 0.0, 0.0]  # window start, frames, bytes, fps, kB/s (delivered)
        self._sent = {}      # live viewer token -> monotonic time its last frame left (loop thread)
        self._tl = None      # the timelapse job handle while timelapse is on (loop thread)
        self._det = None     # the motion detector while motion is on
        self._hit = False    # a motion trigger sequence is queued or running (single flight)
        self._alerted = None  # clock of the last motion alert: the cooldown
        self._logged = {}    # what -> the last capture failure logged for it (log once)
        self._apply_lock = threading.Lock()  # one _motion_apply at a time: a turn-off can't race a turn-on
        self._stopped = False

    def start(self, hub):
        super().start(hub)
        self.photos = Photos(os.path.join(hub.app.cfg.state, "camera"), lambda: self.get_settings()["store_mb"],
                             hub.store, lambda rule, text: hub.alert(rule.partition(".")[2], text))
        hub.every(lambda: 3600, self.photos.prune, always=True)
        self._tl_apply()
        self._pool.submit(self._motion_apply)

    def stop(self):
        self._stopped = True
        self._held = self._tl = None  # hub.close() already cancelled the timelapse job
        # wait (bounded) so a quick re-enable finds the camera free; kill is ~0.03 s, <=4 s worst case
        t = threading.Thread(target=self.cam.close, name="jbw-cam-close", daemon=True)
        t.start()
        t.join(1)  # on the loop: longer stalls pwsock and SSE; a late kill only makes a quick re-enable see busy
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _run(self, fn, *a):
        try:
            return asyncio.get_running_loop().run_in_executor(self._pool, fn, *a)
        except RuntimeError:  # pool shut down: the module stopped
            raise CameraError("camera closed") from None

    # ---- settings ----
    def _cfg(self, pre, codec="mjpeg"):
        s = self.get_settings()
        w, h = s[pre + "_res"].split("x")
        return {"width": int(w), "height": int(h), "quality": s[pre + "_quality"], "fps": s["live_fps"],
                "kbps": s["live_kbps"], "codec": codec,
                "rotation": int(s["rotation"]), "hflip": s["hflip"], "vflip": s["vflip"]}

    def settings_saved(self, keys):
        if keys & LIVE_KEYS:
            self.cam.live_restart(self._cfg("live"))  # running live picks up the new dials now (in its codec)
        if keys & TL_KEYS:
            self.hub.app.loop.call_soon_threadsafe(self._tl_apply)
        if keys & MOTION_KEYS:
            self._motion_apply()

    def _log_once(self, what, exc):
        text = "%s skipped: %s" % (what, exc) if exc else None
        if text and text != self._logged.get(what):
            self.hub.log("camera", text)
        self._logged[what] = text

    # ---- timelapse ----
    def _tl_apply(self):
        """Loop thread: start, stop or re-time the timelapse job to match the settings."""
        on = self.get_settings()["timelapse"] and not self._stopped and not self._off()
        if on and not self._tl:
            self._tl = self.hub.every(lambda: self.get_settings()["timelapse_min"] * 60, self._tl_tick, always=True)
        elif self._tl and not on:
            self._tl.cancel()
            self.hub.handles.remove(self._tl)
            self._tl = None
        elif self._tl:
            self._tl.reset()  # new interval now

    # Each tick's still pauses motion for ~19 s (still, yuv start-up, warm-up). The framework schedules the next
    # tick after this one ends, so times drift by the still's ~2 s per tick.
    async def _tl_tick(self):
        try:
            jpg = await self._run(self.cam.still, self._cfg("snap"))  # the live frame while live; no manager lock on the loop
            await self._run(self.photos.save, jpg, "tl", None)  # timelapse is never job-linked (spec call 5)
        except (CameraBusy, CameraError) as e:
            self._log_once("timelapse", e)
            return
        self._log_once("timelapse", None)

    def _next_tl(self):
        h, loop = self._tl, self.hub.app.loop
        if not h or not h.timer:
            return None
        return time.strftime("%H:%M", time.localtime(time.time() + max(0, h.timer.when() - loop.time())))

    # ---- motion ----
    def _motion_apply(self):
        """Camera pool or executor: watch or stop watching to match the settings (a new sensitivity re-settles)."""
        with self._apply_lock:
            s = self.get_settings()
            try:
                if s["motion"] and not self._stopped and not self._off():
                    self._det = self.detector(s["motion_sens"])
                    self.cam.yuv_start(self._on_yuv)
                else:
                    self._det = None
                    self.cam.yuv_stop()
            except CameraError:
                pass  # module stopped meanwhile

    def _on_yuv(self, y):
        """Reader thread: keep it short and lock-free (yuv_stop waits for this callback)."""
        det = self._det
        if det and det.feed(y) and not self._hit:
            self._hit = True
            try:
                self._pool.submit(self._motion_hit)
            except RuntimeError:  # pool shut down: the module stopped
                self._hit = False

    def _motion_hit(self):
        """Camera pool: stop watching, take a still, save and alert per the cooldown, watch again."""
        resume = True
        try:
            s, now = self.get_settings(), self.clock()
            cool = s["motion_cooldown_min"] * 60
            fresh = self._alerted is None or now - self._alerted >= cool
            if not (fresh or s["motion_save_all"]):
                resume = False  # inside the cooldown with nothing to save: keep watching, no still
                return
            self.cam.yuv_stop()
            if self._det is None:
                return  # motion turned off since the trigger
            jpg = self.cam.still(self._cfg("snap"))
            self._log_once("motion photo", None)
            job = self.hub.store.job_current()
            self.photos.save(jpg, "motion", job and job["id"])
            if fresh:
                at = "Motion at " + time.strftime("%H:%M")
                attach = ("motion.jpg", jpg) if s["motion_attach"] else None
                self.hub.alert("motion", at if attach else at + ": open the camera page", every=cool, attach=attach)
                self._alerted = now  # even when the persisted rate limit held it back: one went out recently
        except (CameraBusy, CameraError) as e:
            self._log_once("motion photo", e)
        except Exception:
            log.exception("camera: motion trigger failed")
        finally:
            self._hit = False
            if resume:
                self._motion_apply()  # resumes watching unless motion was turned off meanwhile

    def _off(self):
        """The camera off switch (devctl.py): the IMX219 is unbound, so nothing here may start it."""
        return getattr(self.hub.app, "camera_off", False)

    # ---- status ----
    def status(self):
        if self._off():
            return {"state": "off", "codec": None, "viewers": 0, "fps": 0, "kbps": 0, "stalled_s": 0,
                    "next_timelapse": None, "err": None, "motion": None}
        mine = self._err and self.clock() - self._err[0] < ERR_TTL and self._err[1]
        st, err = self.cam.state, self.cam.err or mine or None
        if st == "idle" and err:
            st = "busy" if err == "Camera in use by another app" else "nocamera" if "no camera" in err.lower() else "error"
        r, now = self._rate, time.monotonic()
        if now - r[0] >= 2:
            n = max(1, self.viewers)  # per viewer: what one link carries
            r[:] = [now, 0, 0, round(r[1] / (now - r[0]) / n, 1), round(r[2] / 1024 / (now - r[0]) / n, 1)]
        live = st == "live"
        stalled = int(now - min(self._sent.values())) if live and self._sent else 0
        return {"state": st, "codec": self.cam.live_codec if live else None, "viewers": self.viewers, "fps": r[3] if live else 0, "kbps": r[4] if live else 0,
                "stalled_s": stalled,
                "next_timelapse": self._next_tl(), "err": err,
                "motion": ("paused (live)" if live else "waiting for camera" if self.cam.err else "watching")
                if self._det else None}

    def _seen(self, exc):
        self._err = (self.clock(), str(exc)) if exc else None

    # ---- actions (executor) ----
    def actions(self):
        return {"snapshot": self._save, "photos": lambda b: {"photos": self.photos.list(b.get("day"))},
                "days": lambda b: {"days": self.photos.days()}, "delete": self.delete}

    async def _save(self, body):
        try:  # camera pool: a 2-10 s still must not hold one of the 4 default-executor threads
            return await self._run(self.save, body)
        except CameraError:
            raise ActionError(503, "camera closed")

    def save(self, body):
        """Store what the user is looking at: the live frame, else the held snapshot (<2 min), else a fresh still."""
        latest = self.cam.latest() if self.cam.state == "live" else None
        held = self._held
        if latest:
            jpg = latest[1]
        elif held and self.clock() - held[0] <= HOLD:
            jpg = held[1]
        else:
            try:
                jpg = self.cam.still(self._cfg("snap"))
            except CameraBusy as e:
                self._seen(e)
                raise ActionError(409, str(e))
            except CameraError as e:
                self._seen(e)
                raise ActionError(503, str(e))
            self._seen(None)
        job = self.hub.store.job_current()
        name = self.photos.save(jpg, "snap", job and job["id"])
        if not name:
            raise ActionError(503, "photo not saved (see the log)")
        return {"name": name}

    def delete(self, body):
        try:
            self.photos.delete(body.get("day"), body.get("name"))
        except FileNotFoundError:
            raise ActionError(404, "no such photo")
        return {"ok": True}

    # ---- raw routes (on the loop: no blocking here) ----
    def routes(self):
        return [("GET", "live", self._live), ("GET", "live.ws", self._live_ws), ("GET", "snapshot.jpg", self._snapshot),
                ("GET", "photo", self._photo)]

    async def _snapshot(self, req):
        if self._off():
            return _err(409, OFF)
        loop = asyncio.get_running_loop()
        try:
            if self._snap is None:  # single flight: repeated taps don't queue stills behind the camera lock
                self._snap = self._run(self.cam.still, self._cfg("snap"))
                self._snap.add_done_callback(lambda f: setattr(self, "_snap", None))
            jpg = await asyncio.shield(self._snap)
        except CameraBusy as e:
            self._seen(e)
            return _err(409, str(e))
        except CameraError as e:
            self._seen(e)
            return _err(503, str(e))
        self._seen(None)
        held = self._held = (self.clock(), jpg)
        loop.call_later(HOLD, lambda: self._held is held and setattr(self, "_held", None))  # memory: drop it after 2 min
        return Response(200, jpg, "image/jpeg", [("Cache-Control", "no-store")])

    def _read_photo(self, day, name):
        fd = os.open(self.photos.path(day, name), os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise FileNotFoundError(name)
            data = f.read(MAX_PHOTO + 1)  # photos are at most ~2 MB
            if len(data) > MAX_PHOTO:
                raise OSError("photo too big")
            return data

    async def _photo(self, req):
        q = dict(parse_qsl(req.query))
        try:
            body = await self._run(self._read_photo, q.get("day"), q.get("name"))
        except CameraError:
            return _err(503, "camera closed")
        except ValueError:
            return _err(400, "bad day or name")
        except OSError:  # missing, pruned meanwhile, or a symlink swapped in (ELOOP)
            return _err(404, "no such photo")
        return Response(200, body, "image/jpeg", [("Cache-Control", "private, max-age=3600")])

    def _small_buffers(self, w):
        """Hold at most about one frame for this viewer: drain() then waits for the link, and the frames made
        meanwhile are skipped. The default 64 KB + autotuned kernel buffer queues seconds of frames during a stall."""
        try:  # Linux: the kernel reports writable only when < LOWAT is unsent (the raw TCP socket, also under TLS)
            w.transport.set_write_buffer_limits(high=LOWAT)
            w.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, getattr(socket, "TCP_NOTSENT_LOWAT", 25), LOWAT)
        except (AttributeError, NotImplementedError, OSError) as e:
            self._log_once("live buffer limits", e)

    async def _live(self, req):
        if self._off():
            return _err(409, OFF)
        if self.viewers >= MAX_VIEWERS:
            return _err(409, "Too many viewers")
        self.viewers += 1
        loop, run, w = asyncio.get_running_loop(), self._run, req.writer
        gone = lambda: w.is_closing() or req.reader.at_eof()  # a closed tab is seen without waiting for a write
        vid, tok = None, object()
        try:
            s = self.get_settings()
            end = loop.time() + s["live_timeout_min"] * self.MINUTE
            try:
                vid = await run(self.cam.live_start, self._cfg("live"))
                # a failure already known gets a plain error: no tools (spawn failed), or busy while another
                # viewer's child is in its retry backoff
                frame = await run(self.cam.wait_frame, 0, 0)
            except CameraBusy as e:
                self._seen(e)
                return _err(409, str(e))
            except CameraError as e:
                self._seen(e)
                return _err(503, str(e))
            hdrs = [("Content-Type", "multipart/x-mixed-replace; boundary=" + BOUNDARY), ("Cache-Control", "no-store")]
            w.write(("HTTP/1.1 200 OK\r\n" + "".join("%s: %s\r\n" % kv for kv in hdrs + SECURITY)
                     + "Connection: close\r\n\r\n").encode("latin-1"))
            self._small_buffers(w)
            seq = 0
            # the page shows "Starting camera..." until the first part (startup ~8 s, manager watchdog 15 s)
            while not gone():
                left = end - loop.time()
                if left <= 0:
                    w.write(b"--" + BOUNDARY.encode() + b"--\r\n")
                    break
                if frame is None:
                    try:
                        frame = await run(self.cam.wait_frame, seq, min(self.SLICE, left))
                    except (CameraBusy, CameraError) as e:
                        self._seen(e)  # after live_stop the manager's err is gone: keep this one for status
                        break
                    if frame is None:
                        continue
                seq, jpg = frame
                frame = None  # one frame slot per viewer; wait_frame hands over only the newest
                self._seen(None)
                n = len(jpg)
                self._sent.setdefault(tok, time.monotonic())  # stall clock starts at the first frame
                w.write(b"--%s\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n"
                        % (BOUNDARY.encode(), n) + jpg + b"\r\n")
                del jpg
                # slow link: frames skip meanwhile; stalled (out of range, no FIN): dropped
                await asyncio.wait_for(w.drain(), min(self.DRAIN, max(0.1, end - loop.time())))
                self._sent[tok] = time.monotonic()  # delivered (to the network): count it now, not at write
                self._rate[1] += 1
                self._rate[2] += n
            await asyncio.wait_for(w.drain(), 5)
        except asyncio.TimeoutError:
            w.transport.abort()
        except (ConnectionError, OSError):
            pass
        finally:
            self.viewers -= 1
            self._sent.pop(tok, None)
            if vid is not None:
                try:
                    await run(self.cam.live_stop, vid)
                except CameraError:
                    pass  # module stopped: close() dropped every viewer
        return None


    async def _live_ws(self, req):
        proto = ws.csrf_protocol(req)
        if not proto:
            return Response.error(403)
        if self._off():
            return _err(409, OFF)
        s = self.get_settings()
        if s["live_codec"] == "mjpeg":
            return _err(409, "Live is set to MJPEG")
        if self.viewers >= MAX_VIEWERS:
            return _err(409, "Too many viewers")
        self.viewers += 1
        run, w, vid, tok = self._run, req.writer, None, object()
        try:
            cfg = self._cfg("live", "h264")
            try:
                vid = await run(self.cam.live_start, cfg)
                await run(self.cam.wait_aus, 0, 0)  # a failure already known gets a plain error (as _live)
            except CameraBusy as e:
                self._seen(e)
                return _err(409, str(e))
            except CameraError as e:
                self._seen(e)
                return _err(503, str(e))
            sock = await ws.accept(req, proto)
            if isinstance(sock, Response):
                return sock
            self._small_buffers(w)
            loop = asyncio.get_running_loop()
            end = loop.time() + s["live_timeout_min"] * self.MINUTE
            alive = loop.create_task(sock.keepalive())
            mux = ("fmt", "fmp4") in parse_qsl(req.query)
            out = loop.create_task(self._ws_out(sock, w, tok, cfg, end, mux))
            try:
                while await sock.recv() is not None:
                    pass  # the page sends nothing; recv answers pings and sees the close
            finally:
                alive.cancel()
                out.cancel()
                sock.abort()
        except (ConnectionError, OSError):
            pass
        finally:
            self.viewers -= 1
            self._sent.pop(tok, None)
            if vid is not None:
                try:
                    await run(self.cam.live_stop, vid)
                except CameraError:
                    pass  # module stopped: close() dropped every viewer
        return None

    async def _ws_out(self, sock, w, tok, cfg, end, mux=False):
        """Every access unit in order while the link keeps up. A frame made while the last one is still leaving
        (bytes left in the transport) is skipped, and so is every delta after it up to the next keyframe: after a
        stall the picture resumes current, never a replay. A frame stuck DRAIN s drops the viewer, as _live."""
        loop = asyncio.get_running_loop()
        try:
            hello = {"codec": CODEC, "width": cfg["width"], "height": cfg["height"], "fps": cfg["fps"]}
            await sock.send(CTRL + json.dumps(dict(hello, mime=MIME) if mux else hello).encode())
            seq, want_key, pending = 0, True, None  # pending: (bytes, since) of the frame still leaving
            init, frags, dts, dur = None, 0, 0, 0  # fmp4: (sps, pps) last sent in an init, fragments sent, next decode time
            while not sock.closed:
                left = end - loop.time()
                if left <= 0:
                    break
                try:
                    aus = await self._run(self.cam.wait_aus, seq, min(self.SLICE, left))
                except (CameraBusy, CameraError) as e:
                    self._seen(e)
                    break
                for n, key, ts, au in aus:
                    want_key |= n != seq + 1  # frames lost before us (ring moved on, new child): need a keyframe
                    seq = n
                    if pending and not w.transport.get_write_buffer_size():
                        self._sent[tok] = time.monotonic()  # delivered (to the network), counted as _live does
                        self._rate[1] += 1
                        self._rate[2] += pending[0]
                        pending = None
                    if pending:
                        if time.monotonic() - pending[1] > self.DRAIN:
                            return  # stalled: dropped (finally aborts)
                        want_key = True
                        continue
                    if want_key and not key:
                        continue
                    if mux:
                        sp = fmp4.params(au) if key else (None, None)
                        sp = sp if all(sp) else init
                        if sp is None:
                            continue  # a keyframe without SPS/PPS before any init: wait for one with them
                        if want_key or sp != init:
                            c = self._cfg("live")
                            dur = fmp4.TIMESCALE // c["fps"]
                            sock.write(INIT + fmp4.init_segment(*sp, c["width"], c["height"]))
                            init = sp
                        frags += 1
                        msg = FRAG + fmp4.fragment(frags, dts, dur, key, fmp4.sample(au))
                        dts += dur
                    else:
                        msg = FRAME + struct.pack(">BI", key, ts) + au
                    want_key = False
                    self._seen(None)
                    self._sent.setdefault(tok, time.monotonic())  # stall clock starts at the first frame
                    sock.write(msg)
                    pending = (len(au), time.monotonic())
        finally:
            sock.abort()  # also ends the route's recv()


MODULE = Camera
