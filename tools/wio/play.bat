@echo off
rem Walk around in the pretend Wio Terminal: arrows walk and turn, A/D strafe, Esc quits.
python "%~dp0wio_sim.py" play "%~dp0..\..\build\wio\room12"
if errorlevel 1 pause
