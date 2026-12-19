@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" dev\verify_ticket_parse.py
pause
