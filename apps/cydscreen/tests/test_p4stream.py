import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import cydscreen as cy
import p4stream


class GroveData(unittest.TestCase):
    def test_uart_stream(self):
        m = mirror("p4_uart")
        self.assertEqual((m.stream.transport, m.window), ("p4_uart", 1))
        self.assertNotIn("p4_uart", cy.GROVE_SETUPS)
        self.assertEqual(cy.powered("p4_uart", True)["by"], "own")
        svc = cy.Service.__new__(cy.Service)
        svc.cfg = cy.Settings()
        svc.cfg.values["setup"] = "p4_uart"
        self.assertEqual(svc.candidates(), [(cy.GROVE_PORT, "grove")])
        with patch.object(cy, "led") as led:
            svc.grove_setup()
            led.assert_called_once_with("grove_fun", 0)

    def test_auto_order_and_no_power(self):
        svc = cy.Service.__new__(cy.Service)
        svc.cfg = cy.Settings()
        svc.cfg.values.update(setup="p4_auto", wifi_radio="on", radio_board="p4:test",
                              wifi_ssid="test", cyd_ip="192.0.2.2")
        with patch.object(cy, "usb_ports", return_value=[("/dev/ttyACM0", ())]), patch.object(cy, "led") as led:
            self.assertEqual(svc.candidates(), [("/dev/ttyACM0", "usb"), (cy.GROVE_PORT, "grove"),
                                                 ("wifi:192.0.2.2", "wifi")])
            svc.grove_setup()
            led.assert_called_once_with("grove_fun", 0)
            svc.cfg.values["wifi_radio"] = "off"
            self.assertEqual(len(svc.candidates()), 2)
        self.assertNotIn("p4_auto", cy.GROVE_SETUPS)

    def test_old_receiver_retains_base_speed(self):
        svc = cy.Service.__new__(cy.Service)
        svc.cfg = cy.Settings()
        svc.cfg.values["baud"] = "3000000"
        info = {"caps": {"board": "p4"}, "fw": "1.3.3"}
        with patch.object(cy, "handshake", return_value=(info, 1500000)) as hs:
            self.assertEqual(svc.p4_handshake(Mock(), 0)[1], 1500000)
            self.assertEqual(hs.call_count, 1)
            info["fw"] = "1.3.4"
            hs.side_effect = [(info, 1500000), (info, 3000000)]
            self.assertEqual(svc.p4_handshake(Mock(), 0)[1], 3000000)

    def test_wire_budget_hysteresis_and_fixed_resolution(self):
        s = p4stream.Stream()
        s.grove = b = p4stream.GroveBudget(2000000, 30)
        self.assertEqual(b.fps, 20)
        self.assertEqual(s.choose(1, True), (400, 240))
        for _ in range(120):
            b.observe(3200)
        self.assertEqual(s.choose(3, True), (480, 288))
        for _ in range(24):
            b.observe(16500)
        self.assertEqual(s.choose(4, True), (400, 240))
        s.mode = "sharp"
        self.assertEqual(s.choose(5, True), (800, 480))

    def test_auto_rechecks_usb_and_discards_stale_candidates(self):
        svc = cy.Service.__new__(cy.Service)
        svc.cfg = cy.Settings()
        svc.cfg.load = Mock()
        svc.cfg.values.update(setup="p4_auto", radio_board="p4:test", wifi_radio="on",
                              wifi_ssid="test", cyd_ip="192.0.2.2")
        svc.ctl, svc.stored_check, svc.grove_setup = Mock(), Mock(), Mock()
        svc.grove_powered, svc.relink_to = False, None
        svc.session = Mock(side_effect=[None, True])
        with patch.object(cy, "usb_ports", return_value=[("/dev/ttyACM0", ())]):
            svc.link_once()
            self.assertEqual([c.args[1] for c in svc.session.call_args_list], ["usb", "grove"])
            svc.kind = "grove"
            self.assertTrue(svc.p4_upgrade(5))
            self.assertFalse(svc.p4_upgrade(6))
            svc.kind = "usb"
            self.assertFalse(svc.p4_upgrade(10))
        with patch.object(cy, "usb_ports", return_value=[]):
            svc.p4_quiet_until = float("inf")
            svc.session = Mock(return_value=True)
            svc.link_once()
            svc.session.assert_called_once_with("wifi:192.0.2.2", "wifi")

    def test_uart_recovery_stops_on_first_reply(self):
        link = Mock()
        link.request.side_effect = [cy.LinkError("lost"), b"ok"]
        self.assertTrue(cy.grove_resync(link))
        self.assertEqual(link.request.call_count, 2)
        link.request.side_effect = cy.LinkGone("closed")
        with self.assertRaises(cy.LinkGone):
            cy.grove_resync(link)

    def test_reserved_uart_pins(self):
        link = Mock()
        pins = [(j, p, 1) for j, p in cy.JP1_PINS.items() if p not in (30, 31)]
        raw = b"".join(bytes(r) for r in pins)
        link.request.return_value = raw
        self.assertEqual(cy.read_jp1(link), tuple(pins))
        for bad in (raw[:-1], raw[:-1] + bytes([3]), raw[:3]*8):
            link.request.return_value = bad
            with self.assertRaises(cy.LinkError):
                cy.read_jp1(link)


def mirror(kind="wifi", mode="auto"):
    caps = dict(board="p4", features={"jpeg_hw", "view_fit", "zlib"},
                max_payload=65535, max_rect_pix=384000, queue_bytes=1048576)
    info = dict(w=800, h=480, bar_y=480, caps=caps)
    with patch.object(cy, "jpeg_encoder", return_value=Mock()):
        m = cy.Mirror(cy.Link(SimpleNamespace()), SimpleNamespace(w=800, h=480, motion=True), info)
    m.configure_stream(kind, mode)
    m.out = []
    return m


class Picture(unittest.TestCase):
    def test_direct_smooth(self):
        m = mirror(mode="smooth")
        m.info["fw"] = "1.2.7"
        m.info["caps"]["features"].add("zoom")
        m.set_source(SimpleNamespace(w=480,h=288,adaptive=None,direct_mode="smooth"),75)
        raw = bytes(480*288*2)
        with patch.object(m.stream,"compress",return_value=b"jpg") as encode:
            m.send_frame(None,raw)
            self.assertEqual(encode.call_args.args[1],(480,288))
            self.assertEqual(len(encode.call_args.args[0]),len(raw))
        self.assertEqual(m.out[-1][1][:4],bytes([160,0,0,0]))
        self.assertEqual(m.fitted(),(5/3,5/3,0,0))

    def test_native_fit(self):
        geo = p4stream.yuv_header(b"YUV4MPEG2 W640 H360 A1:1 C420jpeg")
        self.assertEqual(p4stream.fit_video(geo,(480,288)),(480,270))
        with self.assertRaises(ValueError):
            p4stream.yuv_header(b"YUV4MPEG2 W640 H360 C420p10")
        try:
            scaler = p4stream.AdaptiveVideo(60)
        except OSError:
            self.skipTest("no libswscale")
        self.addCleanup(scaler.close)
        raw = bytes([235])*(640*360)+bytes([128])*(640*180)
        for w,h in ((480,288),(400,240),(640,384)):
            out = scaler.convert((geo,raw),(w,h))
            self.assertEqual(len(out),w*h*2)
            self.assertEqual(out[:2*w],bytes(2*w))
            self.assertTrue(any(out[w*h:w*h+2]))

    def test_policy(self):
        s = p4stream.Stream()
        self.assertIsNone(s.choose(0, False))
        self.assertIsNone(s.choose(.03, False))
        self.assertEqual(s.choose(.06, False), (640, 384))
        t = .06
        for target in ((480, 288), (400, 240)):
            for _ in range(20):
                t += .06
                size = s.choose(t, True)
            self.assertEqual(size, target)
        for _ in range(45):
            t += .02
            size = s.choose(t, True)
        self.assertEqual(size, (480, 288))
        self.assertIsNone(s.choose(t + 1, False))
        self.assertEqual(s.choose(t + 1.03, True), (640, 384))

    def test_rates_and_mixed_frame_times(self):
        self.assertEqual(p4stream.rate("120"), 30)
        for fps in (20, 30, 45, 60):
            s = p4stream.Stream()
            s.fps = fps
            self.assertEqual(s.choose(0, True), (640, 384) if fps <= 30 else (480, 288))
            t = 0
            for i in range(20):
                t += (.9 if i % 2 else 1.7) / fps
                size = s.choose(t, True)
            self.assertEqual(size, (480, 288) if fps <= 30 else (400, 240))
            self.assertIsNone(s.choose(t + 1, False))

    def test_paced_recovery_and_transient(self):
        s = p4stream.Stream()
        t = 0
        s.choose(t, True)
        for i in range(20):
            t += .05
            size = s.choose(t, True)
            if i == 9:
                self.assertEqual(size, (640, 384))
        self.assertEqual(size, (480, 288))
        for i in range(90):
            t += 1/30
            size = s.choose(t, True)
        self.assertEqual(size, (640, 384))

    def test_retry_holds_one_player_and_restores_quality(self):
        cfg = dict(mode="apps", setup="wifi", cyd_ip="10.77.0.159")
        svc = SimpleNamespace(cfg=cfg, mode="apps", live=None)
        ctl = cy.Control(svc)
        video = ctl.vsrc = Mock(state="playing", paused=False)
        m = SimpleNamespace(src=video, stream=SimpleNamespace(fps=45), video_q=75, half=False)
        ctl.hold_video(m)
        ctl.drain("no CYD link")
        self.assertIs(ctl.vsrc, video)
        new = Mock()
        ctl.check_reconnect(new)
        new.set_source.assert_called_once_with(video, 75, False)
        self.assertEqual(new.stream.fps, 45)
        self.assertIsNone(ctl.reconnect)
        video.close.assert_not_called()

    def test_retry_timeout_user_stop_and_changed_peer(self):
        for reason in ("timeout", "stop", "changed peer"):
            cfg = dict(mode="apps", setup="wifi", cyd_ip="10.77.0.159")
            svc = SimpleNamespace(cfg=cfg, mode="apps", live=None)
            ctl = cy.Control(svc)
            v = ctl.vsrc = Mock(state="playing", paused=False, msg="")
            v.stats.return_value = {}
            m = SimpleNamespace(src=v, stream=SimpleNamespace(fps=45), video_q=75, half=False)
            with patch.object(cy.time, "monotonic", return_value=10):
                ctl.hold_video(m)
            if reason == "changed peer":
                cfg["cyd_ip"] = "10.77.0.160"
            ctl.vstop = reason == "stop"
            with patch.object(cy.time, "monotonic", return_value=46 if reason == "timeout" else 12):
                ctl.check_reconnect()
            self.assertIsNone(ctl.vsrc)
            self.assertIsNone(ctl.reconnect)
            v.close.assert_called_once()

    def test_clock_only_for_supported_wifi_video(self):
        for kind, fw, rate, video, paced in (
                ("wifi","1.3.0",20,75,False), ("wifi","1.3.0",30,75,True), ("wifi","1.2.9",30,75,False),
                ("wifi","1.3.0",30,None,False), ("usb","1.3.0",30,75,False),
                ("wifi","1.3.0",45,75,False), ("wifi","1.3.0",60,75,False)):
            m = mirror(kind)
            m.info["fw"], m.stream.fps, m.video_q = fw, rate, video
            m._stream_view((400,240))
            self.assertEqual(len(m.out[-1][1]),6 if paced else 5)
            if paced:
                self.assertEqual(m.out[-1][1][-1],30)
            m._stream_view(None)
            self.assertEqual(len(m.out[-1][1]),5)

    def test_auto_refine_native(self):
        m = mirror()
        raw = bytes(800*480*2)
        with patch.object(m.stream, "compress", return_value=b"jpg"):
            m.send_frame(None, raw)
        self.assertEqual([t for t, _, _ in m.out], [cy.VIEW, cy.JPEG])
        self.assertEqual(m.stream.size, (640, 384))
        m.out.clear()
        m.refine(raw)
        self.assertEqual([t for t, _, _ in m.out], [cy.VIEW, cy.FILL])
        self.assertIsNone(m.stream.size)
        self.assertIsNone(m.lossy)

    def test_fixed_modes(self):
        for name, size in p4stream.SIZES.items():
            m = mirror(mode=name)
            with patch.object(m.stream, "compress", return_value=b"jpg"):
                m.send_frame(None, bytes(800*480*2))
            self.assertEqual(m.stream.size, size)
            self.assertEqual(m.out[-1][-1], "jpeg_hw")
            self.assertEqual(m.screen_to_source(400, 240), (400, 240))

    def test_hardware_failure_and_oversize(self):
        s = p4stream.Stream()
        with patch.object(p4stream, "Encoder", side_effect=OSError()):
            self.assertIsNone(s.compress(b"", (640,384), 75, 65535))
            self.assertTrue(s.failed)
        s = p4stream.Stream()
        with patch.object(p4stream, "Encoder") as e:
            e.return_value.encode.return_value = bytes(65532)
            self.assertIsNone(s.compress(b"", (640,384), 75, 65535))
            self.assertFalse(s.failed)
            s.close()
            e.return_value.close.assert_called_once()

    def test_pattern_hud(self):
        try:
            import cairo
        except ImportError:
            self.skipTest("needs cairo")
        hud = p4stream.PatternHUD()
        for i in range(46):
            raw = bytes(400*240*2)
            frame = hud.draw(raw,400,240,"auto",45,i/45)
            self.assertEqual(len(frame),len(raw))
            self.assertEqual(frame[-800:],raw[-800:])
        self.assertEqual(hud.metrics,("45.0","22.2","22"))
        self.assertNotEqual(frame,raw)
        self.assertEqual(len(hud.draw(bytes(480*288*2),480,288,"smooth",45,1.1)),480*288*2)

    def test_quality_chosen_on_the_board(self):
        def cp0_screen(quality, codec="auto"):   # cp0's own 320x170 screen, enlarged by the board
            m = mirror()
            m.info["caps"]["quality"] = quality
            m.codec, m.src.motion = codec, False
            m.vw, m.vh, m.view_h = 320, 170, 192
            m.stream.compress = Mock(return_value=b"jpeg")
            m.jpeg = Mock(return_value=b"jpeg")
            m.send_frame(None, bytes(range(256)) * 425)
            return {t for t, *_ in m.out}
        self.assertEqual(cp0_screen(0), {cy.ZRECT})             # best: without any loss
        for quality in (1, 2, None):                            # None: a board without the choice
            self.assertIn(cy.JPEG, cp0_screen(quality))
        self.assertIn(cy.JPEG, cp0_screen(0, "jpeg"))           # an Encoding chosen on cp0 counts more
        m = mirror()                                            # Apps mode's 800x480 stays adaptive
        m.info["caps"]["quality"] = 0
        m.stream.compress = Mock(return_value=b"jpeg")
        self.assertTrue(m._stream_frame(bytes(800 * 480 * 2), True))

    def test_fast_takes_a_lower_jpeg_quality(self):
        for setting in (60, 80):   # 60 is the lowest the menu offers: Fast must still be lighter than Good
            cfg = SimpleNamespace(num=lambda key, lo, hi: setting)
            for quality, want in ((0, setting), (1, setting), (2, 40), (None, setting)):
                self.assertEqual(cy.picture_quality(cfg, {"caps": {"quality": quality}}), want)
            self.assertEqual(cy.picture_quality(cfg, {"caps": None}), setting)

    def test_usb_and_lossless(self):
        for kind in ("usb", "spi"):
            wired = mirror(kind)
            self.assertEqual(wired.stream.transport, kind)
            self.assertFalse(wired._stream_frame(b"", True))
        self.assertIsNone(mirror("grove").stream)
        m = mirror()
        m.codec = "zlib"
        self.assertFalse(m._stream_frame(b"", True))
        m.stream = None
        m.info["caps"]["board"] = "cyd"
        m.configure_stream("wifi", "sharp")
        self.assertIsNone(m.stream)
