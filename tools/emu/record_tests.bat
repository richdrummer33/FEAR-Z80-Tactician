@echo off
rem record_tests.bat TAG : build the FR_EN_TEST ROM of this worktree, record the
rem test scenarios (tools/emu/record_tests.js) and upload them to Proton Drive.
rem Needs WSL with GBDK, build/emu (gg_hook.html + node_modules/playwright), ffmpeg.
setlocal
set TAG=%1
if "%TAG%"=="" for /f %%h in ('git rev-parse --short HEAD') do set TAG=%%h
set PACK=%PACK%
if "%PACK%"=="" set PACK=/mnt/g/Git/FEAR-Z80-Tactician-tiles/build/tiles_pack
wsl -e bash -lc "export GBDK=$HOME/fear/FEAR-Z80-Tactician/.toolchain/gbdk && FR_MAIN=main_fr_persp_gg.c FR_CFLAGS='-DFR_ENEMY -DFR_EN_TEST' bash tools/freeroam/build_freeroam_rom.sh %PACK% build/rec_%TAG%.gg 512" || exit /b 1
node tools\emu\record_tests.js build\rec_%TAG%.gg %TAG%
