@echo off
rem STAGE CHAT TEST: good / neutral / bad / jumpy (out of order) test guests, 10 messages each, bot WITHOUT the AI, Avito test chats.
rem Nothing is sent, the app need not run. Report in stage_test_reports\. Options: --chats 5   --seed 7   --jump 0.7   --versions jumpy
cd /d "%~dp0"
set "PY=python"
python -c "import sys" >nul 2>&1 || set "PY=py -3"
%PY% stage_test.py %*
pause
