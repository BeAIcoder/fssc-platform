@echo off
chcp 65001 >nul
cd /d "%~dp0.."
".venv\Scripts\python.exe" "dev\owner_rent_log_probe.py"
echo.
echo LOG_PROBE_DONE
pause
