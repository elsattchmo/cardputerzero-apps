# Two screens: cpzs-slot (setuid-root slot helper) and cyd-launcher (our touch launcher for the CYD) built natively on
# cp0, the launcher with LinkProbe's shared gfx/plat code; the cpzvfb module is in kmod/ (Kbuild).
LP ?= ../../linkprobe/src
VERSION ?= $(shell sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' ../app-builder.json | head -1)
CFLAGS ?= -O2 -Wall -Wextra

all: cpzs-slot cyd-launcher

cpzs-slot: slot.c slotplan.c slotplan.h
	$(CC) $(CFLAGS) -o $@ slot.c slotplan.c

cyd-launcher: launcher.c desktop.c listview.c proc.c desktop.h listview.h proc.h $(LP)/ui/gfx.c $(LP)/platform/plat_fbdev.c
	$(CC) $(CFLAGS) -DAPP_VERSION=\"$(VERSION)\" -I$(LP) -o $@ $(filter %.c,$^)

tests/test_vfbmodes: tests/test_vfbmodes.c kmod/cpzvfb_modes.h
	$(CC) $(CFLAGS) -o $@ tests/test_vfbmodes.c

tests/test_slotplan: tests/test_slotplan.c slotplan.c slotplan.h
	$(CC) $(CFLAGS) -o $@ tests/test_slotplan.c slotplan.c

tests/test_desktop: tests/test_desktop.c desktop.c proc.c desktop.h proc.h
	$(CC) $(CFLAGS) -o $@ tests/test_desktop.c desktop.c proc.c

tests/test_listview: tests/test_listview.c listview.c listview.h
	$(CC) $(CFLAGS) -o $@ tests/test_listview.c listview.c

# the launcher on a display-less plat, its paths under /tmp/cyd-launcher-test (see tests/test_launcher.sh)
tests/test_launcher: launcher.c desktop.c listview.c proc.c desktop.h listview.h proc.h tests/fake_plat.c $(LP)/ui/gfx.c
	$(CC) $(CFLAGS) -DAPPLAUNCH_DIR=\"/tmp/cyd-launcher-test/base\" -DAPPS_DIR=\"/tmp/cyd-launcher-test/apps\" -DEXTRA_APPS_DIR=\"/tmp/cyd-launcher-test/extra\" -DTOUCH_DEV=\"/tmp/cyd-launcher-test/touch\" -I$(LP) 		-o $@ $(filter %.c,$^)

test: tests/test_vfbmodes tests/test_slotplan tests/test_desktop tests/test_listview tests/test_launcher
	./tests/test_vfbmodes
	./tests/test_slotplan
	./tests/test_desktop
	./tests/test_listview
	bash tests/test_launcher.sh

clean:
	rm -f tests/test_vfbmodes cpzs-slot cyd-launcher tests/test_slotplan tests/test_desktop tests/test_listview tests/test_launcher

.PHONY: all test clean
