# CardputerZero apps: CYD Screen and Terminal

Apps for the **M5Stack CardputerZero** ("cp0"), a pocket Linux computer with a keyboard and a 320x170 screen. These two
make a **Cheap Yellow Display** (CYD, ESP32-2432S028) its second screen, and give it a terminal.

| App | What it is |
|---|---|
| [CYD Screen](apps/cydscreen/README.md) | Mirror, extend or swap the CardputerZero's screen onto a CYD, with touch keys, an app grid and a Home page |
| [Terminal](apps/terminal/README.md) | A terminal (bash, python3) for the CardputerZero and its CYD |

## Install

Download the .deb files from this repo's **Releases** page, and on the CardputerZero run:

```sh
sudo apt install ./cydscreen_<version>_arm64.deb ./terminal_<version>_arm64.deb
```

The apps' READMEs say what each package does and what you need first.

## Build and test

Needs, on Debian, Ubuntu or WSL: `sudo apt install gcc make python3 python3-numpy python3-pil fonts-dejavu-core`
(plus `dpkg-deb`, already there on Debian and Ubuntu, only for the Terminal's package test). Without numpy or Pillow
some tests skip.

On Linux or WSL, from the repo root:

```sh
make -C apps/cydscreen/app
make -C apps/cydscreen/screens all test
make -C apps/terminal all test
(cd apps/cydscreen && python3 -m unittest discover -s tests)
```

Building the packages is in each app's README (Build from source).

## Layout

| Path | What is there |
|---|---|
| `apps/cydscreen/` | CYD Screen: the CardputerZero app, the host service, the CYD firmware, the virtual-screen module |
| `apps/terminal/` | Terminal |
| `apps/linkprobe/src/ui`, `apps/linkprobe/src/platform` | The drawing code and the screen and keyboard code both apps share. They come from the LinkProbe app, which is not part of this repo |
| `tools/device/` | Windows helpers to find and reach the CardputerZero (`cz.ps1`) |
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
