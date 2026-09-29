@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" -m pytest tests\test_invoice_pdf_parser.py tests\test_input_vat_ledger.py -q --no-header
pause
