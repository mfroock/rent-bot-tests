@echo off
cd /d "%~dp0"
rem Real-sounding guests chat with the bot. Notes about every failure go to chat_test_reports\chat_test_<date>.txt
rem Options: --rounds 5   --seed 2   --ai help   --ai-guest   (the last two need Ollama with Qwen)
python -m workflow_builder chattest schemes/zaselenie.json %*
pause
