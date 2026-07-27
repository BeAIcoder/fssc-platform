@echo off
REM 注意：下方进度检查中的目标数 169（期望的BIP凭证PDF数量）为硬编码，
REM       须与「当前进度.md」中记录的目标数量保持一致；目标变更时请同步修改。
:loop
echo [%date% %time%] Starting BIP print...
python -u bip_print_final.py
echo [%date% %time%] Script ended with exit code %errorlevel%
cd /d "D:\Documents\AICode\Trae\zhaodaifei"
python -c "from pathlib import Path; p=Path('output/bip_voucher_pdfs'); pdfs=list(p.glob('*.pdf')); valid=sum(1 for f in pdfs if f.stat().st_size>1000); print(f'Progress: {valid}/169'); exit(0 if valid<169 else 1)"
if %errorlevel%==0 (
    echo [%date% %time%] Not all PDFs done, restarting in 10 seconds...
    timeout /t 10
    goto loop
) else (
    echo [%date% %time%] All 169 PDFs completed!
)
