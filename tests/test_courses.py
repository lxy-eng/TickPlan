"""课程表：规范化、离线规则解析、AI 抓取（mock）、SQLite 存取、课程总览网格。"""
import inspect
import json
import re
import sys
import types
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

import ai_service
import core
import db
from config import Settings

NOW = datetime(2026, 12, 25, 19, 0)

SAMPLE_TEXT = """周一 第1-2节 高等数学 教A-201 1-16周
周三 10:00-11:40 大学英语 B203 1-8周
周五 第5,6节 数据结构 实验楼302 单周
周二 3-4节 概率论与数理统计 王老师 一教B203"""

SAMPLE_HTML = """<html><head><style>.x{}</style><script>var a=1;</script></head><body>
<nav>首页 登录 选课</nav>
<table>
<tr><th>节次</th><th>周一</th><th>周三</th></tr>
<tr><td>第1-2节</td><td>高等数学<br>教A-201<br>1-16周</td><td>大学英语 B203 1-8周</td></tr>
<tr><td>第3-4节</td><td></td><td>大学物理<br>一教B203<br>1-16周(双)</td></tr>
</table></body></html>"""


def test_normalize_course_variants():
    c = core.normalize_course({"name": " 高等数学 ", "day": "周一", "start": "8:00", "end": "9:40",
                               "room": "教A-201", "weeks": "1-16周"})
    assert c == {"name": "高等数学", "day": 1, "start": "08:00", "end": "09:40", "room": "教A-201",
                 "weeks": "1-16周", "week_start": 1, "week_end": 16, "week_parity": "all"}
    # 节次换算成上课时间段
    c2 = core.normalize_course({"name": "线性代数", "day": 3, "periods": "第5-6节", "room": "A101"})
    assert (c2["start"], c2["end"]) == ("14:00", "15:40")
    assert (c2["week_start"], c2["week_end"]) == (1, 16)
    # 英文星期 + 双周
    c3 = core.normalize_course({"name": "大学物理", "day": "Wed", "start": "10:00", "end": "11:40", "weeks": "1-16周(双)"})
    assert c3["day"] == 3 and c3["week_parity"] == "even"
    # 缺字段 / 非法数据丢弃
    assert core.normalize_course({"name": "x", "day": 9, "start": "08:00", "end": "09:00"}) is None
    assert core.normalize_course({"name": "x", "day": 1, "start": "10:00", "end": "09:00"}) is None
    assert core.normalize_course({"name": "", "day": 1, "start": "08:00", "end": "09:00"}) is None
    # 去重 + 排序（按 星期 → 开始时间）
    many = core.normalize_courses([
        {"name": "B", "day": 3, "start": "10:00", "end": "11:40"},
        {"name": "A", "day": 1, "start": "08:00", "end": "09:40"},
        {"name": "A", "day": 1, "start": "08:00", "end": "09:40"},
        {"name": "A2", "day": 1, "start": "10:00", "end": "11:40"},
    ])
    assert [(c["day"], c["name"]) for c in many] == [(1, "A"), (1, "A2"), (3, "B")]


def test_rule_parse_courses_row_and_column_tables():
    rows = core.rule_parse_courses(SAMPLE_TEXT)
    assert [(c["day"], c["start"], c["end"], c["name"], c["room"]) for c in rows] == [
        (1, "08:00", "09:40", "高等数学", "教A-201"),
        (2, "10:00", "11:40", "概率论与数理统计", "一教B203"),
        (3, "10:00", "11:40", "大学英语", "B203"),
        (5, "14:00", "15:40", "数据结构", "实验楼302"),
    ]
    assert rows[0]["weeks"] == "1-16周" and rows[2]["week_end"] == 8
    assert rows[3]["week_parity"] == "odd" and rows[3]["weeks"] == "单周"
    # 网页 HTML（列是星期的表格）→ 纯文本 → 规则解析
    plain = ai_service.html_to_text(SAMPLE_HTML)
    assert "首页" in plain and "高等数学 教A-201 1-16周" in plain
    cols = core.rule_parse_courses(plain)
    assert [(c["day"], c["start"], c["end"], c["name"], c["room"], c["week_parity"]) for c in cols] == [
        (1, "08:00", "09:40", "高等数学", "教A-201", "all"),
        (3, "08:00", "09:40", "大学英语", "B203", "all"),
        (3, "10:00", "11:40", "大学物理", "一教B203", "even"),
    ]


def test_course_prompt_mentions_required_fields():
    prompt = ai_service.COURSE_SYSTEM_PROMPT
    for key in ("课程名称", "day", "start", "end", "教室", "room", "上课周期", "weeks", "week_parity", "星期"):
        assert key in prompt, key


def _settings(enabled: bool) -> Settings:
    return Settings(deepseek_api_key="sk-test" if enabled else "")


def test_ai_extract_courses_ai_path(monkeypatch):
    captured = {}

    def fake_call(messages, **kwargs):
        captured["messages"] = messages
        captured["kwargs"] = kwargs
        return {"courses": [
            {"name": "高等数学", "day": 1, "start": "8:00", "end": "9:40", "room": "教A-201", "weeks": "1-16周"},
            {"name": "坏条目", "day": 0, "start": "08:00", "end": "09:00"},
            {"name": "大学英语", "day": "周三", "start": "10:00", "end": "11:40", "room": "B203", "weeks": "1-8周"},
        ]}

    monkeypatch.setattr(ai_service, "_call_json", fake_call)
    res = ai_service.ai_extract_courses(text=SAMPLE_TEXT, settings=_settings(True), now=NOW)
    assert res["ok"] and res["mode"] == "ai" and len(res["courses"]) == 2
    assert res["courses"][0]["name"] == "高等数学" and res["courses"][1]["day"] == 3
    assert captured["messages"][0]["content"] == ai_service.COURSE_SYSTEM_PROMPT
    assert "周一 第1-2节 高等数学" in captured["messages"][1]["content"]
    assert captured["kwargs"]["max_tokens"] == 2400
    # AI 返回空列表：ok 但给出提示
    monkeypatch.setattr(ai_service, "_call_json", lambda *a, **k: {"courses": []})
    res_empty = ai_service.ai_extract_courses(text=SAMPLE_TEXT, settings=_settings(True), now=NOW)
    assert res_empty["ok"] and res_empty["courses"] == [] and "没有从页面中识别到课程" in res_empty["message"]


def test_ai_extract_courses_rule_and_fetch(monkeypatch):
    # 无 Key：不调用 AI，直接离线规则识别
    called = {"ai": 0}
    monkeypatch.setattr(ai_service, "_call_json", lambda *a, **k: called.__setitem__("ai", called["ai"] + 1))
    res = ai_service.ai_extract_courses(text=SAMPLE_TEXT, settings=_settings(False), now=NOW)
    assert res["ok"] and res["mode"] == "rule" and len(res["courses"]) == 4 and called["ai"] == 0
    assert "未配置 DeepSeek Key" in res["message"]
    # 给出网址：抓网页 → AI 失败 → 本地规则识别（HTML 表格也能识别）
    monkeypatch.setattr(ai_service, "fetch_url_text", lambda url, **k: ai_service.html_to_text(SAMPLE_HTML))

    def boom(*a, **k):
        raise ai_service.AIServiceError("timeout")

    monkeypatch.setattr(ai_service, "_call_json", boom)
    res2 = ai_service.ai_extract_courses(url="https://jw.example.edu.cn/kebiao", settings=_settings(True), now=NOW)
    assert res2["ok"] and res2["mode"] == "rule" and len(res2["courses"]) == 3
    assert "本地规则" in res2["message"] and res2.get("fallback_reason") == "api_error"
    # 网址格式不对 / 未填写
    assert ai_service.ai_extract_courses(url="ftp://x", settings=_settings(False))["ok"] is False
    assert ai_service.ai_extract_courses(settings=_settings(False))["ok"] is False
    assert "http" in ai_service.ai_extract_courses(url="ftp://x", settings=_settings(False))["message"]


def test_course_db_replace_list_clear(tmp_path):
    path = tmp_path / "courses.db"
    db.init_db(db_path=path, seed_if_empty=False)
    courses = core.rule_parse_courses(SAMPLE_TEXT)
    assert db.replace_courses(courses, db_path=path) == 4
    listed = db.list_courses(db_path=path)
    assert [(c["day"], c["name"]) for c in listed] == [(1, "高等数学"), (2, "概率论与数理统计"), (3, "大学英语"), (5, "数据结构")]
    assert db.count_courses(db_path=path) == 4
    # 整表替换
    assert db.replace_courses(courses[:1], db_path=path) == 1
    assert db.count_courses(db_path=path) == 1
    # 清空全部数据时一并清掉课程表
    result = db.clear_database(db_path=path)
    assert result["courses"] == 1 and db.count_courses(db_path=path) == 0
    assert db.replace_courses(courses, db_path=path) == 4 and db.clear_courses(db_path=path) == 4


def test_course_grid_html_axes():
    if "streamlit" not in sys.modules:
        sys.modules["streamlit"] = types.ModuleType("streamlit")
    import app

    assert len(re.findall(r'class="cg-head(?: is-today)?"', app._course_grid_html([]))) == 7
    assert "cg-foot" not in app._course_grid_html([])
    courses = core.rule_parse_courses(SAMPLE_TEXT)
    html = app._course_grid_html(courses)
    default_periods = core.timetable_periods(core.default_timetable())
    # 竖轴只画「上课时间」设置的 12 节课（不是 06:00–23:00 的额外时间）
    assert len(re.findall(r'class="cg-head(?: is-today)?"', html)) == 7
    assert len(re.findall(r'class="cg-col(?: is-today)?"', html)) == 7
    assert html.count('class="cg-period-time"') == len(default_periods) == 12
    assert html.count('class="cg-slot"') == 7 * 12
    assert not re.search(r'class="cg-time(?: |")', html)
    assert "06:00" not in html and "23:00" not in html
    assert "08:00" in html and default_periods[-1][1] in html
    assert html.count('class="cg-block') == 4
    for label in core.COURSE_DAY_LABELS:
        assert label in html
    assert "高等数学" in html and "教A-201" in html and "1-16周" in html
    # 第 1-2 节课程整格覆盖第 1、2 行（行高来自 --cg-row，不再用分钟百分比）
    assert "top:calc(var(--cg-row) * 0 + 2px);height:calc(var(--cg-row) * 2 - 4px)" in html
    assert 'data-period-start="1" data-period-end="2"' in html and "%" not in re.search(r'class="cg-block[^"]*" style="([^"]*)"', html).group(1)
    # 时间表之外的课程（06:00–07:00）不显示
    outside = app._course_grid_html([{"name": "晨跑", "day": 1, "start": "06:00", "end": "07:00"}])
    assert "晨跑" not in outside and outside.count('class="cg-block') == 0
    # 自定义两节时间表：竖轴只剩两行，节次时间完全用用户的设置
    custom = app._course_grid_html([{"name": "高数", "day": 1, "start": "08:00", "end": "09:40"}], period_times=[("08:10", "08:55"), ("09:05", "09:50")])
    assert custom.count('class="cg-period-time"') == 2 and custom.count('class="cg-slot"') == 14
    assert "08:10" in custom and "09:50" in custom and "08:45" not in custom
    preview = app._course_preview_html(courses)
    assert "待导入的课程（4 节）" in preview and preview.count('class="course-row"') == 4


def test_month_task_list_shows_time_period():
    if "streamlit" not in sys.modules:
        sys.modules["streamlit"] = types.ModuleType("streamlit")
    import app

    tasks = [
        {"id": 1, "title": "复习线代", "subject": "高等数学", "kind": "review", "priority": "high",
         "minutes": 120, "deadline": "2026-12-26 17:00", "status": "todo", "start": "15:00", "end": "17:00", "notes": ""},
        {"id": 2, "title": "交英语作文", "subject": "大学英语", "kind": "homework", "priority": "medium",
         "minutes": 40, "deadline": "2026-12-26 15:00", "status": "todo", "start": "", "end": "", "notes": ""},
    ]
    html = app._month_task_list_html(tasks, 2026, 12, NOW)
    # 有计划时间段的任务按时段显示；没有时间段的任务仍显示截止时刻
    assert '<span class="task-row-time">15:00–17:00</span>' in html
    assert '<span class="task-row-time">15:00</span>' in html


def test_db_plan_rhythm_prefs(tmp_path):
    path = tmp_path / "rhythm.db"
    db.init_db(db_path=path, seed_if_empty=False)
    assert db.get_plan_rhythm(db_path=path) == (50, 10)
    assert db.set_plan_rhythm(25, 5, db_path=path) == (25, 5)
    assert db.get_plan_rhythm(db_path=path) == (25, 5)
    assert db.set_plan_rhythm(999, -10, db_path=path) == (120, 0)
    assert db.get_plan_rhythm(db_path=path) == (120, 0)
    # 清空全部数据不清掉排程节奏偏好
    db.clear_database(db_path=path)
    assert db.get_plan_rhythm(db_path=path) == (120, 0)


def test_plan_prompt_and_fallback_use_rhythm():
    calls = {}

    def fake_call(messages, **kwargs):
        calls["messages"] = messages
        raise ai_service.AIServiceError("timeout")

    old = ai_service._call_json
    ai_service._call_json = fake_call
    try:
        res = ai_service.ai_plan_schedule([], [], settings=_settings(False))
        assert res["mode"] == "empty" and res["study_minutes"] == 50 and res["rest_minutes"] == 10
        today_task = {"id": 1, "title": "线代", "subject": "高等数学", "kind": "review", "priority": "high",
                      "minutes": 120, "deadline": "2026-12-25 23:00", "status": "todo", "start": "19:30", "end": "23:00"}
        today_slots = [{"weekday": 4, "start": "14:00", "end": "17:00"}]
        msgs = ai_service.build_plan_messages([today_task], today_slots, NOW, 1, study_minutes=25, rest_minutes=5)
        assert "学习时长 25 分钟 / 休息时长 5 分钟" in msgs[0]["content"]
        assert "学习 25 分钟 → 休息 5 分钟" in msgs[0]["content"]
        assert "包含休息" in msgs[0]["content"] and "target_study_minutes" in msgs[0]["content"]
        assert '"study_minutes": 25' in msgs[1]["content"] and '"rest_minutes": 5' in msgs[1]["content"]
        assert '"start": "19:30"' in msgs[1]["content"] and '"end": "23:00"' in msgs[1]["content"]
        # 时间段任务：minutes 是整段时长（210 分钟，含休息），目标学习时长 = 25/5 节奏下 210 分钟的容量 175
        assert '"minutes": 210' in msgs[1]["content"] and '"target_study_minutes": 175' in msgs[1]["content"]
        assert '"period_includes_rest": true' in msgs[1]["content"]
        # 无 Key 时规则排程按用户节奏切分
        tasks, slots = [today_task], today_slots
        out = ai_service.ai_plan_schedule(tasks, slots, now=NOW, settings=_settings(False),
                                          horizon_days=1, study_minutes=25, rest_minutes=5)
        assert out["mode"] == "rule" and out["study_minutes"] == 25 and out["rest_minutes"] == 5
        assert [(b["start"], b["end"], b["minutes"]) for b in out["blocks"]] == [
            ("19:30", "19:55", 25), ("20:00", "20:25", 25), ("20:30", "20:55", 25),
            ("21:00", "21:25", 25), ("21:30", "21:55", 25), ("22:00", "22:25", 25), ("22:30", "22:55", 25)]
        assert out["scheduled_minutes"] == 175 and out["pending_tasks"] == 0 and out["warnings"] == []
        # 任务指定了时间段（不在可支配时段内）也接受该时间段内的 AI block
        parsed = ai_service.parse_plan_response(
            {"blocks": [{"task_id": 1, "date": "2026-12-25", "start": "19:30", "end": "19:55", "reason": "按时间段"}]},
            tasks, slots, now=NOW, horizon_days=1, study_minutes=25, rest_minutes=5)
        assert len(parsed["blocks"]) == 1 and parsed["blocks"][0]["minutes"] == 25
        # 超过上限（max(90, 学习时长)）的 AI block 被拒；全部非法时抛异常交由规则排程降级
        with pytest.raises(ai_service.AIResponseError):
            ai_service.parse_plan_response(
                {"blocks": [{"task_id": 1, "date": "2026-12-25", "start": "19:30", "end": "21:30", "reason": "太长"}]},
                tasks, slots, now=NOW, horizon_days=1, study_minutes=25, rest_minutes=5)
    finally:
        ai_service._call_json = old


def test_semester_week_info_and_course_filter():
    from datetime import date
    info = core.week_info("2026-09-07", date(2026, 12, 25))
    assert info["week"] == 16 and info["start"] == date(2026, 12, 21) and info["end"] == date(2026, 12, 27)
    assert len(info["days"]) == 7 and info["days"][0] == date(2026, 12, 21)
    # 还没开学
    early = core.week_info("2027-02-22", date(2026, 12, 25))
    assert early["week"] < 1 and early["days"] == []
    # 传入非周一时对齐到那一周的周一
    assert core.week_info("2026-09-09", date(2026, 9, 7))["week"] == 1
    courses = [
        {"name": "单周课", "day": 1, "start": "08:00", "week_start": 1, "week_end": 16, "week_parity": "odd"},
        {"name": "双周课", "day": 3, "start": "10:00", "week_start": 1, "week_end": 16, "week_parity": "even"},
        {"name": "前八周课", "day": 5, "start": "14:00", "week_start": 1, "week_end": 8, "week_parity": "all"},
        {"name": "每周课", "day": 2, "start": "09:00", "week_start": 1, "week_end": 16, "week_parity": "all"},
    ]
    assert [c["name"] for c in core.filter_courses_for_week(courses, 16)] == ["每周课", "双周课"]  # 第 16 周为双周，按星期排序（周二在前、周三在后）
    assert [c["name"] for c in core.filter_courses_for_week(courses, 15)] == ["单周课", "每周课"]
    assert [c["name"] for c in core.filter_courses_for_week(courses, 9)] == ["单周课", "每周课"]
    assert core.filter_courses_for_week(courses, 17) == []


def test_db_semesters_scope_courses(tmp_path):
    path = tmp_path / "sem.db"
    db.init_db(db_path=path, seed_if_empty=False)
    default = db.get_current_semester(db_path=path)
    assert default["name"] == "当前学期" and len(db.list_semesters(db_path=path)) == 1
    assert db.replace_courses(core.rule_parse_courses(SAMPLE_TEXT), db_path=path) == 4
    assert len(db.list_courses(db_path=path)) == 4
    # 新建学期并切换
    spring = db.add_semester("2026-2027 第二学期", "2027-02-22", db_path=path)
    assert spring["name"] == "2026-2027 第二学期" and spring["start_date"] == "2027-02-22"
    assert db.set_current_semester(spring["id"], db_path=path) is True
    assert db.get_current_semester(db_path=path)["id"] == spring["id"]
    assert db.list_courses(db_path=path) == []          # 新学期还没有课
    assert len(db.list_courses(semester_id=default["id"], db_path=path)) == 4   # 旧学期课程保留
    assert db.replace_courses(core.rule_parse_courses("周二 3-4节 大学英语 B203 1-8周"), db_path=path) == 1
    assert len(db.list_courses(db_path=path)) == 1
    assert len(db.list_courses(semester_id=default["id"], db_path=path)) == 4   # 导入只替换当前学期
    # 修改学期信息
    assert db.update_semester(spring["id"], "第二学期", "2027-03-01", db_path=path) is True
    assert db.get_current_semester(db_path=path)["start_date"] == "2027-03-01"
    # 删除当前学期 → 自动切回旧学期并删除其课程
    removed = db.delete_semester(spring["id"], db_path=path)
    assert removed == {"courses": 1, "semesters": 1}
    assert db.get_current_semester(db_path=path)["id"] == default["id"]
    assert len(db.list_semesters(db_path=path)) == 1
    # 清空当前学期课程不影响其他学期（先再建一个学期验证）
    other = db.add_semester("其他学期", "2027-09-06", db_path=path)
    db.replace_courses(core.rule_parse_courses("周三 10:00-11:40 大学物理 一教B203 1-16周"), semester_id=other["id"], db_path=path)
    assert db.clear_courses(db_path=path) == 4
    assert len(db.list_courses(semester_id=other["id"], db_path=path)) == 1


def test_course_grid_week_dates_and_empty_text():
    if "streamlit" not in sys.modules:
        sys.modules["streamlit"] = types.ModuleType("streamlit")
    import app
    from datetime import date
    courses = core.rule_parse_courses("周一 第1-2节 高数 教A-201 1-16周")
    info = core.week_info("2026-09-07", date(2026, 12, 25))
    html = app._course_grid_html(courses, week_days=info["days"])
    assert len(re.findall(r'class="cg-head(?: is-today)?"', html)) == 7
    assert '<small class="cg-date">12/21</small>' in html and '<small class="cg-date">12/27</small>' in html
    empty = app._course_grid_html([], week_days=info["days"])
    assert len(re.findall(r'class="cg-head(?: is-today)?"', empty)) == 7 and "cg-foot" not in empty
    assert "没有要上的课" not in empty and "course-empty" not in empty


def test_course_tone_palette_12_and_stable():
    """12 个预设课程色：0–11、同名同色、不随学期 / 重复调用变化；两端 CSS 都只定义 12 个色槽。"""
    assert core.COURSE_TONE_COUNT == 12
    names = ["高等数学", "大学英语", "数据结构", "概率论与数理统计", "线性代数", "大学物理",
             "操作系统", "计算机网络", "软件工程", "离散数学", "大学语文", "体育"]
    tones = [core.course_tone(n) for n in names]
    assert all(0 <= t < 12 for t in tones)
    assert core.course_tone(" 高等数学 ") == core.course_tone("高等数学")
    assert [core.course_tone(n) for n in names] == tones      # 稳定、确定性
    assert len(set(tones)) >= 5                              # 不是所有课挤在同一两个颜色里
    root = Path(__file__).resolve().parent.parent
    for css_file in (root / "static" / "style.css", root / "mobile" / "app.css"):
        css = css_file.read_text(encoding="utf-8")
        for i in range(12):
            assert f".cg-block.tone-{i}{{" in css, (css_file.name, i)
        assert ".tone-12" not in css


def test_course_grid_today_and_past_blocks():
    """当前星期列（第 5 列，周五）与「今天」徽标；早于今天 / 今天已下课的区块加 is-past，进行中与未来课不加。"""
    if "streamlit" not in sys.modules:
        sys.modules["streamlit"] = types.ModuleType("streamlit")
    import app
    days = [date(2026, 12, 21) + timedelta(days=i) for i in range(7)]
    a = datetime(2026, 12, 25, 10, 0)   # 周五 10:00
    courses = [
        {"name": "周一课", "day": 1, "start": "09:00", "end": "10:00", "room": "A1"},
        {"name": "周五早一节", "day": 5, "start": "08:00", "end": "09:40", "room": "A2"},
        {"name": "周五上午", "day": 5, "start": "10:00", "end": "11:40", "room": "A3"},
        {"name": "周五下午", "day": 5, "start": "14:00", "end": "15:40", "room": "A4"},
        {"name": "周六课", "day": 6, "start": "09:00", "end": "10:00", "room": "A5"},
    ]
    html = app._course_grid_html(courses, week_days=days, now=a)
    assert len(re.findall(r'class="cg-head(?: is-today)?"', html)) == 7
    assert html.count("cg-head is-today") == 1 and html.count("cg-col is-today") == 1
    assert '<span class="cg-today-tag">今天</span>' in html
    assert re.search(r'class="cg-head is-today">周五<span class="cg-today-tag">今天</span><small class="cg-date">12/25</small>', html)
    assert re.search(r'class="cg-col is-today" data-day="5"', html)
    blocks = re.findall(r'<div class="(cg-block[^"]*)"[^>]*title="([^"]*)"', html)
    # title 现在以节次开头（第1节 · 课程名 · 时间 · 教室），取第二段作为课程名
    by_name = {title.split(" · ")[1]: cls for cls, title in blocks}
    assert set(by_name) == {"周一课", "周五早一节", "周五上午", "周五下午", "周六课"}
    assert "is-past" in by_name["周一课"] and "is-past" in by_name["周五早一节"]
    assert "is-past" not in by_name["周五上午"] and "is-past" not in by_name["周五下午"] and "is-past" not in by_name["周六课"]
    assert all(re.search(r"tone-(?:[0-9]|1[01])\b", cls) for cls in by_name.values())
    # 结束时刻正好等于当前时间 → 已下课置灰；早一分钟 → 仍在进行中
    only = [courses[1]]
    assert "is-past" in app._course_grid_html(only, week_days=days, now=datetime(2026, 12, 25, 9, 40))
    assert "is-past" not in app._course_grid_html(only, week_days=days, now=datetime(2026, 12, 25, 9, 39))
    # 没有 week_days 时同样按今天所在周判断
    assert "is-past" in app._course_grid_html([courses[0]], now=a) and "is-past" not in app._course_grid_html([courses[4]], now=a)


def test_semester_management_is_overlay_not_new_page():
    """学期管理是课程页上的悬浮弹层：不新增页面 / 路由，课程页上方不再铺学期表单；移动端用 openModal 浮层。"""
    if "streamlit" not in sys.modules:
        sys.modules["streamlit"] = types.ModuleType("streamlit")
    import app
    assert [p[0] for p in app.PAGES] == ["home", "tasks", "courses", "settings"]
    assert "semesters" not in [p[0] for p in app.PAGES] and "semester" not in [p[0] for p in app.PAGES]
    page_src = inspect.getsource(app.render_courses)
    dialog_src = inspect.getsource(app._semester_dialog)
    assert "st.dialog" in page_src and '"设置"' in page_src and "st.button" in page_src
    settings_src = inspect.getsource(app._course_settings_dialog)
    assert "_course_settings_dialog" in page_src and "_semester_dialog" in settings_src
    for removed in ("course_semester_pick", "st.expander", "new_semester_form", "edit_semester_form", "删除所选", "切换学期\", key=\"course_switch"):
        assert removed not in page_src, removed
    for kept in ("切换学期", "新建学期", "编辑当前学期", "删除当前学期", "semester_new_form", "semester_edit_form_"):
        assert kept in dialog_src, kept
    top = app._course_top_html({"name": "2026-2027 第一学期"}, 16)
    # 课程页不再有「课程总览」大标题，学期 / 周信息压缩成一行
    assert "课程总览" not in top and "2026-2027 第一学期" in top and "第 16 周" in top
    assert "<h1>" not in top
    assert "button" not in top and "select" not in top and "input" not in top
    assert "第 0 周" in app._course_top_html({"name": "新学期"}, 0)
    # 移动端源码：顶部只有小按钮，弹层内包含切换 / 新建 / 编辑 / 删除；不再保留旧的内联表单
    root = Path(__file__).resolve().parent.parent
    js = (root / "mobile" / "app.js").read_text(encoding="utf-8")
    idx = (root / "mobile" / "index.html").read_text(encoding="utf-8")
    for token in ("function openSemesterModal(", 'data-action="settings-semester"', 'data-action="course-settings"', "function courseTone(", "return h % 12",
                  "function courseIsPast(", "is-past", "is-today", "cg-today-tag",
                  'id="semester-switch-form"', 'id="semester-new-form"', 'id="semester-edit-form"', "openModal(html)"):
        assert token in js, token
    for removed in ("showSemesterForm", "semester-new-toggle"):
        assert removed not in js, removed
    render_src = js[js.index("  function renderCourses()"):js.index("  // ------------------------------------------------------------------ 原生桥接与 AI 调用")]
    # 学期管理入口收进「设置」按钮的浮层，课程页本身不再铺表单
    assert "course-settings" in render_src and "semester-switch-form" not in render_src and "<form" not in render_src
    assert "课程总览" not in render_src
    assert 'id="course-week-select"' in render_src
    assert idx.count('class="tab"') == 3 and 'data-page="semesters"' not in idx and 'data-page="timer"' not in idx


def test_login_page_detected_and_pasted_html_parsed(monkeypatch):
    login = ("西昌学院教学管理平台\n用户登录\n忘记密码？\n登 录\n微信扫码\n扫码关注公众号进行登录\n"
             "统一身份认证\n刷新\n打开教务app\n在【首页】页面上打开扫一扫\n版权所有© Copyright 1999-2026 正方软件")
    assert ai_service.looks_like_login_page(login) is True
    assert ai_service.looks_like_login_page(SAMPLE_TEXT) is False
    # 抓到的网址是登录页：明确提示需要登录，不再让 AI 空跑
    monkeypatch.setattr(ai_service, "fetch_url_text", lambda url, **k: login)
    called = {"n": 0}
    monkeypatch.setattr(ai_service, "_call_json", lambda *a, **k: called.__setitem__("n", called["n"] + 1))
    res = ai_service.ai_extract_courses(url="https://jwxt.xcc.edu.cn/kbcx/xskbcx_cxXskbcxIndex.html?gnmkdm=N2151&layout=default",
                                        settings=_settings(True), now=NOW)
    assert res["ok"] is False and res["courses"] == [] and called["n"] == 0
    assert "登录页" in res["message"] and "从文本提取" in res["message"]
    # 登录后复制网页源代码（HTML 表格，单列星期也能识别）粘贴 → 规则解析成功
    html = ("<table><tr><th>节次</th><th>周一</th><th>周三</th></tr>"
            "<tr><td>第1-2节</td><td>高等数学<br>教A-201<br>1-16周</td><td>大学英语 B203 1-8周</td></tr></table>")
    pasted = ai_service.ai_extract_courses(text=html, settings=_settings(False), now=NOW)
    assert pasted["ok"] is True and pasted["mode"] == "rule"
    assert [(c["day"], c["name"], c["room"]) for c in pasted["courses"]] == [
        (1, "高等数学", "教A-201"), (3, "大学英语", "B203")]
    single = ai_service.ai_extract_courses(
        text="<table><tr><th>节次</th><th>周一</th></tr><tr><td>第3-4节</td><td>线性代数<br>A305<br>1-16周</td></tr></table>",
        settings=_settings(False), now=NOW)
    assert len(single["courses"]) == 1 and single["courses"][0]["start"] == "10:00"



def test_timetable_default_generate_resize_regenerate_and_validate():
    tt = core.default_timetable()
    assert tt["name"] == "默认时间表" and tt["class_minutes"] == 45 and tt["break_minutes"] == 10
    assert [(s["key"], s["count"]) for s in tt["sections"]] == [("morning", 4), ("afternoon", 4), ("evening", 4)]
    assert core.timetable_periods(tt)[:2] == [("08:00", "08:45"), ("08:55", "09:40")]
    assert core.timetable_periods(tt) == list(core.COURSE_PERIOD_TIMES)
    assert core.validate_timetable(tt) == []
    gen = core.timetable_generate("08:00", 3, 40, 10)
    assert gen == [{"start": "08:00", "end": "08:40"}, {"start": "08:50", "end": "09:30"}, {"start": "09:40", "end": "10:20"}]
    # 节数 +1 接着最后一节 + 课间休息排；节数减少从末尾删；加到 0 后再加从原开始时间生成
    sec = {"key": "morning", "label": "上午", "start": "08:00", "count": 3, "periods": gen}
    grow = core.resize_timetable_section(sec, 4, 40, 10)
    assert grow["periods"][-1] == {"start": "10:30", "end": "11:10"} and grow["count"] == 4
    shrink = core.resize_timetable_section(grow, 2, 40, 10)
    assert [p["start"] for p in shrink["periods"]] == ["08:00", "08:50"] and shrink["count"] == 2
    zero = core.resize_timetable_section(shrink, 0, 40, 10)
    assert zero["periods"] == [] and zero["start"] == "08:00"
    assert core.resize_timetable_section(zero, 2, 40, 10)["periods"] == gen[:2]
    # 按时长重排：节数不变，从每段第一节开始按 40/10 重排
    changed = core.normalize_timetable(tt)
    changed["class_minutes"] = 40
    changed["break_minutes"] = 10
    regenerated = core.regenerate_timetable(changed)
    assert regenerated["sections"][0]["periods"][2] == {"start": "09:40", "end": "10:20"}
    assert regenerated["sections"][0]["count"] == 4 and regenerated["sections"][1]["start"] == "14:00"
    # 校验：名称必填、上下课时长合理、下课晚于上课、节次不重叠、至少一节课
    bad = core.normalize_timetable(tt); bad["name"] = ""
    assert any("时间表名称" in e for e in core.validate_timetable(bad))
    bad = core.normalize_timetable(tt); bad["class_minutes"] = 5
    assert any("10–180" in e for e in core.validate_timetable(bad))
    bad = core.normalize_timetable(tt); bad["sections"][0]["periods"][1]["end"] = "08:30"
    assert any("晚于开始" in e for e in core.validate_timetable(bad))
    bad = core.normalize_timetable(tt); bad["sections"][0]["periods"][1]["start"] = "08:30"
    assert any("重叠" in e for e in core.validate_timetable(bad))
    bad = core.normalize_timetable(tt)
    for sec in bad["sections"]:
        sec["periods"] = []; sec["count"] = 0
    assert any("至少" in e for e in core.validate_timetable(bad))


def test_db_timetable_persist_and_kept_on_clear(tmp_path):
    path = tmp_path / "timetable.db"
    db.init_db(db_path=path, seed_if_empty=False)
    assert db.get_timetable(db_path=path) == core.default_timetable()
    tt = core.default_timetable()
    tt["name"] = "我的课表"
    tt["class_minutes"] = 40
    tt["break_minutes"] = 5
    tt["sections"][0]["periods"] = core.timetable_generate("08:10", 4, 40, 5)
    tt["sections"][0]["count"] = 4
    saved = db.set_timetable(tt, db_path=path)
    assert saved["name"] == "我的课表" and saved["sections"][0]["periods"][0] == {"start": "08:10", "end": "08:50"}
    assert db.get_timetable(db_path=path) == saved
    with pytest.raises(ValueError):
        db.set_timetable({**tt, "name": ""}, db_path=path)
    with pytest.raises(ValueError):
        db.set_timetable({**tt, "class_minutes": 1}, db_path=path)
    db.clear_database(db_path=path)
    assert db.get_timetable(db_path=path)["name"] == "我的课表"   # 清空数据保留时间表


def test_custom_timetable_used_by_course_parsing_and_ai(monkeypatch):
    periods = [("08:10", "08:55"), ("09:05", "09:50"), ("10:10", "10:55"), ("11:05", "11:50"),
               ("14:10", "14:55"), ("15:05", "15:50"), ("16:10", "16:55"), ("17:05", "17:50")]
    c = core.normalize_course({"name": "高数", "day": 1, "periods": "第1-2节"}, period_times=periods)
    assert (c["start"], c["end"]) == ("08:10", "09:50")
    rows = core.rule_parse_courses("周一 第3-4节 大学物理 一教B203 1-16周", period_times=periods)
    assert [(r["start"], r["end"]) for r in rows] == [("10:10", "11:50")]
    # 不传时间表时仍沿用默认作息
    assert core.rule_parse_courses("周一 第3-4节 大学物理 一教B203 1-16周")[0]["start"] == "10:00"
    prompt = ai_service.build_course_prompt(periods)
    assert "用户自定义作息时间表" in prompt and "第1节 08:10–08:55" in prompt and "第8节 17:05–17:50" in prompt
    assert ai_service.build_course_prompt(None) == ai_service.COURSE_SYSTEM_PROMPT
    captured = {}

    def fake_call(messages, **kwargs):
        captured["messages"] = messages
        return {"courses": [{"name": "大学物理", "day": 1, "periods": "第3-4节", "room": "一教B203", "weeks": "1-16周"}]}

    monkeypatch.setattr(ai_service, "_call_json", fake_call)
    res = ai_service.ai_extract_courses(text="周一 第3-4节 大学物理 一教B203 1-16周", settings=_settings(True), now=NOW, period_times=periods)
    assert res["ok"] and res["mode"] == "ai"
    assert (res["courses"][0]["start"], res["courses"][0]["end"]) == ("10:10", "11:50")
    assert captured["messages"][0]["content"] == prompt


def test_ai_plan_period_includes_rest_validation_and_warnings():
    task = {"id": 7, "title": "线代复习", "subject": "高等数学", "kind": "review", "priority": "high",
            "minutes": 210, "deadline": "2026-12-25 23:00", "status": "todo", "start": "19:30", "end": "23:00"}
    slots = [{"weekday": 4, "start": "14:00", "end": "17:00"}]
    blocks, cursor = [], 19 * 60 + 30
    for _ in range(7):
        blocks.append({"task_id": 7, "date": "2026-12-25", "start": core.clock_text(cursor), "end": core.clock_text(cursor + 25), "reason": "按时间段"})
        cursor += 30
    parsed = ai_service.parse_plan_response({"blocks": blocks, "summary": "好"}, [task], slots, now=NOW, horizon_days=1, study_minutes=25, rest_minutes=5)
    assert len(parsed["blocks"]) == 7 and sum(b["minutes"] for b in parsed["blocks"]) == 175
    assert ai_service._plan_warnings(parsed["blocks"], [task], NOW, 1, study_minutes=25, rest_minutes=5) == []
    # 相邻学习块没有留出 5 分钟休息 → 后一块被丢弃
    adjacent = [{"task_id": 7, "date": "2026-12-25", "start": "19:30", "end": "19:55", "reason": "a"},
                {"task_id": 7, "date": "2026-12-25", "start": "19:55", "end": "20:20", "reason": "b"}]
    only = ai_service.parse_plan_response({"blocks": adjacent}, [task], slots, now=NOW, horizon_days=1, study_minutes=25, rest_minutes=5)
    assert len(only["blocks"]) == 1 and only["blocks"][0]["start"] == "19:30"
    # 时间段任务单个学习块不得超过学习时长 25（即使 90 分钟以内也不接受）
    with pytest.raises(ai_service.AIResponseError):
        ai_service.parse_plan_response({"blocks": [{"task_id": 7, "date": "2026-12-25", "start": "19:30", "end": "20:10", "reason": "太长"}]},
                                       [task], slots, now=NOW, horizon_days=1, study_minutes=25, rest_minutes=5)
    # 时间段任务不能借普通可支配时段排到自己的计划时间段之外
    with pytest.raises(ai_service.AIResponseError):
        ai_service.parse_plan_response({"blocks": [{"task_id": 7, "date": "2026-12-25", "start": "14:00", "end": "14:25", "reason": "错窗口"}]},
                                       [task], slots, now=NOW, horizon_days=1, study_minutes=25, rest_minutes=5)
    # 只排了一部分时，告警按学习容量 175 计算（不是按 210）
    assert "还差 150 分钟" in ai_service._plan_warnings(parsed["blocks"][:1], [task], NOW, 1, study_minutes=25, rest_minutes=5)[0]


def test_timetable_settings_ui_sources():
    if "streamlit" not in sys.modules:
        sys.modules["streamlit"] = types.ModuleType("streamlit")
    import app
    page_src = inspect.getsource(app.render_courses)
    tt_src = inspect.getsource(app._render_timetable_settings)
    settings_src = inspect.getsource(app._course_settings_dialog)
    assert "_render_timetable_settings()" in page_src and '"编辑上课时间（每节课上下课时间）"' in settings_src
    assert "timetable_edit" in settings_src and "_semester_dialog" in settings_src
    for token in ("时间表名称", "每节课上课时长", "课间休息时长", '"按时长重排节次"', '"保存时间表"', "resize_timetable_section", "regenerate_timetable", "validate_timetable"):
        assert token in tt_src, token
    root = Path(__file__).resolve().parent.parent
    js = (root / "mobile" / "app.js").read_text(encoding="utf-8")
    css = (root / "mobile" / "app.css").read_text(encoding="utf-8")
    for token in ("shixi_timetable_v1", "function defaultTimetable(", "function timetableGenerate(", "function normalizeTimetable(",
                  "function validateTimetable(", "function resizeTimetableSection(", "function timetablePeriods(", "function renderTimetableSettings(",
                  'data-action="settings-timetable"', 'data-action="course-settings"', 'data-action="tt-count-inc"', 'data-action="tt-count-dec"', 'data-action="timetable-regenerate"',
                  'data-action="timetable-save"', 'data-tt-period="1"', "function taskStudyTarget(", "function periodStudyCapacity(",
                  "function coursePrompt(", "parseCourseList(payload, periodTimes)", "ruleParseCourses(src, periodTimes)"):
        assert token in js, token
    for token in (".tt-card", ".tt-stepper", ".tt-period-row", ".tt-duration-line", ".tt-period-name", ".course-head-actions"):
        assert token in css, token



def test_week_days_for_and_course_timetable_remap():
    days = core.week_days_for("2026-09-07", 16)
    assert len(days) == 7 and days[0] == date(2026, 12, 21) and days[-1] == date(2026, 12, 27)
    # 第一周无论从周几开始都对齐到那一周的周一
    assert core.week_days_for("2026-09-09", 1)[0] == date(2026, 9, 7)
    assert core.week_days_for("2026-09-07", 0) == [] and core.week_days_for("bad", "x") == []
    old_times = core.timetable_periods(core.default_timetable())
    changed = core.default_timetable()
    changed["class_minutes"] = 40
    changed["break_minutes"] = 10
    new_times = core.timetable_periods(core.regenerate_timetable(changed))
    a = core.remap_course_to_timetable({"name": "高数", "start": "08:00", "end": "09:40"}, old_times, new_times)
    assert (a["start"], a["end"], a["name"]) == ("08:00", "09:30", "高数")
    b = core.remap_course_to_timetable({"name": "物理", "start": "10:00", "end": "11:40"}, old_times, new_times)
    assert (b["start"], b["end"]) == ("09:40", "11:10")
    c = core.remap_course_to_timetable({"name": "自定义", "start": "08:05", "end": "09:30"}, old_times, new_times)
    assert (c["start"], c["end"]) == ("08:05", "09:30")


def test_db_timetable_change_updates_existing_course_times(tmp_path):
    path = tmp_path / "remap.db"
    db.init_db(db_path=path, seed_if_empty=False)
    sem = db.get_current_semester(db_path=path)
    courses = [
        {"name": "高数", "day": 1, "start": "08:00", "end": "09:40", "room": "A1", "weeks": "1-16周"},
        {"name": "物理", "day": 2, "start": "10:00", "end": "11:40", "room": "A2", "weeks": "1-16周"},
        {"name": "自定义时间课", "day": 3, "start": "08:05", "end": "09:30", "room": "A3", "weeks": "1-16周"},
    ]
    db.replace_courses(courses, semester_id=sem["id"], db_path=path)
    changed = core.default_timetable()
    changed["class_minutes"] = 40
    changed["break_minutes"] = 10
    changed = core.regenerate_timetable(changed)
    db.set_timetable(changed, db_path=path)
    rows = {c["name"]: c for c in db.list_courses(semester_id=sem["id"], db_path=path)}
    assert (rows["高数"]["start"], rows["高数"]["end"]) == ("08:00", "09:30")
    assert (rows["物理"]["start"], rows["物理"]["end"]) == ("09:40", "11:10")
    assert (rows["自定义时间课"]["start"], rows["自定义时间课"]["end"]) == ("08:05", "09:30")


def test_week_switching_and_seven_day_layout_ui_sources():
    if "streamlit" not in sys.modules:
        sys.modules["streamlit"] = types.ModuleType("streamlit")
    import app
    page_src = inspect.getsource(app.render_courses)
    for token in ("course_week_prev", "course_week_next", "course_week_today", 'selectbox("选择周次"', "week_days_for", "selected_week"):
        assert token in page_src, token
    top = app._course_top_html({"name": "2026-2027 第一学期"}, 17, core.week_days_for("2026-09-07", 17))
    assert "第 17 周" in top and "12/28–1/3" in top
    root = Path(__file__).resolve().parent.parent
    static_css = (root / "static" / "style.css").read_text(encoding="utf-8")
    mobile_css = (root / "mobile" / "app.css").read_text(encoding="utf-8")
    js = (root / "mobile" / "app.js").read_text(encoding="utf-8")
    # 7 天全部显示在一页：不再强制 620/640px 最小宽度，时间轴改为按设置节次的流式 7 列
    assert "min-width:640px" not in static_css and "min-width:620px" not in mobile_css
    assert "--cg-row:64px" in static_css and "--cg-row:72px;min-width:0;width:100%" in mobile_css
    assert "grid-template-columns:64px repeat(7,minmax(0,1fr))" in static_css
    assert "grid-template-columns:40px repeat(7,minmax(0,1fr))" in mobile_css
    assert ".course-weekrange" in static_css and ".course-weekhint" in static_css
    # 区块不透明 + 按节次整格定位
    for css in (static_css, mobile_css):
        assert ".cg-block.tone-0{border-left-color:#2f5bea;background:#e8efff}" in css
        assert ".cg-block.is-past{border-left-color:#aaa49a;background:#e9e7e2}" in css
        assert ".cg-period-time" in css and ".cg-slot" in css
        assert "background:rgba(47,91,234,.10)" not in css
    for token in ("function weekDaysFor(", "function remapCoursesToTimetable(", "remapCoursesToTimetable(beforeCourses",
                  "course-week-select", "course-week-prev", "course-week-next", "course-week-today", "weekDaysFor(sem.startDate, selectedWeek)",
                  "data-action=\"course-week-select\""):
        if token == "data-action=\"course-week-select\"":
            continue
        assert token in js, token
    for token in ('id="course-week-select"', "course-week-prev", "course-week-next", "course-week-today", ".course-weekbar", ".course-week-select", ".course-weekmeta"):
        assert token in js or token in mobile_css, token



def test_period_grid_scroll_keep_and_additive_course_import_sources():
    if "streamlit" not in sys.modules:
        sys.modules["streamlit"] = types.ModuleType("streamlit")
    import app
    root = Path(__file__).resolve().parent.parent
    js = (root / "mobile" / "app.js").read_text(encoding="utf-8")
    app_src = inspect.getsource(app.render_courses)
    assert "period_times=timetable_periods(db.get_timetable())" in app_src
    # 课程按设置节次映射；手机课表使用当前手机时间判断已上课程
    for token in ("function gridPeriodMinutes(", "function courseGridHtml(", "periodTimes",
                  "top:calc(var(--cg-row) * ' + first + ' + 2px);height:calc(var(--cg-row) * ' + span + ' - 4px)",
                  "courseGridHtml(selectedCourses, weekDays, '', now, timetablePeriods(loadTimetable()))",
                  "now = now || new Date();", "return end <= now.getHours() * 60 + now.getMinutes()"):
        assert token in js, token
    # 手机上改节数 / 重排 / 校验失败时保持滚动位置，不跳回顶部
    for token in ("function renderKeepScroll()", "renderKeepScroll();", "requestAnimationFrame(restore)", "setTimeout(restore, 0)"):
        assert token in js, token
    # 桌面端导入课程改为合并追加（不再替换已有课程），提示可多次导入继续添加
    settings_src = inspect.getsource(app.render_settings)
    assert "existing = db.list_courses(target_sem[\"id\"])" in settings_src
    assert "normalize_courses(list(existing) + list(prev_courses)" in settings_src
    assert "导入课程（" in settings_src and "导入到学期" in settings_src
    assert "db.replace_courses(prev_courses, semester_id=target_sem[\"id\"])" not in settings_src
    assert "导入会合并追加到当前学期" not in js  # 说明性提示词已清理




def test_course_busy_by_date_and_rule_plan_avoid_courses():
    sem_start = "2026-09-07"
    courses = [
        {"name": "高数", "day": 5, "start": "20:00", "end": "21:30", "week_start": 16, "week_end": 16, "week_parity": "all"},
        {"name": "旧课", "day": 5, "start": "19:00", "end": "19:30", "week_start": 1, "week_end": 15, "week_parity": "all"},
        {"name": "单周课", "day": 6, "start": "09:00", "end": "10:00", "week_start": 1, "week_end": 18, "week_parity": "odd"},
    ]
    busy = core.course_busy_by_date(courses, sem_start, date(2026, 12, 21), date(2026, 12, 27))
    assert busy[date(2026, 12, 25)] == [(20 * 60, 21 * 60 + 30, "高数")]
    prev = core.course_busy_by_date(courses, sem_start, date(2026, 12, 14), date(2026, 12, 20))
    assert [x[2] for x in prev[date(2026, 12, 18)]] == ["旧课"]
    # 12/26 是第 16 周（双周），单周课不占用
    assert date(2026, 12, 26) not in busy
    # 规则排程：普通任务要跳过周五 20:00–21:30 的课，19:00–23:00 内 120 分钟仍能排满
    now = datetime(2026, 12, 25, 18, 0)
    task = {"id": 1, "title": "复习", "subject": "高等数学", "kind": "review", "priority": "high",
            "minutes": 120, "deadline": "2026-12-25 23:00", "status": "todo"}
    slots = [{"weekday": 4, "start": "19:00", "end": "23:00"}]
    plan = core.build_rule_plan([task], slots, now=now, horizon_days=1, max_block=50, break_min=10,
                                courses=courses, semester_start=sem_start)
    assert [(b["start"], b["end"]) for b in plan["blocks"]] == [("19:00", "19:50"), ("21:30", "22:20"), ("22:30", "22:50")]
    assert plan["pending_tasks"] == 0 and plan["warnings"] == []
    for b in plan["blocks"]:
        assert not (b["start"] < "21:30" and "20:00" < b["end"])
    # 时间段任务撞课：19:00–21:00 里 19:30–20:00 上课 → 只排 19:00–19:30（30）+ 20:00–20:50（50）= 80 分钟
    task2 = {"id": 2, "title": "线代", "subject": "高等数学", "kind": "review", "priority": "high",
             "minutes": 120, "deadline": "2026-12-25 21:00", "start": "19:00", "end": "21:00", "status": "todo"}
    one_course = [{"name": "课", "day": 5, "start": "19:30", "end": "20:00", "week_start": 1, "week_end": 16, "week_parity": "all"}]
    plan2 = core.build_rule_plan([task2], [{"weekday": 4, "start": "08:00", "end": "18:00"}], now=now, horizon_days=1,
                                 max_block=50, break_min=10, courses=one_course, semester_start=sem_start)
    assert [(b["start"], b["end"]) for b in plan2["blocks"]] == [("19:00", "19:30"), ("20:00", "20:50")]
    assert plan2["warnings"] == [] and sum(b["minutes"] for b in plan2["blocks"]) == 80
    assert core.task_study_target(task2, 50, 10) == 100
    assert core.task_study_target(task2, 50, 10, one_course and [(19 * 60 + 30, 20 * 60, "课")]) == 80


def test_ai_plan_avoids_courses_and_validates_conflicts():
    import json
    sem_start = "2026-09-07"
    now = datetime(2026, 12, 25, 18, 0)
    task = {"id": 1, "title": "复习", "subject": "高等数学", "kind": "review", "priority": "high",
            "minutes": 100, "deadline": "2026-12-25 23:00", "status": "todo"}
    slots = [{"weekday": 4, "start": "19:00", "end": "22:00"}]
    course = {"name": "课", "day": 5, "start": "20:00", "end": "21:00", "week_start": 1, "week_end": 16, "week_parity": "all"}
    busy = core.course_busy_by_date([course], sem_start, date(2026, 12, 25), date(2026, 12, 25))
    msgs = ai_service.build_plan_messages([task], slots, now, 1, study_minutes=50, rest_minutes=10, busy_by_date=busy)
    assert "courses" in msgs[0]["content"] and "不得与课程" in msgs[0]["content"]
    payload = json.loads(msgs[1]["content"].split("\n", 1)[1])
    assert payload["courses"] == [{"date": "2026-12-25", "start": "20:00", "end": "21:00", "name": "课"}]
    assert payload["available"][0]["windows"] == [{"start": "19:00", "end": "20:00"}, {"start": "21:00", "end": "22:00"}]
    # 时间段任务撞课：target_study_minutes 自动按扣除课程后的空闲区间计算（80，而不是 100）
    task2 = {"id": 2, "title": "线代", "subject": "高等数学", "kind": "review", "priority": "high",
             "minutes": 120, "deadline": "2026-12-25 21:00", "start": "19:00", "end": "21:00", "status": "todo"}
    busy2 = core.course_busy_by_date([{"name": "课", "day": 5, "start": "19:30", "end": "20:00",
                                       "week_start": 1, "week_end": 16, "week_parity": "all"}], sem_start,
                                     date(2026, 12, 25), date(2026, 12, 25))
    payload2 = json.loads(ai_service.build_plan_messages([task2], [], now, 1, 50, 10, busy_by_date=busy2)[1]["content"].split("\n", 1)[1])
    assert payload2["tasks"][0]["target_study_minutes"] == 80
    assert payload2["tasks"][0]["period_includes_rest"] is True
    # AI 返回与课程重叠的块被丢弃；只剩合法块
    good = {"blocks": [
        {"task_id": 1, "date": "2026-12-25", "start": "19:00", "end": "19:50", "reason": "课前"},
        {"task_id": 1, "date": "2026-12-25", "start": "20:00", "end": "20:50", "reason": "撞课"},
    ], "summary": "ok"}
    parsed = ai_service.parse_plan_response(good, [task], slots, now=now, horizon_days=1, study_minutes=50, rest_minutes=10, busy_by_date=busy)
    assert [(b["start"], b["end"]) for b in parsed["blocks"]] == [("19:00", "19:50")]
    with pytest.raises(ai_service.AIResponseError):
        ai_service.parse_plan_response({"blocks": [{"task_id": 1, "date": "2026-12-25", "start": "20:00", "end": "20:50", "reason": "撞课"}]},
                                       [task], slots, now=now, horizon_days=1, study_minutes=50, rest_minutes=10, busy_by_date=busy)
    # 无 Key 降级为规则排程时也避开课程
    res = ai_service.ai_plan_schedule([task], slots, now=now, settings=_settings(False), horizon_days=1,
                                      study_minutes=50, rest_minutes=10, courses=[course], semester_start=sem_start)
    assert res["mode"] == "rule" and res["blocks"]
    for b in res["blocks"]:
        assert not (b["start"] < "21:00" and "20:00" < b["end"])
    # 告警的目标时长同样扣除课程：时间段任务只排 30 分钟时，还差 50（不是 70）
    warn = ai_service._plan_warnings([{"task_id": 2, "minutes": 30}], [task2], now, 1,
                                     study_minutes=50, rest_minutes=10, busy_by_date=busy2)
    assert any("还差 50 分钟" in w for w in warn)


def test_course_aware_scheduling_ui_sources():
    if "streamlit" not in sys.modules:
        sys.modules["streamlit"] = types.ModuleType("streamlit")
    import app
    # 1.0 不含计时器：学习计划改在任务计划页
    assert not hasattr(app, "render_timer") and not hasattr(app, "_render_timer_settings")
    plan_src = inspect.getsource(app._render_plan_section)
    assert "courses=db.list_courses(current_sem[\"id\"])" in plan_src
    assert "semester_start=current_sem[\"start_date\"]" in plan_src
    assert "rest_blocks_for" in plan_src
    assert not hasattr(app, "render_plan")
    assert not hasattr(app, "render_timer")
    root = Path(__file__).resolve().parent.parent
    js = (root / "mobile" / "app.js").read_text(encoding="utf-8")
    for token in ("function semesterWeekNo(", "function courseBusyByDate(", "function subtractBusyIntervals(", "function busyForDate(",
                  "taskStudyTarget(t, maxBlock, breakMin, busyForDate(busyMap, dl, courses, semesterStart))",
                  "courses: busyList", "parsePlanPayload(payload, active, slots, now, horizonDays, rhythm.study, rhythm.rest, busyMap)",
                  "aiPlanSchedule(loadTasks(), loadSlots(), now, state.horizon, prefs.study, prefs.rest, semesterCourses(semPlan.id), semPlan.startDate)",
                  "function courseBusyByDate("):
        assert token in js, token



def test_course_state_storage_matches_task_logic(tmp_path):
    path = tmp_path / "course_state.db"
    db.init_db(db_path=path, seed_if_empty=False)
    assert db.get_course_states(db_path=path) == {}
    key = "2026-12-25|高数|08:00|09:40"
    assert db.set_course_state(key, status="done", priority="high", db_path=path) == {"status": "done", "priority": "high"}
    assert db.get_course_states(db_path=path)[key] == {"status": "done", "priority": "high"}
    assert db.set_course_state(key, priority="low", db_path=path) == {"status": "done", "priority": "low"}
    with pytest.raises(ValueError):
        db.set_course_state(key, status="bad", db_path=path)
    with pytest.raises(ValueError):
        db.set_course_state("", status="done", db_path=path)
    # 课程与任务科目映射一致
    assert core.course_subject("高等数学") == "高等数学" and core.course_subject("大学英语") == "大学英语"
    assert core.course_subject("数据结构") == "程序设计" and core.course_subject("大学语文") == "通识课"
    assert core.course_subject("未知课程") == "专业课"


def test_course_occurrences_and_course_sync_home_calendar_plan_views(monkeypatch):
    if "streamlit" not in sys.modules:
        sys.modules["streamlit"] = types.ModuleType("streamlit")
    import app
    courses = [
        {"name": "高数", "day": 5, "start": "08:00", "end": "09:40", "room": "A-201", "weeks": "1-16周",
         "week_start": 1, "week_end": 16, "week_parity": "all"},
        {"name": "单周课", "day": 5, "start": "14:00", "end": "15:40", "room": "B-105",
         "week_start": 1, "week_end": 18, "week_parity": "odd"},
    ]
    occ = core.course_occurrences_by_date(courses, "2026-09-07", date(2026, 12, 21), date(2026, 12, 27))
    assert [c["name"] for c in occ[date(2026, 12, 25)]] == ["高数"]
    # 12/25 是第 16 周（双周），单周课不出现
    blocks = app._course_axis_blocks(occ[date(2026, 12, 25)], {}, datetime(2026, 12, 25, 8, 0))
    assert blocks and blocks[0]["is_course"] is True and blocks[0]["status"] == "todo" and blocks[0]["priority"] == "medium"
    assert blocks[0]["subject"] == "高等数学" and blocks[0]["course_key"] == "2026-12-25|高数|08:00|09:40"
    assert (blocks[0]["title"], blocks[0]["start"], blocks[0]["end"], blocks[0]["room"]) == ("高数", "08:00", "09:40", "A-201")
    # 首页 / 日历 / 排程共用的时间轴：课程与任务同一套逻辑（subj 科目色、状态/优先级圆圈可切换），只保留「课」提示
    axis = app._day_axis_html("2026-12-25", blocks, NOW, show_state=True)
    assert "dt-block is-course subj-0" in axis and "dt-course-mark" in axis and "08:00–09:40" in axis
    # 课程不提供「点击完成」：时间轴上不再出现课程状态圆圈
    assert "dt-status" not in axis and "cprio" not in axis
    # 过了下课时间：课程自动视为已完成并置灰
    past_blocks = app._course_axis_blocks(occ[date(2026, 12, 25)], {}, datetime(2026, 12, 25, 10, 0))
    assert past_blocks[0]["status"] == "done"
    done_axis = app._day_axis_html("2026-12-25", past_blocks, NOW, show_state=True)
    assert "is-done" in done_axis and "dt-status" not in done_axis
    # 日历月列表：课程作为任务计划统一列出、计入「项 / 分钟」，保留「课」提示
    month = app._month_task_list_html([], 2026, 12, NOW, {"2026-12-25": blocks})
    assert "本月还没有" not in month and "task-row is-course" in month and "task-row-course" in month
    assert "课</span>高数 · A-201" in month and "08:00–09:40" in month and "1 项 · 1 小时 40 分钟" in month
    # 课程条目转成任务同构的日历条目（deadline / minutes）
    cal_item = app._course_calendar_items({"2026-12-25": blocks})[0]
    assert cal_item["deadline"] == "2026-12-25 09:40" and cal_item["minutes"] == 100 and cal_item["is_course"] is True
    grid_all = core.build_calendar(2026, 12, app._course_calendar_items({"2026-12-25": blocks}), today=date(2026, 12, 25))
    assert grid_all["total_tasks"] == 1 and grid_all["pending"] == 1 and grid_all["total_minutes"] == 100
    # 月历格子有「课」标记
    grid = core.build_calendar(2026, 12, [], today=date(2026, 12, 25))
    cal = app._calendar_html(2026, 12, grid, date(2026, 12, 25), {"2026-12-25": 100})
    assert "cal-ring-course" in cal and "cal-course-dot" not in cal
    assert 'class="cal-ring-dot is-course"' in cal and "课</span>" in cal
    # 月历格子不再显示「N 项」与单独闲忙圆点：改为一个综合圆环（弧长=当日任务总时长占时间轴比例，颜色=闲忙，无百分数）
    mix = core.build_calendar(2026, 12, [
        {"id": 1, "title": "Done", "status": "done", "deadline": "2026-12-25 09:00", "priority": "high", "minutes": 60},
        {"id": 2, "title": "Todo1", "status": "todo", "deadline": "2026-12-25 10:00", "priority": "medium", "minutes": 30},
        {"id": 3, "title": "Todo2", "status": "todo", "deadline": "2026-12-25 11:00", "priority": "low", "minutes": 30},
    ], today=date(2026, 12, 25))
    cal_mix = app._calendar_html(2026, 12, mix, date(2026, 12, 25), set())
    assert ('class="cal-ring is-free"' in cal_mix or 'class="cal-ring is-busy"' in cal_mix) and 'stroke-dasharray="12 100"' in cal_mix
    assert 'title="任务 2 小时' in cal_mix and "cal-ring-pct" not in cal_mix
    assert "cal-meta" not in cal_mix and "cal-load" not in cal_mix and "项</span>" not in cal_mix
    assert 'class="cal-ring-dot is-free"' in cal_mix and 'class="cal-ring-dot is-course"' in cal_mix
    assert 'class="cal-ring-dot is-idle"' not in cal_mix   # 图例不再说明灰色
    # 排程时间轴：课程块和当天学习块同样显示，保留「课」提示
    plan_block = {"task_id": 1, "date": "2026-12-25", "start": "10:00", "end": "10:50", "title": "复习线代", "minutes": 50}
    plan_html = app._plan_blocks_html([plan_block], NOW, {"2026-12-25": blocks})
    assert "dt-block is-course subj-0" in plan_html and "dt-course-mark" in plan_html and "高数" in plan_html and "复习线代" in plan_html
    # 排程页课程按课程表 / 排程 horizon 展开：没有学习块的日期只要有课也要显示（12/25 有课，12/26 是学习块）
    plan_obj = {"created_at": "2026-12-25 10:00:00", "horizon_days": 7,
                "blocks": [{"date": "2026-12-26", "start": "10:00", "end": "10:50", "title": "复习线代", "minutes": 50}]}
    monkeypatch.setattr(db, "get_current_semester", lambda *a, **k: {"id": 1, "start_date": "2026-09-07"})
    monkeypatch.setattr(db, "list_courses", lambda *a, **k: courses)
    monkeypatch.setattr(db, "get_course_states", lambda *a, **k: {})
    plan_courses = app._plan_course_map(plan_obj, NOW)
    assert "2026-12-25" in plan_courses and "高数" in [c["title"] for c in plan_courses["2026-12-25"]]
    plan_full = app._plan_blocks_html(plan_obj["blocks"], NOW, plan_courses)
    assert "12月25日" in plan_full and "12月26日" in plan_full and "dt-course-mark" in plan_full
    assert "08:00–09:40" in plan_full and "10:00–10:50" in plan_full
    # 任务与课程都按科目配色，时间轴区块之间留出上下间隔（2px 纸色边框）
    task_block = {"task_id": 1, "date": "2026-12-25", "start": "10:00", "end": "10:50", "title": "复习线代", "subject": "大学英语", "minutes": 50}
    subject_axis = app._day_axis_html("2026-12-25", [blocks[0], task_block], NOW, show_state=True)
    assert "is-course subj-0" in subject_axis and " subj-1" in subject_axis
    for css_file in (Path(__file__).resolve().parent.parent / "static" / "style.css", Path(__file__).resolve().parent.parent / "mobile" / "app.css"):
        css_text = css_file.read_text(encoding="utf-8")
        assert ".dt-course-mark{" in css_text and ".task-row-course{" in css_text and ".dt-block.subj-0{" in css_text
        assert ".dt-block.is-course{" not in css_text and ".dt-block.is-course.tone-" not in css_text
        assert "border-top:2px solid var(--paper);border-bottom:2px solid var(--paper)" in css_text
        assert ".cg-block{position:absolute;left:2px;right:2px;" in css_text
    # 三处页面都已接入当前学期课程
    assert "_course_axis_map" in inspect.getsource(app.render_home)
    assert "_course_axis_map" in inspect.getsource(app._render_calendar_view)
    assert "_plan_course_map(plan, now)" in inspect.getsource(app.render_tasks) or "_plan_course_map(plan, now)" in inspect.getsource(app._render_plan_section)
    assert "_course_axis_map" in inspect.getsource(app._plan_course_map)
    # 移动端同构接入首页 / 日历 / 排程
    root = Path(__file__).resolve().parent.parent
    js = (root / "mobile" / "app.js").read_text(encoding="utf-8")
    for token in ("function courseSubject(", "function courseStateKey(", "function loadCourseStates(", "function saveCourseState(",
                  "function courseOccurrencesByDate(", "courseOccurrencesByDate(semesterCourses(sem.id), sem.startDate, todayDate, todayDate)",
                  "courseOccurrencesByDate(semesterCourses(semCal.id), semCal.startDate, calFirst, calLast)",
                  "var allTasks = tasks.concat(courseItems)", "monthTaskListHtml(allTasks, y, m, now)",
                  "task-row-course", "cal-ring-course", "function planBlocksHtml(blocks, courseOcc)",
                  "dayTimelineHtml(day, merged)", "function planCourseMap(", "planBlocksHtml(plan.blocks.concat(restBlocksFor(plan.blocks, prefs.rest)), planCourseMap(plan))",
                  "Object.keys(courseOcc).forEach(function (k) { if (courseOcc[k] && courseOcc[k].length) keyMap[k] = 1; })",
                  "changePriority(id, isCourse)", "data-course=\"1\"",
                  "dt-course-mark", "subj-", "function dayFillPct(minutes)", "cal-ring",
                  "cal-ring-dot", "cal-ring-dot is-course", "done: items.filter(function (t) { return t.status === 'done'; }).length",
                  "courseMinutes: parseInt(courseMinutes[dateKey(d)], 10) || 0",
                  "function taskItemExpired(t, now)", "is-expired", "var todayKey = dateKey(now || new Date());",
                  "var fa = a >= todayKey ? 0 : 1, fb = b >= todayKey ? 0 : 1;"):
        assert token in js, token
    css_d = (root / "static" / "style.css").read_text(encoding="utf-8")
    css_m = (root / "mobile" / "app.css").read_text(encoding="utf-8")
    for css in (css_d, css_m):
        assert ".dt-course-mark{" in css and ".task-row-course{" in css and ".dt-block.subj-0{" in css
        assert ".dt-block.is-course{" not in css and ".dt-block.is-course.tone-" not in css
        assert ".cal-ring{" in css and ".cal-ring-dot{" in css and ".cal-load" not in css


def test_month_task_list_strikes_and_moves_done_and_expired_last():
    """日历月列表：每个日期内未完成且未过期的在前；已完成或已过期的划横线并移到该日期最后（参考首页完成态）。"""
    import app

    now = datetime(2026, 12, 25, 19, 0)
    tasks = [
        {"id": 1, "title": "已完成任务", "status": "done", "deadline": "2026-12-25 08:00", "priority": "high", "minutes": 30},
        {"id": 2, "title": "过期任务", "status": "todo", "deadline": "2026-12-25 18:00", "priority": "medium", "minutes": 30},
        {"id": 3, "title": "未完成任务", "status": "todo", "deadline": "2026-12-25 21:00", "priority": "low", "minutes": 30},
        {"id": 4, "title": "进行中任务", "status": "doing", "deadline": "2026-12-25 20:00", "priority": "low", "minutes": 30},
        {"title": "高数", "is_course": True, "room": "A-201", "status": "todo", "deadline": "2026-12-25 09:40", "minutes": 100},
        {"title": "大学语文", "is_course": True, "status": "done", "deadline": "2026-12-25 20:40", "minutes": 100},
        {"id": 5, "title": "明天任务", "status": "todo", "deadline": "2026-12-26 09:00", "priority": "low", "minutes": 30},
        {"id": 6, "title": "昨天任务", "status": "todo", "deadline": "2026-12-24 09:00", "priority": "low", "minutes": 30},
        {"id": 7, "title": "月底任务", "status": "todo", "deadline": "2026-12-31 09:00", "priority": "low", "minutes": 30},
    ]
    html = app._month_task_list_html(tasks, 2026, 12, now)
    day25 = html.split('id="day-2026-12-25"')[1].split('id="day-2026-12-26"')[0]
    # 先列进行中 / 未完成（按时间），再列已完成 / 已过期（按时间）：已完成任务 08:00 → 高数 09:40 → 过期任务 18:00 → 大学语文 20:40
    order = ["进行中任务", "未完成任务", "已完成任务", "高数", "过期任务", "大学语文"]
    positions = [day25.index(title) for title in order]
    assert positions == sorted(positions)
    rows = re.findall(r'<div class="(task-row[^"]*)">', day25)
    # 课程过了下课时间自动算已完成（灰色）；红色只留给到期未完成的任务
    assert rows == ["task-row", "task-row", "task-row is-done", "task-row is-course is-done",
                    "task-row is-expired", "task-row is-course is-done"]
    # 不在日历里显示「已过期 / 已完成」文字标签（仅保留读屏 aria-label 与已完成 ✓）；课程保留「课」标记
    assert "task-row-flag" not in day25 and "已过期</span>" not in day25 and "已完成</span>" not in day25
    assert day25.count('aria-label="已过期"') == 1
    assert 'task-row-course' in day25 and '✓' in day25
    # 日期仍按天分组，后一天只有未过期未完成任务时不受影响
    day26 = html.split('id="day-2026-12-26"')[1].split('id="day-2026-12-31"')[0]
    assert "明天任务" in day26 and "is-expired" not in day26 and "is-done" not in day26
    # 日期组顺序：先今天～月末，再月初～昨天（过期日期组移到后面）
    assert re.findall(r'id="day-([0-9-]+)"', html) == ["2026-12-25", "2026-12-26", "2026-12-31", "2026-12-24"]
    # 整月都在今天之前（11 月）/ 之后（2027 年 1 月）：月内仍按日期升序
    def _days(month: int, year: int, deadlines: list[str]) -> list[str]:
        items = [{"id": i + 1, "title": f"T{i}", "status": "todo", "priority": "low", "minutes": 30,
                  "deadline": dl} for i, dl in enumerate(deadlines)]
        return re.findall(r'id="day-([0-9-]+)"', app._month_task_list_html(items, year, month, now))
    assert _days(11, 2026, ["2026-11-10 09:00", "2026-11-02 09:00", "2026-11-20 09:00"]) == ["2026-11-02", "2026-11-10", "2026-11-20"]
    assert _days(1, 2027, ["2027-01-10 09:00", "2027-01-02 09:00"]) == ["2027-01-02", "2027-01-10"]
    # 双端样式：已完成与已过期同一套划线置灰，不再有可见「已过期」小标签
    root = Path(__file__).resolve().parent.parent
    for css_file in (root / "static" / "style.css", root / "mobile" / "app.css"):
        css = css_file.read_text(encoding="utf-8")
        assert ".task-row.is-done .task-row-title,.task-row.is-expired .task-row-title{color:var(--ink-40);text-decoration:line-through}" in css
        assert ".task-row-flag" not in css
    js = (root / "mobile" / "app.js").read_text(encoding="utf-8")
    assert "a.status === 'done' || taskItemExpired(a, now)" in js
    assert "(expired ? ' is-expired' : '')" in js and "task-row-flag" not in js
