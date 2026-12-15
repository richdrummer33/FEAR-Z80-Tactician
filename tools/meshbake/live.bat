@echo off
rem Live windows for watching work on the bake: the 3D viewer, which reloads when
rem the scene or tracer code changes, and the emulator-test window.
rem   live.cmd [SRC_WORKTREE] [BAKE_DIR]
rem   default SRC_WORKTREE G:\Git\FEAR-Z80-Tactician-npc, BAKE_DIR build/meshbake/route12_rtx_shadow2
setlocal
title live: 3D viewer
set "HERE=%~dp0"
set "SRC=%~1"
if "%SRC%"=="" set "SRC=G:\Git\FEAR-Z80-Tactician-npc"
set "BAKE=%~2"
if "%BAKE%"=="" set "BAKE=build/meshbake/route12_rtx_shadow2"

start "live: emulator tests" /min node "%HERE%..\emu\live\monitor.js" 8766
start "" /b powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep 1; Start-Process 'http://localhost:8766'; do { Start-Sleep 2; try { $ok = (Invoke-WebRequest http://localhost:8770/live -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200 } catch { $ok = $false } } until ($ok); Start-Process 'http://localhost:8770'"

for /f "delims=" %%p in ('wsl.exe wslpath -a "%SRC%\tools\meshbake"') do set "WSRC=%%p"
for /f "delims=" %%p in ('wsl.exe wslpath -a "%HERE%live_viewer.py"') do set "WLV=%%p"
echo 3D viewer: http://localhost:8770   (code and scene from %SRC%)
echo emulator tests: http://localhost:8766
echo Close this window to stop the 3D viewer.
wsl.exe -e bash -c "[ -f ~/mbvenv/bin/activate ] && source ~/mbvenv/bin/activate; python3 '%WLV%' --src '%WSRC%' --bake '%BAKE%' --scale 2"
pause
endlocal
