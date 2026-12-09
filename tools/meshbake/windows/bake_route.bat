@echo off
rem E1M1 main route (start room to exit, main doors open): bake + 256 MiB ROM
rem on this PC's GPU (through WSL2). Same options as bake.bat (bake.bat -Help).
setlocal
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0bake.ps1" -Scene route %*
rem keep the window open when double-clicked
echo %cmdcmdline% | find /i "%~0" >nul && pause
endlocal
