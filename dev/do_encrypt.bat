@echo off
rem Encrypt plaintext credentials in root .env (runs encrypt_credentials.py non-interactively)
cd /d "%~dp0.."
echo y| ".venv\Scripts\python.exe" encrypt_credentials.py
echo.
echo ===POST-CHECK===
".venv\Scripts\python.exe" encrypt_credentials.py --check
