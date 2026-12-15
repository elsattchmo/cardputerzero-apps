"""The two-screens pieces of the .deb, checked from the build script and the files it ships (the build itself needs the
arm64 cp0)."""
import os
import re
import subprocess
import unittest

APP = os.path.join(os.path.dirname(__file__), "..")


def read(*p):
    with open(os.path.join(APP, *p)) as f:
        return f.read()


class Packaging(unittest.TestCase):
    def setUp(self):
        self.deb = read("packaging", "build-deb.sh")

    def test_files_and_modes_in_the_archive(self):
        d = self.deb
        # not setuid in the archive: postinst sets 4750 once group cydnet exists
        self.assertIn('install -D -m 0750 "$HERE/screens/cpzs-slot" "$STAGE/usr/lib/cydscreen/cpzs-slot"', d)
        self.assertIn('install -D -m 0755 "$HERE/screens/cyd-launcher" "$STAGE/usr/lib/cydscreen/cyd-launcher"', d)
        for f in ("cydbar.py", "cydtop.py", "cydhome.py", "cydmaze.py", "cydcast.py"):   # cydscreen imports them
            self.assertIn('install -D -m 0644 "$HERE/host/%s" "$STAGE/usr/lib/cydscreen/%s"' % (f, f), d)
        for f in ("cpzvfb.c", "cpzvfb_modes.h", "Kbuild"):   # cpzvfb.c includes the header
            self.assertIn('"$HERE/screens/kmod/%s" "$STAGE/usr/src/cpzvfb-$VERSION/%s"' % (f, f), d)
        self.assertIn('-m 0755 "$HERE/packaging/cydscreen-vfb.kernel-hook" "$STAGE/etc/kernel/postinst.d/cydscreen-vfb"', d)
        self.assertIn('"$STAGE/usr/lib/tmpfiles.d/cydscreen-top.conf"', d)
        self.assertEqual(read("packaging", "cydscreen-top.tmpfiles").split()[:5],
                         ["d", "/run/cydscreen-top", "0755", "root", "root"])

    def test_store_and_calculator_desktop_files_installed(self):   # 0.18.4
        self.assertIn('"$HERE/packaging/applications/$a.desktop" "$STAGE/usr/share/cydscreen/applications/$a.desktop"',
                      self.deb)
        self.assertIn("for a in store calculator cp0menu;", self.deb)   # 0.18.5: cp0menu, the stock launcher itself
        for a, exe in (("store", "AppStore"), ("calculator", "Calculator"), ("cp0menu", "APPLaunch")):
            t = read("packaging", "applications", a + ".desktop")
            self.assertIn("Exec=/usr/share/APPLaunch/bin/M5CardputerZero-" + exe + chr(10), t)

    def test_copyright_installed_and_complete(self):
        self.assertIn('install -D -m 0644 "$HERE/packaging/copyright" "$STAGE/usr/share/doc/cydscreen/copyright"', self.deb)
        c = read("packaging", "copyright")
        # a sentence from each licence text, not just its label
        for s in ("PolyForm Noncommercial License 1.0.0", "Required Notice: Copyright (c) 2026 elsattchmo",
                  "/usr/share/common-licenses/GPL-2", "Bitstream Vera", "TFT_eSPI", "XPT2046_Touchscreen", "TJpg_Decoder",
                  "TJpgDec", "arduino-esp32", "ESP-IDF",
                  "Redistributions in binary form must reproduce", "Adafruit_GFX ORIGINAL LIBRARY LICENSE",
                  "Copyright (c) 2012 Adafruit Industries", "Exception for the CYD firmware"):
            self.assertIn(s, c)
        # and a sentence that only the body of each firmware licence paragraph has (the Comment cannot satisfy it)
        for name, sentence in (("LGPL-2.1+", "GNU Lesser General Public"),
                               ("Apache-2.0", "TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION"),
                               ("Newlib", "The newlib subdirectory is a collection of software from several sources."),
                               ("MIT-FreeRTOS", "copies of the Software, and to permit persons to whom the Software is"),
                               ("BSD-3-clause-lwIP", "This file is part of the lwIP TCP/IP stack"),
                               ("BSD-3-clause-wpa-supplicant", "These programs are licensed under the BSD license")):
            para = next(p for p in c.split(chr(10) * 2) if p.startswith("License: " + name + chr(10)))
            self.assertIn(sentence, para, name)
        self.assertNotIn("see-below", c)   # a DEP-5 License: field is a name or a list of names

    def test_hook_in_both_kernel_dirs(self):
        for d in ("postinst.d", "header_postinst.d"):
            self.assertIn('-m 0755 "$HERE/packaging/cydscreen-vfb.kernel-hook" "$STAGE/etc/kernel/%s/cydscreen-vfb"' % d,
                          self.deb)

    def test_depends(self):
        self.assertRegex(self.deb, r"Depends: [^\n]*linux-headers-rpi-v8 \| linux-headers-rpi-2712, make, gcc")

    def test_postinst_slot_mode_and_group(self):
        post = self.deb[self.deb.index("DEBIAN/postinst"):]
        g, c = post.index("groupadd --system cydnet"), post.index("chgrp cydnet /usr/lib/cydscreen/cpzs-slot")
        self.assertLess(g, c)  # the group exists first
        self.assertIn("chmod 4750 /usr/lib/cydscreen/cpzs-slot", post)

    def test_module_built_and_installed_not_loaded_at_boot(self):
        b = read("packaging", "cydscreen-vfb.build")
        self.assertIn("make -C /lib/modules/$k/build", b)
        self.assertIn("/lib/modules/$k/updates/cpzvfb.ko", b)
        self.assertIn("depmod -a", b)
        self.assertIn("@VERSION@", b)
        # built in a temp copy, never under /usr/src (dpkg's)
        self.assertIn("mktemp -d", b)
        self.assertIn("trap 'rm -rf \"$tmp\"' EXIT", b)
        self.assertIn("M=$tmp modules", b)
        self.assertNotIn("M=$src", b)
        self.assertIn('cp "$src/cpzvfb.c" "$src/cpzvfb_modes.h" "$src/Kbuild" "$tmp/"', b)
        self.assertIn('/usr/lib/cydscreen/cydscreen-vfb-build "$(uname -r)" ||', self.deb)  # a failure only warns
        self.assertIn("warning", self.deb)
        self.assertNotIn("modules-load.d", self.deb)
        post = self.deb[self.deb.index("DEBIAN/postinst"):self.deb.index("DEBIAN/preinst")]
        self.assertNotIn("modprobe", post)
        # an upgrade unloads the old build (stop -> rmmod -> start), else the old module keeps running
        stop, rm, start = (post.index(x) for x in ("--user stop cydscreen", "      unload_vfb", "--user start cydscreen"))
        self.assertLess(stop, rm); self.assertLess(rm, start)
        self.assertIn("rmmod cpzvfb", post)

    def test_kernel_hook_builds_for_its_argument(self):
        h = read("packaging", "cydscreen-vfb.kernel-hook")
        self.assertIn("/lib/modules/$1/build", h)
        self.assertIn('cydscreen-vfb-build "$1"', h)
        self.assertIn("exit 0", h)

    def test_prerm_removes_the_modules(self):
        prerm = self.deb[self.deb.index("DEBIAN/prerm"):]
        self.assertIn("rm -f /lib/modules/*/updates/cpzvfb.ko", prerm)
        self.assertIn("depmod -a", prerm)

    def test_scripts_parse(self):
        for f in ("cydscreen-vfb.kernel-hook", "cydscreen-vfb.build", "build-deb.sh"):
            # stdin, LF only: a Windows checkout has CRLF (cyd.ps1 package converts them)
            subprocess.run(["sh", "-n"], input=read("packaging", f).replace("\r\n", "\n"), text=True, check=True)

    def test_version_matches(self):
        v = re.search(r'"version": *"([^"]+)"', read("app-builder.json")).group(1)
        self.assertEqual(v, "0.33.1")
        self.assertIn("host/p4stream.py", self.deb)
        self.assertIn("host/p4jpeg.c", self.deb)
        self.assertIn('VERSION = "%s"' % v, read("host", "cydscreen.py"))

    def test_p4_bulk_udev_rule(self):   # 0.25.0: the service opens the P4 board's bulk interface without root
        self.assertIn('"$HERE/packaging/60-cydscreen-p4.rules" "$STAGE/usr/lib/udev/rules.d/60-cydscreen-p4.rules"', self.deb)
        self.assertIn('SUBSYSTEM=="usb", ATTR{idVendor}=="303a", ATTR{idProduct}=="82aa", MODE="0660", GROUP="plugdev"',
                      read("packaging", "60-cydscreen-p4.rules"))
        self.assertIn("libusb-1.0-0", re.search(r"^Depends: (.*)$", self.deb, re.M).group(1))
        post = self.deb[self.deb.index("DEBIAN/postinst"):self.deb.index("DEBIAN/preinst")]
        self.assertIn("udevadm control --reload-rules && udevadm trigger --subsystem-match=usb --attr-match=idVendor=303a",
                      post)
        self.assertIn("plugdev", read("README.md"))

    def test_deb_depends_on_cairo_and_fonts(self):
        dep = re.search(r"^Depends: (.*)$", self.deb, re.M).group(1)
        self.assertIn("python3-cairo", dep)
        self.assertIn("fonts-dejavu-core", dep)
        self.assertIn('"$HERE/host/cydbig.py" "$STAGE/usr/lib/cydscreen/cydbig.py"', self.deb)

    def test_readme_for_someone_new(self):
        r = read("README.md")
        for h in ("## What you need", "## Install", "## Build from source", "## Tests", "## License"):
            self.assertIn(h, r)
        self.assertNotIn("](../../docs", r)
        self.assertNotRegex(r, r"\]\(docs/")

    def test_readmes_have_no_control_characters(self):
        # a "\1" or "\t" mangled into a control byte breaks a command a reader copies
        paths = [os.path.join(APP, "README.md"), os.path.join(APP, "..", "terminal", "README.md"),
                 os.path.join(APP, "..", "..", "tools", "export", "public-root", "README.md")]
        for p in paths:
            if not os.path.exists(p):   # the root README is not in the exported tree
                continue
            with open(p, encoding="utf-8", newline="") as f:
                bad = sorted({hex(ord(c)) for c in f.read() if ord(c) < 0x20 and c != "\n"})
            self.assertEqual(bad, [], p)

    def test_store_credits(self):
        import json
        s = json.loads(read("app-builder.json"))["store"]
        self.assertEqual((s["source_repo"], s["author"]["github"], s["license"]),
                         ("https://github.com/elsattchmo/cardputerzero-apps", "elsattchmo",
                          "PolyForm-Noncommercial-1.0.0 AND GPL-2.0-only"))

    def test_slot_loads_the_module_on_demand(self):
        s = read("screens", "slot.c")
        self.assertIn('execve("/usr/sbin/modprobe"', s)
        self.assertIn('"PATH=/usr/sbin:/usr/bin:/sbin:/bin", NULL', s)
        self.assertIn("the virtual screen isn't available", s)

    def test_cyd_ps1_ships_the_c_pieces(self):
        p = read("cyd.ps1")
        self.assertIn("'app', 'host', 'packaging', 'screens'", p)
        self.assertIn("linkprobe\src\$d", p)

    def test_postinst_without_jbweb_or_jumpbox(self):   # both users are optional
        d = self.deb
        self.assertIn('if id "$m" >/dev/null 2>&1; then usermod -a -G cydnet "$m"; fi', d)
        self.assertIn("if id -nG jumpbox 2>/dev/null | grep -qw cydnet; then", d)


if __name__ == "__main__":
    unittest.main()
