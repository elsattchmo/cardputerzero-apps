# Terminal (cpz-terminal) 0.1.1

A VT terminal on the framebuffer for the CardputerZero (cp0) and its CYD second screen. It runs your shell (`cpz-terminal`)
or any program (`cpz-terminal python3`) on a pty.

The package adds two tiles to the CYD's app grid: **CLI** (the shell) and **Python** (`cpz-terminal python3`). Nothing is
added to cp0's own menu, which already has CLI and Python.

## Size

- cp0: 53 x 21 characters.
- CYD, in Full screen: 53 x 30 characters (the app lays itself out for the screen it gets, `X-CPZ-AnySize=true`).

## Keys

| Key | Does |
| --- | --- |
| Esc (short) | sends Esc to the program |
| Esc (long, 0.8 s or more) | quits the terminal and ends the shell and its children |
| Shift+Up / Shift+Down | scrollback |
| Ctrl+= / Ctrl+- | bigger / smaller font |

## Install

On the CardputerZero, with the .deb from the GitHub Releases page:

```sh
sudo apt install ./terminal_0.1.1_arm64.deb
```

The package depends only on libc6. It adds the **CLI** and **Python** tiles to the CYD's app grid; for those tiles you
need [cydscreen](../cydscreen/README.md) too. Without it the terminal still runs from the command line.

## Build from source

On the CardputerZero (arm64), from the repo's `apps/terminal` directory:

```sh
make
bash packaging/build-deb.sh          # -> ~/terminal_0.1.1_arm64.deb
```

Or from Windows, in the repo root: `apps\terminal\term.ps1 package` builds it on the device (set it up once with
`tools\device\cz.ps1 find <ip>`) and leaves `~/debs/terminal_0.1.1_arm64.deb`.

## Tests

From the repo root, on Linux or WSL:

```sh
make -C apps/terminal test
```

## License

The terminal's code is under the **PolyForm Noncommercial License 1.0.0**: free to use, change and share for any
noncommercial purpose; you may not sell it, and you must keep the credit line (elsattchmo). The full text is in
`LICENSE` at the top of the repo. The font is third-party; its licence is below and in `packaging/copyright`.

## Font licence

The font is the Adafruit GFX "glcdfont" 5x7 font, under this licence:

Software License Agreement (BSD License)

Copyright (c) 2012 Adafruit Industries.  All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

- Redistributions of source code must retain the above copyright notice,
  this list of conditions and the following disclaimer.
- Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE
LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
POSSIBILITY OF SUCH DAMAGE.
