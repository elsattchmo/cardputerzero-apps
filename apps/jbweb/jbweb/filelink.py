"""jbweb's end of the files helper link: a unix socket the jbweb-files helper (running as pi) connects to.

Only the expected uid (pi) may be the helper (SO_PEERCRED); a new helper replaces an old one. Requests are blocking
(call them from an executor thread), one at a time; a reply may carry one fd (SCM_RIGHTS). The frames are in
packaging/jbweb-files.
"""
import asyncio
import grp
import json
import logging
import os
import socket
import struct
import threading

from .fileops import OpError

log = logging.getLogger("jbweb.files")
MAX_REPLY = 16 * 1024 * 1024   # a 5000-entry listing fits


class HelperGone(Exception):
    pass


def _frame(obj):
    data = json.dumps(obj).encode()
    return struct.pack(">I", len(data)) + data


class FilesLink:
    def __init__(self, path, pi_uid, group="jumpbox"):
        self.path, self.pi_uid, self.group = path, pi_uid, group
        self.lsock = self.conn = self.task = None
        self.lock = threading.Lock()

    @property
    def connected(self):
        return self.conn is not None

    def start(self):
        """Listen (call on the loop thread: the accept task runs on the running loop)."""
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o117)
        try:
            s.bind(self.path)
        finally:
            os.umask(old)
        s.listen(2)
        s.setblocking(False)
        os.chmod(self.path, 0o660)
        if self.group:
            try:
                os.chown(self.path, -1, grp.getgrnam(self.group).gr_gid)
            except (KeyError, PermissionError) as e:
                log.warning("cannot give %s to group %s: %s", self.path, self.group, e)
        self.lsock = s
        self.task = asyncio.get_running_loop().create_task(self._accept())

    async def _accept(self):
        loop = asyncio.get_running_loop()
        while True:
            conn, _ = await loop.sock_accept(self.lsock)
            try:
                _pid, uid, _gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                                                      struct.calcsize("3i")))
            except OSError:
                uid = None
            if uid != self.pi_uid:
                log.warning("files helper connection from uid %s refused (want %s)", uid, self.pi_uid)
                conn.close()
                continue
            conn.setblocking(True)
            conn.settimeout(5)
            try:
                hello, fds = await loop.run_in_executor(None, self._recv, conn)
                for fd in fds:
                    os.close(fd)
                ok = hello.get("hello") == "files 1"
            except (OSError, ValueError, ConnectionError):
                ok = False
            if not ok:
                conn.close()
                continue
            with self.lock:   # a restarted helper replaces the old connection
                old, self.conn = self.conn, conn
            if old:
                old.close()
            log.info("files helper connected")

    @staticmethod
    def _recv(conn):
        data, fds, _flags, _addr = socket.recv_fds(conn, 4, 1)
        try:
            while len(data) < 4:
                more = conn.recv(4 - len(data))
                if not more:
                    raise ConnectionError("helper went away")
                data += more
            n = struct.unpack(">I", data)[0]
            if n > MAX_REPLY:
                raise ConnectionError("reply too big")
            body = b""
            while len(body) < n:
                more = conn.recv(min(n - len(body), 1 << 20))
                if not more:
                    raise ConnectionError("helper went away")
                body += more
            return json.loads(body), fds
        except BaseException:
            for fd in fds:
                os.close(fd)
            raise

    def call(self, root, op, timeout=30, **args):
        """One operation as pi -> (reply, fd or None). OpError for the helper's refusals, HelperGone if it is not
        there (or stopped answering: then it is dropped and reconnects)."""
        # a long copy or delete holds the helper: others wait a little, then get "busy" rather than tie up the
        # executor's few threads
        if not self.lock.acquire(timeout=10):
            raise OpError(503, "busy with another file operation, try again")
        try:
            conn = self.conn
            if conn is None:
                raise HelperGone()
            try:
                conn.settimeout(timeout)
                conn.sendall(_frame(dict(args, root=root, op=op)))
                reply, fds = self._recv(conn)
            except (OSError, ValueError, ConnectionError):
                self.conn = None
                conn.close()
                raise HelperGone()
        finally:
            self.lock.release()
        fd = fds[0] if fds else None
        for extra in fds[1:]:
            os.close(extra)
        if "err" in reply:
            if fd is not None:
                os.close(fd)
            raise OpError(int(reply.get("status", 500)), str(reply["err"]))
        return reply, fd

    def close(self):
        if self.task:
            self.task.cancel()
            self.task = None
        with self.lock:
            if self.conn:
                self.conn.close()
                self.conn = None
        if self.lsock:
            self.lsock.close()
            self.lsock = None
