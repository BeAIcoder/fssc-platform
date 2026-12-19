@echo off
cd /d "%~dp0.."
git add input_vat_ledger.py invoice_pdf_parser.py tests/test_input_vat_ledger.py tests/test_invoice_pdf_parser.py dev/probe_invoice_fields.py dev/probe_invoice_text.py dev/probe_invoice_parse.py dev/run_probe_invoice_fields.bat dev/run_probe_invoice_text.bat dev/run_probe_invoice_parse.bat dev/run_input_vat_tests.bat
git add "鍚姩杩涢」鎶垫墸鍙拌处宸ュ叿.bat" "杩涢」鎶垫墸瀵硅处鍙拌处_浣跨敤璇存槑.md"
echo ==== staged ====
git status -sb | findstr /R "^A  input_vat input_vat dev/ 鍚姩 杩涢」 tests/test_invoice tests/test_input"
echo ==== branch ====
git branch --show-current
