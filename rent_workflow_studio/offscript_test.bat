@echo off
cd /d %~dp0
REM Guests who write about other things. Add --holdout for the hidden set, --typos for typos.
python tools\offscript_test.py %*
pause
