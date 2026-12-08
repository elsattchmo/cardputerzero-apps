import asyncio
import os
import struct
import unittest

from jbweb import ws
from jbweb.http import Request, Response


class FakeWriter:
    def __init__(self):
        self.out = bytearray()
        self.closed = False

    def write(self, b):
        self.out += b

    async def drain(self):
        pass

    def close(self):
        self.closed = True

    def is_closing(self):
        return self.closed


def client_frame(payload, opcode=0x2, fin=True, mask=True, rsv=0):
    b0 = (0x80 if fin else 0) | rsv << 4 | opcode
    n = len(payload)
    if n < 126:
        hdr = bytes([b0, (0x80 if mask else 0) | n])
    elif n < 65536:
        hdr = bytes([b0, (0x80 if mask else 0) | 126]) + struct.pack(">H", n)
    else:
        hdr = bytes([b0, (0x80 if mask else 0) | 127]) + struct.pack(">Q", n)
    if not mask:
        return hdr + payload
    key = os.urandom(4)
    return hdr + key + bytes(c ^ key[i % 4] for i, c in enumerate(payload))


def server_frames(buf):
    """Parse unmasked server frames: [(opcode, payload)]."""
    out, i = [], 0
    while i < len(buf):
        op, n = buf[i] & 0x0F, buf[i + 1] & 0x7F
        i += 2
        if n == 126:
            n, i = struct.unpack(">H", buf[i:i + 2])[0], i + 2
        elif n == 127:
            n, i = struct.unpack(">Q", buf[i:i + 8])[0], i + 8
        out.append((op, bytes(buf[i:i + n])))
        i += n
    return out


def upgrade_req(protocol="jbw.tok", key="dGhlIHNhbXBsZSBub25jZQ==", version="13"):
    h = {"upgrade": "websocket", "connection": "keep-alive, Upgrade", "sec-websocket-version": version,
         "sec-websocket-key": key}
    if protocol is not None:
        h["sec-websocket-protocol"] = "other, " + protocol
    r = Request("GET", "/api/m/intercom/ws", "", "HTTP/1.1", h, ("127.0.0.1", 1))
    r.reader, r.writer = asyncio.StreamReader(), FakeWriter()
    return r


class HandshakeTest(unittest.IsolatedAsyncioTestCase):
    async def test_handshake_accept_value(self):
        r = upgrade_req()
        sock = await ws.accept(r, "jbw.tok")
        self.assertIsInstance(sock, ws.WebSocket)
        head = bytes(r.writer.out).decode()
        self.assertTrue(head.startswith("HTTP/1.1 101 "))
        self.assertIn("Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n", head)
        self.assertIn("Sec-WebSocket-Protocol: jbw.tok\r\n", head)

    async def test_missing_protocol_400(self):
        for req in (upgrade_req(protocol=None), upgrade_req(protocol="jbw.wrong"), upgrade_req(version="8"),
                    upgrade_req(key="short")):
            res = await ws.accept(req, "jbw.tok")
            self.assertIsInstance(res, Response)
            self.assertEqual(res.status, 400)
            self.assertEqual(bytes(req.writer.out), b"")


class FrameTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.reader, self.writer = asyncio.StreamReader(), FakeWriter()
        self.sock = ws.WebSocket(self.reader, self.writer)

    async def test_binary_roundtrip(self):
        self.reader.feed_data(client_frame(b"\x01" + bytes(160)))
        self.assertEqual(await self.sock.recv(), b"\x01" + bytes(160))
        await self.sock.send(b"hello" * 100)
        self.assertEqual(server_frames(self.writer.out), [(0x2, b"hello" * 100)])

    async def test_fragmented_message_reassembled(self):
        self.reader.feed_data(client_frame(b"ab", fin=False) + client_frame(b"cd", opcode=0x0))
        self.assertEqual(await self.sock.recv(), b"abcd")

    async def test_ping_answered_with_pong(self):
        self.reader.feed_data(client_frame(b"p1", opcode=0x9) + client_frame(b"data"))
        self.assertEqual(await self.sock.recv(), b"data")
        self.assertEqual(server_frames(self.writer.out), [(0xA, b"p1")])

    async def test_close_handshake(self):
        self.reader.feed_data(client_frame(struct.pack(">H", 1000), opcode=0x8))
        self.assertIsNone(await self.sock.recv())
        self.assertEqual(server_frames(self.writer.out)[0][0], 0x8)
        self.assertTrue(self.writer.closed)

    async def test_eof_is_none(self):
        self.reader.feed_eof()
        self.assertIsNone(await self.sock.recv())

    async def test_rejects_bad_frames(self):
        cases = [
            (client_frame(bytes(4097)), 1009),                       # oversize
            (client_frame(b"x", mask=False), 1002),                  # unmasked client frame
            (client_frame(b"x", opcode=0x3), 1002),                  # reserved opcode
            (client_frame(b"p", opcode=0x9, fin=False), 1002),       # fragmented control frame
            (client_frame(b"x", rsv=1), 1002),                       # RSV bit without extension
            (client_frame(b"text", opcode=0x1), 1003),               # text frames not accepted
            (client_frame(bytes(3000), fin=False) + client_frame(bytes(3000), opcode=0), 1009),  # reassembled too big
            (client_frame(b"x", opcode=0x0), 1002),                  # continuation with nothing to continue
        ]
        for data, code in cases:
            reader, writer = asyncio.StreamReader(), FakeWriter()
            sock = ws.WebSocket(reader, writer)
            reader.feed_data(data)
            self.assertIsNone(await sock.recv(), code)
            frames = server_frames(writer.out)
            self.assertEqual(frames[-1][0], 0x8, code)
            self.assertEqual(struct.unpack(">H", frames[-1][1][:2])[0], code)
            self.assertTrue(writer.closed)

    async def test_keepalive_pings_then_drops_a_silent_peer(self):     # I3
        task = asyncio.ensure_future(self.sock.keepalive(0.05, 0.3))
        got = asyncio.ensure_future(self.sock.recv())
        await asyncio.sleep(0.15)
        self.assertIn((0x9, b""), server_frames(self.writer.out))
        self.assertIsNone(await asyncio.wait_for(got, 2))               # nothing back for 0.3 s: closed
        self.assertTrue(self.sock.closed)
        await asyncio.wait_for(task, 1)

    async def test_keepalive_kept_by_traffic(self):
        task = asyncio.ensure_future(self.sock.keepalive(0.05, 0.3))
        for _ in range(10):
            self.reader.feed_data(client_frame(b"", opcode=0xA))       # pongs
            self.reader.feed_data(client_frame(b"x"))
            self.assertEqual(await self.sock.recv(), b"x")
            await asyncio.sleep(0.05)
        self.assertFalse(self.sock.closed)
        task.cancel()

    async def test_send_after_close_is_noop(self):
        await self.sock.close()
        await self.sock.send(b"late")
        self.assertEqual([op for op, _ in server_frames(self.writer.out)], [0x8])


if __name__ == "__main__":
    unittest.main()
