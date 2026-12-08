"""I/O page backend: /api/io proxies jumpboxd's ports and port <name> replies, read-only, behind the login."""
from jbweb.ioports import IO, parse_ports, words
from tests.test_modules import Base, call, jcall

PORTS = 'OK eth 2 "100M full" usba 2 "FT232R USB UART -> ttyUSB0" usbc1 0 "host, empty" console 2 "ttyUSB0 on USB-A" ' \
        'power 2 "in, charging 71%" grove 2 "I2C, 5V on: 0x44 0x76" hdmi 0 disconnected'
DET = {"usba": 'OK "Device   FT232R USB UART" "ID       0403:6001 (FTDI)" "Driver   ftdi_sio" "Node     /dev/ttyUSB0"',
       "eth": 'OK "Link     100M full" "IP       198.51.100.24/24"'}


class IOTest(Base):
    def reply(self, line):
        if line == "ports":
            return (PORTS + "\n").encode()
        if line.startswith("port "):
            return (DET.get(line[5:], "OK") + "\n").encode()
        if line == "grove scan":
            return b"ERR Grove is in UART mode: set it to I2C mode first\n"
        return b"ERR unknown command\n"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        IO(self.app)

    def test_words(self):
        self.assertEqual(words('a "b c" "say \\"hi\\" \\\\" ""'), ["a", "b c", 'say "hi" ' + chr(92), ""])
        self.assertEqual(parse_ports('eth 2 "x" moon 1 y usba z q')[0], {"name": "eth", "st": 2, "sum": "x"})

    async def test_ports_with_details(self):
        st, j = await jcall(self.port, "GET", "/api/io")
        self.assertEqual(st, 200)
        names = [p["name"] for p in j["ports"]]
        self.assertEqual(names, ["eth", "usba", "usbc1", "console", "power", "grove", "hdmi"])
        usba = j["ports"][1]
        self.assertEqual((usba["st"], usba["sum"]), (2, "FT232R USB UART -> ttyUSB0"))
        self.assertIn("Driver   ftdi_sio", usba["det"])
        self.assertEqual(j["ports"][2]["det"], [])
        self.assertIn("ports", self.lines())   # read-only: only ports and port <name> were asked
        self.assertTrue(all(x == "ports" or x.startswith("port ") for x in self.lines()))

    async def test_grove_scan_error_shown(self):
        st, j = await jcall(self.port, "POST", "/api/io/grove_scan", {})
        self.assertEqual((st, j["err"]), (409, "Grove is in UART mode: set it to I2C mode first"))
        self.assertEqual((await jcall(self.port, "POST", "/api/io/grove_scan", {}, csrf="no"))[0], 403)

    async def test_login_required(self):
        self.app.authenticate = lambda req: None
        st, _, _ = await call(self.port, "GET", "/api/io")
        self.assertEqual(st, 401)
        self.assertEqual(self.lines(), [])

    async def test_jumpboxd_down_503(self):
        self.fake.srv.close()
        st, j = await jcall(self.port, "GET", "/api/io")
        self.assertEqual((st, j["err"]), (503, "jumpboxd not running"))
