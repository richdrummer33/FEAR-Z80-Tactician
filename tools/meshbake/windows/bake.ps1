<#
.SYNOPSIS
  Bake E1M1 (the pool room, or the whole main route) and build the Game Gear ROM,
  on this PC's GPU, through WSL2.

.DESCRIPTION
  1. Checks WSL2.
  2. Copies the project into WSL (first run; later runs refresh only the code).
  3. Runs the one-time Linux setup if needed: compiler, Python, CUDA PyTorch.
  4. Runs the bake with a live view of every stage, then copies the ROM and
     previews to -OutDir.
  Stop any time with Ctrl-C. Run again and the bake picks up where it stopped.

.EXAMPLE
  .\bake.ps1                      # everything with defaults
.EXAMPLE
  .\bake.ps1 -Scene route         # the main route, start room to exit (256 MiB cart)
.EXAMPLE
  .\bake.ps1 -Scene route12       # the route on a 12-unit grid, Doom-style motion (512 MiB cart)
.EXAMPLE
  .\bake.ps1 -Scene route -Motion doom   # Doom-style motion on the 16-unit route: repack only
.EXAMPLE
  .\bake.ps1 -Fresh               # also refit palettes and tile set
.EXAMPLE
  .\bake.ps1 -Tracer cpu          # render on the CPU (C tracer)
.EXAMPLE
  .\bake.ps1 -Sound 'Windows Notify Messaging.wav'   # pick the done chime
.EXAMPLE
  .\bake.ps1 -Setup               # redo the Linux setup (e.g. after a driver update)
#>
[CmdletBinding()]
param(
  # What to bake: pool (the start room, 64 MiB), route (start room to exit,
  # main doors open, nukage and secrets off the walk; 256 MiB, ~4x the bake
  # time) or route12 (the route on a 12-unit grid, Doom-style motion; 512 MiB,
  # ~7x the bake time).
  [ValidateSet('pool','route','route12')][string]$Scene = 'pool',
  # Movement: doom (momentum, view bob), classic (eased speeds), doom-blend
  # (doom plus two spots on alternate frames between spots: jitters on sharp
  # screens), auto (route12 doom, the others classic). Changing it on a
  # finished bake only redoes the pack and the ROM.
  [ValidateSet('auto','classic','doom','doom-blend')][string]$Motion = 'auto',
  # Cart size in MiB; 0 = the scene's own (pool 64, route 256, route12 512). Over 64 needs an
  # emulator build that takes big GG-X carts.
  [ValidateSet(0,64,128,256,512,1024)][int]$CartMiB = 0,
  # Re-fit the sample views, palettes and tile set (adds ~3-4 min).
  [switch]$Fresh,
  # Throw away a half-finished bake instead of resuming it.
  [switch]$RestartBake,
  # Who renders the views: auto (GPU if available), gpu, cpu.
  [ValidateSet('auto','gpu','cpu')][string]$Tracer = 'auto',
  # Who fits the tiles: auto, gpu, cpu.
  [ValidateSet('auto','gpu','cpu')][string]$TileFit = 'auto',
  # Dither patches a view: fewer = smaller cart, a little less smooth.
  [ValidateRange(0,360)][int]$MaxB = 64,
  # Spots rendered to fit palettes and tiles (only with -Fresh or a first run;
  # 0 = the scene's: pool 48, route 96).
  [ValidateRange(0,400)][int]$SampleSpots = 0,
  # Where the ROM and previews are copied (Windows folder; default out\<scene>).
  [string]$OutDir = '',
  # The project folder to install from (default: next to this script).
  [string]$Source = '',
  # WSL distro (default: your default distro).
  [string]$Distro = '',
  # Folder inside WSL for the project.
  [string]$WslDir = '~/fear',
  # Run the Linux setup (compiler, Python, CUDA PyTorch) even if it looks done.
  [switch]$Setup,
  # Re-copy the whole project into WSL, including the shipped bake inputs.
  [switch]$Reinstall,
  # Plain ASCII symbols (for old consoles).
  [switch]$Ascii,
  # Don't open the output folder when done.
  [switch]$NoOpen,
  # Sound when the bake finishes: a .wav path or a file name in C:\Windows\Media.
  # Default: a soft Windows 11 notification chime.
  [string]$Sound = '',
  # No sound when done.
  [switch]$NoSound
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:WSL_UTF8 = '1'

function Say([string]$msg) { Write-Host ">> $msg" -ForegroundColor Cyan }
function Note([string]$msg) { Write-Host "   $msg" -ForegroundColor DarkGray }
function Fail([string]$msg) { Write-Host "!! $msg" -ForegroundColor Red; exit 1 }

$distroArgs = @()
if ($Distro) { $distroArgs = @('-d', $Distro) }
# Bash command lines here use single quotes only: Windows PowerShell 5.1 mangles
# double quotes inside arguments to programs. --exec skips WSL's default shell,
# which would otherwise re-split the arguments.
function Wsl([string]$bash) {
  # run a bash command line in WSL, output to the console; returns the exit code
  & wsl.exe @distroArgs --exec bash -lc $bash | Out-Host
  return $LASTEXITCODE
}
function WslOut([string]$bash) {
  # run it and return its output as text (stderr dropped on the Linux side)
  $o = & wsl.exe @distroArgs --exec bash -lc "$bash 2>/dev/null"
  return (($o -join "`n") -replace "`0", '').Trim()
}
function Play-DoneSound {
  if ($NoSound) { return }
  # soft Windows 11 chimes, gentlest first; the first one on this PC plays
  $media = Join-Path $env:WINDIR 'Media'
  $names = @('Windows Notify Calendar.wav', 'Windows Notify Messaging.wav',
             'Windows Notify Email.wav', 'chimes.wav')
  if ($Sound) { $names = @($Sound) + $names }
  foreach ($n in $names) {
    $f = if (Test-Path $n) { $n } else { Join-Path $media $n }
    if (Test-Path $f) {
      try { (New-Object System.Media.SoundPlayer $f).PlaySync() } catch { }
      return
    }
  }
}
function Q([string]$s) { "'" + ($s -replace "'", "'\''") + "'" }   # bash single-quote

Write-Host ''
$sceneName = @{ pool = 'pool room'; route = 'main route'; route12 = 'main route, 12-unit grid' }[$Scene]
Write-Host (' E1M1 ' + $sceneName + ' - GPU bake launcher') -ForegroundColor White
Write-Host ''

# 1. WSL
Say 'Checking WSL2'
if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
  Fail 'WSL is not installed. In an admin PowerShell run:  wsl --install -d Ubuntu   then reboot and run this again.'
}
$ok = WslOut 'echo ok'
if ($ok -ne 'ok') {
  Fail "WSL has no working Linux distro$(if ($Distro) {" named '$Distro'"}). Run:  wsl --install -d Ubuntu"
}
$home_ = WslOut 'printf %s $HOME'
$dir = $WslDir -replace '^~', $home_
$repo = "$dir/FEAR-Z80-Tactician"
Note "Linux folder: $repo"

# 2. project into WSL
if (-not $Source) {
  $cands = @((Join-Path $PSScriptRoot 'FEAR-Z80-Tactician'), (Join-Path $PSScriptRoot '..\..\..'))
  foreach ($c in $cands) { if (Test-Path (Join-Path $c 'tools\meshbake\bake_ui.py')) { $Source = $c; break } }
}
if (-not $Source -or -not (Test-Path (Join-Path $Source 'tools\meshbake\bake_ui.py'))) {
  Fail "Can't find the project next to this script. Unzip the whole kit and run bake.bat from its folder, or pass -Source."
}
$Source = (Resolve-Path $Source).Path
$srcW = WslOut ("wslpath -a " + (Q ($Source -replace '\\', '/')))
$installed = (Wsl ("test -f " + (Q "$repo/tools/meshbake/bake_ui.py"))) -eq 0
if (-not $installed -or $Reinstall) {
  Say 'Copying the project into WSL (fast disk for the bake)'
  $code = Wsl ("mkdir -p " + (Q $repo) + " && cp -a " + (Q "$srcW/.") + " " + (Q "$repo/"))
  if ($code -ne 0) { Fail 'Copy into WSL failed.' }
} else {
  Say 'Refreshing code in WSL (bake data kept)'
  $parts = @('tools', 'src', 'docs') | Where-Object { Test-Path (Join-Path $Source $_) }
  foreach ($p in $parts) {
    $code = Wsl ("cp -a " + (Q "$srcW/$p") + " " + (Q "$repo/"))
    if ($code -ne 0) { Fail "Refreshing $p failed." }
  }
  if ((Wsl ("test -d " + (Q "$repo/.toolchain/gbdk"))) -ne 0 -and (Test-Path (Join-Path $Source '.toolchain'))) {
    Wsl ("cp -a " + (Q "$srcW/.toolchain") + " " + (Q "$repo/")) | Out-Null
  }
  # shipped bake inputs that a newer kit adds (e.g. the route's opened-door
  # level and walkable grid): copied only where the WSL copy has none yet
  foreach ($f in @('build/meshbake/e1m1_route.soup', 'build/meshbake/route16', 'build/meshbake/route12')) {
    if ((Test-Path (Join-Path $Source $f)) -and (Wsl ("test -e " + (Q "$repo/$f"))) -ne 0) {
      Wsl ("mkdir -p " + (Q "$repo/build/meshbake") + " && cp -a " + (Q "$srcW/$f") + " " + (Q "$repo/$f")) | Out-Null
    }
  }
}
Wsl ("chmod +x " + (Q "$repo/.toolchain/gbdk/bin") + "/* " + (Q "$repo/tools/meshbake") + "/*.sh " + (Q "$repo/tools/freeroam") + "/*.sh 2>/dev/null; true") | Out-Null

# 3. Linux setup
$venvOk = (Wsl "test -x ~/mbvenv/bin/python && ~/mbvenv/bin/python -c 'import numpy, PIL, torch' 2>/dev/null") -eq 0
if ($Setup -or -not $venvOk) {
  Say 'One-time Linux setup (compiler, Python, CUDA PyTorch)'
  $code = Wsl ("bash " + (Q "$repo/tools/meshbake/setup_wsl.sh"))
  if ($code -ne 0) { Fail 'Setup failed (see above). Fix it and run again, or run with -Setup.' }
}

# 4. bake
if (-not $OutDir) { $OutDir = Join-Path (Join-Path $PSScriptRoot 'out') $Scene }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$OutDir = (Resolve-Path $OutDir).Path
$outW = WslOut ("wslpath -a " + (Q ($OutDir -replace '\\', '/')))
if (-not $outW) { Fail "Can't map $OutDir into WSL." }
$a = @('--scene', $Scene, '--motion', $Motion, '--cart-mib', $CartMiB, '--tracer', $Tracer, '--tilefit', $TileFit, '--max-b', $MaxB, '--sample-spots', $SampleSpots, '--copy-to', (Q $outW))
if ($Fresh) { $a += '--fresh' }
if ($RestartBake) { $a += '--restart-bake' }
if ($Ascii) { $a += '--ascii' }
Say 'Baking'
# straight to the console (not through a pipe), so the live view can redraw
& wsl.exe @distroArgs --exec bash -lc ("source ~/mbvenv/bin/activate && cd " + (Q $repo) + " && python3 tools/meshbake/bake_ui.py " + ($a -join ' '))
$code = $LASTEXITCODE
if ($code -eq 0) {
  $rom = Join-Path $OutDir ('e1m1_' + $Scene + '_persp.gg')
  Write-Host ''
  Write-Host "   ROM:      $rom" -ForegroundColor Green
  Write-Host "   Previews: $(Join-Path $OutDir 'preview')" -ForegroundColor Green
  Play-DoneSound
  if (-not $NoOpen) { Start-Process explorer.exe $OutDir }
  exit 0
} elseif ($code -eq 130) {
  Write-Host '   Stopped. Run bake.bat again to carry on.' -ForegroundColor Yellow
  exit 130
} else {
  exit $code
}
