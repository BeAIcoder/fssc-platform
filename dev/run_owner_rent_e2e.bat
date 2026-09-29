@echo off
chcp 65001 >nul
cd /d "%~dp0.."
".venv\Scripts\python.exe" dev\owner_rent_e2e.py
echo.
echo E2E_DONE
