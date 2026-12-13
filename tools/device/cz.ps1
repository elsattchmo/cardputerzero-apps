# CardputerZero device helper (Windows OpenSSH). See apps/cydscreen/README.md (Build from source).
#   .\tools\device\cz.ps1 find [host-or-ip] [-User pi] [-Port 22] | find -Usb
#   .\tools\device\cz.ps1 setup-key | deploy <app|path.deb> | run <app> [secs] [-Sudo]
#   .\tools\device\cz.ps1 logs [lines] [-Follow] | shell [cmd...] | facts
#   .\tools\device\cz.ps1 web    (over USB: jbweb at http://127.0.0.1:8780; Remote Control > Screen = its display and keys)
param(
  [Parameter(Position = 0)][string]$Cmd = 'help',
  [Parameter(Position = 1, ValueFromRemainingArguments = $true)][string[]]$Rest = @(),
  [string]$User = 'pi',
  [int]$Port = 22,
  [switch]$Usb,
  [switch]$Follow,
  [switch]$Sudo
)
$Repo = Split-Path (Split-Path $PSScriptRoot)
$ConfFile = Join-Path $PSScriptRoot 'device.local'
# shortcut: mDNS guesses (cp0 = the test device; .local did not resolve from Windows on the test LAN). Pass an IP when they fail.
$Candidates = 'cp0.local', 'cardputerzero.local', 'cardputer-zero.local', 'raspberrypi.local'
$SshOpts = '-o', 'ConnectTimeout=5', '-o', 'StrictHostKeyChecking=accept-new', '-o', 'BatchMode=yes'  # fail, never hang at a hidden prompt
$PwOpts = '-o', 'ConnectTimeout=5', '-o', 'StrictHostKeyChecking=accept-new'  # setup-key only: password allowed

function Fail($msg) { Write-Host $msg -ForegroundColor Red; exit 1 }
# a shell opened before platform-tools was installed has the old PATH: pick up the saved one
if (-not (Get-Command adb -ErrorAction SilentlyContinue)) {
  $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
}

function Test-Ssh($h, $p) {
  $c = New-Object Net.Sockets.TcpClient
  try { $c.ConnectAsync($h, [int]$p).Wait(5000) -and $c.Connected } catch { $false } finally { $c.Close() }
}

function Get-Target {
  if (-not (Test-Path $ConfFile)) { Fail "No device saved yet. Run: cz.ps1 find [host-or-ip]   (or: cz.ps1 find -Usb)" }
  $c = Get-Content $ConfFile -Raw | ConvertFrom-StringData
  if ($c.usb -eq '1') { adb forward tcp:$($c.port) tcp:22 *> $null }  # adb forwards die with the adb server; renew each time
  if (-not (Test-Ssh $c.host $c.port)) { Fail "Device not found at $($c.host):$($c.port) (saved in $ConfFile). Is it on and reachable? Re-run: cz.ps1 find" }
  $c
}

function Invoke-Ssh($c) {
  & ssh @SshOpts -p $c.port "$($c.user)@$($c.host)" @args
  exit $LASTEXITCODE
}

switch ($Cmd) {
  'find' {
    if ($Usb) {
      if (-not (Get-Command adb -ErrorAction SilentlyContinue)) { Fail "adb not on PATH. Install Android platform-tools (winget install Google.PlatformTools)." }
      $h = '127.0.0.1'; $Port = 2222
      adb forward tcp:$Port tcp:22 *> $null
      if ($LASTEXITCODE) { Fail "No ADB device. Slide USB-SW to device mode, enable Settings > Developer > ADB, use the right-hand USB-C port." }
      if (-not (Test-Ssh $h $Port)) { Fail "ADB is up but sshd on the device does not answer on port 22." }
    } else {
      $list = if ($Rest) { $Rest } else { $Candidates }
      $h = $list | Where-Object { Write-Host "trying $_`:$Port ..."; Test-Ssh $_ $Port } | Select-Object -First 1
      if (-not $h) { Fail "Device not found (tried: $($list -join ', ')). Pass its IP from the launcher's network screen: cz.ps1 find 192.0.2.50" }
    }
    "host=$h`nuser=$User`nport=$Port`nusb=$([int][bool]$Usb)" | Set-Content $ConfFile -Encoding Ascii
    Write-Host "Saved $User@$h port $Port to $ConfFile"
  }
  'setup-key' {
    $c = Get-Target
    $key = Join-Path $env:USERPROFILE '.ssh\id_ed25519'
    if (-not (Test-Path "$key.pub")) {
      New-Item -ItemType Directory -Force (Split-Path $key) | Out-Null
      Write-Host "Press Enter twice for no passphrase (needed for unattended runs; ssh-agent is off by default on Windows)."
      ssh-keygen -t ed25519 -f $key
    }
    $pub = (Get-Content "$key.pub" -Raw).Trim()
    Write-Host "Installing $key.pub on the device. Type the device password when ssh asks for it."
    & ssh @PwOpts -p $c.port "$($c.user)@$($c.host)" "umask 077; mkdir -p ~/.ssh; grep -qxF '$pub' ~/.ssh/authorized_keys 2>/dev/null || echo '$pub' >> ~/.ssh/authorized_keys"
    & ssh @SshOpts -p $c.port "$($c.user)@$($c.host)" true
    if ($LASTEXITCODE) { Fail "Key login without a prompt fails. If the key has a passphrase, remove it: ssh-keygen -p -f $key" }
    Write-Host "Key login works."
  }
  'deploy' {
    if (-not $Rest) { Fail "usage: cz.ps1 deploy <app>|<path.deb>" }
    $deb = if (Test-Path $Rest[0] -PathType Leaf) { Get-Item $Rest[0] } else {
      Get-ChildItem (Join-Path $Repo "apps\$($Rest[0])\dist\*_arm64.deb") -ErrorAction SilentlyContinue | Sort-Object LastWriteTime | Select-Object -Last 1
    }
    if (-not $deb) { Fail "No .deb for '$($Rest[0])'. Build it first (WSL): bash apps/$($Rest[0])/packaging/build-deb.sh" }
    $c = Get-Target
    Write-Host "Deploying $($deb.FullName)"
    & scp @SshOpts -P $c.port $deb.FullName "$($c.user)@$($c.host):/tmp/$($deb.Name)"
    if ($LASTEXITCODE) { Fail "scp failed." }
    # APPLaunch is a systemd *user* unit of the login user (not a system unit), so restart it without sudo.
    # No double quotes in remote commands: PowerShell 5.1 mangles them for native exes.
    Invoke-Ssh $c -t ('f=/tmp/{0}; sudo apt-get install -y --reinstall --no-install-recommends $f && systemctl --user restart APPLaunch.service; r=$?; rm -f $f; exit $r' -f $deb.Name)
  }
  'run' {
    if (-not $Rest) { Fail "usage: cz.ps1 run <app> [seconds]" }
    $secs = if ($Rest.Count -gt 1) { $Rest[1] } else { 30 }
    $pre = if ($Sudo) { 'sudo ' } else { '' }  # APPLaunch starts apps as the login user (keep_root=0)
    Invoke-Ssh (Get-Target) -t "$pre/usr/share/APPLaunch/bin/$($Rest[0]) --cli $secs"
  }
  'logs' {
    $n = if ($Rest) { $Rest[0] } else { 200 }
    $f = if ($Follow) { '-f' } else { '' }
    Invoke-Ssh (Get-Target) -t "journalctl --user -u APPLaunch.service --no-pager -n $n $f"
  }
  'shell' { Invoke-Ssh (Get-Target) -t @Rest }
  'web' {
    # jbweb listens on cp0's 127.0.0.1:8780: the adb forward lands there. A PC process on 8780 would shadow it
    if (-not (Get-Command adb -ErrorAction SilentlyContinue)) { Fail "adb not found: winget install Google.PlatformTools" }
    if (-not (adb devices | Select-String "\sdevice$")) { Fail "No CardputerZero on USB: USB-SW to device, Settings > Developer > ADB, right-hand USB-C" }
    adb forward tcp:8780 tcp:8780 *> $null
    if ($LASTEXITCODE) { Fail "adb forward failed (port 8780 in use on this PC?)" }
    Write-Host "jbweb over USB: http://127.0.0.1:8780  (the screen and keys: Remote Control > Screen)"
    Start-Process "http://127.0.0.1:8780/#m/remote"
  }
  'facts' {
    $c = Get-Target
    # tr strips the CRs and UTF-8 BOM PowerShell may add when piping to a native exe (facts.sh is ASCII)
    Get-Content (Join-Path $PSScriptRoot 'facts.sh') -Raw | & ssh @SshOpts -p $c.port "$($c.user)@$($c.host)" "tr -d '\r\357\273\277' | sh"
    exit $LASTEXITCODE
  }
  default { Get-Content $PSCommandPath -TotalCount 5 | Select-Object -Skip 1 | ForEach-Object { $_.TrimStart('# ') } }
}
