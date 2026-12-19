@echo off
chcp 65001 >nul
cd /d "%~dp0\.."
".venv\Scripts\python.exe" "dev\owner_rent_probe_v2.py"
echo.
echo PROBE_V2_DONE
pause
