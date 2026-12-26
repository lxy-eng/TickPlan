"""命令行工具：python seed.py 导入演示数据（空库时）；--reset 清空并重新导入；--clear 清空全部数据。

正式使用默认是空库启动，不含演示数据；需要演示/截图时再运行本脚本导入 16 条虚构任务与 11 个可支配时段。
"""
from __future__ import annotations

import argparse

import db
from config import get_settings


def main() -> None:
    parser = argparse.ArgumentParser(description="TickPlan · 数据工具（演示数据可选）")
    parser.add_argument("--reset", action="store_true", help="清空任务、时段与计划，重新导入 16 条演示任务与 11 个可支配时段")
    parser.add_argument("--clear", action="store_true", help="清空全部任务、可支配时段与排程计划（不导入演示数据）")
    args = parser.parse_args()

    settings = get_settings()
    if args.clear:
        result = db.clear_database()
        print(f"已清空：{result['tasks']} 条任务、{result['slots']} 个可支配时段、{result['plans']} 份计划：{settings.db_path}")
        return
    if args.reset:
        result = db.reset_database()
        print(f"已导入演示数据：{result['tasks']} 条任务、{result['slots']} 个可支配时段：{settings.db_path}")
        return

    db.init_db(seed_if_empty=True)
    print(f"数据库已就绪，共 {db.count_tasks()} 条任务、{db.count_slots()} 个可支配时段：{settings.db_path}")


if __name__ == "__main__":
    main()
