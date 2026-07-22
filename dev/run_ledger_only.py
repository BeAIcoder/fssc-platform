"""仅运行数据提取和台账导出，跳过PDF处理。"""

import asyncio
import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from browser_manager import BrowserManager
from auth import AuthManager
from navigator import Navigator
from filter import DataFilter
from data_extractor import DataExtractor
from ledger_export import LedgerExporter
from config import DATE_START, DATE_END, BUSINESS_SOURCES, OUTPUT_DIR
from logger import log_operation, log_error
from datetime import datetime


async def main():
    print("=" * 70)
    print("  仅提取数据 + 生成云南项目台账")
    print(f"  日期范围: {DATE_START} ~ {DATE_END}")
    print(f"  业务来源: {BUSINESS_SOURCES}")
    print("=" * 70)

    # 1. 启动浏览器
    bm = BrowserManager(headless=True)
    await bm.start()

    try:
        # 2. 登录
        auth = AuthManager(bm)
        login_ok = await auth.login()
        if not login_ok:
            print("登录失败！")
            return

        # 3. 导航到付款池会计
        nav = Navigator(bm)
        nav_ok = await nav.navigate_to_target()
        if not nav_ok:
            print("导航失败！")
            return

        # 4. 筛选并提取数据
        df = DataFilter(bm)
        extractor = DataExtractor(bm)

        all_records = []
        for source in BUSINESS_SOURCES:
            print(f"\n--- 开始筛选: {source} ---")

            # 重置
            await df.reset_filter()
            await asyncio.sleep(1)

            # 设置日期
            await df.set_date_range(DATE_START, DATE_END)

            # 设置业务来源
            await df.set_business_source(source)

            # 查询
            await df.apply_filter()
            await asyncio.sleep(2)

            # 获取总数
            total = await df.get_total_count()
            print(f"  {source} 总记录数: {total}")

            # 提取所有记录
            records = await extractor.get_all_records(max_records=0)
            print(f"  {source} 提取完成: {len(records)} 条")

            for r in records:
                r["business_source"] = source

            all_records.extend(records)

        print(f"\n{'=' * 70}")
        print(f"  全部提取完成: 共 {len(all_records)} 条记录")

        # 5. 生成台账
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        # 云南项目台账
        yunnan_path = str(OUTPUT_DIR / f"云南项目台账_{timestamp}.xlsx")
        exporter = LedgerExporter()
        exporter.export_to_excel(all_records, yunnan_path, filter_yunnan=True)

        # 全部记录台账（不过滤）
        all_path = str(OUTPUT_DIR / f"全部记录台账_{timestamp}.xlsx")
        exporter.export_to_excel(all_records, all_path, filter_yunnan=False)

        # CSV格式
        csv_path = str(OUTPUT_DIR / f"云南项目台账_{timestamp}.csv")
        exporter.export_to_csv(all_records, csv_path, filter_yunnan=True)

        # JSON备份
        json_path = str(OUTPUT_DIR / f"原始数据_{timestamp}.json")
        import json
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(all_records, f, ensure_ascii=False, indent=2)

        print(f"\n{'=' * 70}")
        print(f"  台账生成完成！")
        print(f"  云南项目台账: {yunnan_path}")
        print(f"  全部记录台账: {all_path}")
        print(f"  CSV格式: {csv_path}")
        print(f"  JSON备份: {json_path}")
        print(f"{'=' * 70}")

        # 打印云南项目摘要
        from config import is_yunnan_record
        yunnan_records = [r for r in all_records if is_yunnan_record(r)]
        print(f"\n云南项目记录摘要 ({len(yunnan_records)} 条):")
        print(f"{'单据编号':<30} {'申请人':<8} {'业务来源':<12} {'金额':<10}")
        print("-" * 65)
        for r in yunnan_records:
            doc = r.get("document_no", "")
            app = r.get("applicant", "")
            src = r.get("business_source", "")
            amt = r.get("applied_payment_amount", "")
            print(f"{doc:<30} {app:<8} {src:<12} {amt:<10}")

    finally:
        await bm.close()


if __name__ == "__main__":
    asyncio.run(main())
