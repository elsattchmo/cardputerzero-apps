import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import p4spi as spi
import cydscreen as cy


class SpiBench(unittest.TestCase):
    def test_full_size_packet_roundtrip(self):
        for size in (1, 252, 253, 4091, 4092, 4093, 65535):
            data = bytes((i % 256 for i in range(size)))
            raw = cy.pack(cy.JPEG, 9, data)
            parser = cy.Parser(65535)
            packets = []
            for block in spi.blocks(raw):
                wire = spi.envelope(block)
                self.assertEqual(len(wire) % 4, 0)
                self.assertTrue(256 <= len(wire) <= 4096)
                self.assertEqual(wire[:2], b"P4")
                n = int.from_bytes(wire[2:4], "little")
                packets.extend(parser.feed(wire[4:4+n]))
            self.assertEqual(packets, [(cy.JPEG, 9, data)])

    def test_bad_responses_and_limits(self):
        self.assertEqual(spi.unpack(spi.envelope(b"")), b"")
        for msg in (bytes(256), spi.envelope(bytes(253)), b"P4\0\0"):
            with self.assertRaises(OSError):
                spi.unpack(msg)
        with self.assertRaises(ValueError):
            spi.envelope(bytes(4093))

    def test_delayed_ack(self):
        port = object.__new__(spi.SpiPort)
        port.pending = bytearray()
        packets = []
        parser = cy.Parser(65535)
        reply = [b""]
        def exchange(chunk):
            port.pending.extend(spi.unpack(spi.envelope(reply.pop())))
            packets.extend(parser.feed(chunk))
            reply.append(cy.pack(cy.ACK, packets[-1][1], b"") if packets else b"")
        with patch.object(port, "exchange", exchange):
            link = cy.Link(port)
            link.request(cy.JPEG, bytes(40000))
            self.assertEqual(len(packets), 1)

    def test_single_jpeg_at_limit(self):
        data = bytes(65531)
        self.assertEqual(list(spi.frames(b"", 800, 480, data, 75)), [(0, data)])


if __name__ == "__main__":
    unittest.main()
