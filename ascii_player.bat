@echo off
rem Double-click to open, or drop a video on this file.
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0ascii_player.py" %*
