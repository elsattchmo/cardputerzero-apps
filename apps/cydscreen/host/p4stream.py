"""Wireless P4 picture policy and single-owner CM0 JPEG encoder."""
import ctypes as c
from ctypes.util import find_library
from functools import lru_cache
import logging
from pathlib import Path

MODES = {"auto": "Auto", "sharp": "Sharp", "balanced": "Balanced",
         "smooth": "Smooth", "performance": "Performance"}
SIZES = {"sharp": (800, 480), "balanced": (640, 384),
         "smooth": (480, 288), "performance": (400, 240)}
RATES = ("20", "30", "45", "60")


def rate(value):
    return int(value) if value in RATES else 30


LEVELS = ("balanced", "smooth", "performance")
log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _scaler():
    """Use FFmpeg's installed libraries without requiring development headers."""
    sw, av = find_library("swscale"), find_library("avutil")
    if not sw or not av:
        raise OSError("FFmpeg scaler unavailable")
    lib, util = c.CDLL(sw), c.CDLL(av)
    ptr, num = c.c_void_p, c.c_int
    util.av_get_pix_fmt.argtypes = [c.c_char_p]
    lib.sws_getContext.argtypes = [num]*7 + [ptr]*3
    lib.sws_getContext.restype = ptr
    lib.sws_freeContext.argtypes = [ptr]
    lib.sws_freeContext.restype = None
    lib.sws_scale.argtypes = [ptr, c.POINTER(ptr), c.POINTER(num), num, num, c.POINTER(ptr), c.POINTER(num)]
    return lib, util.av_get_pix_fmt(b"yuv420p"), util.av_get_pix_fmt(b"rgb565le")


def yuv_header(header):
    """YUV4MPEG2 header from our yuv420p pipe. Keep sample aspect for anamorphic sources."""
    fields = header.split()
    values = {s[:1]: s[1:] for s in fields[1:]}
    if fields[:1] != [b"YUV4MPEG2"] or values.get(b"C", b"420") not in (b"420", b"420jpeg", b"420mpeg2", b"420paldv"):
        raise ValueError("expected planar 4:2:0 video")
    w, h = int(values.get(b"W", 0)), int(values.get(b"H", 0))
    if min(w,h) < 1 or w*h > 4096*2160 or max(w,h) > 8192:
        raise ValueError("unsupported video size")
    a,b = map(int, values.get(b"A", b"1:1").split(b":"))
    if min(a,b) <= 0:
        a = b = 1
    return w,h,a,b


def fit_video(src, target):
    w,h,a,b = src
    tw,th = target
    ratio = w*a / (h*b)
    return max(1, min(tw, round(th*ratio))), max(1, min(th, round(tw/ratio)))


class AdaptiveVideo:
    """Fit the newest decoded YUV frame once, directly into a JPEG-sized RGB565 frame."""
    def __init__(self, fps):
        self.lib, self.yuv, self.rgb = _scaler()
        self.policy = Stream()
        self.policy.fps = fps
        self.ctx = self.key = None

    def close(self):
        if self.ctx:
            self.lib.sws_freeContext(self.ctx)
            self.ctx = self.key = None

    def convert(self, frame, target):
        src, raw = frame
        w,h,_,_ = src
        tw,th = target
        cw,ch = (w+1)//2, (h+1)//2
        if len(raw) != w*h + 2*cw*ch:
            raise ValueError("incomplete YUV frame")
        if self.key != (src, target):
            self.close()
            dw,dh = self.fit = fit_video(src, target)
            self.ctx = self.lib.sws_getContext(w,h,self.yuv,dw,dh,self.rgb,1,None,None,None)
            if not self.ctx:
                raise ValueError("video scaler unavailable")
            self.key = src, target
            # Separate aligned rows keep SIMD padding out of the black borders.
            self.stride = (2*dw+63) & ~63
            self.buf = c.create_string_buffer(self.stride*dh+64)
            self.dst = (c.c_void_p*4)(c.addressof(self.buf))
            self.pitch = (c.c_int*4)(self.stride)
            self.steps = (c.c_int*4)(w,cw,cw)
        dw,dh = self.fit
        padded = raw + bytes(64)
        addr = c.cast(c.c_char_p(padded), c.c_void_p).value
        planes = (c.c_void_p*4)(addr,addr+w*h,addr+w*h+cw*ch)
        if self.lib.sws_scale(self.ctx, planes, self.steps, 0, h, self.dst, self.pitch) != dh:
            raise ValueError("incomplete scaled frame")
        if dw == tw and self.stride == tw*2:
            pixels = self.buf[:2*tw*dh]
        else:
            left = bytes(2*((tw-dw)//2))
            right = bytes(2*(tw-dw)-len(left))
            pixels = b"".join(left + self.buf[i:i+2*dw] + right for i in range(0, self.stride*dh, self.stride))
        top = (th-dh)//2
        return bytes(2*tw*top) + pixels + bytes(2*tw*(th-dh-top))


class PatternHUD:
    """One cached RGB565 strip per second. Sample actual player intervals before encode."""
    def __init__(self):
        self.start = self.last = None
        self.count = self.peak = 0
        self.key = None
        self.metrics = ("--", "--", "--")

    def draw(self, frame, w, h, mode, target, now):
        if self.start is None:
            self.start = self.last = now
        else:
            self.peak = max(self.peak, now - self.last)
            self.last = now
            self.count += 1
            elapsed = now - self.start
            if elapsed >= 1:
                self.metrics = ("%.1f" % (self.count / elapsed), "%.1f" % (1000 * elapsed / self.count),
                                "%.0f" % (1000 * self.peak))
                self.start, self.count, self.peak = now, 0, 0
        key = (w,h,mode,target,self.metrics)
        if key != self.key:
            import cairo
            fps, avg, peak = self.metrics
            lines = ("PLAYER  %s FPS     %dx%d" % (fps,w,h),
                     "%s  /  %d FPS     AVG %s ms    MAX %s ms" % (mode.upper(),target,avg,peak))
            rows = min(h, round(w*.154))
            surface = cairo.ImageSurface(cairo.FORMAT_RGB16_565, w, rows)
            ctx = cairo.Context(surface)
            ctx.set_source_rgb(.025,.055,.09)
            ctx.paint()
            ctx.select_font_face("DejaVu Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            for line, scale, baseline, colour in zip(lines, (.061,.039), (.069,.131), ((1,1,1),(.35,.93,1))):
                ctx.set_font_size(w*scale)
                width = ctx.text_extents(line)[4]
                if width > w*.95:
                    ctx.set_font_size(w*scale*w*.95/width)
                ctx.move_to(w*.024, w*baseline)
                ctx.set_source_rgb(*colour)
                ctx.show_text(line)
            surface.flush()
            self.strip = bytes(surface.get_data())
            self.key = key
        return self.strip + frame[len(self.strip):]


class Encoder:
    def __init__(self, w, h, quality):
        self.lib = c.CDLL(str(Path(__file__).resolve().with_name("p4jpeg.so")), use_errno=True)
        self.output = c.create_string_buffer(1024 * 1024)
        self.key = w, h, quality
        if self.lib.jpeg_open(b"/dev/video31", w, h, quality):
            raise OSError(c.get_errno(), "opening V4L2 JPEG encoder")

    def encode(self, raw):
        n = self.lib.jpeg_encode(raw, len(raw), self.output, len(self.output))
        if n < 0:
            raise OSError(c.get_errno(), "V4L2 JPEG encode")
        return self.output[:n]

    def close(self):
        self.lib.jpeg_close()


class GroveBudget:
    """Use actual JPEG sizes and UART wire time, independent of playback stalls."""
    def __init__(self, baud, fps):
        self.baud, self.fps = baud, min(20, fps)
        self.level = 2
        self.quality = 35
        self.bytes = self.frames = self.good = self.slow = 0

    def observe(self, n):
        self.bytes += n
        self.frames += 1
        if self.frames < 12:
            return
        load = self.bytes * 10 * self.fps / (self.frames * self.baud)
        self.frames = self.bytes = 0
        self.good = self.good + 1 if load < .65 else 0
        self.slow = self.slow + 1 if load > .94 else 0
        if self.slow >= 2:
            if self.level < 2:
                self.level += 1
            else:
                self.quality = max(30, self.quality - 5)
            self.slow = 0
        elif self.good >= 5:
            if self.quality < 40:
                self.quality += 5
            elif self.level > 0:
                self.level -= 1
            self.good = 0


class Stream:
    """One per wireless session. Scale only the encoded frame, never the UI or touch space."""
    def __init__(self):
        self.grove = None
        self.encoder = None
        self.failed = False
        self.mode = "auto"
        self.fps = 30
        self.frames = 0
        self.reset()

    def reset(self):
        self.level = self.streak = self.fast = 0
        self.samples = []
        self.slow = self.stable = 0
        self.retry = 0
        self.last = None
        self.size = None

    def close(self):
        if self.encoder:
            self.encoder.close()
            self.encoder = None

    def choose(self, now, motion):
        if self.grove and motion and self.mode == "auto":
            return SIZES[LEVELS[self.grove.level]]
        # Isolated edits use the existing native dirty rectangles. A video or
        # three successive changes start a moving picture. Ignore idle gaps.
        dt = now - self.last if self.last is not None else 1
        self.last = now
        if dt > .20:
            self.streak = self.fast = 0
            self.samples.clear()
            self.slow = self.stable = self.retry = 0
            self.level = int(motion and self.fps > 30)
        self.streak += 1
        if self.mode != "auto":
            return SIZES[self.mode]
        if not motion and self.streak < 3:
            return None
        # Average a block so alternating quick and slow frames still count.
        # Demand sustained headroom before increasing the encoded area.
        target = self.fps if motion else 30
        if 0 < dt <= .20:
            self.samples.append(dt)
            self.fast = self.fast + 1 if dt < .84 / target else 0
            if len(self.samples) >= 10:
                elapsed = sum(self.samples)
                self.samples.clear()
                # Ignore a slow startup block. At the source cap dt cannot show
                # extra headroom, so occasionally retry a dropped quality level.
                self.slow = self.slow + 1 if elapsed > 10 / (.84 * target) else 0
                self.stable = self.stable + 10 if elapsed <= 10 / (.95 * target) else 0
                if self.slow >= 2 and self.level < len(LEVELS) - 1:
                    self.level += 1
                    self.fast = self.stable = self.slow = 0
                elif self.stable >= 3 * target and self.level > int(motion and target > 30) and now >= self.retry:
                    self.level -= 1
                    self.fast = self.stable = self.slow = 0
                    self.retry = now + 15
            if self.fast >= 45:
                self.level = max(0, self.level - 1)
                self.samples.clear()
                self.fast = 0
        return SIZES[LEVELS[self.level]]

    def compress(self, raw, size, quality, limit):
        if self.failed:
            return None
        try:
            key = (*size, quality)
            if self.encoder is None or self.encoder.key != key:
                self.close()
                self.encoder = Encoder(*key)
            data = self.encoder.encode(bytes(raw))
        except (OSError, AttributeError) as exc:
            self.close()
            self.failed = True
            log.warning("P4 hardware JPEG unavailable, using normal encoder: %s", exc)
            return None
        if len(data) + 4 > limit:
            return None
        self.frames += 1
        return data
