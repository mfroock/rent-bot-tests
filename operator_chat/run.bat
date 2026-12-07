@echo off
cd /d "%~dp0"
start "" http://127.0.0.1:18090/
python -m inbox --port 18090
pause
