"""TickPlan 1.0 新需求测试：学习时间轴校验 / 课程优先 / 休息块 / 计时器事件 / 关键 UI 约定。"""
import sys
import types
from datetime import date, datetime

import pytest

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))
import core  # noqa: E402

NOW = datetime(2026, 12, 25, 10, 0)


def _slots():
    return [{"id": 1, "weekday": 4, "start": "19:00", "end": "21:00"}]


def test_task_slot_ok_only_inside_study_window():
    slots = _slots()
    # 2026-12-25 是周五（weekday=4）
    assert core.task_slot_ok("2026-12-25", "19:00", "20:00", slots) is True
    assert core.task_slot_ok("2026-12-25", "18:30", "20:00", slots) is False
    assert core.task_slot_ok("2026-12-25", "20:30", "21:30", slots) is False
    # 没有任何空闲时段时不限制
    assert core.task_slot_ok("2026-12-25", "08:00", "09:00", []) is True
    assert core.task_slot_message("2026-12-25", "18:30", "20:00", slots)
    assert "休息时间不要安排计划" in core.task_slot_message("2026-12-25", "18:30", "20:00", slots)
    assert core.task_slot_message("2026-12-25", "19:00", "20:00", slots) == ""


def test_courses_squeeze_conflicting_tasks():
    courses = [{"name": "高数", "day": 5, "start": "19:00", "end": "20:40", "room": "A-201",
                "weeks": "1-16周", "week_start": 1, "week_end": 16, "week_parity": "all"}]
    tasks = [{"id": 7, "title": "高数习题", "deadline": "2026-12-25 20:00", "start": "19:00", "end": "20:00"}]
    conflicts = core.course_task_conflicts(courses, tasks, "2026-09-07")
    assert len(conflicts) == 1 and conflicts[0]["id"] == 7
    text = core.conflict_report_text(conflicts)
    assert "2026-12-25" in text and "19:00–20:00" in text and "高数习题" in text
    # 不冲突的任务保留
    other = [{"id": 8, "title": "英语", "deadline": "2026-12-25 20:00", "start": "21:00", "end": "21:30"}]
    assert core.course_task_conflicts(courses, other, "2026-09-07") == []


def test_rest_blocks_between_study_blocks():
    blocks = [
        {"date": "2026-12-25", "start": "19:00", "end": "19:50", "task_id": 1},
        {"date": "2026-12-25", "start": "20:00", "end": "20:50", "task_id": 1},
    ]
    rests = core.rest_blocks_for(blocks, 10)
    assert len(rests) == 1
    assert rests[0]["start"] == "19:50" and rests[0]["end"] == "20:00"
    assert rests[0]["title"] == "休息" and rests[0]["is_rest"] is True
    assert core.rest_blocks_for(blocks, 0) == []


def test_overdue_warning_and_long_press_reschedule():
    """过期未完成任务红色高亮；长按重要程度改为「选择」；长按任务文字可重新安排时间。"""
    root = __import__("pathlib").Path(__file__).resolve().parent.parent
    js = (root / "mobile" / "app.js").read_text(encoding="utf-8")
    for token in ("function openPriorityPicker(", "function openRescheduleModal(", "function applyPriority(",
                  "is-expired", "data-action=\"set-priority\"", "form.id === 'reschedule-form'"):
        assert token in js, token
    css = (root / "mobile" / "app.css").read_text(encoding="utf-8")
    assert ".dt-block.is-expired" in css and ".task-card.is-expired" in css
    dcss = (root / "static" / "style.css").read_text(encoding="utf-8")
    assert ".dt-block.is-expired" in dcss and ".dt-resched{" in dcss
    if "streamlit" not in sys.modules:
        sys.modules["streamlit"] = types.ModuleType("streamlit")
    import app
    src = __import__("inspect").getsource(app.render_home)
    assert "priopick" in src and "resched" in src
    axis_src = __import__("inspect").getsource(app._day_axis_html)
    assert "is-expired" in axis_src and "priopick=" in axis_src and "dt-resched" in axis_src


def test_task_cannot_conflict_with_course():
    """课程优先级最高：任务时段与上课时间冲突时，添加任务失败并提示。"""
    courses = [{"name": "高数", "day": 5, "start": "19:00", "end": "20:40", "room": "A-201",
                "weeks": "1-16周", "week_start": 1, "week_end": 16, "week_parity": "all"}]
    # 2026-12-25 是周五（weekday=5）
    hit = {"title": "习题", "start": "19:30", "end": "20:00", "deadline": "2026-12-25 20:00"}
    miss = {"title": "英语", "start": "21:00", "end": "21:30", "deadline": "2026-12-25 21:30"}
    msg = core.task_course_conflict_message(courses, hit, "2026-09-07")
    assert "添加失败" in msg and "高数" in msg and "19:00–20:40" in msg
    assert "课程优先级最高" in msg
    assert core.task_course_conflict_message(courses, miss, "2026-09-07") == ""
    assert core.task_course_conflict_message([], hit, "2026-09-07") == ""
    root = __import__("pathlib").Path(__file__).resolve().parent.parent
    js = (root / "mobile" / "app.js").read_text(encoding="utf-8")
    assert "function taskCourseConflict(" in js
    assert "function findTaskConflicts(" in js and js.count("findTaskConflicts(") >= 3   # 新建任务 / 一句话解析 / 重排时间统一走冲突流程


def test_calendar_ring_single_arc_segments():
    """日历圆环为单环多段：总占比段（>50% 红 / ≤50% 绿）+ 课程段（蓝），蓝色不被红色融合。"""
    root = __import__("pathlib").Path(__file__).resolve().parent.parent
    for rel in ("static/style.css", "mobile/app.css"):
        css = (root / rel).read_text(encoding="utf-8")
        assert ".cal-ring.is-free{--cal-ring-color:#22a35a}" in css
        assert ".cal-ring.is-busy{--cal-ring-color:#d9483b}" in css
        assert ".cal-ring-course{stroke:#2f5bea" in css
        assert ".cal-ring-track{stroke:rgba(21,23,28,.14)" in css
        assert "cal-ring-course-track" not in css   # 不做内外环
    # 占用构成：总占比 > 50% 记 busy（红），否则 green
    occ = core.day_occupancy(60, 0)
    assert occ["total_pct"] == 6 and occ["busy"] is False
    occ2 = core.day_occupancy(300, 300)
    assert occ2["total_minutes"] == 600 and occ2["busy"] is True
    assert occ2["course_pct"] == 30 and occ2["total_pct"] == 59
    occ3 = core.day_occupancy(0, 100)
    assert occ3["course_pct"] == 10 and occ3["busy"] is False
    # 蓝弧长度 = 总弧长 × 课程 ÷（课程 + 任务）
    occ4 = core.day_occupancy(120, 100)
    assert occ4["total_pct"] == 22
    assert occ4["course_pct"] == round(22 * 100 / 220)
    # 无课程时没有蓝弧；只有课程时蓝弧 = 总弧长
    assert core.day_occupancy(120, 0)["course_pct"] == 0
    js = (root / "mobile" / "app.js").read_text(encoding="utf-8")
    assert 'class="cal-ring-course" cx="10" cy="10" r="7.5"' in js
    assert 'cal-ring-course-track' not in js


def test_calendar_ring_blue_segment_on_top():
    """课程段（蓝）必须画在红/绿总占比段之后，蓝色不被红绿融合。"""
    root = __import__("pathlib").Path(__file__).resolve().parent.parent
    if "streamlit" not in sys.modules:
        sys.modules["streamlit"] = types.ModuleType("streamlit")
    import app
    cell = {"in_month": True, "date": "2026-12-25", "day": 25, "count": 2,
            "minutes": 120, "pending_minutes": 120, "load_level": "medium"}
    html = app._cal_cell_html(cell, 100)
    fill_at = html.index('class="cal-ring-fill"')
    course_at = html.index('class="cal-ring-course"')
    assert fill_at < course_at, "课程段必须画在总占比段之后（覆盖在上层）"
    assert 'class="cal-ring-track"' in html
    # 有课程但没有任务时：只有蓝色课程段，没有红/绿段
    only_course = app._cal_cell_html(dict(cell, count=0, minutes=0), 100)
    assert 'class="cal-ring-course"' in only_course and 'class="cal-ring-fill"' not in only_course
    # 课程段与总段同起点（都在 12 点方向起画），因此蓝段就是圆环的头一段
    assert 'class="cal-ring-course" cx="10" cy="10" r="7.5" pathLength="100" stroke-dasharray="10 100" transform="rotate(-90 10 10)"' in html
    assert "stroke-dashoffset" not in html
    # 提示只展示任务/课程时长与最终占比，不暴露中间计算过程
    assert "共占" not in html and "÷" not in html and "比例" not in html
    assert "占时间轴" in html




def test_v1_has_no_timer_but_plan_stays_on_tasks_page():
    """1.0 不含计时器功能（已抽到 2.0 模块）；学习计划仍在任务计划页。"""
    if "streamlit" not in sys.modules:
        sys.modules["streamlit"] = types.ModuleType("streamlit")
    import app
    assert [p[0] for p in app.PAGES] == ["home", "tasks", "courses", "settings"]
    assert not hasattr(app, "render_timer")
    assert not hasattr(app, "_render_timer_settings")
    assert not hasattr(core, "clock_svg")
    assert not hasattr(core, "timer_plan_blocks")
    assert not hasattr(core, "timer_events_for")
    tasks_src = __import__("inspect").getsource(app.render_tasks)
    assert "plan" in tasks_src.lower()
    root = __import__("pathlib").Path(__file__).resolve().parent.parent
    js = (root / "mobile" / "app.js").read_text(encoding="utf-8")
    for token in ("function renderTimer(", "function clockSvg(", "function timerPlanBlocks(",
                  "function timerEventsFor(", "data-action=\"timer-add\"", "setTimerAlarms"):
        assert token not in js, token
    html = (root / "mobile" / "index.html").read_text(encoding="utf-8")
    assert 'data-page="timer"' not in html
    java = (root / "android" / "app" / "src" / "main" / "java" / "com" / "shixi" / "app" / "MainActivity.java").read_text(encoding="utf-8")
    for token in ("setTimerAlarms", "ReminderReceiver", "vibrateNow", "AlarmManager"):
        assert token not in java, token
