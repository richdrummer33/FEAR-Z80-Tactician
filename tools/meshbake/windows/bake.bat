@echo off
rem E1M1 (pool room by default; -Scene route for the main route): bake + ROM on this PC's GPU (through WSL2). Options:
rem   bake.bat -Fresh -Tracer cpu -MaxB 48 ...   (see: bake.bat -Help)
setlocal
chcp 65001 >nul
if /I "%~1"=="-Help" (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-Help '%~dp0bake.ps1' -Detailed"
  goto :end
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0bake.ps1" %*
:end
rem keep the window open when double-clicked
echo %cmdcmdline% | find /i "%~0" >nul && pause
endlocal
