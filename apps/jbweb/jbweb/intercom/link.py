"""jbweb's end of the audio helper link: a unix socket the jbweb-audio helper (running as pi) connects to.

Frames both ways: [type: b"C" control line | b"A" audio s16le][length u16 BE][payload].
Only the expected uid (pi) may be the helper (SO_PEERCRED); a new helper replaces an old one.
"""
import asyncio
import grp
import logging
import os
import socket
import struct

log = logging.getLogger("jbweb.intercom")
AUDIO_Q = 25                   # 0.5 s of 20 ms frames; a slow consumer loses the oldest, never grows memory
CMD_TIMEOUT = 12               # longer than the helper's slowest step (close: about 9 s, see jbweb-audio STEP)


class HelperGone(Exception):
    pass


def frame(kind, payload):
    return kind + struct.pack(">H", len(payload)) + payload


class HelperLink:
    def __init__(self, path, pi_uid, group="jumpbox"):
        self.path, self.pi_uid, self.group = path, pi_uid, group
        self.server = None
        self.writer = None
        self.replies = asyncio.Queue()
        self.audio = asyncio.Queue(AUDIO_Q)
        self.lock = asyncio.Lock()     # one command in flight at a time

    @property
    def connected(self):
        return self.writer is not None and not self.writer.is_closing()

    async def start(self):
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        old = os.umask(0o117)
        try:
            self.server = await asyncio.start_unix_server(self._client, self.path)
        finally:
            os.umask(old)
        os.chmod(self.path, 0o660)
        if self.group:
            try:
                os.chown(self.path, -1, grp.getgrnam(self.group).gr_gid)
            except (KeyError, PermissionError) as e:
                log.warning("cannot give %s to group %s: %s", self.path, self.group, e)

    def _peer_uid(self, writer):
        sock = writer.get_extra_info("socket")
        try:
            _pid, uid, _gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                                                  struct.calcsize("3i")))
            return uid
        except OSError:
            return None

    async def _client(self, reader, writer):
        uid = self._peer_uid(writer)
        if uid != self.pi_uid:
            log.warning("audio helper connection from uid %s refused (want %s)", uid, self.pi_uid)
            writer.close()
            return
        try:
            kind, payload = await asyncio.wait_for(self._read(reader), 5)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
            writer.close()
            return
        if kind != b"C" or payload != b"hello 1":
            writer.close()
            return
        if self.connected:   # a restarted helper replaces the old connection
            self.writer.close()
        self._drain_queues()
        self.writer = writer
        log.info("audio helper connected")
        try:
            while True:
                kind, payload = await self._read(reader)
                if kind == b"C":
                    self.replies.put_nowait(payload.decode("ascii", "replace"))
                elif kind == b"A":
                    if self.audio.full():
                        self.audio.get_nowait()
                    self.audio.put_nowait(payload)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            if self.writer is writer:
                self.writer = None
                if self.audio.full():   # make room: a reader must always learn the helper has gone
                    self.audio.get_nowait()
                self.audio.put_nowait(None)
                self.replies.put_nowait(None)
                log.info("audio helper disconnected")
            writer.close()

    @staticmethod
    async def _read(reader):
        hdr = await reader.readexactly(3)
        n = struct.unpack(">H", hdr[1:])[0]
        return hdr[:1], await reader.readexactly(n)

    def discard_audio(self):
        """Throw away buffered mic audio: what the device heard after the last call's indicator stopped."""
        while not self.audio.empty():
            if self.audio.get_nowait() is None:   # keep the "helper gone" signal
                self.audio.put_nowait(None)
                return

    def _drain_queues(self):
        for q in (self.audio, self.replies):
            while not q.empty():
                q.get_nowait()

    async def cmd(self, line):
        """Send one command line; return the helper's reply ("ok" or "err <reason>"). HelperGone if not there."""
        async with self.lock:
            if not self.connected:
                raise HelperGone()
            w = self.writer
            w.write(frame(b"C", line.encode("ascii")))
            try:
                await w.drain()
                reply = await asyncio.wait_for(self.replies.get(), CMD_TIMEOUT)
            except (ConnectionError, asyncio.TimeoutError):
                w.close()   # a late reply would answer the next command: drop the helper, it reconnects in step
                raise HelperGone()
            except asyncio.CancelledError:
                w.close()
                raise
            if reply is None:
                raise HelperGone()
            return reply

    async def send_audio(self, pcm):
        if not self.connected:
            raise HelperGone()
        self.writer.write(frame(b"A", pcm))
        if self.writer.transport.get_write_buffer_size() > 64 * 1024:   # helper stalled: don't buffer forever
            await self.writer.drain()

    async def recv_audio(self):
        """Next 20 ms of device mic audio (s16le). HelperGone once the helper has gone."""
        if not self.connected and self.audio.empty():
            raise HelperGone()
        pcm = await self.audio.get()
        if pcm is None:
            raise HelperGone()
        return pcm

    def close(self):
        if self.writer:
            self.writer.close()
            self.writer = None
        if self.server:
            self.server.close()
            self.server = None
