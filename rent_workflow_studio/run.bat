@echo off
cd /d "%~dp0"
start "" http://127.0.0.1:8080/
python -m workflow_builder serve --port 8080 --out-dir schemes
pause
