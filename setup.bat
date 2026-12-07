@echo off
rem Installs and checks everything the bot needs. Safe to run again: finished parts are skipped.
rem   setup.bat                       everything (asks before big downloads)
rem   setup.bat --yes                 no questions
rem   setup.bat --from C:\old\bot     first copy settings, chats and test files from an older version
rem   setup.bat --only passports      one part: settings, tesseract, debt, receipts, passports, checks
cd /d "%~dp0"
if exist settings.bat call settings.bat
set "PY=python"
python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 (
  py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
  if errorlevel 1 (
    echo Python 3.10 or newer was not found.
    echo Install Python 3.12 from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
    pause
    exit /b 1
  )
  set "PY=py -3"
)
%PY% setup_all.py %*
pause
