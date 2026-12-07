@echo off
rem Starts the inbox, the editor, the debt service and the receipt and passport checkers.
rem Your paths and options are in settings.bat (made by setup.bat from settings.example.bat).
cd /d "%~dp0"
if exist settings.bat call settings.bat
set "PY=python"
python -c "import sys" >nul 2>&1 || set "PY=py -3"
%PY% start.py %*
pause
