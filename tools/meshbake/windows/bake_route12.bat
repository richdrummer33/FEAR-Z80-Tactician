@echo off
rem E1M1 main route on a 12-unit grid with Doom-style motion (blend between
rem spots, momentum, view bob): bake + 512 MiB ROM on this PC's GPU (through
rem WSL2). Same options as bake.bat (bake.bat -Help).
setlocal
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0bake.ps1" -Scene route12 %*
rem keep the window open when double-clicked
echo %cmdcmdline% | find /i "%~0" >nul && pause
endlocal
