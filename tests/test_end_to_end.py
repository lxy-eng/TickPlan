"""TickPlan 1.0 端到端业务闭环测试（桌面端核心链路）。

覆盖：学期/课程 → 学习时间轴 → 任务 → 规则排程 → 课程优先冲突 → 课程自动完成 → 计划存取 → 统计/CSV。
"""
import os
import sys
import tempfile
from datetime import date, datetime

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# 本机未安装 streamlit 时用桩模块，保证纯逻辑测试可运行
try:
    import streamlit  # noqa: F401
except ModuleNotFoundError:
    import types
    stub = types.ModuleType("streamlit")
    for _name in ("session_state", "columns", "expander", "markdown", "button", "selectbox", "text_input",
                  "number_input", "date_input", "time_input", "text_area", "form", "dialog", "tabs",
                  "radio", "checkbox", "download_button", "spinner", "caption", "write", "info",
                  "success", "warning", "error", "empty", "container", "rerun", "set_page_config",
                  "query_params", "popover", "toggle", "metric", "dataframe", "table", "image"):
        setattr(stub, _name, lambda *a, **k: None)
    sys.modules["streamlit"] = stub

import app  # noqa: E402
import core  # noqa: E402
import db  # noqa: E402


@pytest.fixture()
def store(tmp_path):
    path = str(tmp_path / "t.db")
    db.init_db(db_path=path, seed_if_empty=False)
    return path


def _sem(path):
    return db.get_current_semester(db_path=path)


def _course(path, name="高等数学", day=1, start="08:00", end="09:40"):
    db.replace_courses([{
        "name": name, "day": day, "start": start, "end": end, "room": "A-201",
        "weeks": "1-16周", "week_start": 1, "week_end": 16, "week_parity": "all",
    }], semester_id=_sem(path)["id"], db_path=path)
    return db.list_courses(db_path=path)


def _task(path, title="高数第三章习题", day="2026-12-28", start="19:00", end="21:00"):
    db.add_task({
        "title": title, "subject": "高等数学", "kind": "homework", "priority": "medium",
        "minutes": 120, "deadline": f"{day} 21:00:00", "notes": "", "start": start, "end": end,
    }, db_path=path)
    return db.list_tasks(db_path=path)


def test_course_semester_and_task_roundtrip(store):
    """课程与任务可正常入库并按学期隔离。"""
    courses = _course(store)
    assert [(c["name"], c["start"], c["end"], c["day"]) for c in courses] == [("高等数学", "08:00", "09:40", 1)]
    tasks = _task(store)
    assert [(t["title"], t["start"], t["end"]) for t in tasks] == [("高数第三章习题", "19:00", "21:00")]
    assert db.count_courses(db_path=store) == 1
    assert db.count_tasks(db_path=store) == 1


def test_rule_plan_respects_slots_and_courses(store):
    """规则排程按学习时间轴切块、避开课程，并给出块。"""
    courses = _course(store)
    db.add_slot(0, "18:00", "22:00", db_path=store)   # 周一 18:00–22:00
    tasks = _task(store)
    plan = core.build_rule_plan(tasks, db.list_slots(db_path=store),
                                now=datetime(2026, 12, 26, 10, 0),
                                courses=courses, semester_start=_sem(store)["start_date"])
    assert [(b["date"], b["start"], b["end"]) for b in plan["blocks"]] == [
        ("2026-12-28", "19:00", "19:50"), ("2026-12-28", "20:00", "20:50"),
    ]
    assert plan["warnings"] == []


def test_course_priority_blocks_conflicting_task(store):
    """课程优先级最高：与上课时段冲突的任务会被识别。"""
    courses = _course(store)
    conflicts = core.course_task_conflicts(
        courses,
        [{"id": 99, "title": "冲突任务", "start": "08:30", "end": "09:00", "deadline": "2026-12-28 09:00:00"}],
        _sem(store)["start_date"],
    )
    assert len(conflicts) == 1
    assert conflicts[0]["conflict_course"] == "高等数学"
    assert conflicts[0]["conflict_start"] == "08:00"
    # 提示文案明确「课程优先级最高 / 添加失败」
    msg = core.task_course_conflict_message(
        courses,
        {"start": "08:30", "end": "09:00", "deadline": "2026-12-28 09:00:00"},
        _sem(store)["start_date"],
    )
    assert "添加失败" in msg and "课程优先级最高" in msg
    # 不冲突则无提示
    assert core.task_course_conflict_message(
        courses,
        {"start": "19:00", "end": "21:00", "deadline": "2026-12-28 21:00:00"},
        _sem(store)["start_date"],
    ) == ""


def test_course_auto_completed_after_class(store):
    """课程过了下课时间自动视为已完成（灰色），未到时间仍是待上课。"""
    courses = _course(store)
    occ = core.course_occurrences_by_date(courses, _sem(store)["start_date"], date(2026, 12, 28), date(2026, 12, 28))
    before = app._course_axis_blocks(occ[date(2026, 12, 28)], {}, datetime(2026, 12, 28, 7, 0))
    assert before[0]["status"] == "todo"
    after = app._course_axis_blocks(occ[date(2026, 12, 28)], {}, datetime(2026, 12, 28, 10, 0))
    assert after[0]["status"] == "done"


def test_plan_persistence_and_stats_export(store):
    """计划可持久化与读取，统计与 CSV 导出正常。"""
    courses = _course(store)
    db.add_slot(0, "18:00", "22:00", db_path=store)
    tasks = _task(store)
    plan = core.build_rule_plan(tasks, db.list_slots(db_path=store),
                                now=datetime(2026, 12, 26, 10, 0),
                                courses=courses, semester_start=_sem(store)["start_date"])
    db.save_plan("rule", 7, plan["blocks"], plan["warnings"], "", db_path=store)
    saved = db.get_latest_plan(db_path=store)
    assert len(saved["blocks"]) == 2
    stats = db.get_stats(db_path=store)
    assert stats["total"] == 1 and stats["todo"] == 1 and stats["pending_minutes"] == 120
    header = core.tasks_to_csv(tasks).decode("utf-8-sig").splitlines()[0]
    assert header.startswith("编号,标题,科目")


def test_calendar_ring_arc_lengths_follow_ratio_rule(store):
    """圆环弧长规则：蓝弧 = 课程 ÷（课程+任务）总时长；红/绿弧 = 总时长 ÷ 总时间轴；蓝弧覆盖在上层。"""
    import re as _re

    courses = _course(store)                                    # 周一 08:00–09:40 = 100 分钟
    db.add_slot(0, "18:00", "22:00", db_path=store)
    tasks = _task(store)                                        # 120 分钟
    target = date(2026, 12, 28)
    raw = core.course_occurrences_by_date(courses, _sem(store)["start_date"], target, target)
    blocks = app._course_axis_blocks(raw[target])
    items = app._course_calendar_items({target.isoformat(): blocks})
    grid = core.build_calendar(2026, 12, tasks + items, today=target)
    cell = [c for w in grid["weeks"] for c in w if c["date"] == target.isoformat()][0]
    course_min = sum(core.minute_of_day(b["end"]) - core.minute_of_day(b["start"]) for b in blocks)
    assert course_min == 100
    # 网格分钟已含课程条目 → 圆环计算需先扣除课程，避免重复计入
    assert cell["minutes"] == 220
    html = app._cal_cell_html(cell, course_min)
    arcs = [int(x) for x in _re.findall(r'stroke-dasharray="(\d+) 100"', html)]
    assert arcs == [22, 10], f"期望 红/绿弧 22%、蓝弧 10%，实际 {arcs}"
    # 总时长 220 / 时间轴 1020 = 21.6% → 22%；蓝弧 = 22% × 100/220 = 10%
    occ = core.day_occupancy(cell["minutes"] - course_min, course_min)
    assert occ["total_minutes"] == 220 and occ["total_pct"] == 22
    assert occ["course_pct"] == 10 and occ["busy"] is False
    # 蓝弧必须画在总弧之后（覆盖在上层），且两者同起点
    assert html.index('cal-ring-fill') < html.index('cal-ring-course')
    assert 'stroke-dashoffset' not in html
