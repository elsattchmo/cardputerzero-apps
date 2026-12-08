# CardputerZero apps: CYD Screen, Terminal and JumpBox

Apps for the **M5Stack CardputerZero** ("cp0"), a pocket Linux computer with a keyboard and a 320x170 screen. These apps
make a **Cheap Yellow Display** (CYD, ESP32-2432S028) its second screen, give it a terminal, and turn it into a Wi-Fi
hotspot that reaches the VLANs on its Ethernet port, with a web hub for your phone.

| App | What it is |
|---|---|
| [CYD Screen](apps/cydscreen/README.md) | Mirror, extend or swap the CardputerZero's screen onto a CYD, with touch keys, an app grid and a Home page |
| [Terminal](apps/terminal/README.md) | A terminal (bash, python3) for the CardputerZero and its CYD |
| [JumpBox](apps/jumpbox/README.md) and [jbweb](apps/jbweb/README.md) | A Wi-Fi hotspot that routes its clients into VLANs on the Ethernet port, with a firewall and a screen app; jbweb is its phone-friendly web hub |

## Install

Download the .deb files from this repo's **Releases** page, and on the CardputerZero run:

```sh
sudo apt install ./cydscreen_<version>_arm64.deb ./terminal_<version>_arm64.deb
sudo apt install ./jumpbox_<version>_arm64.deb ./jbweb_<version>_all.deb
```

The apps' READMEs say what each package does and what you need first.

Every release also carries a `SHA256SUMS` file. To check a download, put it next to the debs and run
`sha256sum --ignore-missing -c SHA256SUMS`. jbweb's Maintenance page uses the same file: it finds newer releases of
the installed apps here and installs a deb only when its checksum matches.

## Build and test

Needs, on Debian, Ubuntu or WSL: `sudo apt install gcc make python3 python3-numpy python3-pil fonts-dejavu-core cmake
libsdl2-dev nodejs` (plus `dpkg-deb`, already there on Debian and Ubuntu, only for the package tests). Without numpy or
Pillow some tests skip. jbweb needs Python 3.11 or later and Node.js 18 or later.

On Linux or WSL, from the repo root:

```sh
make -C apps/cydscreen/app
make -C apps/cydscreen/screens all test
make -C apps/terminal all test
(cd apps/cydscreen && python3 -m unittest discover -s tests)
cmake -S apps/jumpbox -B build/jb -DJB_BACKEND=sdl && cmake --build build/jb -j
ctest --test-dir build/jb --output-on-failure
(cd apps/jbweb && python3 -m unittest discover -s tests -t .)
(cd apps/jbweb && node --test tests/*.mjs)
```

Building the packages is in each app's README (Build from source). To publish your own builds as a release, write
their checksums with `bash tools/release/make-sums.sh <dir-with-the-debs>` and attach the `SHA256SUMS` it makes next to
the debs (`bash tools/release/test_make_sums.sh` tests it).

## Layout

| Path | What is there |
|---|---|
| `apps/cydscreen/` | CYD Screen: the CardputerZero app, the host service, the CYD firmware, the virtual-screen module |
| `apps/terminal/` | Terminal |
| `apps/jumpbox/` | JumpBox: the service (`jumpboxd`), the screen app, the firewall guard |
| `apps/jbweb/` | jbweb, JumpBox's web hub |
| `apps/linkprobe/`, `apps/lanprobe/` | The shared parts only: drawing, screen and keyboard code, link and ping code, and the VLAN profile and network control code JumpBox builds from. They come from the LinkProbe and LanProbe apps, which are not part of this repo |
| `tools/device/` | Windows helpers to find and reach the CardputerZero (`cz.ps1`), and `cp0-tune.sh`, which jbweb's package carries |
| `tools/release/` | `make-sums.sh`, which writes the `SHA256SUMS` file a release carries |
| `hardware/cp0-cyd-enclosure/` | A 3D-printable case, below |

## Enclosure

A hinged case that holds a CardputerZero and a CYD, as STL files and one STEP file:
[hardware/cp0-cyd-enclosure/README.md](hardware/cp0-cyd-enclosure/README.md). It is licensed CC BY-NC 4.0.

## License

- **Our code** (the apps, firmware, tools): the **PolyForm Noncommercial License 1.0.0**. You may use, change and share it
  for any noncommercial purpose, free of charge. You may not sell it, and you must keep the credit line (elsattchmo).
  The text is in [LICENSE](LICENSE).
- **The CYD firmware** has an exception for the LGPL 2.1 parts of the Arduino core it links; [LICENSE](LICENSE) describes it.
- **The virtual-screen kernel module** (`apps/cydscreen/screens/kmod`, `cpzvfb`): **GPL-2.0-only**.
- **The enclosure files**: **Creative Commons Attribution-NonCommercial 4.0** (CC BY-NC 4.0).
- **Third-party parts** (the CYD firmware's libraries, the terminal's font, and others) keep their own licences, listed in
  each app's `packaging/copyright`.
