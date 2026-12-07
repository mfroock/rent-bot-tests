@echo off
rem SELF-TEST: services, every part's tests, and a test guest from the first message to «можно заселяться».
rem Start the app first (start.bat). Options: selftest.bat --no-unit   --no-guest   --rc-login   --passport X.jpg
cd /d "%~dp0"
if exist settings.bat call settings.bat
set "PY=python"
python -c "import sys" >nul 2>&1 || set "PY=py -3"
%PY% selftest.py %*
pause
