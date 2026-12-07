@echo off
rem Records the Ostrovok registration form while you fill it in by hand. Saves to form_steps\
cd /d "%~dp0"
if not exist venv (
  echo First time: installing Playwright, a few minutes...
  python -m venv venv
  venv\Scripts\pip install playwright
  venv\Scripts\playwright install chromium
)
venv\Scripts\python record_form.py
pause
