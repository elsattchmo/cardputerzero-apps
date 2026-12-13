"""JumpBox module: cp0's Wi-Fi networks through jumpboxd's `wifi` ctl commands (fake ctl socket)."""
import json
import time
import unittest

from jbweb.modules import BadReply
from jbweb.modules.jumpbox import _word, ctl_words, parse_wifi
from tests.test_modules import Base, jcall

WIFI = 'OK up "Home Wi-Fi" 72 idle "" "" "No Tailscale: stayed on Home" "Home Wi-Fi" - 72 5 1 1 Van "Home Wi-Fi" 40 -1 2 0 "a\\"b\\\\c" - -1 3600 0 1'
TS = "OK Running 100.64.0.2 tail.ts.net - -"
PSK = "hunter two 2!"


def c_ctl_word(line, n):
    """A line-for-line port of ctl_word() in apps/jumpbox/src/common/ctl.c: (word, rest) or None."""
    p = 0
    while p < len(line) and line[p] == " ":
        p += 1
    w = []
    if p >= len(line) or line[p] != '"':
        l = p
        while l < len(line) and line[l] not in ' "':
            l += 1
        if l == p or l - p >= n or (l < len(line) and line[l] == '"'):
            return None
        w, p = list(line[p:l]), l
    else:
        p += 1
        while True:
            if p >= len(line) or line[p] == "":
                return None
            if line[p] == '"':
                break
            if line[p] == "\\":
                p += 1
                if p >= len(line):
                    return None
            if len(w) + 1 >= n:
                return None
            w.append(line[p])
            p += 1
        p += 1
        if p < len(line) and line[p] != " ":
            return None
    while p < len(line) and line[p] == " ":
        p += 1
    return "".join(w), line[p:]


class WordTest(unittest.TestCase):
    def test_word_round_trips_through_the_daemons_parser(self):
        hostile = ['a"b', "\\", "trail\\", "-x", "-", "two  spaces", " lead", "trail ", 'q"', '"', "a b c", "é" * 16, "x" * 32,
                   'p"a\\s s"w\\' + "o" * 40, '"' * 31 + "\\" * 32]
        for v in hostile:
            n = 33 if len(v.encode()) <= 32 else 64
            for line in (_word(v), _word(v) + " " + _word("next")):
                got = c_ctl_word(line, 64)
                self.assertEqual(got and got[0], v, line)
            got = c_ctl_word(_word(v) + " " + _word("next"), 64)
            self.assertEqual(c_ctl_word(got[1], 64)[0], "next")   # and the next word is intact
        psk = ('"\\' * 30) + "abc"   # 63 chars
        self.assertEqual(len(psk), 63)
        self.assertEqual(c_ctl_word(_word(psk), 64)[0], psk)
        self.assertEqual(c_ctl_word(_word("x" * 32), 33)[0], "x" * 32)   # ssid_word's 33-byte buffer

    def test_reply_words_round_trip_too(self):
        for v in ['a"b', "\\", "trail\\", "-x", "", "a b"]:
            self.assertEqual(ctl_words(_word(v) + " tail"), [v, "tail"])

    def test_parser_is_linear_on_hostile_replies(self):
        for bad in ("a" * 8000 + '"', 'a "' + "\\" * 4000, '"' + "a" * 8000, ("a" * 50 + " ") * 160 + '"x'):
            t = time.monotonic()
            with self.assertRaises(BadReply):
                ctl_words(bad)
            self.assertLess(time.monotonic() - t, 0.05)


class WifiTest(Base):
    def reply(self, line):
        if line == "wifi":
            return (WIFI + "\n").encode()
        if line == "ts":
            return getattr(self, "reply_ts", (TS + "\n").encode())
        if line == "wifi scan":
            return b'OK "Cafe Net" 55 1 Open 80 0\n'
        if line.startswith("wifi "):
            return self.wifi_reply
        if line == "autojoin":
            return b'OK idle "Home Wi-Fi" waiting "" Pixel\n'
        if line == "get wifi_autojoin":
            return b"OK 1\n"
        if line == "get bt_autojoin":
            return b"OK 0\n"
        if line == "get wifi_order":
            return b"OK u1,u2\n"
        if line == "get bt_pref":
            return b"OK aa:bb:cc:dd:ee:ff:1,11:22:33:44:55:66:0\n"
        return self.ok_reply

    wifi_reply = b"OK\n"
    ok_reply = b"OK\n"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.mods.load()

    async def act(self, name, obj=None):
        self.fake.got.clear()
        st, b = await jcall(self.port, "POST", "/api/m/jumpbox/" + name, obj or {})
        return st, b, [l for l in self.lines() if l not in ("status", "profiles", "wifi", "ts")]

    async def test_state(self):
        st, b, _ = await self.act("wifi-state")
        self.assertEqual(st, 200)
        self.assertEqual((b["state"], b["ssid"], b["signal"], b["step"], b["note"]), ("up", "Home Wi-Fi", 72, "idle", "No Tailscale: stayed on Home"))
        self.assertEqual(b["nets"], [{"ssid": "Home Wi-Fi", "via": "-", "signal": 72, "age": 5, "prio": 1, "auto": True},
                                     {"ssid": "Van", "via": "Home Wi-Fi", "signal": 40, "age": -1, "prio": 2, "auto": False},
                                     {"ssid": 'a"b\\c', "via": "-", "signal": -1, "age": 3600, "prio": 0, "auto": True}])
        self.assertEqual(b["ts"], {"state": "Running", "addr": "100.64.0.2"})

    async def test_reachable_ts_state_passes_through(self):
        self.reply_ts = b"OK Reachable 100.64.0.2 tail.ts.net - -\n"

        st, b, _ = await self.act("wifi-state")
        self.assertEqual(b["ts"], {"state": "Reachable", "addr": "100.64.0.2"})

    async def test_bad_ts_reply_does_not_break_the_card(self):
        self.reply_ts = b'OK Running "unterminated\n'

        st, b, _ = await self.act("wifi-state")
        self.assertEqual((st, b["ts"], b["state"]), (200, None, "up"))

    async def test_scan(self):
        st, b, _ = await self.act("wifi-scan")
        self.assertEqual(b["nets"], [{"ssid": "Cafe Net", "signal": 55, "secure": True}, {"ssid": "Open", "signal": 80, "secure": False}])

    def test_reply_parsing(self):
        self.assertEqual(ctl_words('a "b c" "" "x\\"y\\\\"'), ["a", "b c", "", 'x"y\\'])
        with self.assertRaises(BadReply):
            ctl_words('a "unterminated')
        self.assertEqual(len(parse_wifi('up X 5 idle "" "" ""  A - 1 2 1 1 B')["nets"]), 1)   # a cut-short reply drops the partial one
        with self.assertRaises(BadReply):
            parse_wifi("up X")

    async def test_add_encoding_and_psk_never_leaks(self):
        st, b, lines = await self.act("wifi-add", {"ssid": 'My "Net" \\1', "psk": PSK})
        self.assertEqual((st, b), (200, {"ok": True}))
        self.assertEqual(lines, ['wifi add "My \\"Net\\" \\\\1" "%s"' % PSK])
        self.assertNotIn(PSK, json.dumps(b))
        entries = json.dumps(self.store.log_get(limit=100), default=str)
        self.assertNotIn(PSK, entries)
        self.assertIn("added My", entries)

    async def test_add_open_has_no_psk_word(self):
        self.assertEqual((await self.act("wifi-add", {"ssid": "Open Cafe"}))[2], ['wifi add "Open Cafe"'])
        self.assertEqual((await self.act("wifi-add", {"ssid": "Open Cafe", "psk": ""}))[2], ['wifi add "Open Cafe"'])

    async def test_daemon_error_is_scrubbed_of_the_psk(self):
        self.wifi_reply = ("ERR bad thing %s\n" % PSK).encode()
        st, b, _ = await self.act("wifi-add", {"ssid": "X", "psk": PSK})
        self.assertEqual(st, 409)
        self.assertNotIn(PSK, b["err"])

    async def test_validation_sends_nothing(self):
        bad = [{"ssid": ""}, {"ssid": "x" * 33}, {"ssid": "é" * 17}, {"ssid": "a\nb"}, {"ssid": "a\x00b"}, {"ssid": "a\x7fb"},
               {"ssid": 5}, {}, {"ssid": "X", "psk": "short"}, {"ssid": "X", "psk": "x" * 64}, {"ssid": "X", "psk": "a" * 64},
               {"ssid": "X", "psk": "pässwörd1"}, {"ssid": "X", "psk": "tab\tpassword"}, {"ssid": "X", "psk": 12345678}]
        for body in bad:
            st, b, lines = await self.act("wifi-add", body)
            self.assertEqual((st, lines), (400, []), body)
            self.assertNotIn("x" * 8, b["err"])   # the message never repeats the password
        self.assertEqual((await self.act("wifi-add", {"ssid": "é" * 16}))[0], 200)   # 32 bytes
        self.assertEqual((await self.act("wifi-add", {"ssid": "X", "psk": "x" * 63}))[0], 200)
        self.assertEqual((await self.act("wifi-add", {"ssid": "X", "psk": "x" * 8}))[0], 200)

    async def test_connect_and_forget(self):
        self.assertEqual((await self.act("wifi-connect", {"ssid": "Van"}))[2], ['wifi connect "Van"'])
        self.assertEqual((await self.act("wifi-forget", {"ssid": "Home Wi-Fi"}))[2], ['wifi forget "Home Wi-Fi"'])
        self.assertEqual((await self.act("wifi-connect", {"ssid": "a\nb"}))[:1], (400,))

    async def test_busy_passes_through(self):
        self.wifi_reply = b"ERR busy connecting: wait\n"
        for name in ("wifi-connect", "wifi-forget", "wifi-add"):
            st, b, _ = await self.act(name, {"ssid": "Van"})
            self.assertEqual((st, b["err"]), (409, "busy connecting: wait"))
        st, b, _ = await self.act("wifi-via", {"ssid": "Van", "via": "Home Wi-Fi"})
        self.assertEqual((st, b["err"]), (409, "busy connecting: wait"))

    async def test_via(self):
        self.assertEqual((await self.act("wifi-via", {"ssid": "Van", "via": "Home Wi-Fi"}))[2], ['wifi via "Van" "Home Wi-Fi"'])
        self.assertEqual((await self.act("wifi-via", {"ssid": "Van", "via": None}))[2], ['wifi via "Van" -'])
        self.assertEqual((await self.act("wifi-via", {"ssid": "Van", "via": ""}))[2], ['wifi via "Van" -'])
        for via in ("Nowhere", "Van", "-", "x\ny"):
            st, _, lines = await self.act("wifi-via", {"ssid": "Van", "via": via})
            self.assertEqual((st, lines), (400, []), via)

    async def test_radio(self):
        self.assertEqual((await self.act("radio", {"radio": "bt", "on": False}))[:3:2], (200, ["radio bt off"]))
        self.assertEqual((await self.act("radio", {"radio": "wifi", "on": True}))[2], ["radio wifi on"])
        self.ok_reply = b"OK the hotspot is off too\n"
        st, b, _ = await self.act("radio", {"radio": "wifi", "on": False})
        self.assertEqual((st, b), (200, {"ok": True, "note": "the hotspot is off too"}))
        for body in ({"radio": "usb", "on": True}, {"radio": "bt", "on": "no"}, {"radio": "bt"}, {"on": True}):
            self.assertEqual((await self.act("radio", body))[::2], (400, []), body)

    async def test_wifi_order(self):
        self.assertEqual((await self.act("wifi-order", {"ssids": ["Home Wi-Fi", "Van"]}))[2], ['wifi order "Home Wi-Fi" "Van"'])
        self.assertEqual((await self.act("wifi-order", {"ssids": []}))[2], ["wifi order -"])
        self.assertEqual((await self.act("wifi-order", {"ssids": ["-"]}))[2], ['wifi order "-"'])
        for body in ({"ssids": ["A", "A"]}, {"ssids": ["x" * 33]}, {"ssids": "A"}, {"ssids": [["a"]]}, {"ssids": [5]}, {}, {"ssids": [str(i) for i in range(17)]}):
            self.assertEqual((await self.act("wifi-order", body))[::2], (400, []), body)
        st, b, lines = await self.act("wifi-order", {"ssids": ["%02d" % i + "x" * 30 for i in range(16)]})
        self.assertEqual((st, lines, b["err"]), (400, [], "too many long network names to save at once"))
        self.wifi_reply = b"ERR no saved network Gone\n"
        self.assertEqual((await self.act("wifi-order", {"ssids": ["Gone"]}))[:2], (409, {"err": "no saved network Gone"}))

    async def test_wifi_auto(self):
        self.assertEqual((await self.act("wifi-auto", {"ssid": "Van", "on": False}))[2], ['wifi auto "Van" 0'])
        self.assertEqual((await self.act("wifi-auto", {"ssid": "Van", "on": True}))[2], ['wifi auto "Van" 1'])
        for body in ({"ssid": "Van", "on": 1}, {"ssid": "", "on": True}, {"ssid": "Van"}):
            self.assertEqual((await self.act("wifi-auto", body))[::2], (400, []), body)
        self.wifi_reply = b"ERR joins through Home: connect by hand\n"
        self.assertEqual((await self.act("wifi-auto", {"ssid": "Van", "on": True}))[0], 409)

    async def test_autojoin(self):
        st, b, lines = await self.act("autojoin")
        self.assertEqual((st, lines), (200, ["autojoin", "get wifi_autojoin", "get wifi_order", "get bt_autojoin"]))
        self.assertEqual(b, {"wifi": {"state": "idle", "name": "Home Wi-Fi", "on": True, "order_set": True, "hotspot": "Pixel"},
                             "bt": {"state": "waiting", "name": "", "on": False}})
        st, b, lines = await self.act("autojoin", {"wifi": False, "bt": True})
        self.assertEqual(lines[:2], ["set wifi_autojoin 0", "set bt_autojoin 1"])
        self.assertEqual((await self.act("autojoin", {"bt": True}))[2][0], "set bt_autojoin 1")
        for body in ({"wifi": 1}, {"bt": "on"}):
            self.assertEqual((await self.act("autojoin", body))[::2], (400, []), body)

    async def test_bt_pref(self):
        st, b, lines = await self.act("bt-pref")
        self.assertEqual((st, lines), (200, ["get bt_pref"]))
        self.assertEqual(b, {"list": [{"mac": "aa:bb:cc:dd:ee:ff", "auto": True}, {"mac": "11:22:33:44:55:66", "auto": False}]})
        st, b, lines = await self.act("bt-pref", {"list": [{"mac": "AA:BB:CC:DD:EE:FF", "auto": True}]})
        self.assertEqual(lines[0], "bt pref aa:bb:cc:dd:ee:ff:1")
        self.assertEqual((await self.act("bt-pref", {"list": []}))[2][0], "bt pref -")
        self.assertEqual((await self.act("bt-pref", {"list": [{"mac": "a:b", "auto": True}, {"mac": "aa:bb:cc:dd:ee:ff", "auto": 1}]}))[::2], (400, []))
        for lst in ([{"mac": "aa:bb:cc:dd:ee", "auto": True}], [{"mac": "aa:bb:cc:dd:ee:ff", "auto": 1}], "x", [{"auto": True}],
                    [{"mac": "aa:bb:cc:dd:ee:ff", "auto": True}] * 2):
            self.assertEqual((await self.act("bt-pref", {"list": lst}))[::2], (400, []), lst)
        nine = [{"mac": "aa:bb:cc:dd:ee:%02x" % i, "auto": True} for i in range(9)]
        st, b, lines = await self.act("bt-pref", {"list": nine})
        self.assertEqual((st, b.get("err"), lines), (400, "at most 8 preferred phones", []))
        self.assertEqual((await self.act("bt-pref", {"list": nine[:8]}))[2][0].count(":1"), 8)

    async def test_down(self):
        self.fake.srv.close()
        st, b, _ = await self.act("wifi-state")
        self.assertEqual((st, b["err"]), (503, "jumpboxd not running"))


if __name__ == "__main__":
    unittest.main()
