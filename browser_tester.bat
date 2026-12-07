@echo off
rem BROWSER TESTER: a robot guest in Microsoft Edge (start the app first with start.bat).
rem Options: browser_tester.bat --scenarios happy,problems,traps,random --guests 10 --ai both --speed fast
cd /d "%~dp0"
if exist settings.bat call settings.bat
set "PY=rc-bot\venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" -c "import playwright" >nul 2>&1 || (
  echo Installing Playwright for the tester...
  "%PY%" -m pip install playwright
)
"%PY%" browser_tester.py %*
pause
