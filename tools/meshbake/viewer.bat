@echo off
rem The meshbake viewer (viewer.py) through WSL2: open http://localhost:8765
rem   viewer.bat [--bake build/meshbake/route12b] [--scene ...] [--scale 2]
rem Run it from the repo that holds the bake (build/meshbake/...).
setlocal
cd /d "%~dp0..\.."
wsl.exe --cd "%CD%" -e bash -c "[ -f ~/mbvenv/bin/activate ] && source ~/mbvenv/bin/activate; python3 tools/meshbake/viewer.py $*" -- %*
echo %cmdcmdline% | %SystemRoot%\System32\find.exe /i "%~0" >nul && pause
endlocal
