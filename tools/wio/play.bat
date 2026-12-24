@echo off
rem Walk around in the pretend Wio Terminal: arrows walk and turn, A/D strafe, Esc quits.
rem play.bat         the start room, hallway and second room, with bounced light
rem play.bat route   the whole route, with the old flat light
set "ROOM=%~dp0..\..\build\wio\light\rooms"
if /i "%~1"=="route" set "ROOM=%~dp0..\..\build\wio\route"
if not exist "%ROOM%\sd.bin" set "ROOM=%~dp0..\..\build\wio\route"
python "%~dp0wio_sim.py" play "%ROOM%"
if errorlevel 1 pause
