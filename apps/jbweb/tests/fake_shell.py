"""Stands in for `bash -l` in the shell tests: runs in the helper's PTY, says its size, echoes lines, obeys a few words."""
import os
import sys
import time


def say(s):
    os.write(1, s.encode())


c, r = os.get_terminal_size(0)
say("ready %dx%d cwd=%s term=%s\r\n" % (c, r, os.getcwd(), os.environ.get("TERM")))
while True:
    line = sys.stdin.readline()
    if not line:
        break
    w = line.split()
    if w == ["size"]:
        c, r = os.get_terminal_size(0)
        say("size %dx%d\r\n" % (c, r))
    elif w == ["exit"]:
        break
    elif w[:1] == ["delay"]:
        time.sleep(float(w[1]))
        say("delayed\r\n")
    elif w[:1] == ["spam"]:
        say("x" * int(w[1]) + "!\r\n")
    else:
        say("got: %s\r\n" % line.strip())
