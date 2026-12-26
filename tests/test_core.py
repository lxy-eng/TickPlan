"""TickPlan · 核心逻辑与数据层测试：校验、规则排程、口语解析、数据库。"""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta

import pytest

import config
import core
import db
from seed_data import build_seed_slots, build_seed_tasks

NOW = datetime(2026, 12, 19, 13, 0)  # 周六 13:00


def _task(i=1, title="任务", minutes=60, deadline="2026-12-20 22:00", priority="medium",
          subject="其他", kind="homework", status="todo"):
    return {"id": i, "title": title, "subject": subject, "kind": kind, "priority": priority,
            "minutes": minutes, "deadline": deadline, "status": status}


# ---------------------------------------------------------------------------
# 时间与文本工具
# ---------------------------------------------------------------------------

def test_time_helpers():
    assert core.parse_datetime("2026-12-20 22:00") == datetime(2026, 12, 20, 22, 0)
    assert core.parse_datetime("2026-12-20T22:00:30") == datetime(2026, 12, 20, 22, 0)
    assert core.parse_datetime("不是时间") is None
    assert core.minute_of_day("19:30") == 19 * 60 + 30
    assert core.minute_of_day("24:00") == 1440
    assert core.minute_of_day("25:00") is None
    assert core.clock_text(870) == "14:30"
    assert core.format_minutes(90) == "1 小时 30 分钟"
    assert core.format_minutes(30) == "30 分钟"
    assert core.format_minutes(120) == "2 小时"
    assert "今天" in core.format_deadline_cn("2026-12-19 22:00", NOW)
    assert "明天" in core.format_deadline_cn("2026-12-20 22:00", NOW)
    assert "已过期" in core.format_deadline_cn("2026-12-18 22:00", NOW)
    assert core.format_day_cn("2026-12-19", NOW) == "12月19日 · 周六 · 今天"


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

def test_validate_task_ok_and_rounds_minutes():
    cleaned, errors = core.validate_task({
        "title": "  高数第三章习题  ", "subject": "高等数学", "kind": "homework", "priority": "high",
        "minutes": 43, "deadline": "2026-12-20 22:00", "notes": "带书",
    }, now=NOW)
    assert errors == {}
    assert cleaned["title"] == "高数第三章习题"
    assert cleaned["minutes"] == 45
    assert cleaned["deadline"] == "2026-12-20 22:00"


def test_validate_task_rejects_bad_fields():
    _, errors = core.validate_task({
        "title": "x", "subject": "天文", "kind": "nope", "priority": "urgent",
        "minutes": 5, "deadline": "2026-12-18 10:00", "notes": "a" * 201,
    }, now=NOW)
    for field in ("title", "subject", "kind", "priority", "minutes", "deadline", "notes"):
        assert field in errors, field


def test_validate_slot_and_overlap():
    cleaned, errors = core.validate_slot({"weekday": 2, "start": "19:00", "end": "21:30"})
    assert errors == {} and cleaned == {"weekday": 2, "start": "19:00", "end": "21:30"}
    _, err = core.validate_slot({"weekday": 7, "start": "22:00", "end": "21:00"})
    assert "weekday" in err and "end" in err
    _, err2 = core.validate_slot({"weekday": 1, "start": "19:00", "end": "19:10"})
    assert "end" in err2
    slots = [{"weekday": 1, "start": "19:00", "end": "21:30"}]
    assert core.slot_overlaps(1, 20 * 60, 22 * 60, slots) is True
    assert core.slot_overlaps(1, 21 * 60 + 30, 22 * 60, slots) is False  # 首尾相接不算重叠
    assert core.slot_overlaps(2, 19 * 60, 21 * 60, slots) is False


# ---------------------------------------------------------------------------
# 紧急度
# ---------------------------------------------------------------------------

def test_urgency_ordering():
    same_dl = "2026-12-21 22:00"
    high = core.task_urgency(_task(priority="high", deadline=same_dl), NOW)
    med = core.task_urgency(_task(priority="medium", deadline=same_dl), NOW)
    low = core.task_urgency(_task(priority="low", deadline=same_dl), NOW)
    assert high > med > low
    sooner = core.task_urgency(_task(priority="medium", deadline="2026-12-20 10:00"), NOW)
    assert sooner > med  # 同优先级，截止更近更紧急
    # 远期高优先级不应压过临近的低优先级 12 小时以上
    far_high = core.task_urgency(_task(priority="high", deadline="2026-12-25 22:00"), NOW)
    near_low = core.task_urgency(_task(priority="low", deadline="2026-12-19 22:00"), NOW)
    assert near_low > far_high


# ---------------------------------------------------------------------------
# 规则排程
# ---------------------------------------------------------------------------

def test_rule_plan_respects_constraints():
    tasks = [
        _task(1, "A-高数作业", 90, "2026-12-20 22:00", "high", "高等数学"),
        _task(2, "B-英语作文", 40, "2026-12-20 20:00", "medium", "大学英语"),
        _task(3, "C-已完成的", 60, "2026-12-20 22:00", "high", status="done"),
    ]
    slots = build_seed_slots()
    plan = core.build_rule_plan(tasks, slots, now=NOW, horizon_days=3)
    blocks = plan["blocks"]
    assert blocks, "应排出时间块"
    assert all(b["title"] != "C-已完成的" for b in blocks)
    # 不越过各自截止时间
    tmap = {t["id"]: t for t in tasks}
    for b in blocks:
        assert b["date"] + " " + b["end"] <= tmap[b["task_id"]]["deadline"]
        assert 10 <= b["minutes"] <= 50
    # 同一天同一时段内不重叠
    by_day = {}
    for b in blocks:
        by_day.setdefault(b["date"], []).append(b)
    for rows in by_day.values():
        rows.sort(key=lambda x: x["start"])
        for prev, nxt in zip(rows, rows[1:]):
            assert nxt["start"] >= prev["end"], (prev, nxt)
    # 长任务被切段，总时长不超过预计用时
    total_a = sum(b["minutes"] for b in blocks if b["task_id"] == 1)
    assert total_a <= 90 and sum(1 for b in blocks if b["task_id"] == 1) >= 2
    # 块都落在可支配时段内
    slot_index = {}
    for s in slots:
        slot_index.setdefault(s["weekday"], []).append((core.minute_of_day(s["start"]), core.minute_of_day(s["end"])))
    for b in blocks:
        wd = datetime.strptime(b["date"], "%Y-%m-%d").weekday()
        st, en = core.minute_of_day(b["start"]), core.minute_of_day(b["end"])
        assert any(a <= st and en <= z for a, z in slot_index.get(wd, [])), b
    # 相邻块之间至少留 10 分钟休息
    rows = sorted(by_day[blocks[0]["date"]], key=lambda x: x["start"])
    for prev, nxt in zip(rows, rows[1:]):
        if core.minute_of_day(nxt["start"]) - core.minute_of_day(prev["end"]) < 20:
            assert core.minute_of_day(nxt["start"]) - core.minute_of_day(prev["end"]) >= 10


def test_rule_plan_reports_infeasible_task():
    # 只在周六 14:30–15:30 有一个 60 分钟窗口，却塞了一个 120 分钟、当天 23:00 截止的任务
    tasks = [_task(1, "写不完的报告", 120, "2026-12-19 23:00", "high")]
    slots = [{"weekday": 5, "start": "14:30", "end": "15:30"}]
    plan = core.build_rule_plan(tasks, slots, now=NOW, horizon_days=1)
    assert plan["scheduled_minutes"] < 120
    assert plan["pending_tasks"] == 1
    assert any("排不进去" in w for w in plan["warnings"])


def test_rule_plan_without_slots_or_tasks():
    plan = core.build_rule_plan([_task(1)], [], now=NOW, horizon_days=3)
    assert plan["blocks"] == [] and any("可支配时段" in w for w in plan["warnings"])
    plan2 = core.build_rule_plan([], build_seed_slots(), now=NOW, horizon_days=3)
    assert plan2["blocks"] == [] and any("没有需要排程" in w for w in plan2["warnings"])


def test_rule_plan_seed_is_clean_and_horizon_bound():
    tasks = [dict(t, id=i + 1) for i, t in enumerate(build_seed_tasks(NOW))]
    plan = core.build_rule_plan(tasks, build_seed_slots(), now=NOW, horizon_days=7)
    assert plan["blocks"] and plan["scheduled_minutes"] > 0
    dates = sorted({b["date"] for b in plan["blocks"]})
    assert dates[0] == "2026-12-19" and dates[-1] <= "2026-12-25"
    # 种子任务的不可行量很小，但必须如实给出告警而不是静默丢弃
    assert len(plan["warnings"]) <= 3


# ---------------------------------------------------------------------------
# 一句话多任务拆分（离线规则）
# ---------------------------------------------------------------------------

def test_rule_parse_tasks_text_by_time_period_not_content():
    # 以时间段为单位：一个时间段里说了几件事，合并为一条，时长 = 时间段长度
    one = core.rule_parse_tasks_text("明天下午2点到4点先写高数再背单词", NOW)
    assert len(one) == 1
    assert one[0]["minutes"] == 120 and (one[0]["start"], one[0]["end"]) == ("14:00", "16:00")
    assert one[0]["deadline"] == "2026-12-20 16:00"
    # 两个时间段 → 两条；后续省略午别的“4-6点”沿用下午语境（16:00-18:00）
    two = core.rule_parse_tasks_text("明天下午2-4点写高数，4-6点写英语", NOW)
    assert len(two) == 2
    assert [(d["start"], d["end"], d["minutes"]) for d in two] == [("14:00", "16:00", 120), ("16:00", "18:00", 120)]
    assert [d["deadline"] for d in two] == ["2026-12-20 16:00", "2026-12-20 18:00"]
    # 同一件事跨两个时间段：按时间段拆成两条
    cross = core.rule_parse_tasks_text("明天下午3点到5点复习高数，还有晚上7点到8点复习高数", NOW)
    assert len(cross) == 2 and [d["minutes"] for d in cross] == [120, 60]
    # 一个时间段里明说别的时长：仍以时间段长度为准
    fixed = core.rule_parse_tasks_text("明天下午2-4点写高数，大概30分钟", NOW)
    assert len(fixed) == 1 and fixed[0]["minutes"] == 120


def test_rule_parse_tasks_text_without_period_is_single():
    # 没有任何明确时间段（只有截止时间）→ 整句只生成一条，不按事情内容拆
    single = core.rule_parse_tasks_text(
        "明天下午三点前交英语作文，大概40分钟，还有周五前复习高数第三章1.5小时", NOW)
    assert len(single) == 1
    assert "交英语作文" in single[0]["title"] and "高数" in single[0]["title"]
    assert "start" not in single[0] and single[0]["deadline"] == "2026-12-20 15:00"
    single2 = core.rule_parse_tasks_text("明天交英语作文，后天交高数作业", NOW)
    assert len(single2) == 1 and "start" not in single2[0]
    # 一句话最多 40 条（超出只取前 40 个时间段）
    assert core.MAX_TEXT_TASKS == 40
    many = "；".join(f"明天下午{1 + (i % 5)}点到{2 + (i % 5)}点复习第{i}章" for i in range(1, core.MAX_TEXT_TASKS + 4))
    assert len(core.rule_parse_tasks_text(many, NOW)) == core.MAX_TEXT_TASKS


def test_rule_parse_multi_day_schedule_with_date_headers():
    # 用户样例：按天连续写（日期小标题 + 顿号 / 分号分隔的多个时间段），每个时间段继承最近的日期
    text = ("12月25日周五，19:30–23:00 Linux第1–2章；"
            "12月26日周六，8:00–12:00 Linux第3–5章、14:00–17:00 Linux第6–7章、17:00–18:00 Linux七章自测、19:30–23:00 Java选择题50道和判断题50道记忆第一遍；"
            "12月27日周日，8:00–11:00 Java填空题50道记忆第一遍与错题整理、13:30–18:00 Java大题40道记忆第一遍、19:30–22:30 Java客观题错题重做和大题复述、22:30–23:00 软件工程重点浏览；"
            "12月28日周一，7:00–8:40 Linux考前速览、12:40–14:10 Java客观题错题和大题要点回顾、17:30–19:00 软件工程重点通读、19:00–21:00 软件工程重点提炼、21:00–22:30 软件工程合书复述、22:30–23:00 易忘定义回顾；"
            "12月29日周二，6:30–7:10 软件工程框架关键词回顾。")
    now = datetime(2026, 12, 25, 19, 40)
    drafts = core.rule_parse_tasks_text(text, now)
    assert len(drafts) == 16
    got = [(d["deadline"], d["start"], d["end"], d["minutes"]) for d in drafts]
    assert got == [
        ("2026-12-25 23:00", "19:30", "23:00", 210),
        ("2026-12-26 12:00", "08:00", "12:00", 240),
        ("2026-12-26 17:00", "14:00", "17:00", 180),
        ("2026-12-26 18:00", "17:00", "18:00", 60),
        ("2026-12-26 23:00", "19:30", "23:00", 210),
        ("2026-12-27 11:00", "08:00", "11:00", 180),
        ("2026-12-27 18:00", "13:30", "18:00", 270),
        ("2026-12-27 22:30", "19:30", "22:30", 180),
        ("2026-12-27 23:00", "22:30", "23:00", 30),
        ("2026-12-28 08:40", "07:00", "08:40", 100),
        ("2026-12-28 14:10", "12:40", "14:10", 90),
        ("2026-12-28 19:00", "17:30", "19:00", 90),
        ("2026-12-28 21:00", "19:00", "21:00", 120),
        ("2026-12-28 22:30", "21:00", "22:30", 90),
        ("2026-12-28 23:00", "22:30", "23:00", 30),
        ("2026-12-29 07:10", "06:30", "07:10", 40),
    ]
    titles = [d["title"] for d in drafts]
    assert titles[0] == "Linux第1–2章" and titles[1] == "Linux第3–5章" and titles[-1] == "软件工程框架关键词回顾"
    assert titles[9] == "Linux考前速览" and titles[10] == "Java客观题错题和大题要点回顾"
    # 今天 / 明天 按当前时间换算成具体日期
    rel = core.rule_parse_tasks_text("今天20:00–21:00 背单词；明天8:00–10:00 写高数、14:00–16:00 写英语", now)
    assert [(d["deadline"], d["start"], d["end"]) for d in rel] == [
        ("2026-12-25 21:00", "20:00", "21:00"),
        ("2026-12-26 10:00", "08:00", "10:00"),
        ("2026-12-26 16:00", "14:00", "16:00"),
    ]
    # 跨天同一时段（19:30–23:00）不应因为时间段相同被合并；带「今天 / 明天」的 AI 响应日期不同
    assert "今天" not in text and drafts[4]["deadline"][:10] == "2026-12-26" and drafts[0]["deadline"][:10] == "2026-12-25"


def test_axis_hour_px_stretches_when_blocks_crowd():
    # 空轴或稀疏块：保持默认每小时高度
    assert core.axis_hour_px([]) == 30
    sparse = [core.axis_geometry(9 * 60, 11 * 60), core.axis_geometry(19 * 60, 21 * 60)]
    assert core.axis_hour_px(sparse) == 30
    # 相邻两块只隔 30 分钟：自动拉长，保证起点间距 >= 26px（桌面）
    half = [core.axis_geometry(9 * 60, 9 * 60 + 30), core.axis_geometry(9 * 60 + 30, 10 * 60)]
    px = core.axis_hour_px(half)
    assert px > 30 and px == 52.5
    gap_px = (half[1][0] - half[0][0]) / 100 * (17 * px)
    assert gap_px >= 26
    # 移动端参数：默认 26、最小间距 22
    px_m = core.axis_hour_px(half, base_hour_px=26, min_gap_px=22)
    assert px_m == 44.5 and (half[1][0] - half[0][0]) / 100 * (17 * px_m) >= 22
    # 每隔 25 分钟一块的密集日程：相邻块不再重叠（块最小高 20px）
    dense = [core.axis_geometry(10 * 60 + i * 25, 10 * 60 + i * 25 + 20) for i in range(8)]
    px_d = core.axis_hour_px(dense, base_hour_px=26, min_gap_px=22)
    assert px_d > 26
    for g1, g2 in zip(dense, dense[1:]):
        assert (g2[0] - g1[0]) / 100 * (17 * px_d) >= 22 - 0.01
    # 极端密集（每 10 分钟一块）封顶 150px/小时，不至于无限拉长
    extreme = [core.axis_geometry(10 * 60 + i * 10, 10 * 60 + i * 10 + 10) for i in range(10)]
    assert core.axis_hour_px(extreme) == 150
    # 同一位置的块（重叠的同 top 块）不参与间距计算，不会除零或无限放大
    same = [(0.0, 10.0), (0.0, 5.0), (50.0, 5.0)]
    assert core.axis_hour_px(same) == 30


# ---------------------------------------------------------------------------
# 标题清理：不残留时间词、口语填充词、时长的后半截
# ---------------------------------------------------------------------------

def test_rule_title_cleanup():
    cases = {
        "明天下午三点前把英语作文交了，40分钟": ("把英语作文交了", 40),
        "明天下午3点到5点我要去图书馆复习高数第三章": ("去图书馆复习高数第三章", 120),
        "周五前一定要把高数第三章的习题做完，大概一个半小时": ("把高数第三章的习题做完", 90),
        "今天必须交英语作业": ("交英语作业", 60),
        "下周三下午2点考试高数，急": ("考试高数", 60),
        "周末之前把线代错题整理一下": ("把线代错题整理一下", 60),
        "上课前把笔记看一下": ("把笔记看一下", 60),
        "明天上午十点前把实验报告写完": ("把实验报告写完", 60),
        "今晚背50个单词 半小时": ("背50个单词", 30),
        "背单词两小时": ("背单词", 120),
        "周五前复习高数第三章 1.5小时 很急": ("复习高数第三章", 90),
    }
    for text, (title, minutes) in cases.items():
        draft = core.rule_parse_task_text(text, NOW)
        assert draft["title"] == title, (text, draft)
        assert draft["minutes"] == minutes, (text, draft)


# ---------------------------------------------------------------------------
# 时间段解析
# ---------------------------------------------------------------------------

def test_extract_time_range_formats():
    assert core.extract_time_range("明天下午3点到5点复习高数", NOW) == (900, 1020)
    assert core.extract_time_range("明天下午三点到五点做作业", NOW) == (900, 1020)
    assert core.extract_time_range("明天3-5点写作文", NOW) == (180, 300)
    assert core.extract_time_range("明天15:00-17:00做实验", NOW) == (900, 1020)
    assert core.extract_time_range("明天下午三点开始复习", NOW) == (900, 960)
    assert core.extract_time_range("周五下午2点开组会", NOW) == (840, 900)
    # “三点前交”是截止，不是时间段
    assert core.extract_time_range("明天下午三点前交英语作文", NOW) is None
    # “下午3点开始复习2小时”：只有起点 + 明说时长 → 段长取时长
    assert core.extract_time_range("明天下午3点开始复习2小时", NOW) == (900, 1020)
    # “上午10点……需要3小时”：单个钟点 + 明说时长是截止时刻，不是时间段
    assert core.extract_time_range("12月25号上午10点 数据结构大作业 需要3小时", NOW) is None
    draft = core.rule_parse_task_text("12月25号上午10点 数据结构大作业 需要3小时", NOW)
    assert "start" not in draft and draft["minutes"] == 180 and draft["deadline"] == "2026-12-25 10:00"


def test_rule_parse_task_with_time_range():
    draft = core.rule_parse_task_text("明天下午3点到5点复习高数第三章", NOW)
    assert draft["start"] == "15:00" and draft["end"] == "17:00"
    assert draft["minutes"] == 120 and draft["deadline"] == "2026-12-20 17:00"
    assert draft["title"] == "复习高数第三章"
    # 以时间段为单位：时长恒等于时间段长度，截止取时间段结束时刻（上午 10 点到 12 点 = 正午 12:00）
    d2 = core.rule_parse_task_text("明天上午10点到12点复习线代2小时", NOW)
    assert d2["minutes"] == 120 and d2["deadline"] == "2026-12-20 12:00"
    assert (d2["start"], d2["end"]) == ("10:00", "12:00")
    # 没有时间段的句子不受影响
    d3 = core.rule_parse_task_text("明天下午三点前交英语作文，大概40分钟", NOW)
    assert "start" not in d3 and d3["minutes"] == 40


def test_multi_task_each_has_own_time_range():
    drafts = core.rule_parse_tasks_text("明天下午3点到5点复习高数，还有晚上7点到8点背单词", NOW)
    assert len(drafts) == 2
    assert (drafts[0]["start"], drafts[0]["end"]) == ("15:00", "17:00")
    assert (drafts[1]["start"], drafts[1]["end"]) == ("19:00", "20:00")
    assert drafts[0]["title"] == "复习高数" and drafts[1]["title"] == "背单词"


def test_validate_task_time_range():
    base = {"title": "复习高数", "subject": "高等数学", "kind": "review", "priority": "high",
            "minutes": 60, "deadline": "2026-12-25 23:00"}
    cleaned, errors = core.validate_task({**base, "start": "15:00", "end": "17:00"}, now=NOW)
    assert errors == {} and cleaned["start"] == "15:00" and cleaned["end"] == "17:00" and cleaned["minutes"] == 120
    _, errors = core.validate_task({**base, "start": "17:00", "end": "15:00"}, now=NOW)
    assert "time" in errors
    _, errors = core.validate_task({**base, "start": "abc", "end": "17:00"}, now=NOW)
    assert "time" in errors
    cleaned2, errors2 = core.validate_task(base, now=NOW)
    assert errors2 == {} and cleaned2["start"] == "" and cleaned2["end"] == ""


def test_rule_plan_uses_task_time_range():
    tasks = [
        {"id": 1, "title": "复习高数", "subject": "高等数学", "kind": "review", "priority": "high",
         "minutes": 120, "deadline": "2026-12-20 17:00", "status": "todo", "start": "15:00", "end": "17:00"},
    ]
    slots = [{"weekday": 5, "start": "09:00", "end": "12:00"}, {"weekday": 6, "start": "09:00", "end": "12:00"}]
    plan = core.build_rule_plan(tasks, slots, now=NOW, horizon_days=3)
    assert plan["blocks"], "should produce blocks"
    assert all(b["date"] == "2026-12-20" and b["start"] >= "15:00" and b["end"] <= "17:00" for b in plan["blocks"])
    assert "按你指定的时间段" in plan["blocks"][0]["reason"]
    # 其它未指定时间段的任务仍按普通空闲时间排
    tasks.append({"id": 2, "title": "背单词", "subject": "大学英语", "kind": "review", "priority": "low",
                  "minutes": 30, "deadline": "2026-12-20 22:00", "status": "todo"})
    plan2 = core.build_rule_plan(tasks, slots, now=NOW, horizon_days=3)
    other = [b for b in plan2["blocks"] if b["task_id"] == 2]
    assert other and other[0]["start"] == "09:00" and other[0]["date"] == "2026-12-20" 


# ---------------------------------------------------------------------------
# 月历网格
# ---------------------------------------------------------------------------

def test_build_calendar_grid():
    tasks = [
        {"id": 1, "title": "A", "minutes": 60, "deadline": "2026-12-20 22:00", "priority": "high", "status": "todo"},
        {"id": 2, "title": "B", "minutes": 30, "deadline": "2026-12-20 15:00", "priority": "low", "status": "done"},
        {"id": 3, "title": "C", "minutes": 45, "deadline": "2026-12-31 10:00", "priority": "medium", "status": "todo"},
        {"id": 4, "title": "D", "minutes": 20, "deadline": "2027-01-02 09:00", "priority": "medium", "status": "todo"},
    ]
    grid = core.build_calendar(2026, 12, tasks, today=date(2026, 12, 20))
    assert grid["label"] == "2026年12月"
    assert grid["prev"] == "2026-11" and grid["next"] == "2027-01"
    # 只统计本月任务：D 在 2027-01-02，不计入 12 月
    assert grid["total_tasks"] == 3 and grid["pending"] == 2 and grid["done"] == 1
    assert grid["total_minutes"] == 135
    flat = [cell for week in grid["weeks"] for cell in week]
    # 2026-12-01 是周二 → 周一起始的网格从 11-30 开始，5 行共 35 格
    assert len(grid["weeks"]) == 5 and len(flat) == 35
    assert flat[0]["date"] == "2026-11-30" and flat[0]["in_month"] is False
    assert flat[-1]["date"] == "2027-01-03" and flat[-1]["in_month"] is False
    # 12-20 是周日：当天两项按截止时刻排序，并带 is_today 与合计分钟
    cell = next(c for c in flat if c["date"] == "2026-12-20")
    assert cell["is_today"] is True and cell["count"] == 2 and cell["pending"] == 1
    assert [t["id"] for t in cell["tasks"]] == [2, 1]
    assert cell["minutes"] == 90 and cell["pending_minutes"] == 60
    # 闲忙按「当天未完成任务总时长 ÷ 06:00–23:00 时间轴（1020 分钟）」：60/1020 ≈ 5.9% → 适中
    assert cell["load_level"] == "medium" and cell["load_pct"] == 6
    assert next(c for c in flat if c["date"] == "2026-12-31")["count"] == 1
    # 空月份也要给出完整 4–6 行网格且不报错
    empty = core.build_calendar(2027, 2, [], today=date(2027, 2, 10))
    assert all(c["count"] == 0 for week in empty["weeks"] for c in week)
    assert empty["total_tasks"] == 0 and empty["weeks"][0][0]["date"] == "2027-02-01"
    # 没有未完成任务的日期 → 闲（0%）
    flat2 = [c for week in grid["weeks"] for c in week]
    def _cell(date_text):
        return next(c for c in flat2 if c["date"] == date_text)
    assert _cell("2026-12-15")["load_level"] == "free" and _cell("2026-12-15")["load_pct"] == 0
    assert _cell("2026-12-20")["load_level"] == "medium"   # 有未完成任务
    assert _cell("2026-12-21")["load_level"] == "free" and _cell("2026-12-21")["pending"] == 0
    # 只有已完成任务的日期仍算闲（已完成任务不计入闲忙）
    done_only = core.build_calendar(2026, 12, [
        {"id": 9, "title": "Done", "status": "done", "deadline": "2026-12-22 09:00", "priority": "low", "minutes": 20},
    ], today=date(2026, 12, 20))
    c22 = next(c for w in done_only["weeks"] for c in w if c["date"] == "2026-12-22")
    assert c22["load_level"] == "free" and c22["pending"] == 0 and c22["pending_minutes"] == 0 and c22["count"] == 1


def test_day_load_levels_and_axis_geometry():
    # 时间轴固定 06:00–23:00 = 17 小时 = 1020 分钟
    assert core.DAY_AXIS_START == 360 and core.DAY_AXIS_END == 1380 and core.DAY_AXIS_MINUTES == 1020
    # 0% 闲；0–50% 适中；>50% 忙（占比显示向上取整、封顶 100%）
    assert core.day_load(0) == ("free", 0)
    assert core.day_load(1) == ("medium", 1)
    assert core.day_load(60) == ("medium", 6)
    assert core.day_load(510) == ("medium", 50)     # 恰好 50% 仍是适中
    assert core.day_load(511) == ("busy", 51)       # 超过 50% 为忙
    assert core.day_load(1020) == ("busy", 100)
    assert core.day_load(2000) == ("busy", 100)     # 占比封顶 100%
    # 块按起止分钟定位在 17 小时轴上
    assert core.axis_geometry(360, 420) == (0.0, round(60 / 1020 * 100, 3))
    assert core.axis_geometry(900, 1020) == (round(540 / 1020 * 100, 3), round(120 / 1020 * 100, 3))
    # 完全在 06:00 之前 / 23:00 之后：贴顶 / 贴底；块很短时保留 20 分钟的可见高度
    assert core.axis_geometry(0, 120) == (0.0, round(120 / 1020 * 100, 3))
    assert core.axis_geometry(0, 5) == (0.0, round(20 / 1020 * 100, 3))
    assert core.axis_geometry(1380, 1440) == (round(960 / 1020 * 100, 3), round(60 / 1020 * 100, 3))
    top, height = core.axis_geometry(1380, 1390)
    assert round(top + height, 3) == 100.0 and height == round(20 / 1020 * 100, 3)
    # 跨轴端点：裁到轴内
    assert core.axis_geometry(300, 420) == (0.0, round(60 / 1020 * 100, 3))
    assert core.axis_geometry(1320, 1440) == (round(960 / 1020 * 100, 3), round(60 / 1020 * 100, 3))
    assert core.axis_geometry(None, 100) is None and core.axis_geometry(100, 100) is None


def test_calendar_load_levels():
    # 闲忙档位只算未完成任务：12-21 待完成 240+180=420 分钟 → 41.2% → 适中
    tasks = [
        {"id": 1, "title": "A", "minutes": 240, "deadline": "2026-12-21 12:00", "priority": "medium", "status": "todo"},
        {"id": 2, "title": "B", "minutes": 180, "deadline": "2026-12-21 22:00", "priority": "medium", "status": "todo"},
        {"id": 3, "title": "C", "minutes": 240, "deadline": "2026-12-22 22:00", "priority": "medium", "status": "todo"},
        {"id": 4, "title": "D", "minutes": 60, "deadline": "2026-12-22 22:00", "priority": "medium", "status": "done"},
    ]
    grid = core.build_calendar(2026, 12, tasks, today=date(2026, 12, 20))
    flat = [c for w in grid["weeks"] for c in w]
    c21 = next(c for c in flat if c["date"] == "2026-12-21")
    c22 = next(c for c in flat if c["date"] == "2026-12-22")
    assert c21["pending_minutes"] == 420 and c21["load_level"] == "medium" and c21["load_pct"] == 42
    # 12-22：已完成 60 分钟不计入，仅 240 分钟 → 23.5% → 适中
    assert c22["pending_minutes"] == 240 and c22["load_level"] == "medium" and c22["load_pct"] == 24
    # 同一天待完成 540 分钟 → 52.9% → 忙
    heavy = [
        {"id": 1, "title": "A", "minutes": 300, "deadline": "2026-12-22 22:00", "priority": "medium", "status": "todo"},
        {"id": 2, "title": "B", "minutes": 240, "deadline": "2026-12-22 22:00", "priority": "medium", "status": "todo"},
    ]
    grid2 = core.build_calendar(2026, 12, heavy, today=date(2026, 12, 20))
    c = next(x for w in grid2["weeks"] for x in w if x["date"] == "2026-12-22")
    assert c["pending_minutes"] == 540 and c["load_level"] == "busy" and c["load_pct"] == 53


def test_day_fill_pct_and_calendar_done_count():
    # 月历圆环弧长 = 当天任务总时长 ÷ 06:00–23:00 时间轴（1020 分钟）：0 → 0，非零至少 1%，向上取整，封顶 100%
    assert core.day_fill_pct(0) == 0 and core.day_fill_pct(-5) == 0
    assert core.day_fill_pct(1) == 1 and core.day_fill_pct(60) == 6
    assert core.day_fill_pct(120) == 12 and core.day_fill_pct(510) == 50 and core.day_fill_pct(511) == 51
    assert core.day_fill_pct(1020) == 100 and core.day_fill_pct(2000) == 100
    # 圆环弧长用总时长（含已完成），颜色档位仍按未完成时长判定
    tasks = [
        {"id": 1, "title": "Done", "status": "done", "deadline": "2026-12-25 09:00", "priority": "high", "minutes": 60},
        {"id": 2, "title": "Todo1", "status": "todo", "deadline": "2026-12-25 10:00", "priority": "medium", "minutes": 30},
        {"id": 3, "title": "Todo2", "status": "todo", "deadline": "2026-12-25 11:00", "priority": "low", "minutes": 30},
    ]
    grid = core.build_calendar(2026, 12, tasks, today=date(2026, 12, 25))
    cell = next(c for w in grid["weeks"] for c in w if c["date"] == "2026-12-25")
    assert cell["count"] == 3 and cell["done"] == 1 and cell["pending"] == 2
    assert cell["minutes"] == 120 and core.day_fill_pct(cell["minutes"]) == 12
    # 圆环颜色按未完成时长判闲忙：60 分钟 → 适中
    assert cell["load_level"] == "medium" and core.day_load(60) == ("medium", 6)
    # 全部完成：弧长仍按当天总任务时长，颜色变为闲（没有未完成任务）
    done_only = core.build_calendar(2026, 12, [
        {"id": 1, "title": "Done", "status": "done", "deadline": "2026-12-25 09:00", "priority": "high", "minutes": 120},
    ], today=date(2026, 12, 25))
    done_cell = next(c for w in done_only["weeks"] for c in w if c["date"] == "2026-12-25")
    assert done_cell["load_level"] == "free" and core.day_fill_pct(done_cell["minutes"]) == 12


# ---------------------------------------------------------------------------
# 拆解与口语解析
# ---------------------------------------------------------------------------

def test_template_breakdown_totals():
    for kind in core.KINDS:
        sub = core.template_breakdown(90, kind)
        assert len(sub) == 3
        assert sum(s["minutes"] for s in sub) == 90
        assert all(s["minutes"] >= 10 for s in sub)
    small = core.template_breakdown(30, "homework")
    assert sum(s["minutes"] for s in small) <= 35 and all(s["minutes"] >= 10 for s in small)


@pytest.mark.parametrize("text,expected", [
    ("明天下午三点前交英语作文，大概40分钟",
     {"title": "交英语作文", "subject": "大学英语", "kind": "homework", "minutes": 40, "deadline": "2026-12-20 15:00"}),
    ("周五前复习高数第三章 1.5小时 很急",
     {"subject": "高等数学", "kind": "review", "priority": "high", "minutes": 90, "deadline": "2026-12-25 22:00"}),
    ("今晚背50个单词 半小时",
     {"subject": "大学英语", "kind": "review", "minutes": 30, "deadline": "2026-12-19 20:00"}),
    ("12月25号上午10点 数据结构大作业 需要3小时",
     {"subject": "程序设计", "kind": "project", "minutes": 180, "deadline": "2026-12-25 10:00"}),
])
def test_rule_parse_task_text(text, expected):
    draft = core.rule_parse_task_text(text, NOW)
    for key, value in expected.items():
        assert draft[key] == value, (key, draft)


def test_rule_parse_defaults():
    draft = core.rule_parse_task_text("整理一下课堂笔记", NOW)
    assert draft["minutes"] == 60
    assert draft["deadline"] == "2026-12-19 22:00"  # 13:00 输入且未提日期：默认今晚 22:00
    assert draft["priority"] == "medium"
    late = core.rule_parse_task_text("整理一下课堂笔记", datetime(2026, 12, 19, 23, 0))
    assert late["deadline"] == "2026-12-20 22:00"  # 已过 22:00 → 顺延到明天 22:00


def test_task_time_label_prefers_planned_period():
    assert core.task_time_label({"start": "15:00", "end": "17:00", "deadline": "2026-12-26 22:00"}) == "15:00–17:00"
    assert core.task_time_label({"start": "", "end": "", "deadline": "2026-12-26 22:00"}) == "22:00"
    assert core.task_time_label({"start": "17:00", "end": "15:00", "deadline": "2026-12-26 22:00"}) == "22:00"
    assert core.task_time_label({"deadline": "2026-12-26 09:40"}, datetime(2026, 12, 26, 9, 40)) == "09:40"
    assert core.task_time_label({}) == ""


def test_tasks_to_csv_has_bom_and_labels():
    data = core.tasks_to_csv([_task(1, "高数作业", 90, subject="高等数学", kind="review", priority="high")])
    assert data.startswith("\ufeff".encode("utf-8"))
    text = data.decode("utf-8-sig")
    assert "标题" in text and "高数作业" in text and "复习" in text and "高" in text


# ---------------------------------------------------------------------------
# 数据库
# ---------------------------------------------------------------------------

def test_db_seed_and_crud(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(db_path=path, base_time=NOW)
    tasks = db.list_tasks(db_path=path)
    assert len(tasks) == 16
    assert db.count_slots(db_path=path) == 11
    assert sum(1 for t in tasks if t["status"] == "done") == 2

    new_id = db.add_task({
        "title": "线性代数习题", "subject": "高等数学", "kind": "homework", "priority": "high",
        "minutes": 55, "deadline": "2026-12-21 21:00", "status": "todo", "notes": "第二章",
    }, db_path=path)
    assert db.get_task(new_id, db_path=path)["title"] == "线性代数习题"
    assert any(t["id"] == new_id for t in db.list_tasks(keyword="线代 第二章", db_path=path)) or \
        any(t["id"] == new_id for t in db.list_tasks(keyword="线性", db_path=path))

    assert db.set_task_status(new_id, "done", db_path=path) is True
    done = db.get_task(new_id, db_path=path)
    assert done["status"] == "done" and done["completed_at"]
    assert db.set_task_status(new_id, "todo", db_path=path) and db.get_task(new_id, db_path=path)["completed_at"] == ""

    stats = db.get_stats(db_path=path, now=NOW)
    assert stats["total"] == 17 and stats["done"] == 2 and stats["pending_minutes"] > 0
    assert stats["due_today"] >= 1  # 种子里的“背 50 个四级核心词”当天 22:00 截止
    assert db.delete_task(new_id, db_path=path) is True
    assert db.get_task(new_id, db_path=path) is None


def test_db_filters_and_subject_counts(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(db_path=path, base_time=NOW)
    high = db.list_tasks(priority="high", db_path=path)
    assert high and all(t["priority"] == "high" for t in high)
    todo = db.list_tasks(status="todo", db_path=path)
    assert all(t["status"] == "todo" for t in todo)
    done = db.list_tasks(status="done", db_path=path)
    assert len(done) == 2
    found = db.list_tasks(keyword="高数", db_path=path)
    assert found and all("高数" in (t["title"] + t["notes"] + t["subject"]) for t in found)
    counts = db.subject_counts(db_path=path)
    assert counts.get("高等数学", 0) >= 3
    assert sum(counts.values()) == len(db.list_tasks(status=None, db_path=path)) - 2


def test_db_slots_and_plan(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(db_path=path, base_time=NOW)
    sid = db.add_slot(2, "20:00", "22:00", db_path=path)
    assert db.count_slots(db_path=path) == 12
    assert db.delete_slot(sid, db_path=path) and db.count_slots(db_path=path) == 11

    assert db.get_latest_plan(db_path=path) is None
    blocks = [{"taskId": 1, "title": "X", "date": "2026-12-19", "start": "14:30", "end": "15:00", "minutes": 30, "reason": "测试"}]
    db.save_plan("rule", 7, blocks, ["告警一"], "", db_path=path)
    plan = db.get_latest_plan(db_path=path)
    assert plan["mode"] == "rule" and plan["blocks"][0]["title"] == "X" and plan["warnings"] == ["告警一"]
    db.save_plan("ai", 3, blocks, [], "先紧后松", db_path=path)
    assert db.get_latest_plan(db_path=path)["mode"] == "ai"
    db.clear_plans(db_path=path)
    assert db.get_latest_plan(db_path=path) is None


def test_db_clear_keeps_schema_and_is_writable(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(db_path=path, base_time=NOW)
    db.save_plan("rule", 7, [{"taskId": 1}], [], "", db_path=path)
    deleted = db.clear_database(db_path=path)
    assert deleted == {"tasks": 16, "slots": 11, "plans": 1, "courses": 0}
    assert db.count_tasks(db_path=path) == 0 and db.list_slots(db_path=path) == []
    assert db.get_latest_plan(db_path=path) is None
    db.add_slot(0, "19:00", "21:00", db_path=path)
    assert db.count_slots(db_path=path) == 1


def test_persist_env_writes_and_clears(tmp_path, monkeypatch):
    import config
    env_file = tmp_path / ".env"
    monkeypatch.setattr(config, "ENV_PATH", env_file)
    for key in ("DEEPSEEK_API_KEY", "DEEPSEEK_MODEL"):
        monkeypatch.delenv(key, raising=False)
    try:
        config.persist_env({"DEEPSEEK_API_KEY": "sk-test", "DEEPSEEK_MODEL": "deepseek-chat"})
        text = env_file.read_text(encoding="utf-8")
        assert "DEEPSEEK_API_KEY=sk-test" in text and "DEEPSEEK_MODEL=deepseek-chat" in text
        assert os.environ.get("DEEPSEEK_API_KEY") == "sk-test"
        config.persist_env({"DEEPSEEK_API_KEY": ""})
        text = env_file.read_text(encoding="utf-8")
        assert "DEEPSEEK_API_KEY" not in text and "DEEPSEEK_MODEL=deepseek-chat" in text
        assert "DEEPSEEK_API_KEY" not in os.environ
    finally:
        for key in ("DEEPSEEK_API_KEY", "DEEPSEEK_MODEL"):
            os.environ.pop(key, None)


def test_settings_default_auto_seed_off(monkeypatch):
    monkeypatch.delenv("AUTO_SEED", raising=False)
    assert config.get_settings().auto_seed is False
    monkeypatch.setenv("AUTO_SEED", "true")
    assert config.get_settings().auto_seed is True


def test_db_reset_restores_seed(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(db_path=path, base_time=NOW)
    db.add_task({"title": "临时任务", "subject": "其他", "kind": "homework", "priority": "low",
                 "minutes": 30, "deadline": "2026-12-20 10:00", "status": "todo", "notes": ""}, db_path=path)
    result = db.reset_database(db_path=path, base_time=NOW)
    assert result == {"tasks": 16, "slots": 11}
    assert db.count_tasks(db_path=path) == 16



# ---------------------------------------------------------------------------
# 计划时间段冲突
# ---------------------------------------------------------------------------

def test_find_slot_conflict():
    existing = [
        {"id": 1, "title": "复习高数", "deadline": "2026-12-20 17:00", "start": "15:00", "end": "17:00", "status": "todo"},
    ]
    # 部分重叠
    c = {"title": "背单词", "deadline": "2026-12-20 20:00", "start": "16:00", "end": "18:00"}
    conflict = core.find_slot_conflict(c, existing)
    assert conflict and conflict["task"]["id"] == 1 and conflict["overlap"] == ("16:00", "17:00")
    # 完全重叠
    c2 = {"title": "x", "deadline": "2026-12-20 17:00", "start": "15:00", "end": "17:00"}
    assert core.find_slot_conflict(c2, existing)["overlap"] == ("15:00", "17:00")
    # 相邻不算冲突（15–16 与 16–18）
    assert core.find_slot_conflict({"title": "y", "deadline": "2026-12-20 18:00", "start": "17:00", "end": "18:00"}, existing) is None
    # 不同天不算
    assert core.find_slot_conflict({"title": "y", "deadline": "2026-12-21 17:00", "start": "15:00", "end": "17:00"}, existing) is None
    # 没设时间段的候选不冲突
    assert core.find_slot_conflict({"title": "z", "deadline": "2026-12-20 22:00"}, existing) is None
    # 同一批草稿之间
    a = {"title": "a", "deadline": "2026-12-20 12:00", "start": "09:00", "end": "11:00"}
    b = {"title": "b", "deadline": "2026-12-20 12:00", "start": "10:00", "end": "12:00"}
    assert core.find_slot_conflict(b, [], [a])["task"]["title"] == "a"
    msg = core.slot_conflict_message("2026-12-20", conflict)
    assert "已被占用" in msg and "复习高数" in msg


def test_normalize_rhythm_and_rule_plan_splits_by_setting():
    assert core.normalize_rhythm(None, None) == (50, 10)
    assert core.normalize_rhythm(23, 7) == (25, 5)
    assert core.normalize_rhythm(999, -5) == (120, 0)
    assert core.normalize_rhythm("abc", "x") == (50, 10)
    assert core.DEFAULT_STUDY_MINUTES == 50 and core.DEFAULT_REST_MINUTES == 10
    now = datetime(2026, 12, 20, 13, 0)
    task = dict(_task(1, "线代复习", 180, "2026-12-20 23:00", "high"), start="19:30", end="23:00")
    slots = [{"weekday": 6, "start": "14:00", "end": "17:00"}]
    # 时间段 19:30–23:00 共 210 分钟且包含休息：默认 50/10 的容量 = 50+50+50+30 = 180 分钟学习
    default_plan = core.build_rule_plan([task], slots, now=now)
    assert [(b["start"], b["end"], b["minutes"]) for b in default_plan["blocks"]] == [
        ("19:30", "20:20", 50), ("20:30", "21:20", 50), ("21:30", "22:20", 50), ("22:30", "23:00", 30)]
    assert default_plan["scheduled_minutes"] == 180 and default_plan["pending_tasks"] == 0 and default_plan["warnings"] == []
    assert default_plan["study_minutes"] == 50 and default_plan["rest_minutes"] == 10
    # 用户设置为 学习 25 分钟 / 休息 5 分钟：210 分钟里可排 7 段 × 25 = 175 分钟学习（不是用 minutes 当学习总量）
    custom = core.build_rule_plan([task], slots, now=now, max_block=25, break_min=5)
    assert [(b["start"], b["end"], b["minutes"]) for b in custom["blocks"]] == [
        ("19:30", "19:55", 25), ("20:00", "20:25", 25), ("20:30", "20:55", 25), ("21:00", "21:25", 25),
        ("21:30", "21:55", 25), ("22:00", "22:25", 25), ("22:30", "22:55", 25)]
    assert all(b["minutes"] == 25 for b in custom["blocks"])
    assert custom["scheduled_minutes"] == 175 and custom["pending_tasks"] == 0 and custom["warnings"] == []
    assert core.period_study_capacity("19:30", "23:00", 25, 5) == 175
    assert core.period_study_capacity("19:30", "23:00", 50, 10) == 180
    assert core.task_study_target(task, 50, 10) == 180 and core.task_study_target(_task(3, "普通任务", 70, "2026-12-20 18:00", "medium"), 50, 10) == 70
    # 学习 40 / 休息 0：不留休息，首尾相接
    back_to_back = core.build_rule_plan([task], slots, now=now, max_block=40, break_min=0)
    assert [(b["start"], b["end"]) for b in back_to_back["blocks"]] == [
        ("19:30", "20:10"), ("20:10", "20:50"), ("20:50", "21:30"), ("21:30", "22:10"),
        ("22:10", "22:50"), ("22:50", "23:00")]
    assert back_to_back["scheduled_minutes"] == 210 and back_to_back["pending_tasks"] == 0
    # 普通空闲时段（无计划时间段）也按同样节奏切分
    free_task = _task(2, "背单词", 70, "2026-12-20 18:00", "medium")
    free_plan = core.build_rule_plan([free_task], slots, now=now, max_block=30, break_min=10)
    assert [(b["start"], b["end"]) for b in free_plan["blocks"]] == [
        ("14:00", "14:30"), ("14:40", "15:10"), ("15:20", "15:30")]
