@echo off
rem 360 video -> Game Gear look-around ROM (GPU, through WSL2).
rem   bake_video.bat START END [FPS] [PITCHES] [CART_MIB] [NAME]
rem   e.g. bake_video.bat 7 40            (the first stretch, 256 MiB cart)
rem        bake_video.bat 7 123 15 7 1024 hl2_train_full
rem The video is the .webm in the repo root.
setlocal
chcp 65001 >nul
cd /d "%~dp0..\.."
wsl.exe --exec bash -lc "cd \"$(wslpath -a '%CD%')\" && bash tools/videobake/bake_video.sh \"$(ls *.webm | head -1)\" %1 %2 %3 %4 %5 %6"
echo %cmdcmdline% | find /i "%~0" >nul && pause
endlocal
