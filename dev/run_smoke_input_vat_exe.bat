@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" dev\smoke_input_vat_exe.py
pause
