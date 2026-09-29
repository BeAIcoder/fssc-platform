@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" dev\probe_approval_time.py %*
pause
