@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" scripts\build_input_vat_tool.py
pause
