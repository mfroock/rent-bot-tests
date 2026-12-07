@echo off
cd /d %~dp0
REM 500 complete guest chats, 200 of them with traps. Report: chat_test_reports\test500_20261128\report_zaselenie.txt
REM Separate check set: test500.bat --phrases chat_test_reports\test500_20261128\check_phrases.json --traps chat_test_reports\test500_20261128\check_traps.json --seed 7
python tools\test500.py %*
pause
