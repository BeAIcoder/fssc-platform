#!/bin/bash
# 自动循环运行BIP凭证打印，利用断点续打功能
# 每次运行完成后自动检查是否还有遗漏，继续下一轮

cd "$(dirname "$0")"

# 目标总数 = 198（169 条已匹配 + 29 条未匹配），须与「当前进度.md」保持一致
TOTAL_TARGET=198
MAX_ROUNDS=20

# 账簿简称列表：优先读本机 local_business.json（真实值，不入库），缺失则用示例值
BOOKS=$(python -c "import json,pathlib;p=pathlib.Path('local_business.json');d=json.loads(p.read_text(encoding='utf-8')) if p.exists() else {};print(' '.join(s for _,s in d.get('books',[])))" 2>/dev/null)
[ -z "$BOOKS" ] && BOOKS="金湾 茶溪 示例 园洲"

for round in $(seq 1 $MAX_ROUNDS); do
    count=$(ls output/bip_voucher_pdfs/*.pdf 2>/dev/null | wc -l)
    echo ""
    echo "=========================================="
    echo "  第 ${round} 轮 | 当前PDF: ${count}/${TOTAL_TARGET}"
    echo "=========================================="
    
    if [ "$count" -ge "$TOTAL_TARGET" ]; then
        echo "✅ 已达到目标数量，停止"
        break
    fi
    
    # 依次处理每个账簿
    for book in $BOOKS; do
        echo ""
        echo "--- 处理账簿: ${book} ---"
        python bip_print_final.py --book "$book" 2>&1 | tail -5
        echo ""
    done
    
    new_count=$(ls output/bip_voucher_pdfs/*.pdf 2>/dev/null | wc -l)
    echo "本轮结束: ${count} → ${new_count}"
    
    if [ "$new_count" -eq "$count" ]; then
        echo "⚠️ 没有新增PDF，可能全部完成或需要手动干预"
        break
    fi
done

echo ""
echo "========== 最终统计 =========="
for book in $BOOKS; do
    count=$(ls output/bip_voucher_pdfs/${book}_*.pdf 2>/dev/null | wc -l)
    echo "$book: $count"
done
echo "Total: $(ls output/bip_voucher_pdfs/*.pdf 2>/dev/null | wc -l)"
