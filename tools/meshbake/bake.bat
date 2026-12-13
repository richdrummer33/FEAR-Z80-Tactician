@echo off
rem A meshbake bake through WSL2 (bake.sh): the same command starts a bake and
rem resumes it after a crash, from its last checkpoint.
rem   bake.bat --scene route12 --out build/meshbake/route12x --tiles 360 --tracer gpu --tilefit gpu
rem Add --fresh for new palettes and tiles, --restart-bake to start the views over.
setlocal
cd /d "%~dp0..\.."
if "%~1"=="" (set "ARGS=--scene route12 --out build/meshbake/route12x --tiles 360 --tracer gpu --tilefit gpu") else (set "ARGS=%*")
wsl.exe --cd "%CD%" -e bash tools/meshbake/bake.sh %ARGS%
echo.
echo Bake stopped or finished. Run this again to resume.
pause
endlocal
