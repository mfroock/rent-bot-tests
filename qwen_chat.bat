@echo off
rem QWEN CHATS WITH ITSELF: Qwen plays the guests from qwen_guests.txt, the bot answers. All chats in one file in qwen_chats\.
rem Nothing is sent to anyone. Options: --chats 30   --guest Anna   --messages 20   --mode check
cd /d "%~dp0"
if exist settings.bat call settings.bat
set "PY=python"
python -c "import sys" >nul 2>&1 || set "PY=py -3"
%PY% qwen_chat.py %*
pause
