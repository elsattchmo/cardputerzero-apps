"""What the CYD can do per setup, how it is connected and powered (the service computes it; the UIs only show it)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from test_cydscreen import cz  # noqa: E402

NAMES = {"firmware", "scan", "monitor", "sleep", "bench", "video"}


def caps(setup, kind=None, linked=True, asleep=False, fw_why=None, video_why=None, busy="none"):
    kind = kind or {"grove": "grove", "usb": "usb", "grove_wifi": "grove", "wifi": "wifi", "p4_uart": "grove", "p4_auto": "usb"}[setup]
    return cz.capabilities(setup, kind, linked, asleep, fw_why, video_why, busy)


class Caps(unittest.TestCase):
    def test_every_setup_has_every_name(self):
        for s in cz.SETUPS:
            self.assertEqual(set(caps(s)), NAMES)

    def test_cable_setups_can_do_everything(self):
        for s in ("grove", "usb", "grove_wifi"):
            for n, c in caps(s).items():
                self.assertEqual(c, {"ok": True}, (s, n))

    def test_wifi_firmware_needs_a_cable(self):
        c = caps("wifi")
        self.assertEqual(c["firmware"], {"ok": False, "why": "needs a cable: plug in Grove or USB"})

    def test_wifi_scan_and_monitor_allowed(self):
        c = caps("wifi")
        self.assertTrue(c["scan"]["ok"])
        self.assertTrue(c["monitor"]["ok"])
        self.assertTrue(c["bench"]["ok"] and c["video"]["ok"])

    def test_wifi_sleep_is_backlight_only(self):
        c = caps("wifi")["sleep"]
        self.assertTrue(c["ok"])
        self.assertIn("backlight off only", c["note"])

    def test_not_linked(self):
        for s in cz.SETUPS:
            for n, c in caps(s, linked=False).items():
                self.assertEqual(c, {"ok": False, "why": "no CYD link"}, (s, n))

    def test_asleep(self):
        c = caps("grove", asleep=True)
        for n in ("firmware", "scan", "monitor", "bench", "video"):
            self.assertEqual(c[n]["why"], "the CYD is asleep (it wakes while this page is open)")
        self.assertTrue(c["sleep"]["ok"])

    def test_busy_and_asleep_override(self):
        c = caps("grove", busy="monitor")
        for n in ("firmware", "scan", "monitor", "bench", "video"):
            self.assertEqual(c[n], {"ok": False, "why": "busy: monitor"})
        self.assertTrue(c["sleep"]["ok"])

    def test_firmware_why_is_passed_on(self):
        c = caps("usb", fw_why="the CardputerZero is on battery: plug its charger in first")
        self.assertEqual(c["firmware"]["why"], "the CardputerZero is on battery: plug its charger in first")
        self.assertTrue(c["scan"]["ok"])

    def test_firmware_already_on_it_is_a_can(self):
        c = caps("usb", fw_why="firmware 0.12.1" + cz.FW_CURRENT)
        self.assertEqual(c["firmware"], {"ok": True, "note": "up to date"})
        self.assertEqual(caps("usb", fw_why="firmware 0.12.1" + cz.FW_CURRENT, busy="scan")["firmware"],
                         {"ok": False, "why": "busy: scan"})

    def test_video_why_is_passed_on(self):
        self.assertEqual(caps("usb", video_why="no video")["video"], {"ok": False, "why": "no video"})

    def test_connected_text(self):
        self.assertEqual(cz.connected_text("grove", "2500000", {}), "Grove, 2.5 Mbaud")
        self.assertEqual(cz.connected_text("grove", 1500000, {}), "Grove, 1.5 Mbaud")
        self.assertEqual(cz.connected_text("grove", "2000000", {}), "Grove, 2 Mbaud")
        self.assertEqual(cz.connected_text("usb", "", {}), "USB")
        self.assertEqual(cz.connected_text("wifi", "", {"ssid": "Lab", "rssi": "-46", "ip": "10.252.128.253"}),
                         'Wi-Fi "Lab", -46 dBm, 10.252.128.253')
        self.assertEqual(cz.connected_text(None, "", {}), "not linked")

    def test_powered_text(self):
        self.assertEqual(cz.powered("grove", True), {"by": "cp0_grove", "text": "by cp0 through Grove"})
        self.assertEqual(cz.powered("grove_wifi", True)["by"], "cp0_grove")
        self.assertEqual(cz.powered("usb", False), {"by": "cp0_usb", "text": "by cp0 through USB"})
        self.assertEqual(cz.powered("wifi", True)["text"], "by cp0 through Grove")   # 5V left on: say what is true
        self.assertEqual(cz.powered("wifi", False), {"by": "own", "text": "by its own supply"})




class JoinReason(unittest.TestCase):
    def test_words(self):
        self.assertIn("can't see it", cz.join_reason(201))
        for code in (2, 15, 202, 204):
            self.assertEqual(cz.join_reason(code), "wrong password")
        self.assertEqual(cz.join_reason(None), "wrong password or out of range")
        self.assertEqual(cz.join_reason(0), "wrong password or out of range")
        self.assertEqual(cz.join_reason(203), "assoc failed")
        self.assertEqual(cz.join_reason(77), "reason 77")


if __name__ == "__main__":
    unittest.main()
