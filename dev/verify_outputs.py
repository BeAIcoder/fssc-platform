"""验证输出文件有效性。"""
import os
from pypdf import PdfReader

print("=" * 60)
print("输出文件有效性验证")
print("=" * 60)

# 1. 验证审批表单PDF
print("\n[1] 审批表单PDF")
print_path = "output/records/90000TE0226052000001/print_90000TE0226052000001.pdf"
if os.path.exists(print_path):
    r = PdfReader(print_path)
    size_kb = os.path.getsize(print_path) / 1024
    print(f"  路径: {print_path}")
    print(f"  页数: {len(r.pages)} 页")
    print(f"  大小: {size_kb:.1f} KB")
    print(f"  状态: 有效")
else:
    print(f"  状态: 文件不存在!")

# 2. 验证合并PDF
print("\n[2] 合并PDF")
merge_path = "output/records/90000TE0226052000001/90000TE0226052000001_合并.pdf"
if os.path.exists(merge_path):
    r = PdfReader(merge_path)
    size_kb = os.path.getsize(merge_path) / 1024
    print(f"  路径: {merge_path}")
    print(f"  页数: {len(r.pages)} 页")
    print(f"  大小: {size_kb:.1f} KB")
    print(f"  状态: 有效")
else:
    print(f"  状态: 文件不存在!")

# 3. 验证附件文件
print("\n[3] 附件文件")
attach_dir = "output/records/90000TE0226052000001/90000TE0226052000001"
if os.path.exists(attach_dir):
    files = os.listdir(attach_dir)
    total_size = sum(os.path.getsize(os.path.join(attach_dir, f)) for f in files)
    print(f"  目录: {attach_dir}")
    print(f"  文件数: {len(files)} 个")
    print(f"  总大小: {total_size / 1024:.1f} KB")
    for f in sorted(files):
        fsize = os.path.getsize(os.path.join(attach_dir, f)) / 1024
        print(f"    - {f} ({fsize:.1f} KB)")
else:
    print(f"  状态: 目录不存在!")

# 4. 验证台账Excel
print("\n[4] 台账Excel")
from openpyxl import load_workbook
ledger_path = "output/待付池台账_20260618_013323.xlsx"
if os.path.exists(ledger_path):
    wb = load_workbook(ledger_path)
    ws = wb.active
    print(f"  路径: {ledger_path}")
    print(f"  规模: {ws.max_row}行 x {ws.max_column}列")
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    print(f"  表头: {headers}")
    for row in range(2, ws.max_row + 1):
        data = [ws.cell(row, c).value for c in range(1, ws.max_column + 1)]
        print(f"  行{row}: {data}")
    print(f"  状态: 有效")
else:
    print(f"  状态: 文件不存在!")

# 5. 验证报告文件
print("\n[5] 报告文件")
reports = [
    ("对账报告", "output/对账报告_20260618_013323.md"),
    ("最终报告", "output/最终报告_20260618_013346.md"),
    ("审计报告", "output/审计报告_20260618_013346.md"),
    ("API分析报告", "output/api_analysis_20260618_013341.md"),
]
for name, path in reports:
    if os.path.exists(path):
        size_kb = os.path.getsize(path) / 1024
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        print(f"  [{name}] {path}")
        print(f"    大小: {size_kb:.1f} KB, 行数: {len(lines)}")
    else:
        print(f"  [{name}] 文件不存在!")

# 6. 验证进度文件
print("\n[6] 进度文件")
progress_path = "output/progress.json"
if os.path.exists(progress_path):
    import json
    with open(progress_path, "r", encoding="utf-8") as f:
        progress = json.load(f)
    print(f"  路径: {progress_path}")
    print(f"  记录数: {len(progress)}")
    for key, val in progress.items():
        overall = val.get("overall_status", "unknown")
        print(f"    {key}: {overall}")
else:
    print(f"  状态: 文件不存在!")

print("\n" + "=" * 60)
print("验证完成")
print("=" * 60)
