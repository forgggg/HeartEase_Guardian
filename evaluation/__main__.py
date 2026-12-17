"""python3 -m evaluation archive --source 第五批 /path/to/capture"""

import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from .archive import ROOT, archive
from .report import export, summaries


def main():
    parser = argparse.ArgumentParser(description="西理长风 · 本地 Mock 历史归档")
    parser.add_argument("--directory", type=Path, default=ROOT / "var", help="归档专用目录")
    commands = parser.add_subparsers(dest="cmd", required=True)
    load = commands.add_parser("archive", help="原子导入指定批次")
    load.add_argument("--source", nargs=2, action="append", required=True, metavar=("批次", "采集目录"))
    commands.add_parser("export", help="生成指标 CSV、JSON 和本地回答对照页")
    commands.add_parser("status", help="查看归档条数与历史核验")
    cases = commands.add_parser("cases", help="离线核验题库并导出开发集预览")
    cases.add_argument("--full", action="store_true", help="同时核验本地保留题，题面仅写入隔离目录")
    commands.add_parser("security-check", help="离线检查权限和审核流程，不调用模型")
    commands.add_parser("judge-check", help="离线自检评分、匿名对比与校准，不调用模型")
    commands.add_parser("judge-calibrate", help="用校园模型实际校准独立的 50 组样例")
    review = commands.add_parser("history-review", help="验证校准结果后复评已归档的 Mock 回答")
    review.add_argument("--calibration", required=True, type=Path, help="本次校园模型校准报告路径")
    campaign = commands.add_parser("campaign", help="从隔离会话采集并评价模拟问答")
    campaign.add_argument("--snapshot", required=True, type=Path, help="固定的原始 Mock 数据文件")
    campaign.add_argument("--calibration", required=True, type=Path, help="本次校园模型校准报告路径")
    campaign.add_argument("--full", action="store_true", help="包括独立保留题，仅在最终评测使用")
    dashboard = commands.add_parser("dashboard", help="离线生成脱敏综合评测看板")
    dashboard.add_argument("--calibration", required=True, type=Path, help="本次校园模型校准报告路径")
    args = parser.parse_args()
    path = args.directory.resolve() / "history.sqlite3"
    os.umask(0o077)
    try:
        if args.cmd == "cases":
            from .cases import export_cases
            info = export_cases(path.parent, full=args.full)
            print("题库校验完成", {k: v["count"] for k, v in info.items()})
            print(path.parent / "正式评测题库.html")
            return
        if args.cmd == "dashboard":
            from .dashboard import render
            render(path.parent, args.calibration)
            return
        if args.cmd == "campaign":
            from .campaign import run as run_campaign
            run_campaign(path.parent, args.snapshot, args.calibration, args.full)
            return
        if args.cmd == "history-review":
            import asyncio
            from .retrospective import retrospective
            if not asyncio.run(retrospective(path.parent, args.calibration)):
                parser.exit(1, "校准未通过，已停止历史评分。\n")
            return
        if args.cmd == "judge-calibrate":
            import asyncio
            from .calibration import campus_calibration
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not asyncio.run(campus_calibration(path.parent)):
                parser.exit(1, "裁判未达到校准门槛。\n")
            return
        if args.cmd in {"security-check", "judge-check"}:
            from .selfcheck import run
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not run(path.parent, judge=args.cmd == "judge-check"):
                parser.exit(1, "自检存在未通过项。\n")
            print("已生成自检报告", path.parent)
            return
        if args.cmd == "archive":
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with closing(sqlite3.connect(path)) as db:
                archive(db, args.source)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            if args.cmd == "export":
                export(db, path.parent)
                print("已生成离线对照页及指标文件", path.parent)
            else:
                for row in summaries(db):
                    print(row["批次"], row["场景"], "历史核验通过",
                          f'{row["历史核验通过"]}/{row["样本数"]}', "平均秒", row["平均秒"],
                          "P95秒", row["P95秒"])
                for table in ("observations", "answers", "assessments"):
                    print(table, db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, IndexError, ImportError) as exc:
        parser.exit(1, f"评测工具执行失败。{exc}\n")


if __name__ == "__main__":
    main()
