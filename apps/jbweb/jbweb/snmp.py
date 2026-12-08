"""A minimal SNMP v2c client (GET, GETNEXT, walk, one SET) in the standard library: the BER subset SNMP uses.

Why not pysnmp: a heavy dependency for four PDUs. v3 (USM auth/priv) is not here: priv needs AES, which the standard
library lacks; the Links module stores v3 credentials but polls with v2c (shortcut: add USM when a site needs v3).

Values come back decoded: INTEGER/Counter/Gauge/TimeTicks -> int, OCTET STRING -> bytes, OID -> dotted str,
IpAddress -> dotted str, NULL / noSuchObject / noSuchInstance / endOfMibView -> None.
"""
import os
import socket

INT, OCTETS, NULL, OID, SEQ = 0x02, 0x04, 0x05, 0x06, 0x30
IPADDR, COUNTER32, GAUGE32, TICKS, OPAQUE, COUNTER64 = 0x40, 0x41, 0x42, 0x43, 0x44, 0x46
NO_OBJECT, NO_INSTANCE, END_OF_MIB = 0x80, 0x81, 0x82
GET, GETNEXT, RESPONSE, SET = 0xA0, 0xA1, 0xA2, 0xA3
MAX_REPLY = 65507
ERRORS = {1: "tooBig", 2: "noSuchName", 3: "badValue", 4: "readOnly", 5: "genErr", 6: "noAccess", 7: "wrongType",
          10: "wrongValue", 16: "authorizationError", 17: "notWritable", 18: "inconsistentName"}


class SnmpError(Exception):
    """The agent answered with an error status (text in .args[0]), or the reply was not SNMP."""


class SnmpTimeout(SnmpError):
    """No answer from the agent (wrong address, wrong community: agents stay silent, or a firewall)."""


# ---- BER ----

def _len(n):
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def tlv(tag, body):
    return bytes([tag]) + _len(len(body)) + body


def enc_int(v, tag=INT):
    n = max(1, (v.bit_length() + 8) // 8)   # room for the sign bit
    return tlv(tag, v.to_bytes(n, "big", signed=True))


def enc_oid(oid):
    parts = [int(p) for p in oid.strip(".").split(".")]
    if len(parts) < 2 or parts[0] > 2 or parts[1] > 39 or any(p < 0 for p in parts):
        raise ValueError("bad OID %r" % oid)
    out = bytearray([parts[0] * 40 + parts[1]])
    for p in parts[2:]:
        chunk = [p & 0x7F]
        p >>= 7
        while p:
            chunk.append(0x80 | (p & 0x7F))
            p >>= 7
        out += bytes(reversed(chunk))
    return tlv(OID, bytes(out))


def dec(buf, i=0):
    """(tag, body, next index) of the TLV at i."""
    if i + 2 > len(buf):
        raise SnmpError("truncated")
    tag, n, i = buf[i], buf[i + 1], i + 2
    if n & 0x80:
        k = n & 0x7F
        if not 1 <= k <= 4 or i + k > len(buf):
            raise SnmpError("bad length")
        n, i = int.from_bytes(buf[i:i + k], "big"), i + k
    if i + n > len(buf):
        raise SnmpError("truncated")
    return tag, buf[i:i + n], i + n


def dec_oid(body):
    if not body:
        raise SnmpError("empty OID")
    parts, v = [min(body[0] // 40, 2), body[0] - 40 * min(body[0] // 40, 2)], 0
    for b in body[1:]:
        v = (v << 7) | (b & 0x7F)
        if not b & 0x80:
            parts.append(v)
            v = 0
    return ".".join(map(str, parts))


def value(tag, body):
    if tag in (INT,):
        return int.from_bytes(body, "big", signed=True) if body else 0
    if tag in (COUNTER32, GAUGE32, TICKS, COUNTER64):
        return int.from_bytes(body, "big") if body else 0
    if tag in (OCTETS, OPAQUE):
        return bytes(body)
    if tag == OID:
        return dec_oid(body)
    if tag == IPADDR:
        return ".".join(str(b) for b in body) if len(body) == 4 else None
    return None   # NULL, noSuchObject, noSuchInstance, endOfMibView


def seq_items(body):
    out, i = [], 0
    while i < len(body):
        tag, b, i = dec(body, i)
        out.append((tag, b))
    return out


def message(community, pdu_tag, reqid, binds):
    """binds: [(oid, None)] or [(oid, int)] for a SET."""
    vb = b"".join(tlv(SEQ, enc_oid(o) + (tlv(NULL, b"") if v is None else enc_int(v))) for o, v in binds)
    pdu = tlv(pdu_tag, enc_int(reqid) + enc_int(0) + enc_int(0) + tlv(SEQ, vb))
    return tlv(SEQ, enc_int(1) + tlv(OCTETS, community.encode()) + pdu)


def parse_message(buf):
    """-> (version, community bytes, pdu tag, reqid, err status, err index, [(oid, tag, body)])"""
    tag, body, _ = dec(buf)
    if tag != SEQ:
        raise SnmpError("not an SNMP message")
    items = seq_items(body)
    if len(items) != 3 or items[0][0] != INT or items[1][0] != OCTETS:
        raise SnmpError("not an SNMP message")
    ptag, pbody = items[2]
    p = seq_items(pbody)
    if len(p) != 4 or p[3][0] != SEQ:
        raise SnmpError("bad PDU")
    binds = []
    for t, b in seq_items(p[3][1]):
        pair = seq_items(b)
        if t != SEQ or len(pair) != 2 or pair[0][0] != OID:
            raise SnmpError("bad varbind")
        binds.append((dec_oid(pair[0][1]), pair[1][0], pair[1][1]))
    return (value(INT, items[0][1]), bytes(items[1][1]), ptag, value(INT, p[0][1]), value(INT, p[1][1]),
            value(INT, p[2][1]), binds)


# ---- the client ----

class Snmp:
    """One agent. timeout is per try; retries extra tries. Every call sends one PDU and waits for its reqid."""

    def __init__(self, host, community, port=161, timeout=1.0, retries=1):
        self.host, self.community, self.port, self.timeout, self.retries = host, community, port, timeout, retries

    def _call(self, tag, binds):
        reqid = int.from_bytes(os.urandom(3), "big")
        msg = message(self.community, tag, reqid, binds)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(self.timeout)
            s.connect((self.host, self.port))   # only replies from that address and port reach us
            for _ in range(1 + self.retries):
                s.send(msg)
                try:
                    while True:
                        data = s.recv(MAX_REPLY)
                        try:
                            _, _, ptag, rid, es, ei, out = parse_message(data)
                        except SnmpError:
                            continue
                        if ptag == RESPONSE and rid == reqid:
                            break
                except socket.timeout:
                    continue
                except OSError as e:   # ICMP port unreachable, no route
                    raise SnmpTimeout("%s: %s" % (self.host, e.strerror or e))
                if es:
                    raise SnmpError("%s (index %d)" % (ERRORS.get(es, "error %d" % es), ei))
                return out
        raise SnmpTimeout("no SNMP answer from %s (check the address and community)" % self.host)

    def get(self, oids):
        """{oid: value} for each asked OID (None when the agent has no such object)."""
        return {o: value(t, b) for o, t, b in self._call(GET, [(o, None) for o in oids])}

    def getnext(self, oid):
        """(next oid, value), or (None, None) at the end of the MIB."""
        (o, t, b), = self._call(GETNEXT, [(oid, None)])
        return (None, None) if t == END_OF_MIB else (o, value(t, b))

    def walk(self, prefix, limit=2000):
        """[(oid, value)] under prefix, in order, at most limit."""
        out, cur, pre = [], prefix, prefix.strip(".") + "."
        while len(out) < limit:
            o, v = self.getnext(cur)
            if o is None or not o.startswith(pre) or o == cur:
                break
            out.append((o, v))
            cur = o
        return out

    def set_int(self, oid, v):
        """One INTEGER SET; the value the agent answers with."""
        (o, t, b), = self._call(SET, [(oid, v)])
        return value(t, b)


def text(v):
    """An OCTET STRING as text (printable ASCII), else None."""
    if isinstance(v, bytes):
        s = v.decode("latin-1").strip("\x00 ")
        return s if all(32 <= ord(c) < 127 for c in s) else None
    return None


def number(v):
    """An INTEGER, or a number written as text ("-63.5", "-63 dBm"), as float; else None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return float(v)
    s = text(v)
    if s:
        w = s.split()[0] if s.split() else ""
        try:
            return float(w)
        except ValueError:
            return None
    return None


def mac(v):
    if isinstance(v, bytes) and len(v) == 6:
        return ":".join("%02x" % b for b in v)
    s = text(v)
    return s.lower() if s else None
