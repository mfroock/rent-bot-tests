@echo off
cd /d "%~dp0"
rem What the bot did not understand in real chats. Report: data\learn_<date>.txt
rem Also adds those messages to the chat tester. Add --add-rules to turn short ones into rules (it asks first).
python -m inbox learn --to-phrases %*
pause
