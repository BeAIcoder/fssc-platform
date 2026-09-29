@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" dev\analyze_debug.py %*
pause
