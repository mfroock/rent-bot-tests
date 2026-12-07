@echo off
rem MCP server for Qwen (Qwen Code, LM Studio, ...): apartments and the API. The inbox (run.bat) must be running.
cd /d "%~dp0"
python -m inbox mcp
