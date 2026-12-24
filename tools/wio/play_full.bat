@echo off
rem Walk the whole route, start to exit, with bounced light. Arrows walk and turn, A/D strafe, Shift sprints, Esc quits.
rem play.bat is the smaller build: the first two rooms.
python "%~dp0wio_sim.py" play "%~dp0..\..\build\wio\light\route"
if errorlevel 1 pause
