@echo off
rem Watch the display lines being extracted. Needs nets.pkl and names.pkl (gerber_nets.py, design_nets.py) in build\wio\board.
python "%~dp0window.py" "%~dp0..\..\..\build\wio\board"
if errorlevel 1 pause
