# cpz-terminal: a VT terminal (bash, python3) for the CardputerZero, built natively on cp0 with LinkProbe's gfx/plat code.
LP ?= ../linkprobe/src
VERSION ?= $(shell sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' app-builder.json | head -1)
CFLAGS ?= -O2 -Wall -Wextra -std=c11

all: cpz-terminal tests/test_vt tests/test_keys tests/test_pty tests/test_render tests/test_plat_keys

tests/test_vt: tests/test_vt.c src/vt.c src/vt.h
	$(CC) $(CFLAGS) -Isrc -o $@ tests/test_vt.c src/vt.c

test: tests/test_vt tests/test_keys tests/test_pty tests/test_render tests/test_plat_keys
	./tests/test_vt
	./tests/test_keys
	./tests/test_pty
	./tests/test_render
	./tests/test_plat_keys
	@if command -v dpkg-deb >/dev/null; then bash tests/test_package.sh; fi

tests/test_keys: tests/test_keys.c src/keys.c src/keys.h
	$(CC) $(CFLAGS) -Isrc -o $@ tests/test_keys.c src/keys.c

# -iquote, not -Isrc: our pty.h must not shadow the system <pty.h> (forkpty)
tests/test_pty: tests/test_pty.c src/pty.c src/pty.h
	$(CC) $(CFLAGS) -iquote src -o $@ tests/test_pty.c src/pty.c -lutil

tests/test_render: tests/test_render.c src/render.c src/render.h src/font6x8.h src/vt.c src/vt.h
	$(CC) $(CFLAGS) -iquote src -I$(LP) -o $@ tests/test_render.c src/render.c src/vt.c

# the shared evdev key mapping; the test #includes plat_fbdev.c
tests/test_plat_keys: $(LP)/platform/tests/test_keys.c $(LP)/platform/plat_fbdev.c
	$(CC) $(CFLAGS) -o $@ $<

cpz-terminal: $(wildcard src/*.c src/*.h) $(LP)/platform/plat_fbdev.c $(LP)/platform/plat.h
	$(CC) $(CFLAGS) -iquote src -I$(LP) -DAPP_VERSION=\"$(VERSION)\" -o $@ $(wildcard src/*.c) $(LP)/platform/plat_fbdev.c -lutil

clean:
	rm -f cpz-terminal tests/test_vt tests/test_keys tests/test_pty tests/test_render tests/test_plat_keys

.PHONY: all test clean
