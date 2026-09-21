@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" dev\verify_encrypt.py
