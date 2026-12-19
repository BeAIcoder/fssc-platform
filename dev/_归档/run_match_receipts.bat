@echo off
rem 回单匹配 CLI：%1=下载报告.json  %2=回单目录  %3=额外参数（如 --merge）
cd /d "%~dp0.."
".venv\Scripts\python.exe" "receipt_matcher.py" --report "%~1" --receipts-dir "%~2" %3 %4
