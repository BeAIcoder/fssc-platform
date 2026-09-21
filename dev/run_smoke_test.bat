@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" dev\smoke_test_exe.py
