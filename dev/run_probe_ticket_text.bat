@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" dev\probe_ticket_text.py
pause
