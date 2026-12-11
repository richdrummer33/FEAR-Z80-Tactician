@echo off
rem 360 video -> Game Gear look-around ROM (GPU, through WSL2).
rem   bake_video.bat START END [FPS] [PITCHES] [CART_MIB] [NAME] [fit]
rem   e.g. bake_video.bat 7 40            (the first stretch, 256 MiB cart)
rem        bake_video.bat 7 123 15 7 512 hl2_full fit   (start trimmed to fit 512 MiB)
rem The video is the .webm in the repo root.
setlocal
chcp 65001 >nul
cd /d "%~dp0..\.."
wsl.exe --cd "%CD%" --exec bash tools/videobake/bake_video.sh auto %1 %2 %3 %4 %5 %6 %7
echo %cmdcmdline% | %SystemRoot%\System32\find.exe /i "%~0" >nul && pause
endlocal
