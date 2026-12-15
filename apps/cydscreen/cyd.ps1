# cydscreen helper (Windows). See apps/cydscreen/README.md.
#   .\apps\cydscreen\cyd.ps1 flash [cyd2usb|cyd2usb-ili|cyd] [-Com COM5]   build + flash the CYD plugged into this PC
#   .\apps\cydscreen\cyd.ps1 flash-device [env] [-Com /dev/ttyUSB0]         build here, flash through the CardputerZero
#   .\apps\cydscreen\cyd.ps1 ota [env] [-Com /dev/ttyUSB0]                  build here, update over the link (Grove)
#   .\apps\cydscreen\cyd.ps1 test -Com COM3 [seconds]                      test pattern + keys, CYD on this PC
#   .\apps\cydscreen\cyd.ps1 package                                       build the app + .deb on the device -> dist\
#   .\apps\cydscreen\cyd.ps1 push                                          copy cydscreen.py + cydvideo.py + cydbar.py + cydtop.py to the device (~/)
#   .\apps\cydscreen\cyd.ps1 run [args...]                                 run it there, e.g.: run --pattern -v
#   .\apps\cydscreen\cyd.ps1 crash [env] 0x400d1234 0x...                  a crash's addresses (--diag's ADDRS) -> function:line
# The device target is the one tools\device\cz.ps1 find saved. PlatformIO lives in a venv at <repo>\..\.tools\piovenv (see README: Build from source).
param(
  [Parameter(Position = 0)][string]$Cmd = 'help',
  [Parameter(Position = 1, ValueFromRemainingArguments = $true)][string[]]$Rest = @(),
  [string]$Com,
  [switch]$Force
)
$App = $PSScriptRoot
$Tools = Join-Path (Split-Path (Split-Path (Split-Path $App))) '.tools'
$ConfFile = Join-Path (Split-Path (Split-Path $App)) 'tools\device\device.local'
$SshOpts = '-o', 'ConnectTimeout=5', '-o', 'StrictHostKeyChecking=accept-new', '-o', 'BatchMode=yes'

function Fail($msg) { Write-Host $msg -ForegroundColor Red; exit 1 }

function Get-Target {
  if (-not (Test-Path $ConfFile)) { Fail "No device saved yet. Run: .\tools\device\cz.ps1 find <ip>" }
  Get-Content $ConfFile -Raw | ConvertFrom-StringData
}

switch ($Cmd) {
  'flash' {
    $pio = Join-Path $Tools 'piovenv\Scripts\pio.exe'
    if (-not (Test-Path $pio)) { Fail "PlatformIO not found at $pio. Install: python -m venv $Tools\piovenv; $Tools\piovenv\Scripts\python -m pip install --no-cache-dir platformio" }
    $envName = if ($Rest.Count) { $Rest[0] } else { 'cyd2usb' }
    $env:PLATFORMIO_CORE_DIR = Join-Path $Tools 'platformio'
    $env:TEMP = Join-Path $Tools 'tmp'; $env:TMP = $env:TEMP
    New-Item -ItemType Directory -Force $env:TEMP | Out-Null
    $a = @('run', '-d', (Join-Path $App 'firmware'), '-e', $envName, '-t', 'upload')
    if ($Com) { $a += @('--upload-port', $Com) }
    & $pio @a
    exit $LASTEXITCODE
  }
  'flash-device' {
    # build here, flash from the CardputerZero through the CYD on its USB port (PlatformIO's esptool, pyserial there)
    $pio = Join-Path $Tools 'piovenv\Scripts\pio.exe'
    $envName = if ($Rest.Count) { $Rest[0] } else { 'cyd2usb' }
    $env:PLATFORMIO_CORE_DIR = Join-Path $Tools 'platformio'
    $env:TEMP = Join-Path $Tools 'tmp'; $env:TMP = $env:TEMP
    & $pio run -s -d (Join-Path $App 'firmware') -e $envName
    if ($LASTEXITCODE) { Fail "build failed" }
    $st = Join-Path $env:TEMP 'esp'
    Remove-Item -Recurse -Force $st -ErrorAction SilentlyContinue
    New-Item -ItemType Directory $st | Out-Null
    $pk = Join-Path $Tools 'platformio\packages'
    Copy-Item -Recurse "$pk\tool-esptoolpy\esptool" "$st\esptool"
    Copy-Item "$pk\tool-esptoolpy\esptool.py", "$pk\framework-arduinoespressif32\tools\partitions\boot_app0.bin" $st
    $b = Join-Path $App "firmware\.pio\build\$envName"
    Copy-Item "$b\bootloader.bin", "$b\partitions.bin", "$b\firmware.bin" $st
    Get-ChildItem $st -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
    $c = Get-Target
    & ssh @SshOpts -p $c.port "$($c.user)@$($c.host)" 'rm -rf /tmp/esp'
    & scp @SshOpts -q -r -P $c.port $st "$($c.user)@$($c.host):/tmp/"
    $port = if ($Com) { $Com } else { '/dev/ttyUSB0' }
    # Flashing keeps the CYD busy (and drawing) for seconds: on battery that has tripped the CardputerZero's
    # under-voltage shutdown, so refuse unless it is on its charger (-Force to do it anyway).
    $guard = if ($Force) { 'true' } else { 'grep -qx Discharging /sys/class/power_supply/*/status && { echo ''The CardputerZero is on battery: plug its charger in first, or use -Force.''; exit 3; }; true' }
    & ssh @SshOpts -p $c.port "$($c.user)@$($c.host)" "$guard && systemctl --user stop cydscreen.service 2>/dev/null; pkill -f '^python3 cydscreen'; cd /tmp/esp && python3 esptool.py --chip esp32 --port $port --baud 460800 write_flash -z 0x1000 bootloader.bin 0x8000 partitions.bin 0xe000 boot_app0.bin 0x10000 firmware.bin | grep -vE '^Writing at'; systemctl --user start cydscreen.service 2>/dev/null; true"
    exit $LASTEXITCODE
  }
  'ota' {
    # build here, update the CYD over the link it already has (Grove by default; -Com /dev/ttyUSB0 for USB).
    # Needs firmware 0.6+ on the CYD already. Two SSH connections; the service is stopped for it and started again.
    $pio = Join-Path $Tools 'piovenv\Scripts\pio.exe'
    $envName = if ($Rest.Count) { $Rest[0] } else { 'cyd2usb' }
    $env:PLATFORMIO_CORE_DIR = Join-Path $Tools 'platformio'
    $env:TEMP = Join-Path $Tools 'tmp'; $env:TMP = $env:TEMP
    & $pio run -s -d (Join-Path $App 'firmware') -e $envName
    if ($LASTEXITCODE) { Fail "build failed" }
    $st = Join-Path $env:TEMP 'cydota'
    Remove-Item -Recurse -Force $st -ErrorAction SilentlyContinue
    New-Item -ItemType Directory $st | Out-Null
    Copy-Item (Join-Path $App "firmware\.pio\build\$envName\firmware.bin") $st
    foreach ($f in 'cydscreen.py', 'cydvideo.py', 'cydbar.py', 'cydtop.py', 'cydbig.py', 'cydhome.py', 'cydcast.py', 'cydmaze.py', 'p4stream.py') {   # cydscreen imports them
      $py = [IO.File]::ReadAllText((Join-Path $App "host\$f")).Replace("`r`n", "`n")
      [IO.File]::WriteAllText((Join-Path $st $f), $py)
    }
    $c = Get-Target
    & scp @SshOpts -q -r -P $c.port $st "$($c.user)@$($c.host):/tmp/"
    $link = if ($Com) { "--port $Com" } else { '--grove --grove-no-power' }
    $guard = if ($Force) { 'true' } else { 'grep -qx Discharging /sys/class/power_supply/*/status && { echo ''The CardputerZero is on battery: plug its charger in first, or use -Force.''; exit 3; }; true' }
    & ssh @SshOpts -p $c.port "$($c.user)@$($c.host)" "$guard && systemctl --user stop cydscreen.service 2>/dev/null; pkill -f '^python3 cydscreen.py'; python3 /tmp/cydota/cydscreen.py $link --no-keys --once --ota /tmp/cydota/firmware.bin; r=`$?; sleep 2; systemctl --user start cydscreen.service 2>/dev/null; exit `$r"
    exit $LASTEXITCODE
  }
  'test' {
    $py = Join-Path $Tools 'piovenv\Scripts\python.exe'
    if (-not $Com) { Fail "Which port? cyd.ps1 test -Com COM3 [seconds]" }
    & $py -c 'import serial' 2>$null
    if ($LASTEXITCODE) { & $py -m pip install -q --no-cache-dir pyserial }
    $env:PYTHONDONTWRITEBYTECODE = '1'
    & $py (Join-Path $App 'host\pclink.py') $Com @Rest
    exit $LASTEXITCODE
  }
  'package' {
    # build the CYD Screen app and the .deb on the device (native gcc), bring the .deb and screenshots back to dist\.
    # Three SSH connections in all (the device's firewall bans a source that opens many quickly).
    $c = Get-Target
    $st = Join-Path $Tools 'tmp\cydpkg'
    Remove-Item -Recurse -Force $st -ErrorAction SilentlyContinue
    New-Item -ItemType Directory "$st\apps\cydscreen", "$st\apps\linkprobe\src" | Out-Null
    foreach ($d in 'app', 'host', 'packaging', 'screens') { Copy-Item -Recurse (Join-Path $App $d) "$st\apps\cydscreen\$d" }
    # the CYD firmware for every board, built here: it ships in the package and the app flashes it
    $pio = Join-Path $Tools 'piovenv\Scripts\pio.exe'
    if (-not (Test-Path $pio)) { Fail "PlatformIO not found at $pio. Install: python -m venv $Tools\piovenv; $Tools\piovenv\Scripts\python -m pip install --no-cache-dir platformio" }
    $env:PLATFORMIO_CORE_DIR = Join-Path $Tools 'platformio'
    $env:TEMP = Join-Path $Tools 'tmp'; $env:TMP = $env:TEMP
    $fwv = (Select-String -Path (Join-Path $App 'firmware\src\main.cpp') -Pattern '#define FW_VERSION "([^"]+)"').Matches[0].Groups[1].Value
    $fwOut = "$st\apps\cydscreen\firmware-bin"
    New-Item -ItemType Directory $fwOut | Out-Null
    [IO.File]::WriteAllText("$fwOut\VERSION", "$fwv`n")
    $bootApp0 = Join-Path $Tools 'platformio\packages\framework-arduinoespressif32\tools\partitions\boot_app0.bin'
    foreach ($b in 'cyd2usb', 'cyd2usb-ili', 'cyd') {
      & $pio run -s -d (Join-Path $App 'firmware') -e $b
      if ($LASTEXITCODE) { Fail "firmware build failed ($b)" }
      New-Item -ItemType Directory "$fwOut\$b" | Out-Null
      $bd = Join-Path $App "firmware\.pio\build\$b"
      Copy-Item "$bd\bootloader.bin", "$bd\partitions.bin", "$bd\firmware.bin", $bootApp0 "$fwOut\$b"
    }
    # the ESP32-P4 board's firmware (hardware\jc4880p443\firmware\tools\stage.sh puts it in firmware-bin\p4)
    $p4 = Join-Path $App 'firmware-bin\p4'
    if (Test-Path "$p4\VERSION") { Copy-Item -Recurse $p4 "$fwOut\p4" } else { Write-Host "no P4 firmware staged: the package leaves it out" -ForegroundColor Yellow }
    Copy-Item (Join-Path $App 'README.md'), (Join-Path $App 'app-builder.json') "$st\apps\cydscreen"
    foreach ($d in 'ui', 'platform') { Copy-Item -Recurse (Join-Path $App "..\linkprobe\src\$d") "$st\apps\linkprobe\src\$d" }
    Get-ChildItem $st -Recurse -File -Include *.sh, Makefile, *.c, *.h, *.py, *.service, *.desktop | ForEach-Object {
      $t = [IO.File]::ReadAllText($_.FullName); [IO.File]::WriteAllText($_.FullName, $t.Replace("`r`n", "`n")) }
    $tgz = Join-Path $Tools 'tmp\cydpkg.tgz'
    & tar -czf $tgz -C $st apps
    if ($LASTEXITCODE) { Fail "tar failed (GNU tar from Git Bash can't take E:\ paths: run this from PowerShell)" }
    & scp @SshOpts -q -P $c.port $tgz "$($c.user)@$($c.host):/tmp/cydpkg.tgz"
    & ssh @SshOpts -p $c.port "$($c.user)@$($c.host)" 'set -e; rm -rf /tmp/cydpkg; mkdir -p /tmp/cydpkg; tar -xzf /tmp/cydpkg.tgz -C /tmp/cydpkg; sh /tmp/cydpkg/apps/cydscreen/packaging/build-deb.sh; mkdir -p /tmp/cydpkg/apps/cydscreen/dist/shots; /tmp/cydpkg/apps/cydscreen/app/cydscreen-app --screenshots /tmp/cydpkg/apps/cydscreen/dist/shots >/dev/null; mkdir -p ~/debs; cp /tmp/cydpkg/apps/cydscreen/dist/*.deb ~/debs/'
    if ($LASTEXITCODE) { Fail "build failed" }
    New-Item -ItemType Directory -Force (Join-Path $App 'dist') | Out-Null
    & scp @SshOpts -q -r -P $c.port "$($c.user)@$($c.host):/tmp/cydpkg/apps/cydscreen/dist/*" (Join-Path $App 'dist')
    Get-ChildItem (Join-Path $App 'dist') -Filter *.deb | Select-Object Name, Length
    exit $LASTEXITCODE
  }
  'push' {
    $c = Get-Target
    $modules = Get-ChildItem -Path (Join-Path $App 'host') -File -Filter '*.py' | Where-Object { $_.Name -match '^(cyd.*|p4stream)\.py$' }
    & scp @SshOpts -P $c.port $modules.FullName "$($c.user)@$($c.host):"
    exit $LASTEXITCODE
  }
  'run' {
    $c = Get-Target
    & ssh @SshOpts -t -p $c.port "$($c.user)@$($c.host)" python3 cydscreen.py @Rest
    exit $LASTEXITCODE
  }
  'crash' {
    # addr2line against the ELF of the build that crashed (build it from the same source first: cyd.ps1 flash/ota did)
    $envName = 'cyd2usb'
    $addrs = @($Rest)
    if ($addrs.Count -and $addrs[0] -notmatch '^0x') { $envName = $addrs[0]; $addrs = $addrs[1..($addrs.Count)] | Where-Object { $_ } }
    $elf = Join-Path $App "firmware\.pio\build\$envName\firmware.elf"
    if (-not (Test-Path $elf)) { Fail "no $($elf): build $envName first" }
    if (-not $addrs.Count) { Fail "give the addresses, e.g. from cydscreen --diag's ADDRS line" }
    $a2l = Join-Path $Tools 'platformio\packages\toolchain-xtensa-esp32\bin\xtensa-esp32-elf-addr2line.exe'
    & $a2l -pfiaC -e $elf @addrs
    exit $LASTEXITCODE
  }
  default {
    Get-Content $PSCommandPath | Select-Object -Skip 1 -First 9 | ForEach-Object { $_.TrimStart('# ') }
  }
}
