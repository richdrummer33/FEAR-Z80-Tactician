@echo off
rem Doom route ROM with the shotgun sergeant (through WSL2), copied to a
rem USB-connected phone's Download folder when one is there.
rem   build_enemy_rom.bat [BAKE_DIR_IN_WSL] [CART_MIB] [NAME]
setlocal
chcp 65001 >nul
cd /d "%~dp0..\.."
wsl.exe --cd "%CD%" --exec bash tools/freeroam/build_enemy_rom.sh %1 %2 %3
echo %cmdcmdline% | %SystemRoot%\System32\find.exe /i "%~0" >nul && pause
endlocal
