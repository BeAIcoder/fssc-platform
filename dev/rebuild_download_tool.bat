@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" scripts\build_download_tool.py
