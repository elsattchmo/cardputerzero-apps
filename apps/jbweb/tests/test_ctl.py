import os
import socket
import tempfile
import threading
import time
import unittest

from jbweb.ctl import MAX_REPLY, Ctl, CtlDown, parse_status

STATUS = ("OK ap=1 routing=1 busy=0 ssid=JumpBox-AB12 channel=6 clients=2 uplink=wifi "
          "internet=1 tailscale=off profiles=mgmt:20:10.20.0.250/24:up,office:native:dhcp:down "
          "clients_list=aa:bb:cc:dd:ee:01@10.77.0.5,aa:bb:cc:dd:ee:02@- err=wifi lost, retrying")


class Fake:
    """Unix-socket server; reply is bytes, a callable(request)->bytes, or None (hang)."""

    def __init__(self, path, reply):
        self.reply, self.got = reply, []
        self.srv = socket.socket(socket.AF_UNIX)
        self.srv.bind(path)
        self.srv.listen(4)
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            data = c.recv(1024)
            self.got.append(data)
            r = self.reply(data) if callable(self.reply) else self.reply
            if r is None:
                time.sleep(3)
            else:
                c.sendall(r)
            c.close()


class CtlTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.d.name, "ctl")

    def tearDown(self):
        self.d.cleanup()

    def test_ok_err(self):
        f = Fake(self.path, lambda d: b"OK fine\n" if d.startswith(b"get") else b"ERR nope\n")
        c = Ctl(self.path)
        self.assertEqual(c.cmd("get ssid"), (True, "fine"))
        self.assertEqual(c.cmd("bad"), (False, "nope"))
        self.assertEqual(f.got[0], b"get ssid\n")

    def test_bare_ok(self):
        Fake(self.path, b"OK\n")
        self.assertEqual(Ctl(self.path).cmd("on"), (True, ""))

    def test_timeout(self):
        Fake(self.path, None)
        t = time.time()
        with self.assertRaises(CtlDown):
            Ctl(self.path, timeout=0.3).cmd("status")
        self.assertLess(time.time() - t, 1.5)

    def test_no_socket(self):
        with self.assertRaises(CtlDown):
            Ctl(self.path).cmd("status")

    def test_max_reply(self):
        body = "x" * (MAX_REPLY - 3)
        Fake(self.path, ("OK " + body + "\n").encode())
        ok, rest = Ctl(self.path).cmd("get psk")
        self.assertTrue(ok)
        self.assertEqual(rest, body)

    def test_reply_without_newline(self):
        Fake(self.path, b"OK a")  # closed before the newline: truncated
        with self.assertRaises(CtlDown):
            Ctl(self.path).cmd("x")

    def test_partial_then_close(self):
        Fake(self.path, b"OK abc")
        with self.assertRaises(CtlDown):
            Ctl(self.path).cmd("get psk")

    def test_oversize_reply(self):
        Fake(self.path, b"OK " + b"x" * (MAX_REPLY - 2) + b"\n")  # newline at byte MAX_REPLY + 1
        with self.assertRaises(CtlDown):
            Ctl(self.path).cmd("get psk")
        Fake(os.path.join(self.d.name, "c2"), b"OK " + b"x" * (MAX_REPLY + 2000) + b"\n")
        with self.assertRaises(CtlDown):
            Ctl(os.path.join(self.d.name, "c2")).cmd("get psk")

    def test_request_rejected(self):
        c = Ctl(self.path)
        for bad in ("a\nb", "a\r", "x" * 512):
            with self.assertRaises(ValueError):
                c.cmd(bad)
        Fake(self.path, b"OK\n")
        c.cmd("x" * 511)

    def test_parse_status(self):
        s = parse_status(STATUS)
        self.assertEqual((s["ap"], s["routing"], s["busy"]), (1, 1, 0))
        self.assertEqual((s["ssid"], s["channel"], s["clients"]), ("JumpBox-AB12", 6, 2))
        self.assertEqual((s["uplink"], s["internet"], s["tailscale"]), ("wifi", 1, "off"))
        self.assertEqual(s["profiles"], [
            {"name": "mgmt", "vlan": 20, "addr": "10.20.0.250/24", "up": True},
            {"name": "office", "vlan": "native", "addr": "dhcp", "up": False}])
        self.assertEqual(s["clients_list"], [
            {"mac": "aa:bb:cc:dd:ee:01", "ip": "10.77.0.5"},
            {"mac": "aa:bb:cc:dd:ee:02", "ip": None}])
        self.assertEqual(s["err"], "wifi lost, retrying")

    def test_parse_status_empty(self):
        head = STATUS.split(" profiles=")[0]
        s = parse_status(head + " profiles=- clients_list=- err=-")
        self.assertEqual((s["profiles"], s["clients_list"], s["err"]), ([], [], None))
        self.assertEqual(s["ap"], 1)  # works with or without the OK prefix
        self.assertEqual(parse_status(head[3:] + " profiles=- clients_list=- err=-")["ap"], 1)

    def test_parse_status_odd(self):
        for line in ("profiles=foo", "profiles=", "profiles=a:b:c", "profiles=:1:x:up,ok:5:d:down",
                     "ap=² junk =x ssid=1234", "clients_list=nomac,@203.0.113.4,aa@x",
                     "profiles=x:1:dhcp:up,,", "ap=-1 channel=٣"):
            s = parse_status("OK " + line)  # must not raise
            self.assertIsInstance(s["profiles"], list)
        self.assertEqual(parse_status("profiles=foo")["profiles"], [])
        self.assertEqual(parse_status("profiles=")["profiles"], [])
        self.assertEqual(parse_status("profiles=:1:x:up,ok:5:d:down")["profiles"],
                         [{"name": "ok", "vlan": 5, "addr": "d", "up": False}])
        self.assertEqual(parse_status("ap=²")["ap"], "²")
        self.assertEqual(parse_status("ap=-1")["ap"], -1)

    def test_parse_status_phone_usb(self):
        # usb=- (no UDC) stays the word, not a number; addresses stay strings
        s = parse_status("OK ap=0 phone_bt=10.112.125.217 phone_hs=- usb=- err=-")
        self.assertEqual((s["phone_bt"], s["phone_hs"], s["usb"]), ("10.112.125.217", "-", "-"))
        self.assertEqual((parse_status("usb=1")["usb"], parse_status("usb=0")["usb"]), (1, 0))
        self.assertEqual(parse_status("ssid=1234")["ssid"], "1234")
        self.assertEqual(parse_status("clients_list=nomac,@203.0.113.4,aa@x")["clients_list"],
                         [{"mac": "aa", "ip": "x"}])

    def test_parse_status_err_anchor(self):
        s = parse_status("OK ssid=xerr=1 ap=1 err=boom err=2")
        self.assertEqual((s["ssid"], s["err"]), ("xerr=1", "boom err=2"))
        self.assertEqual(parse_status("err=only")["err"], "only")
        self.assertIsNone(parse_status("ap=1")["err"])


if __name__ == "__main__":
    unittest.main()
