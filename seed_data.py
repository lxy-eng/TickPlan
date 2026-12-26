"""TickPlan · 种子数据：16 条虚构学习任务 + 每周可支配时段。"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

# (标题, 科目, 类型, 优先级, 预计分钟, 截止距今天数, 截止时刻, 状态, 备注)
_RAW_TASKS: list[tuple[str, str, str, str, int, int, str, str, str]] = [
    ("背 50 个四级核心词", "大学英语", "review", "medium", 30, 0, "22:00", "todo", "用单词软件过一遍，重点记熟面孔"),
    ("高数第三章习题（3.1–3.4）", "高等数学", "homework", "high", 90, 1, "22:00", "todo", "先把 3.2 的例题看懂再动笔"),
    ("英语作文 My Campus Life", "大学英语", "homework", "medium", 40, 1, "20:00", "todo", "150 词左右，写完读一遍改时态"),
    ("操作系统作业：进程调度", "专业课", "homework", "medium", 60, 2, "18:00", "doing", "课上留了两道计算题"),
    ("预习数据结构：树与二叉树", "程序设计", "preview", "medium", 35, 2, "21:00", "todo", "教材第 6 章前半部分"),
    ("英语听力精听一篇", "大学英语", "review", "low", 30, 2, "22:00", "todo", "盲听一遍再对照原文"),
    ("程序设计实验报告：排序算法", "程序设计", "homework", "medium", 75, 3, "22:00", "todo", "附上时间复杂度和测试数据"),
    ("预习概率论第二章", "高等数学", "preview", "low", 40, 3, "20:00", "todo", ""),
    ("读《人类简史》第 3 章并做笔记", "通识课", "reading", "low", 50, 4, "22:00", "todo", "摘三条印象最深的观点"),
    ("高数期中复习：极限与连续", "高等数学", "review", "high", 120, 4, "22:00", "todo", "先过知识清单，再做一套真题"),
    ("数据结构课程设计：链表通讯录", "程序设计", "project", "high", 180, 5, "22:00", "todo", "需求：增删改查 + 文件保存"),
    ("整理线代错题本", "高等数学", "review", "low", 45, 6, "22:00", "todo", ""),
    ("近代史纲要知识清单", "考试冲刺", "exam", "high", 100, 6, "22:00", "todo", "按时间线整理大事年表"),
    ("整理一周课堂笔记", "专业课", "review", "medium", 45, 1, "21:30", "todo", ""),
    # 已完成的两条（用于统计与已完成筛选）
    ("线代第二章课后题", "高等数学", "homework", "medium", 60, -1, "22:00", "done", "已提交"),
    ("英语阅读两篇", "大学英语", "reading", "low", 30, -1, "21:00", "done", ""),
]

# (weekday, start, end)：周一至周五晚自习 + 周二/周四下午 + 周末白天
_RAW_SLOTS: list[tuple[int, str, str]] = [
    (0, "19:00", "21:30"),
    (1, "14:00", "16:00"),
    (1, "19:00", "21:30"),
    (2, "19:00", "21:30"),
    (3, "14:00", "16:00"),
    (3, "19:00", "21:30"),
    (4, "19:00", "21:00"),
    (5, "09:30", "11:30"),
    (5, "14:30", "17:00"),
    (6, "15:00", "17:30"),
    (6, "19:00", "21:00"),
]


def build_seed_tasks(base_time: datetime | None = None) -> list[dict[str, Any]]:
    base = (base_time or datetime.now()).replace(second=0, microsecond=0)
    tasks: list[dict[str, Any]] = []
    for title, subject, kind, priority, minutes, day_offset, clock, status, notes in _RAW_TASKS:
        hour, minute = (int(part) for part in clock.split(":"))
        deadline = (base + timedelta(days=day_offset)).replace(hour=hour, minute=minute)
        created = base - timedelta(days=2)
        completed = ""
        if status == "done":
            completed = (base - timedelta(hours=18)).strftime("%Y-%m-%d %H:%M")
        tasks.append({
            "title": title,
            "subject": subject,
            "kind": kind,
            "priority": priority,
            "minutes": minutes,
            "deadline": deadline.strftime("%Y-%m-%d %H:%M"),
            "status": status,
            "notes": notes,
            "created_at": created.strftime("%Y-%m-%d %H:%M:%S"),
            "completed_at": completed,
        })
    return tasks


def build_seed_slots() -> list[dict[str, Any]]:
    return [{"weekday": weekday, "start": start, "end": end} for weekday, start, end in _RAW_SLOTS]
