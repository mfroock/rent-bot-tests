@echo off
rem GUEST TESTER: guests from guest_scenarios.txt chat with the bot until the payment; all chats go into one file in guest_chats\.
rem Nothing is sent, the app need not run. Options: --only собак   --ai (with Qwen)
cd /d "%~dp0"
set "PY=python"
python -c "import sys" >nul 2>&1 || set "PY=py -3"
%PY% guest_tester.py %*
pause
