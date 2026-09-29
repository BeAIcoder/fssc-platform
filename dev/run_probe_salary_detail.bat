@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" dev\probe_salary_detail.py
pause
