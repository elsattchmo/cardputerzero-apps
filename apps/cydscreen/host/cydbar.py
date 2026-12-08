"""The control bar a tap shows over a playing video, and the top bar a hold shows over an app on the CYD (mode Apps):
their layout, their pixels (RGB565 LE, drawn into the picture cp0 sends) and which button a tap hits; the scaling
label and the hold's progress line drawn on a picture. All in source pixels; the caller maps taps from the screen
(Mirror)."""
import math
import struct

try:
    from PIL import Image, ImageDraw
except ImportError:   # Pillow is optional: then the bar is shapes only, no text
    Image = ImageDraw = None

BUTTONS = ("pause", "mute", "down", "up", "scale", "stop")
TOP_BUTTONS = ("close", "keyboard", "scale")
BUTTON_PX = 40   # on the screen: a finger hits it
TEXT_ROWS = 12   # the status line, in source rows (Pillow's default font)


def _c(r, g, b):
    return struct.pack("<H", (r >> 3) << 11 | (g >> 2) << 5 | b >> 3)


BG, KEY, ON, FG, DIM = _c(10, 12, 16), _c(48, 52, 62), _c(0, 120, 170), _c(232, 234, 238), _c(110, 116, 126)


def layout(w, h, scale_y, buttons=BUTTONS):
    """The bar at the bottom of a w x h picture whose rows the CYD draws scale_y screen rows tall."""
    bh = math.ceil(BUTTON_PX / scale_y)
    top = h - bh - TEXT_ROWS
    return {"top": top, "height": bh + TEXT_ROWS, "text_y": top + bh,
            "buttons": [(n, i * w // len(buttons), (i + 1) * w // len(buttons)) for i, n in enumerate(buttons)]}


def _time(s):
    s = int(s)
    return "%d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60) if s >= 3600 else "%d:%02d" % (s // 60, s % 60)


def status_text(state):
    if state.get("text"):   # a label for a moment (the scaling's name), or the top bar's line
        return state["text"]
    t = _time(state["position_s"]) + (" / " + _time(state["length_s"]) if state["length_s"] else "")
    if state["paused"]:
        return "paused · " + t
    return t + " · " + ("muted" if state["muted"] else "vol %d %%" % state["volume"] if state["sound"] else "no sound")


def draw(w, lay, state):
    """The bar's rows (lay["top"] onwards) as RGB565 LE. The top bar's state is just {"text": ...}."""
    h, bh = lay["height"], lay["text_y"] - lay["top"]
    px = bytearray(BG * (w * h))

    def rect(x0, y0, x1, y1, c):
        for y in range(y0, y1):
            px[2 * (y * w + x0):2 * (y * w + x1)] = c * (x1 - x0)

    def box(x0, y0, x1, y1, c):   # an outline, 2 px
        rect(x0, y0, x1, y0 + 2, c)
        rect(x0, y1 - 2, x1, y1, c)
        rect(x0, y0, x0 + 2, y1, c)
        rect(x1 - 2, y0, x1, y1, c)

    for name, x0, x1 in lay["buttons"]:
        lit = state.get("paused") if name == "pause" else state.get("muted") if name == "mute" else False
        rect(x0 + 1, 1, x1 - 1, bh - 1, ON if lit else KEY)
        fg = DIM if name in ("mute", "down", "up") and not state.get("sound", True) else FG
        cx, cy, s = (x0 + x1) // 2, bh // 2, max(2, min(x1 - x0, bh) // 4)   # the shape's centre, half its size
        if name == "pause" and state.get("paused"):   # play: a triangle pointing right
            for dy in range(-s, s + 1):
                rect(cx - s, cy + dy, cx - s + 2 * (s - abs(dy)) + 1, cy + dy + 1, fg)
        elif name == "pause":
            rect(cx - s, cy - s, cx - s // 3, cy + s + 1, fg)
            rect(cx + s // 3, cy - s, cx + s, cy + s + 1, fg)
        elif name == "mute":   # a speaker: a box and its cone
            rect(cx - s, cy - s // 2, cx - s // 3, cy + s // 2 + 1, fg)
            for dy in range(-s, s + 1):
                rect(cx - s // 3 + max(0, abs(dy) - s // 2), cy + dy, cx + s // 2, cy + dy + 1, fg)
        elif name == "stop":
            rect(cx - s, cy - s, cx + s + 1, cy + s + 1, fg)
        elif name == "close":   # an X
            for d in range(-s, s + 1):
                rect(cx + d - 1, cy + d, cx + d + 2, cy + d + 1, fg)
                rect(cx - d - 1, cy + d, cx - d + 2, cy + d + 1, fg)
        elif name in ("keyboard", "scale"):   # a keyboard: a box and its space bar; scaling: a box in a box
            box(cx - s - s // 2, cy - s, cx + s + s // 2 + 1, cy + s + 1, fg)
            if name == "keyboard":
                rect(cx - s // 2, cy + s // 3, cx + s // 2 + 1, cy + s // 3 + 2, fg)
            else:
                box(cx - s // 2, cy - s // 2, cx + s // 2 + 1, cy + s // 2 + 1, fg)
        else:   # - and +
            t = max(1, s // 3)
            rect(cx - s, cy - t // 2, cx + s + 1, cy - t // 2 + t, fg)
            if name == "up":
                rect(cx - t // 2, cy - s, cx - t // 2 + t, cy + s + 1, fg)
    if ImageDraw is not None:
        mask = Image.new("L", (w, h - bh))
        ImageDraw.Draw(mask).text((4, 0), status_text(state), fill=255)
        for i, v in enumerate(mask.tobytes()):
            if v > 127:
                o = 2 * (bh * w + i)
                px[o:o + 2] = FG
    return bytes(px)


def hit(lay, x, y):
    """The button at (x, y), or None: the whole bar's height counts (the status line too, under its button)."""
    if not lay["top"] <= y < lay["top"] + lay["height"]:
        return None
    return next((n for n, x0, x1 in lay["buttons"] if x0 <= x < x1), None)


def draw_progress(img, f, w=320, rows=3):
    """The hold's progress line along the bottom of a w-wide picture (a bytearray): f (0..1) of it lit."""
    h = len(img) // (2 * w)
    n = max(0, min(w, round(f * w)))
    for y in range(h - rows, h):
        img[2 * y * w:2 * (y + 1) * w] = ON * n + BG * (w - n)


def draw_frame(img, colour, x0, x1, y1, w=320, px=3):
    """A px-wide frame in colour (RGB565) around columns x0..x1 and rows 0..y1 of a w-wide picture (a bytearray)."""
    c = struct.pack("<H", colour)
    for y in range(y1 + 1):
        if y < px or y > y1 - px:
            img[2 * (y * w + x0):2 * (y * w + x1 + 1)] = c * (x1 - x0 + 1)
        else:
            img[2 * (y * w + x0):2 * (y * w + x0 + px)] = c * px
            img[2 * (y * w + x1 + 1 - px):2 * (y * w + x1 + 1)] = c * px


def draw_label(img, text, w=320):
    """text in a box across the middle of a w-wide picture (a bytearray); without Pillow the box only."""
    h = len(img) // (2 * w)
    bw, bh = min(w, 6 * len(text) + 16), 20
    x0, y0 = (w - bw) // 2, (h - bh) // 2
    for y in range(y0, y0 + bh):
        img[2 * (y * w + x0):2 * (y * w + x0 + bw)] = KEY * bw
    if ImageDraw is not None:
        mask = Image.new("L", (bw, bh))
        ImageDraw.Draw(mask).text((8, 4), text, fill=255)
        for i, v in enumerate(mask.tobytes()):
            if v > 127:
                o = 2 * ((y0 + i // bw) * w + x0 + i % bw)
                img[o:o + 2] = FG
