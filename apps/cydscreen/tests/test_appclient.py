"""The C app's socket client (app/appsock.c) against a fake server: a reply in pieces, a silent server, a signal."""
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(__file__)
MAIN = r'''
#include <stdio.h>
#include <signal.h>
#include "appsock.h"
static void h(int s) { (void)s; }
int main(void) {
    char r[256];
    signal(SIGALRM, h);
    struct sigaction sa = {.sa_handler = h};
    sigaction(SIGALRM, &sa, NULL); /* no SA_RESTART: poll sees EINTR */
    alarm(1);
    int x = appsock_ask("{\"cmd\":\"status\"}", r, sizeof r, 4000);
    printf("%d %s\n", x, r);
    return 0;
}
'''


@unittest.skipUnless(shutil.which("gcc") and hasattr(socket, "AF_UNIX") and os.name == "posix", "gcc and Unix sockets")
class Client(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        with open(os.path.join(self.d, "t.c"), "w") as f:
            f.write("#define _DEFAULT_SOURCE\n" + MAIN)
        subprocess.check_call(["gcc", "-I", os.path.join(HERE, "..", "app"), "-o", os.path.join(self.d, "t"),
                               os.path.join(self.d, "t.c"), os.path.join(HERE, "..", "app", "appsock.c")])
        self.path = os.path.join(self.d, "s")
        self.srv = socket.socket(socket.AF_UNIX)
        self.srv.bind(self.path)
        self.srv.listen(1)

    def tearDown(self):
        self.srv.close()
        shutil.rmtree(self.d, ignore_errors=True)

    def run_client(self, serve):
        t = threading.Thread(target=serve)
        t.start()
        out = subprocess.run([os.path.join(self.d, "t")], env={"CYDSCREEN_SOCK": self.path},
                             capture_output=True, text=True, timeout=20).stdout.strip()
        t.join()
        return out

    def test_reply_in_pieces_survives_a_signal(self):
        def serve():
            c, _ = self.srv.accept()
            c.recv(100)
            c.sendall(b'{"ok": tr')
            time.sleep(1.6)   # the client's alarm fires meanwhile (EINTR): it keeps waiting
            c.sendall(b'ue}\n')
            c.close()
        self.assertEqual(self.run_client(serve), '0 {"ok": true}')

    def test_silent_server_times_out(self):
        def serve():
            c, _ = self.srv.accept()
            time.sleep(4.6)
            c.close()
        self.assertEqual(self.run_client(serve), "-1 timeout")


if __name__ == "__main__":
    unittest.main()
