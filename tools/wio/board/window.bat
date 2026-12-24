@echo off
rem Watch the display lines being extracted. Needs the Gerbers and nets.pkl in build\wio\board.
python "%~dp0window.py" "%~dp0..\..\..\build\wio\board"
if errorlevel 1 pause
