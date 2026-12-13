"""The tap bar over a playing video (cydbar) and the mirror's side of it.

    python -m unittest discover -s apps/cydscreen/tests -v
"""
import os
import struct
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_cydscreen import Source, cz, frame, linked_cyd  # noqa: E402

import cydbar  # noqa: E402

STATE = {"paused": False, "muted": False, "volume": 60, "position_s": 42, "length_s": 596, "sound": True}


class Bar(unittest.TestCase):
    def test_layout_buttons_cover_the_width_in_order(self):
        lay = cydbar.layout(320, 170, 1.0)
        self.assertEqual([b[0] for b in lay["buttons"]], ["pause", "mute", "down", "up", "scale", "stop"])
        self.assertEqual((lay["buttons"][0][1], lay["buttons"][-1][2]), (0, 320))
        self.assertEqual(lay["top"] + lay["height"], 170)
        self.assertGreaterEqual(lay["text_y"] - lay["top"], 40)

    def test_buttons_are_40_screen_px_in_half_size(self):
        lay = cydbar.layout(160, 96, 2.0)   # half-size video, each row drawn twice
        self.assertGreaterEqual((lay["text_y"] - lay["top"]) * 2.0, 40)

    def test_status_text(self):
        self.assertEqual(cydbar.status_text(STATE), "0:42 / 9:56 · vol 60 %")
        self.assertEqual(cydbar.status_text(dict(STATE, volume=100, length_s=None)), "0:42 · vol 100 %")
        self.assertEqual(cydbar.status_text(dict(STATE, paused=True, length_s=None)), "paused · 0:42")
        self.assertEqual(cydbar.status_text(dict(STATE, muted=True)), "0:42 / 9:56 · muted")
        self.assertEqual(cydbar.status_text(dict(STATE, sound=False, position_s=3725)), "1:02:05 / 9:56 · no sound")

    def test_draw_size(self):
        lay = cydbar.layout(320, 170, 1.0)
        self.assertEqual(len(cydbar.draw(320, lay, STATE)), 2 * 320 * lay["height"])

    def test_draw_shows_the_state(self):
        lay = cydbar.layout(320, 170, 1.0)
        a = cydbar.draw(320, lay, STATE)
        self.assertNotEqual(a, cydbar.draw(320, lay, dict(STATE, paused=True)))
        self.assertNotEqual(a, cydbar.draw(320, lay, dict(STATE, muted=True)))
        self.assertNotEqual(a, cydbar.draw(320, lay, dict(STATE, volume=70)))   # the text

    def test_draw_without_pillow_is_shapes_only(self):
        lay = cydbar.layout(320, 170, 1.0)
        with mock.patch.object(cydbar, "ImageDraw", None):
            a = cydbar.draw(320, lay, STATE)
            self.assertEqual(len(a), 2 * 320 * lay["height"])
            self.assertEqual(a, cydbar.draw(320, lay, dict(STATE, volume=70)))   # no text
            self.assertNotEqual(a, cydbar.draw(320, lay, dict(STATE, paused=True)))   # the play shape
        self.assertNotEqual(a, cydbar.draw(320, lay, STATE))   # with Pillow: the text line too

    def test_six_buttons_hit(self):
        lay = cydbar.layout(320, 170, 1.0)
        self.assertEqual(cydbar.hit(lay, 5, lay["top"] + 2), "pause")
        self.assertEqual(cydbar.hit(lay, 315, lay["top"] + 2), "stop")
        self.assertEqual(cydbar.hit(lay, 160, lay["top"] + 2), "up")
        self.assertEqual(cydbar.hit(lay, 250, lay["top"] + 2), "scale")
        self.assertIsNone(cydbar.hit(lay, 100, lay["top"] - 1))
        self.assertIsNone(cydbar.hit(lay, 320, lay["top"] + 2))

    def test_top_bar_hit(self):
        lay = cydbar.layout(320, 170, 192 / 170, cydbar.TOP_BUTTONS)
        self.assertEqual([b[0] for b in lay["buttons"]], ["close", "keyboard", "scale"])
        self.assertEqual(lay["top"] + lay["height"], 170)
        self.assertEqual([cydbar.hit(lay, x, lay["top"] + 2) for x in (5, 160, 315)], ["close", "keyboard", "scale"])
        self.assertIsNone(cydbar.hit(lay, 160, lay["top"] - 1))
        self.assertEqual(len(cydbar.draw(320, lay, {"text": "Notes"})), 2 * 320 * lay["height"])

    def test_label_and_progress_draw_on_the_picture(self):
        img = bytearray(2 * 320 * 170)
        cydbar.draw_progress(img, 0.5)
        last = img[2 * 320 * 169:]
        self.assertEqual(last[:2 * 150], cydbar.ON * 150)     # the done half lit
        self.assertEqual(last[2 * 170:], cydbar.BG * 150)     # the rest a dark track
        img = bytearray(2 * 320 * 170)
        cydbar.draw_label(img, "Fill screen")
        self.assertNotEqual(img[2 * 320 * 85:2 * 320 * 86], bytes(640))   # a box across the middle
        self.assertEqual(img[:640], bytes(640))


class Mapping(unittest.TestCase):
    def mirror(self, w, h, **kw):
        cyd, link, info = linked_cyd("0.11.0")
        m = cz.Mirror(link, Source([frame(w, h)], w, h), info, follow_backlight=False, status=False)
        m.set_source(m.src, **kw)
        return m

    def test_tap_maps_through_zoom(self):
        # half-size video (zoom): a tap at the screen centre of the "stop" button hits "stop"
        m = self.mirror(160, 96, quality=50, half=True)
        self.assertEqual((m.view_h, m.zoom, m.ox), (96, True, 80))
        m.show_bar(STATE)
        _, x0, x1 = m.bar["buttons"][-1]
        cx, cy = (x0 + x1), (m.bar["top"] + m.bar["text_y"])   # source centre, drawn 2x2: screen = 2 * source
        self.assertEqual(cydbar.hit(m.bar, *m.screen_to_source(cx, cy)), "stop")
        self.assertEqual(m.screen_to_source(0, 0), (0, 0))
        self.assertEqual(m.screen_to_source(319, 191), (159, 95))

    def test_tap_maps_through_stretch_and_1_to_1(self):
        m = self.mirror(320, 170)
        m.set_fill("stretch")
        m.set_status(False)   # as the service does after set_fill: no offset when filled
        self.assertEqual(m.screen_to_source(10, 191), (10, 169))
        m.set_fill("off")
        m.set_status(False)   # centred: 11 rows above
        self.assertEqual(m.oy, 11)
        self.assertEqual(m.screen_to_source(10, 111), (10, 100))

    def test_picture_taps_map_back_to_the_screen(self):
        # jbweb's mirror taps the picture; source_to_screen undoes screen_to_source through zoom, offset and 1:1
        centred = self.mirror(320, 170)
        centred.set_fill("off")
        centred.set_status(False)
        for m in (self.mirror(160, 96, quality=50, half=True), self.mirror(320, 170), centred):
            for x, y in ((0, 0), (10, 20), (m.vw - 1, m.vh - 1)):
                self.assertEqual(m.screen_to_source(*m.source_to_screen(x, y)), (x, y))
        self.assertEqual(centred.source_to_screen(10, 100), (10, 111))

    def test_frame_and_touch_commands(self):
        import types
        import base64
        import zlib
        got = []
        m = self.mirror(320, 170)
        svc = types.SimpleNamespace(live=None, on_touch=lambda x, y, d: got.append((x, y, d)))
        ctl = cz.Control(svc)
        self.assertEqual(ctl.cmd_frame({}), cz._err("no CYD link"))
        svc.live = m
        self.assertEqual(ctl.cmd_frame({}), cz._err("no CYD picture yet"))
        m.shown, m.frames = bytes(range(256)) * 425, 7   # 320 x 170 RGB565
        r = ctl.cmd_frame({})
        self.assertEqual((r["w"], r["h"], r["seq"]), (320, 170, 7))
        self.assertEqual(zlib.decompress(base64.b64decode(r["z"])), m.shown)
        self.assertEqual(ctl.cmd_frame({"since": 7}), {"ok": True, "same": True})
        self.assertEqual(ctl.cmd_touch({"x": 10, "y": 20, "down": True}), {"ok": True})
        self.assertEqual(got, [m.source_to_screen(10, 20) + (True,)])
        self.assertFalse(ctl.cmd_touch({"x": 320, "y": 0, "down": True})["ok"])   # off the picture
        self.assertFalse(ctl.cmd_touch({"x": 1, "y": 1, "down": 1})["ok"])

    def test_bar_rows_stay_out_of_video_frames(self):
        m = self.mirror(160, 96, quality=50, half=True)
        m.jpeg = lambda pix, w, h, q: b"J" + struct.pack("<2H", w, h)   # a stand-in: its size, not a picture

        def bottoms():   # where each JPEG band of the frame ends
            return [struct.unpack_from("<H", p, 2)[0] + struct.unpack_from("<H", p, 7)[0]
                    for t, p, _ in m.out if t == cz.JPEG]
        m.out = []
        m.send_frame(None, frame(160, 96, 1))
        self.assertEqual(max(bottoms()), 96)
        self.assertFalse(m.bar_due)
        m.show_bar(STATE)
        self.assertTrue(m.bar_due)
        m.out = []
        a, b = frame(160, 96, 2), frame(160, 96, 3)
        m.send_frame(a, b)
        self.assertEqual(max(bottoms()), m.bar["top"])
        m.out = []
        m.send_frame(None, b)   # the whole picture again (a lost packet): above the bar, and the bar after it
        self.assertEqual(max(bottoms()), m.bar["top"])
        self.assertTrue(m.bar_due)
        m.out = []
        m.send_frame(b[:2 * 160 * m.bar["top"]] + a[2 * 160 * m.bar["top"]:], b)   # only the bar's rows changed
        self.assertEqual(m.out, [])
        m.show_bar(STATE)   # the same state: nothing to send again
        m.bar_due = False
        m.show_bar(STATE)
        self.assertFalse(m.bar_due)
        m.hide_bar()
        self.assertTrue(m.resend)   # the next frame covers the bar's rows again
        self.assertIsNone(m.bar)


if __name__ == "__main__":
    unittest.main()
