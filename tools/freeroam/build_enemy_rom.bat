@echo off
rem Doom route ROM with enemies (through WSL2), copied to a USB-connected
rem phone's Download folder when one is there.
rem   build_enemy_rom.bat [SOURCE] [BAKE_DIR_IN_WSL] [CART_MIB] [NAME]
rem SOURCE: a Doom WAD, a folder of its lumps, the Doom_Decompiled_Advenced
rem .rar (its "Doom 1" folder is extracted to %%TEMP%% and removed after), or
rem a magenta-keyed sheet PNG (one sergeant). Default:
rem assets\Doom_Decompiled_Advenced.rar. E1M1's monsters at skill 3 (set
rem SKILL=1..5 first for another); see build_enemy_rom.sh.
setlocal
chcp 65001 >nul
cd /d "%~dp0..\.."
set "SRC=%~f1"
if "%~1"=="" set "SRC=%CD%\assets\Doom_Decompiled_Advenced.rar"
if not exist "%SRC%" (echo no monster source: "%SRC%" & goto end)
set "X="
for %%F in ("%SRC%") do if /i "%%~xF"==".rar" (
  set "X=%TEMP%\fear_doom_%RANDOM%%RANDOM%"
)
if defined X (
  echo extracting the Doom 1 folder of "%SRC%"
  mkdir "%X%"
  %SystemRoot%\System32\tar.exe -xf "%SRC%" -C "%X%" "Doom 1" || (echo extraction failed & goto clean)
  set "SRC=%X%\Doom 1"
)
wsl.exe --cd "%CD%" -e env SKILL=%SKILL% bash tools/freeroam/build_enemy_rom.sh "%SRC%" %2 %3 %4
:clean
if defined X rmdir /s /q "%X%"
:end
echo %cmdcmdline% | %SystemRoot%\System32\find.exe /i "%~0" >nul && pause
endlocal