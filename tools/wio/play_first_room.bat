@echo off
rem Walk in the first finished bounced-light bake: start room and hallway, eyes adjusting.
rem Arrows walk and turn, A/D strafe, Esc quits. play.bat is the newer, larger bake.
python "%~dp0wio_sim.py" play "%~dp0..\..\build\wio\light\first_room"
if errorlevel 1 pause
