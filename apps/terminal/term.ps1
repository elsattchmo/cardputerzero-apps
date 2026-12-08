# Terminal (cpz-terminal) helper (Windows). See apps/terminal/README.md.
#   .\apps\terminal\term.ps1 package    build the .deb on the device (native gcc) -> ~/debs/terminal_<ver>_arm64.deb there
# The device target is the one tools\device\cz.ps1 find saved.
param(
  [Parameter(Position = 0)][string]$Cmd = 'help'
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
  'package' {
    # Two SSH connections (scp + ssh); the device's firewall bans a source that opens many quickly.
    $c = Get-Target
    $st = Join-Path $Tools 'tmp\termpkg'
    Remove-Item -Recurse -Force $st -ErrorAction SilentlyContinue
    New-Item -ItemType Directory "$st\apps\terminal", "$st\apps\linkprobe\src" | Out-Null
    foreach ($d in 'src', 'tests', 'packaging') { Copy-Item -Recurse (Join-Path $App $d) "$st\apps\terminal\$d" }
    Copy-Item (Join-Path $App 'Makefile'), (Join-Path $App 'README.md'), (Join-Path $App 'app-builder.json') "$st\apps\terminal"
    foreach ($d in 'ui', 'platform') { Copy-Item -Recurse (Join-Path $App "..\linkprobe\src\$d") "$st\apps\linkprobe\src\$d" }
    Get-ChildItem $st -Recurse -File -Include *.sh, Makefile, *.c, *.h, *.desktop, *.md, *.json | ForEach-Object {
      $t = [IO.File]::ReadAllText($_.FullName); [IO.File]::WriteAllText($_.FullName, $t.Replace("`r`n", "`n")) }
    $tgz = Join-Path $Tools 'tmp\termpkg.tgz'
    & tar -czf $tgz -C $st apps
    if ($LASTEXITCODE) { Fail "tar failed (GNU tar from Git Bash can't take E:\ paths: run this from PowerShell)" }
    & scp @SshOpts -q -P $c.port $tgz "$($c.user)@$($c.host):/tmp/termpkg.tgz"
    if ($LASTEXITCODE) { Fail "copy failed" }
    # build on the device; the .deb goes to ~/debs (not /tmp: that is RAM on cp0) and the staging folder is removed
    & ssh @SshOpts -p $c.port "$($c.user)@$($c.host)" 'set -e; rm -rf /tmp/termpkg; mkdir -p /tmp/termpkg ~/debs; tar -xzf /tmp/termpkg.tgz -C /tmp/termpkg; DEST=~/debs bash /tmp/termpkg/apps/terminal/packaging/build-deb.sh; rm -rf /tmp/termpkg /tmp/termpkg.tgz; ls -l ~/debs/terminal_*.deb'
    if ($LASTEXITCODE) { Fail "build failed" }
    exit 0
  }
  default {
    Get-Content $PSCommandPath | Select-Object -Skip 1 -First 2 | ForEach-Object { $_.TrimStart('# ') }
  }
}
