# CYD Screen app: built natively on the CardputerZero (gcc + make, no cmake), with LinkProbe's shared gfx/plat code.
LP ?= ../../linkprobe/src
VERSION ?= $(shell sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' ../app-builder.json | head -1)
CFLAGS ?= -O2 -Wall -Wextra

cydscreen-app: main.c views.c appsock.c $(LP)/ui/gfx.c $(LP)/platform/plat_fbdev.c
	$(CC) $(CFLAGS) -DAPP_VERSION=\"$(VERSION)\" -I$(LP) -o $@ $^

# views.c against a fake socket and a fake gfx (test_views.c has both)
test_views: test_views.c views.c
	$(CC) $(CFLAGS) -I$(LP) -o $@ $^

test: test_views
	./test_views

clean:
	rm -f cydscreen-app test_views

.PHONY: clean test
