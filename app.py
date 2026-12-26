"""TickPlan · AI 学习日程规划助手（Streamlit 入口）。"""
from __future__ import annotations

import html
from datetime import date, datetime, time, timedelta
from pathlib import Path
from urllib.parse import quote

import streamlit as st

import ai_service
import db
from config import Settings, get_settings, persist_env
from core import (
    AXIS_BASE_HOUR_PX, AXIS_MIN_BLOCK_GAP_PX, COURSE_DAY_LABELS, DAY_AXIS_END, DAY_AXIS_MINUTES,
    DAY_AXIS_START, KIND_LABELS, KINDS, LOAD_LABELS, PRIORITIES, PRIORITY_LABELS, STATUS_LABELS,
    COURSE_WEEK_MAX, SUBJECTS, TIMETABLE_MAX_PER_SECTION, WEEKDAYS, axis_geometry, axis_hour_px, build_calendar, clock_text, day_fill_pct,
    conflict_report_text, course_is_past, course_occurrences_by_date, course_state_key, course_subject, course_tone,
    course_task_conflicts, day_occupancy, filter_courses_for_week, find_slot_conflict,
    format_day_cn, format_deadline_cn, format_minutes, minute_of_day, normalize_courses, parse_datetime,
    regenerate_timetable, resize_timetable_section, rest_blocks_for, timetable_periods, week_days_for,
    slot_conflict_message, slot_overlaps, task_course_conflict_message, task_slot_message, task_slot_ok, task_time_label, tasks_to_csv, truncate,
    validate_slot, validate_task,
    week_info,
)

PAGES = (("home", "首页"), ("tasks", "日历"), ("courses", "课程"), ("settings", "设置"))
HORIZON_OPTIONS = {"未来 3 天": 3, "未来 5 天": 5, "未来 7 天": 7}
STATUS_REVERSE = {"待开始": "todo", "进行中": "doing", "已完成": "done"}
PRIORITY_REVERSE = {"高": "high", "中": "medium", "低": "low"}
CSS_PATH = Path(__file__).resolve().parent / "static" / "style.css"


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _clock_from_minute(minutes: int) -> time:
    m = max(0, min(24 * 60 - 1, int(minutes)))
    return time(m // 60, m % 60)


def _esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""))


def _qp(name: str, default: str = "") -> str:
    value = st.query_params.get(name, default)
    if isinstance(value, (list, tuple)):
        value = value[0] if value else default
    return str(value) if value is not None else default


def _open_page(page: str, **params: object) -> None:
    payload = {"page": page}
    payload.update({key: str(value) for key, value in params.items() if value is not None})
    st.query_params.from_dict(payload)


def _set_flash(kind: str, message: str) -> None:
    st.session_state["flash"] = {"kind": kind, "message": message}


def _alert(kind: str, message: str, extra_html: str = "") -> None:
    """所有提示框统一在页面中央显示。"""
    st.markdown(
        '<div class="modal-mask"><div class="modal-card alert-' + _esc(kind) + '">'
        '<button class="modal-close" type="button" onclick="this.parentNode.remove()">×</button>'
        '<div class="modal-body">' + _esc(message) + '</div>' + extra_html + '</div></div>',
        unsafe_allow_html=True,
    )


def _ai_mask(message: str) -> None:
    """AI 需要时间运算时显示全屏遮罩，运算结束前用户无法点击任何位置。"""
    st.markdown(
        '<div class="ai-mask"><div class="ai-mask-card"><span class="ai-spinner"></span>'
        '<p>' + _esc(message) + '</p></div></div>',
        unsafe_allow_html=True,
    )


def _conflict_modal(tasks: list[dict]) -> None:
    """课程优先：提示被挤掉的任务，并给出可复制的文本。"""
    if not tasks:
        return
    text = conflict_report_text(tasks)
    rows = "".join(f"<li>{_esc(line)}</li>" for line in text.splitlines())
    st.markdown(
        '<div class="modal-mask"><div class="modal-card alert-warning">'
        '<button class="modal-close" type="button" onclick="this.parentNode.remove()">×</button>'
        f'<div class="modal-body"><strong>课程优先：这 {len(tasks)} 个任务被上课时间占用，已移出日程</strong>'
        f'<ul class="conflict-list">{rows}</ul></div>'
        f'<textarea class="conflict-text" rows="{min(8, len(tasks) + 1)}" readonly>{_esc(text)}</textarea>'
        '</div></div>',
        unsafe_allow_html=True,
    )

def render_flash() -> None:
    flash = st.session_state.pop("flash", None)
    if flash:
        _alert(flash.get("kind", "info"), flash.get("message", ""))


# ---------------------------------------------------------------------------
# 通用渲染
# ---------------------------------------------------------------------------

def render_css() -> None:
    css = CSS_PATH.read_text(encoding="utf-8") if CSS_PATH.exists() else ""
    st.markdown("<style>" + css + "</style>", unsafe_allow_html=True)


def render_header(active: str) -> None:
    links = "".join(
        f'<a class="nav-link{" active" if key == active else ""}" href="?page={key}"'
        f'{" aria-current=\"page\"" if key == active else ""}>{label}</a>'
        for key, label in PAGES
    )
    st.markdown(
        '<header class="site-header"><a class="brand" href="?page=home">'
        '<span class="brand-mark" aria-hidden="true">'
        '<svg viewBox="0 0 192 192">'
        '<rect width="192" height="192" fill="#2f5bea"></rect>'
        '<rect x="28" y="42" width="136" height="124" fill="#f5f1e8"></rect>'
        '<path d="M136 166 164 138v28z" fill="#d9cfbc"></path>'
        '<rect x="28" y="42" width="136" height="38" fill="#e9a23b"></rect>'
        '<rect x="56" y="26" width="13" height="32" fill="#15171c"></rect>'
        '<rect x="123" y="26" width="13" height="32" fill="#15171c"></rect>'
        '<path d="M54 117 85 146 139 90" fill="none" stroke="#2f5bea" stroke-width="20" stroke-linecap="round" stroke-linejoin="round"></path>'
        '</svg></span>'
        '<span class="brand-text"><strong>TickPlan</strong><small>学习日程</small></span></a>'
        f'<nav class="top-nav" aria-label="主导航">{links}</nav></header>',
        unsafe_allow_html=True,
    )


def render_footer() -> None:
    st.markdown(
        '<footer class="site-footer"><span><strong>TickPlan</strong></span>'
        '<span>本地运行 · 数据保存在本机</span></footer>',
        unsafe_allow_html=True,
    )


def _page_head(eyebrow: str, title: str, subtitle: str = "") -> None:
    head = f'<span class="eyebrow">{_esc(eyebrow)}</span>' if eyebrow else ""
    sub = f"<p>{_esc(subtitle)}</p>" if subtitle else ""
    st.markdown(f'<div class="page-head">{head}<h1>{_esc(title)}</h1>{sub}</div>', unsafe_allow_html=True)


def _mini_title(text: str, hint: str = "") -> None:
    hint_html = f'<p class="hint" style="margin:0 0 12px">{_esc(hint)}</p>' if hint else ""
    st.markdown(f'<div class="mini-title">{_esc(text)}</div>{hint_html}', unsafe_allow_html=True)


def _empty_state(title: str, text_html: str) -> None:
    st.markdown(
        '<div class="empty-state"><span class="empty-icon" aria-hidden="true">'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round">'
        '<rect x="4" y="5.5" width="16" height="14.5"></rect><path d="M4 10h16M8 13.5h8"></path></svg></span>'
        f'<h3>{_esc(title)}</h3><p>{text_html}</p></div>',
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# 任务与计划片段
# ---------------------------------------------------------------------------

def _task_card_html(task: dict, now: datetime) -> str:
    status = str(task.get("status") or "todo")
    priority = str(task.get("priority") or "medium")
    deadline_dt = parse_datetime(task.get("deadline"))
    overdue = status != "done" and deadline_dt is not None and deadline_dt < now
    badges = (
        f'<span class="badge badge-{priority}">优先级 {PRIORITY_LABELS.get(priority, "中")}</span>'
        f'<span class="badge badge-{status}">{STATUS_LABELS.get(status, status)}</span>'
        f'<span class="chip chip-subject">{_esc(task.get("subject", ""))}</span>'
        f'<span class="task-id">#{int(task.get("id") or 0):02d}</span>'
    )
    deadline_text = _esc(format_deadline_cn(task.get("deadline"), now))
    if overdue:
        deadline_text += ' · <span class="overdue">已过期</span>'
    notes = str(task.get("notes") or "").strip()
    note_html = f'<p class="task-note">{_esc(truncate(notes, 120))}</p>' if notes else ""
    return (
        f'<article class="task-card{" is-done" if status == "done" else ""}">'
        f'<div class="task-head">{badges}</div>'
        f'<div class="task-title">{_esc(task.get("title", ""))}</div>'
        f'<div class="task-meta"><span>截止 · {deadline_text}</span>'
        f'<span>预计 · {_esc(format_minutes(task.get("minutes")))}</span>'
        f'<span>{_esc(KIND_LABELS.get(str(task.get("kind")), ""))}</span></div>'
        f'{note_html}</article>'
    )


def _subject_tone(subject: object) -> int:
    """任务科目 → 0..6 配色索引（高等数学、大学英语、程序设计、专业课、通识课、考试冲刺、其他）。"""
    text = str(subject or "").strip()
    try:
        return max(0, min(len(SUBJECTS) - 1, list(SUBJECTS).index(text)))
    except ValueError:
        return max(0, len(SUBJECTS) - 1)


def _course_axis_blocks(items: list[dict], states: dict[str, dict[str, str]] | None = None,
                         now: datetime | None = None) -> list[dict]:
    """课程 → 与任务同构的时间轴块（保留 is_course 与 course_key）。

    课程不需要手动点击完成：过了下课时间就自动视为「已完成」（显示为灰色），未到时间即为待上课。
    """
    states = states or {}
    now = now or datetime.now()
    out: list[dict] = []
    for c in items or []:
        item = dict(c)
        item.setdefault("date", "")
        item.setdefault("title", item.get("name", ""))
        key = course_state_key(item)
        state = states.get(key) or {}
        title = str(item.get("title") or "课程")
        day_text = str(item.get("date") or "")
        end_text = str(item.get("end") or "")
        end_dt = parse_datetime(f"{day_text} {end_text}".strip())
        finished = bool(end_dt and end_dt <= now)
        status = "done" if finished else "todo"
        priority = str(state.get("priority") or "medium")
        out.append({
            "id": 0, "task_id": 0, "date": day_text,
            "title": title, "subject": course_subject(title),
            "start": str(item.get("start") or ""), "end": end_text,
            "status": status,
            "priority": priority if priority in ("high", "medium", "low") else "medium",
            "is_course": True, "room": str(item.get("room") or ""), "course_key": key,
        })
    return out


def _course_calendar_items(course_map: dict[str, list[dict]]) -> list[dict]:
    """课程时间轴块 → 与任务同构的日历条目（deadline=日期+下课时间、minutes=课程时长），计入日历统计。"""
    out: list[dict] = []
    for day, blocks in (course_map or {}).items():
        for b in blocks or []:
            s, e = minute_of_day(b.get("start")), minute_of_day(b.get("end"))
            if s is None or e is None or e <= s:
                continue
            item = dict(b)
            item["deadline"] = f"{day} {b.get('end', '')}".strip()
            item["date"] = day
            item["minutes"] = e - s
            out.append(item)
    return out


def _course_axis_map(start_day: date, end_day: date) -> dict[str, list[dict]]:
    """当前学期在 [start_day, end_day] 内实际要上的课 → {date: [任务同构时间轴块]}（按周次 / 单双周过滤）。"""
    try:
        current = db.get_current_semester()
        raw = course_occurrences_by_date(db.list_courses(current["id"]), current.get("start_date"), start_day, end_day)
        states = db.get_course_states()
    except Exception:
        return {}
    return {day.isoformat(): _course_axis_blocks(items, states, datetime.now()) for day, items in raw.items()}


def _day_axis_html(day: str, blocks: list[dict], now: datetime, empty_note: str = "",
                   show_state: bool = False) -> str:
    """一天固定 06:00–23:00 的时间轴：块按起止分钟定位；块挤在一起时自动拉长每小时高度避免重叠。"""
    first_hour, last_hour = DAY_AXIS_START // 60, DAY_AXIS_END // 60

    clean = sorted((b for b in blocks or [] if str(b.get("date")) == day),
                   key=lambda b: (minute_of_day(b.get("start")) or 0, int(b.get("id") or b.get("task_id") or 0)))
    placements: list[tuple[dict, int | None, tuple[float, float]]] = []
    for block in clean:
        start, end = minute_of_day(block.get("start")), minute_of_day(block.get("end"))
        geo = axis_geometry(start, end)
        if geo is not None:
            placements.append((block, start, geo))
    hour_px = axis_hour_px([geo for _b, _s, geo in placements],
                           base_hour_px=AXIS_BASE_HOUR_PX, min_gap_px=AXIS_MIN_BLOCK_GAP_PX)
    hours = "".join(f'<div class="dt-hour"><span>{h:02d}:00</span></div>' for h in range(first_hour, last_hour))
    hours += f'<div class="dt-hour dt-hour-end"><span>{last_hour:02d}:00</span></div>'
    parts = [
        f'<div class="dt" role="list" style="--dt-hour:{hour_px}px" data-hour-px="{hour_px}" '
        f'aria-label="{_esc(format_day_cn(day, now))} 时间轴 {first_hour:02d}:00–{last_hour:02d}:00">',
        f'<div class="dt-hours" aria-hidden="true">{hours}</div>',
        '<div class="dt-track">',
    ]
    if not placements:
        parts.append(f'<div class="dt-empty">{empty_note or "这一天还没有安排"}</div>')
    for block, start, geo in placements:
        top, height = geo
        # 完全在 23:00 之后的块：贴住时间轴底端（bottom:0），避免固定 min-height 把块顶出轨道
        style = "bottom:0" if (start is not None and start >= DAY_AXIS_END) else f"top:{min(top, 99.0):.3f}%;height:{height:.3f}%"
        title = str(block.get("title") or "")
        status = str(block.get("status") or "todo")
        priority = str(block.get("priority") or "medium")
        is_course = bool(block.get("is_course"))
        subject = str(block.get("subject") or (course_subject(title) if is_course else "")).strip()
        done = status == "done"
        tid = int(block.get("id") or block.get("task_id") or 0)
        deadline_dt = parse_datetime(block.get("deadline"))
        expired = bool((not done) and (not is_course) and deadline_dt and deadline_dt < now)
        tip = f'{block.get("start")}–{block.get("end")} {title}'.strip()
        if expired:
            tip += " · 已过期未完成"
        if is_course and block.get("room"):
            tip += f" · {block.get('room')}"
        markers = ""
        if show_state and not is_course:
            # 课程不提供「点击完成」；只有任务可以标记完成 / 选择重要程度
            plabel = _esc(PRIORITY_LABELS.get(priority, "中"))
            aria = (f"已完成 · 重要程度{plabel}（点击选择重要程度）" if done
                    else f"标记为已完成 · 重要程度{plabel}（点击选择重要程度）")
            if tid:
                markers += (f'<a class="dt-status p-{_esc(priority)}" href="?page=home&amp;priopick={tid}" target="_self" role="button" '
                            f'aria-label="{aria}" title="{aria}">{"✓" if done else ""}</a>')
            else:
                markers += f'<span class="dt-status p-{_esc(priority)}" aria-hidden="true">{"✓" if done else ""}</span>'
        tone_cls = f" subj-{_subject_tone(subject)}" if subject else ""
        is_rest = bool(block.get("is_rest"))
        cls = ("dt-block" + (" is-rest" if is_rest else "") + (" is-course" if is_course else "")
               + tone_cls + (" is-done" if done and show_state else "") + (" is-expired" if expired else ""))
        hint = '<span class="dt-course-mark" aria-hidden="true">课</span>' if is_course else ''
        resched = ""
        if not is_course and tid and show_state:
            resched = (f'<a class="dt-resched" href="?page=home&amp;resched={tid}" target="_self" '
                       f'role="button" title="重新安排时间">重排</a>')
        parts.append(
            f'<div class="{cls}" role="listitem" '
            f'style="{style}" title="{_esc(tip)}">'
            f'<span class="dt-block-time">{_esc(block.get("start"))}–{_esc(block.get("end"))}</span>'
            f'{markers}{hint}'
            f'<span class="dt-block-title">{_esc(title)}</span>{resched}</div>'
        )
    parts.append("</div></div>")
    return "".join(parts)


def _today_task_blocks(tasks: list[dict], plan: dict | None = None, now: datetime | None = None) -> list[dict]:
    """首页今日时间轴的块：只取今天到期的任务，按任务自身的时间段（或按截止时间倒推）定位。

    首页不展示生成的学习计划块，也不显示休息块：只显示当日所有任务及它们的时间段。
    """
    now = now or datetime.now()
    today = now.date()
    today_iso = today.isoformat()
    out: list[dict] = []
    for task in tasks or []:
        deadline = parse_datetime(task.get("deadline"))
        if deadline is None or deadline.date() != today:
            continue
        tid = int(task.get("id") or 0)
        start = minute_of_day(task.get("start"))
        end = minute_of_day(task.get("end"))
        if start is None or end is None or end <= start:
            end = deadline.hour * 60 + deadline.minute
            duration = max(10, int(task.get("minutes") or 0))
            start = max(0, end - duration)
            if end <= start:
                end = min(1440, start + 10)
        out.append({
            "id": tid, "task_id": tid, "date": today_iso,
            "title": str(task.get("title") or ""),
            "start": clock_text(start), "end": clock_text(end),
            "status": str(task.get("status") or "todo"),
            "priority": str(task.get("priority") or "medium"),
            "deadline": str(task.get("deadline") or ""),
        })
    out.sort(key=lambda b: (minute_of_day(b["start"]) or 0, int(b["id"] or 0)))
    return out

def _date_heading(day: date, today: date) -> str:
    text = f"{day.month}月{day.day}日 {WEEKDAYS[day.weekday()]}"
    return text + (" · 今天" if day == today else "")


def _month_task_list_html(tasks: list[dict], year: int, month: int, now: datetime,
                           course_blocks: dict[str, list[dict]] | None = None) -> str:
    """日历页下方：与任务同一套逻辑列出当月条目（课程作为任务计划同步，保留「课」提示）。"""
    items_all: list[dict] = list(tasks or [])
    for day_key, blocks in (course_blocks or {}).items():
        for b in blocks or []:
            if not isinstance(b, dict):
                continue
            s, e = minute_of_day(b.get("start")), minute_of_day(b.get("end"))
            if s is None or e is None or e <= s:
                continue
            item = dict(b)
            item.setdefault("is_course", True)
            if not item.get("title"):
                item["title"] = item.get("name") or "课程"
            if not item.get("deadline"):
                item["deadline"] = f"{b.get('date') or str(day_key)[:10]} {b.get('end', '')}".strip()
            item["minutes"] = int(item.get("minutes") or (e - s))
            items_all.append(item)
    groups: dict[date, list[dict]] = {}
    for task in items_all:
        deadline = parse_datetime(task.get("deadline"))
        if deadline is not None and deadline.year == year and deadline.month == month:
            groups.setdefault(deadline.date(), []).append(task)
    if not groups:
        return '<p class="hint month-empty">本月还没有任务或课程记录。</p>'
    today = now.date()
    out: list[str] = ['<div class="month-list">']
    # 日期分组顺序：先显示今天～当月最后一天，再显示当月第一天～昨天（过了今天即移到后面）；
    # 查看整月都在今天之前 / 之后的月份时，该月内仍按日期升序。
    for day in sorted(groups, key=lambda d: (0 if d >= today else 1, d)):
        items = groups[day]

        def _key(task: dict) -> tuple[int, int, int]:
            deadline = parse_datetime(task.get("deadline")) or now
            is_course = bool(task.get("is_course"))
            done = task.get("status") == "done" or (is_course and deadline < now)
            expired = (not done) and (not is_course) and deadline < now
            return (1 if (done or expired) else 0,
                    deadline.hour * 60 + deadline.minute, int(task.get("id") or 0))

        items = sorted(items, key=_key)
        minutes = sum(int(t.get("minutes") or 0) for t in items)
        rows: list[str] = []
        for task in items:
            deadline = parse_datetime(task.get("deadline")) or now
            is_course = bool(task.get("is_course"))
            # 课程：过了下课时间自动视为已完成（灰色），不需要手动点击完成
            done = task.get("status") == "done" or (is_course and deadline < now)
            # 红色警告只给「到期未完成」的任务
            expired = (not done) and (not is_course) and deadline < now
            mark = "✓" if done else ""
            state_label = "已完成" if done else ("已过期" if expired else "未完成")
            row_state = " is-done" if done else (" is-expired" if expired else "")
            room = f' · {task.get("room")}' if is_course and task.get("room") else ""
            if is_course:
                title_html = f'<span class="task-row-course" aria-hidden="true">课</span>{_esc(task.get("title", ""))}{_esc(room)}'
                row_cls = "task-row is-course" + row_state
            else:
                title_html = _esc(task.get("title", ""))
                row_cls = "task-row" + row_state
            rows.append(
                f'<div class="{row_cls}">'
                f'<span class="task-row-time">{_esc(task_time_label(task, deadline))}</span>'
                f'<span class="task-row-title">{title_html}</span>'
                f'<span class="task-row-state" aria-label="{state_label}">{mark}</span></div>'
            )
        out.append(
            f'<div class="month-day" id="day-{day.isoformat()}">'
            f'<div class="month-day-head"><h3>{_esc(_date_heading(day, today))}</h3>'
            f'<span class="month-day-meta">{len(items)} 项 · {_esc(format_minutes(minutes))}</span></div>'
            + "".join(rows) + "</div>"
        )
    out.append("</div>")
    return "".join(out)


def _plan_blocks_html(blocks: list[dict], now: datetime, course_blocks: dict[str, list[dict]] | None = None) -> str:
    if not blocks:
        return '<p class="hint">计划里还没有时间块。</p>'
    groups: dict[str, list[dict]] = {}
    for block in blocks:
        groups.setdefault(str(block.get("date") or ""), []).append(block)
    course_blocks = course_blocks or {}
    # 课程按课程表的日期同步：即使某天没有学习块，只要有课也按课程表显示；有学习块的天同样附带当天课程
    days = sorted(set(groups) | {d for d, items in course_blocks.items() if items})
    out: list[str] = []
    for day in days:
        merged = list(groups.get(day, [])) + list(course_blocks.get(day) or [])
        out.append(
            f'<div class="plan-day"><div class="plan-day-head">{_esc(format_day_cn(day, now))}</div>'
            f'{_day_axis_html(day, merged, now)}</div>'
        )
    return "".join(out)


def _plan_course_map(plan: dict, now: datetime) -> dict[str, list[dict]]:
    """排程页课程时间：按排程生成的日期范围（created_at + horizon_days，并覆盖学习块实际日期）展开课程表。"""
    blocks = plan.get("blocks") or []
    block_days: list[date] = []
    for b in blocks:
        try:
            block_days.append(date.fromisoformat(str(b.get("date") or "")[:10]))
        except ValueError:
            continue
    created = parse_datetime(plan.get("created_at") or "") or now
    try:
        horizon = max(1, int(plan.get("horizon_days") or 7))
    except (TypeError, ValueError):
        horizon = 7
    start_day = created.date()
    end_day = start_day + timedelta(days=horizon - 1)
    if block_days:
        start_day = min(start_day, min(block_days))
        end_day = max(end_day, max(block_days))
    return _course_axis_map(start_day, end_day)


def _plan_banner(plan: dict) -> str:
    mode = str(plan.get("mode") or "rule")
    created = str(plan.get("created_at") or "")[5:16]
    blocks = plan.get("blocks") or []
    total = sum(int(b.get("minutes") or 0) for b in blocks)
    label = "AI 排程" if mode == "ai" else "规则排程"
    mark = "AI" if mode == "ai" else "规"
    cls = "ai" if mode == "ai" else "rule"
    note = str(plan.get("summary") or "").strip() if mode != "ai" else ""
    body = f"生成于 {_esc(created)}" + (f" · {_esc(note)}" if note else "")
    return (
        f'<div class="mode-banner {cls}"><span class="mode-mark">{mark}</span><div>'
        f'<strong>{label} · {len(blocks)} 个学习块 · 共 {_esc(format_minutes(total))}</strong>'
        f'<span class="body">{body}</span></div></div>'
    )


# ---------------------------------------------------------------------------
# 首页
# ---------------------------------------------------------------------------

def _render_task_actions(task: dict) -> None:
    status = str(task.get("status") or "todo")
    actions: list[tuple[str, str]] = []
    if status == "todo":
        actions.append(("开始", "doing"))
    if status in ("todo", "doing"):
        actions.append(("标记完成", "done"))
    if status == "done":
        actions.append(("恢复待开始", "todo"))
    actions.append(("删除", "delete"))
    cols = st.columns([1.1, 1.3, 1.6, 4.2])
    for col, (label, target) in zip(cols, actions):
        with col:
            if st.button(label, key=f"act_{target}_{task['id']}", width="stretch" if target != "delete" else "content"):
                title = task.get("title", "")
                if target == "delete":
                    db.delete_task(int(task["id"]))
                    _set_flash("info", f"已删除任务「{title}」。")
                elif target == "done":
                    db.set_task_status(int(task["id"]), "done")
                    _set_flash("success", f"「{title}」已标记完成。")
                elif target == "doing":
                    db.set_task_status(int(task["id"]), "doing")
                    _set_flash("info", f"「{title}」已开始，切换到进行中。")
                else:
                    db.set_task_status(int(task["id"]), "todo")
                    _set_flash("info", f"「{title}」已恢复为待开始。")
                st.rerun()


def render_home(settings: Settings) -> None:
    """首页：今天 06:00–23:00 的时间轴（任务 + 休息 + 课程）。"""
    prio_id = _qp("prio", "")
    if prio_id.isdigit():
        task = db.get_task(int(prio_id))
        if task:
            order = ["high", "medium", "low"]
            current = str(task.get("priority") or "medium")
            target = order[(order.index(current) + 1) % 3] if current in order else "medium"
            db.set_task_priority(int(prio_id), target)
            label = {"high": "高", "medium": "中", "low": "低"}.get(target, target)
            _set_flash("success", f"「{task.get('title', '')}」重要程度改为{label}。")
        _open_page("home")
        st.rerun()
    prio_pick = _qp("priopick", "")
    if prio_pick.isdigit():
        target_task = db.get_task(int(prio_pick))
        if target_task:
            @st.dialog("选择重要程度", width="small")
            def _prio_dialog(tid: int = int(prio_pick), tsk: dict = target_task) -> None:
                labels = ["高", "中", "低"]
                current = {"high": "高", "medium": "中", "low": "低"}.get(str(tsk.get("priority") or "medium"), "中")
                choice = st.radio("重要程度", labels, index=labels.index(current), key=f"prio_radio_{tid}")
                if st.button("保存", type="primary", width="stretch", key=f"prio_save_{tid}"):
                    db.set_task_priority(tid, {"高": "high", "中": "medium", "低": "low"}[choice])
                    _set_flash("success", f"「{tsk.get('title', '')}」重要程度已改为{choice}。")
                    st.rerun()
            _prio_dialog()
        else:
            _open_page("home")
            st.rerun()
    resched_id = _qp("resched", "")
    if resched_id.isdigit():
        target_task = db.get_task(int(resched_id))
        if target_task:
            @st.dialog("重新安排时间", width="small")
            def _resched_dialog(tid: int = int(resched_id), tsk: dict = target_task) -> None:
                dl = parse_datetime(tsk.get("deadline")) or now
                slots = db.list_slots()
                day_value = st.date_input("日期", value=dl.date(), key=f"rs_date_{tid}")
                c1, c2 = st.columns(2)
                with c1:
                    start_t = st.time_input("开始", value=_clock_from_minute(minute_of_day(tsk.get("start")) or (dl.hour * 60)),
                                            key=f"rs_s_{tid}")
                with c2:
                    end_t = st.time_input("结束", value=_clock_from_minute(minute_of_day(tsk.get("end")) or (dl.hour * 60 + dl.minute)),
                                          key=f"rs_e_{tid}")
                if st.button("保存新时间", type="primary", width="stretch", key=f"rs_save_{tid}"):
                    s_min = start_t.hour * 60 + start_t.minute
                    e_min = end_t.hour * 60 + end_t.minute
                    if e_min <= s_min:
                        _set_flash("warning", "结束时间需要晚于开始时间。")
                    else:
                        note = task_slot_message(day_value.isoformat(), start_t.strftime("%H:%M"), end_t.strftime("%H:%M"), slots)
                        course_note = ""
                        if not note:
                            sem_now = db.get_current_semester()
                            course_note = task_course_conflict_message(
                                db.list_courses(sem_now["id"]),
                                {"start": start_t.strftime("%H:%M"), "end": end_t.strftime("%H:%M"),
                                 "deadline": datetime.combine(day_value, end_t).strftime("%Y-%m-%d %H:%M:%S")},
                                sem_now["start_date"])
                        if note or course_note:
                            _set_flash("warning", note or course_note)
                        else:
                            db.update_task(tid, {
                                "start": start_t.strftime("%H:%M"), "end": end_t.strftime("%H:%M"),
                                "deadline": datetime.combine(day_value, end_t).strftime("%Y-%m-%d %H:%M:%S"),
                                "minutes": max(10, e_min - s_min),
                            })
                            _set_flash("success", f"「{tsk.get('title', '')}」已重新安排到 "
                                                  f"{day_value.month}月{day_value.day}日 {start_t.strftime('%H:%M')}–{end_t.strftime('%H:%M')}。")
                    st.rerun()
            _resched_dialog()
        else:
            _open_page("home")
            st.rerun()
    toggle = _qp("toggle", "")
    if toggle.isdigit():
        task = db.get_task(int(toggle))
        if task:
            target = "todo" if str(task.get("status")) == "done" else "done"
            db.set_task_status(int(toggle), target)
            _set_flash("success", f"「{task.get('title', '')}」{'已恢复为待开始' if target == 'todo' else '已标记完成'}。")
        _open_page("home")
        st.rerun()
    now = datetime.now()
    plan = db.get_latest_plan()
    today_text = now.date().isoformat()
    blocks = (_today_task_blocks(db.list_tasks(), plan, now)
              + _course_axis_map(now.date(), now.date()).get(today_text, []))
    note = '今天没有到期任务 · <a class="text-link" href="?page=tasks&amp;new=1">添加任务</a>' if not blocks else ""
    st.markdown(
        f'<div class="home-top"><h1>{now.month}月{now.day}日 {WEEKDAYS[now.weekday()]}</h1></div>',
        unsafe_allow_html=True,
    )
    st.markdown(_day_axis_html(today_text, blocks, now, note, show_state=True), unsafe_allow_html=True)

def _save_drafts(drafts: list[dict], now: datetime, default_deadline: datetime | None = None):
    """把草稿列表逐条校验（含计划时间段冲突）并写入数据库；返回 (cleaned_list, error_lines, first_day)。"""
    default_dl = default_deadline or (now + timedelta(days=1)).replace(hour=22, minute=0)
    cleaned_list: list[dict] = []
    error_lines: list[str] = []
    for idx, draft in enumerate(drafts):
        dl = parse_datetime(draft.get("deadline")) if draft else None
        if dl is None or dl <= now:
            dl = default_dl
        cleaned, errors = validate_task({
            "title": draft.get("title", ""),
            "subject": draft.get("subject") if draft.get("subject") in SUBJECTS else SUBJECTS[0],
            "kind": draft.get("kind") if draft.get("kind") in KINDS else "homework",
            "priority": draft.get("priority") if draft.get("priority") in PRIORITIES else "medium",
            "minutes": draft.get("minutes") or 60,
            "deadline": dl,
            "notes": "",
            "start": draft.get("start") or "",
            "end": draft.get("end") or "",
        }, now=now)
        if errors:
            prefix = f"任务 {idx + 1}：" if len(drafts) > 1 else ""
            error_lines.extend(prefix + message for message in errors.values())
        else:
            cleaned_list.append(cleaned)
    if error_lines:
        return [], error_lines, ""
    slots = db.list_slots()
    for c in cleaned_list:
        note = task_slot_message(c["deadline"][:10], c.get("start"), c.get("end"), slots)
        if note:
            error_lines.append(note)
    if not error_lines:
        current_sem = db.get_current_semester()
        courses = db.list_courses(current_sem["id"])
        for i, c in enumerate(cleaned_list):
            course_note = task_course_conflict_message(courses, c, current_sem["start_date"])
            if course_note:
                prefix = f"任务 {i + 1}：" if len(cleaned_list) > 1 else ""
                error_lines.append(prefix + course_note)
    for i, c in enumerate(cleaned_list):
        conflict = find_slot_conflict(c, [], cleaned_list[:i])
        if conflict:
            prefix = f"任务 {i + 1}：" if len(cleaned_list) > 1 else ""
            error_lines.append(prefix + slot_conflict_message(c["deadline"][:10], conflict))
    if not error_lines:
        for c in cleaned_list:
            conflict = find_slot_conflict(c, db.list_tasks())
            if conflict:
                error_lines.append(slot_conflict_message(c["deadline"][:10], conflict))
    if error_lines:
        return [], error_lines, ""
    for cleaned in cleaned_list:
        db.add_task(cleaned)
    first_day = min(c["deadline"][:10] for c in cleaned_list)
    return cleaned_list, [], first_day


def _render_draft_form(settings: Settings, now: datetime) -> None:
    """添加任务：只填日期、时间段与内容；保存或收起后清空已填内容。"""
    stored = st.session_state.get("task_drafts") or []
    drafts = stored if stored else [{}]
    nonce = int(st.session_state.get("draft_nonce", 0))
    default_dl = (now + timedelta(days=1)).replace(hour=22, minute=0)
    slots = db.list_slots()
    current_sem = db.get_current_semester()
    courses = db.list_courses(current_sem["id"])
    semester_start = current_sem["start_date"]
    label = f"保存全部（{len(drafts)} 条）" if len(drafts) > 1 else "保存任务"

    with st.form("task_form", border=False, clear_on_submit=True):
        for idx, draft in enumerate(drafts):
            if len(drafts) > 1:
                st.markdown(f'<div class="draft-sep">任务 {idx + 1}</div>', unsafe_allow_html=True)
            dl = parse_datetime(draft.get("deadline")) if draft else None
            if dl is None or dl <= now:
                dl = default_dl
            st.text_input("任务内容 *", key=f"tf_title_{nonce}_{idx}", max_chars=40,
                          value=str(draft.get("title") or ""),
                          placeholder="例如：高数第三章习题（3.1–3.4）")
            c1, c2, c3 = st.columns([1, 1, 1], vertical_alignment="bottom")
            with c1:
                st.date_input("日期 *", value=dl.date(), key=f"tf_date_{nonce}_{idx}")
            with c2:
                st.time_input("时间段（开始）", value=time(0, 0), key=f"tf_start_{nonce}_{idx}", step=300)
            with c3:
                st.time_input("时间段（结束）", value=time(0, 0), key=f"tf_end_{nonce}_{idx}", step=300)
        b1, b2 = st.columns([1, 1.2])
        with b1:
            submitted = st.form_submit_button(label, type="primary", width="stretch")
        with b2:
            cancelled = st.form_submit_button("收起并清空", width="stretch")

    if cancelled:
        st.session_state.pop("task_drafts", None)
        st.session_state["draft_nonce"] = nonce + 1
        st.session_state["new_task_open"] = False
        _set_flash("info", "已清空刚才填写的内容。")
        st.rerun()

    if submitted:
        cleaned_list, error_lines = [], []
        for idx in range(len(drafts)):
            title = str(st.session_state.get(f"tf_title_{nonce}_{idx}", "") or "").strip()
            dl_date = st.session_state.get(f"tf_date_{nonce}_{idx}", default_dl.date())
            ps_val = st.session_state.get(f"tf_start_{nonce}_{idx}")
            pe_val = st.session_state.get(f"tf_end_{nonce}_{idx}")
            if not title:
                error_lines.append(f"任务 {idx + 1}：请填写任务内容。")
                continue
            start_text = ps_val.strftime("%H:%M") if ps_val else "00:00"
            end_text = pe_val.strftime("%H:%M") if pe_val else "00:00"
            s_min, e_min = minute_of_day(start_text), minute_of_day(end_text)
            if s_min is None or e_min is None or e_min <= s_min:
                error_lines.append(f"任务 {idx + 1}：请选择有效的时间段（开始早于结束）。")
                continue
            day_text = dl_date.isoformat()
            slot_note = task_slot_message(day_text, start_text, end_text, slots)
            if slot_note:
                error_lines.append(f"任务 {idx + 1}：{slot_note}")
                continue
            course_note = task_course_conflict_message(
                courses, {"start": start_text, "end": end_text,
                          "deadline": datetime.combine(dl_date, pe_val or default_dl.time()).strftime("%Y-%m-%d %H:%M:%S")},
                semester_start)
            if course_note:
                error_lines.append(f"任务 {idx + 1}：{course_note}")
                continue
            cleaned, errors = validate_task({
                "title": title,
                "subject": SUBJECTS[0],
                "kind": "homework",
                "priority": "medium",
                "minutes": max(10, e_min - s_min),
                "deadline": datetime.combine(dl_date, pe_val or default_dl.time()),
                "notes": "",
                "start": start_text,
                "end": end_text,
            }, now=now)
            if errors:
                error_lines.extend(f"任务 {idx + 1}：{message}" for message in errors.values())
            else:
                cleaned_list.append(cleaned)
        for i, c in enumerate(cleaned_list):
            conflict = find_slot_conflict(c, [], cleaned_list[:i])
            if conflict:
                error_lines.append(f"任务 {i + 1}：{slot_conflict_message(c['deadline'][:10], conflict)}")
        if not error_lines:
            for c in cleaned_list:
                conflict = find_slot_conflict(c, db.list_tasks())
                if conflict:
                    error_lines.append(slot_conflict_message(c["deadline"][:10], conflict))
        if error_lines:
            items = "".join(f"<li>{_esc(message)}</li>" for message in error_lines)
            st.markdown(f'<div class="form-error"><strong>请修正以下问题：</strong><ul>{items}</ul></div>', unsafe_allow_html=True)
        else:
            for cleaned in cleaned_list:
                db.add_task(cleaned)
            st.session_state.pop("task_drafts", None)
            st.session_state.pop("task_draft", None)
            st.session_state["draft_nonce"] = nonce + 1
            first_day = min(c["deadline"][:10] for c in cleaned_list)
            message = (f"已添加任务「{cleaned_list[0]['title']}」" if len(cleaned_list) == 1
                       else f"已添加 {len(cleaned_list)} 条任务")
            _set_flash("success", message + f"，已在日历中定位到 {format_day_cn(first_day)}。")
            _open_page("tasks", ym=first_day[:7], d=first_day)
            st.rerun()

def _render_breakdown(now: datetime, show_title: bool = True) -> None:
    if show_title:
        _mini_title("AI 拆解大任务")
    with st.form("breakdown_form", border=False):
        c1, c2, c3 = st.columns([2.2, 1.3, 1.2])
        with c1:
            goal = st.text_input("大任务", key="bd_goal", placeholder="例如：复习高数第三章")
        with c2:
            subject = st.selectbox("科目", SUBJECTS, key="bd_subject")
        with c3:
            kind = st.selectbox("类型", KINDS, key="bd_kind", format_func=lambda k: KIND_LABELS.get(k, k))
        c4, c5, c6 = st.columns([1.1, 1.2, 1.2])
        with c4:
            minutes = st.number_input("总时长（分钟）", min_value=30, max_value=480, step=10, value=90, key="bd_minutes")
        with c5:
            deadline_date = st.date_input("截止日期", value=(now + timedelta(days=1)).date(), key="bd_date")
        with c6:
            deadline_time = st.time_input("截止时间", value=time(22, 0), key="bd_time")
        go = st.form_submit_button("AI 拆解", width="stretch")

    if go:
        goal_text = str(st.session_state.get("bd_goal") or "").strip()
        if len(goal_text) < 2:
            _set_flash("warning", "请先写下要拆解的大任务（至少 2 个字）。")
        else:
            with st.spinner("正在拆解…"):
                result = ai_service.ai_breakdown_task(goal_text, int(minutes), kind)
            nonce = int(st.session_state.get("bd_nonce", 0)) + 1
            st.session_state["bd_nonce"] = nonce
            st.session_state["breakdown"] = {
                "nonce": nonce, "goal": goal_text, "subject": subject,
                "kind": kind,
                "minutes": int(minutes),
                "deadline": datetime.combine(deadline_date, deadline_time).strftime("%Y-%m-%d %H:%M"),
                "mode": result.get("mode"), "subtasks": result.get("subtasks", []),
                "message": result.get("fallback_message", ""),
            }
            _set_flash("success" if result.get("mode") == "ai" else "info",
                       "AI 已拆解完成，请勾选要加入的子任务。"
                       if result.get("mode") == "ai"
                       else f"{result.get('fallback_message') or '未配置 Key'} 已用模板拆解，请勾选要加入的子任务。")
        st.rerun()

    breakdown = st.session_state.get("breakdown")
    if not breakdown:
        return
    subtasks = breakdown.get("subtasks") or []
    labels = [f"{s['title']}（{s['minutes']} 分钟）" for s in subtasks]
    picked = st.multiselect("选择要加入的子任务", labels, default=labels, key=f"bd_pick_{breakdown['nonce']}")
    c1, c2 = st.columns([1.4, 4])
    with c1:
        add_clicked = st.button("加入任务清单", type="primary", key=f"bd_add_{breakdown['nonce']}", width="stretch")
    with c2:
        if st.button("取消拆解", key=f"bd_cancel_{breakdown['nonce']}"):
            st.session_state.pop("breakdown", None)
            st.rerun()
    if add_clicked:
        chosen = [s for s, label in zip(subtasks, labels) if label in picked]
        if not chosen:
            _set_flash("warning", "请至少勾选一个子任务。")
        else:
            for sub in chosen:
                title = truncate(f"{breakdown['goal']}：{sub['title']}", 40)
                db.add_task({
                    "title": title, "subject": breakdown["subject"], "kind": breakdown["kind"],
                    "priority": "medium", "minutes": int(sub["minutes"]),
                    "deadline": breakdown["deadline"], "status": "todo",
                    "notes": f"拆自「{truncate(breakdown['goal'], 30)}」",
                })
            st.session_state.pop("breakdown", None)
            _set_flash("success", f"已把 {len(chosen)} 个子任务加入任务清单。")
        st.rerun()


def _cal_cell_html(cell: dict, course_minutes: int = 0) -> str:
    classes = ["cal-cell"]
    if not cell["in_month"]:
        classes.append("is-out")
    if cell.get("is_today"):
        classes.append("is-today")
    href = f'#day-{cell["date"]}'
    parts = [
        f'<a class="{" ".join(classes)}" href="{href}" aria-label="{_esc(cell["date"])}">',
        f'<span class="cal-day">{cell["day"]}</span>',
    ]
    if cell["in_month"]:
        # cell["minutes"] 已含课程条目（课程按日历项计入），故任务时长需先扣除课程部分，
        # 否则课程会被重复计入总时长，红/绿弧长度偏大。
        total_in_cell = int(cell.get("minutes") or 0)
        course_min = max(0, int(course_minutes or 0))
        minutes = max(0, total_in_cell - course_min)
        if minutes or course_min:
            occ = day_occupancy(minutes, course_min)
            total_pct = int(occ["total_pct"])
            course_pct = int(occ["course_pct"])
            level = "busy" if occ["busy"] else "free"
            tip_bits = [f"任务 {format_minutes(minutes)}"]
            if course_min:
                tip_bits.append(f"课程 {format_minutes(course_min)}")
            tip_bits.append(f"占时间轴 {total_pct}%")
            tip = _esc(" · ".join(tip_bits))
            # 底色：灰色整环；有任务才画红/绿总占比段
            # 课程段（蓝）从同一起点起画，且最后绘制：始终是圆环的头一段，不会跑到中间或末尾
            fill_arc = ""
            if minutes:
                fill_arc = (f'<circle class="cal-ring-fill" cx="10" cy="10" r="7.5" pathLength="100" '
                            f'stroke-dasharray="{total_pct} 100" transform="rotate(-90 10 10)"></circle>')
            course_arc = ""
            if course_pct:
                course_arc = (f'<circle class="cal-ring-course" cx="10" cy="10" r="7.5" pathLength="100" '
                              f'stroke-dasharray="{course_pct} 100" transform="rotate(-90 10 10)"></circle>')
            parts.append(
                f'<span class="cal-ring is-{level}" title="{tip}" aria-label="{tip}" role="img">'
                '<svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">'
                '<circle class="cal-ring-track" cx="10" cy="10" r="7.5"></circle>'
                f'{fill_arc}{course_arc}'
                '</svg></span>'
            )
    parts.append("</a>")
    return "".join(parts)


def _calendar_html(year: int, month: int, grid: dict, today: date,
                   course_days: dict[str, int] | set[str] | None = None) -> str:
    head = "".join(f"<span>{_esc(day[1])}</span>" for day in WEEKDAYS)
    if isinstance(course_days, dict):
        course_minutes = {str(k): int(v or 0) for k, v in course_days.items()}
    else:
        course_minutes = {str(d): 0 for d in (course_days or set())}
    cells = "".join(_cal_cell_html(cell, course_minutes.get(str(cell.get("date")), 0))
                    for week in grid["weeks"] for cell in week)
    today_ym = f"{today.year:04d}-{today.month:02d}"
    legend = (
        '<span class="cal-legend">'
        '<i class="cal-ring-dot is-free"></i>适中'
        '<i class="cal-ring-dot is-busy"></i>忙'
        '<i class="cal-ring-dot is-course"></i>课'
        '</span>'
    )
    return (
        '<div class="cal">'
        '<div class="cal-bar">'
        f'<a class="cal-nav" href="?page=tasks&amp;ym={grid["prev"]}">‹ 上月</a>'
        f'<div class="cal-title">{_esc(grid["label"])}</div>'
        f'<a class="cal-nav" href="?page=tasks&amp;ym={grid["next"]}">下月 ›</a>'
        f'<a class="cal-today" href="?page=tasks&amp;ym={today_ym}">今天</a>'
        '</div>'
        f'<div class="cal-grid cal-head">{head}</div>'
        f'<div class="cal-grid cal-body">{cells}</div>'
        f'<div class="cal-foot"><span>本月共 {grid["total_tasks"]} 项 · 待完成 {grid["pending"]} · 已完成 {grid["done"]}'
        f' · 预计 {_esc(format_minutes(grid["total_minutes"]))}</span>{legend}</div>'
        '</div>'
    )


def _render_calendar_view(tasks: list[dict], now: datetime) -> None:
    """任务日历：格内圆环弧长为当天任务总时长占时间轴比例、颜色映射闲忙档位，下方按天列出本月全部任务。"""
    raw_ym = _qp("ym", "")
    year, month = now.year, now.month
    if len(raw_ym) == 7 and raw_ym[4] == "-" and raw_ym[:4].isdigit() and raw_ym[5:].isdigit():
        y, m = int(raw_ym[:4]), int(raw_ym[5:])
        if 2020 <= y <= 2100 and 1 <= m <= 12:
            year, month = y, m
    month_first = date(year, month, 1)
    next_first = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    course_map = _course_axis_map(month_first, next_first - timedelta(days=1))
    course_items = _course_calendar_items(course_map)
    all_items = list(tasks or []) + course_items
    grid = build_calendar(year, month, all_items, today=now.date())
    course_minutes: dict[str, int] = {}
    for day_key, blocks in (course_map or {}).items():
        total = 0
        for b in blocks or []:
            s_min, e_min = minute_of_day(b.get("start")), minute_of_day(b.get("end"))
            if s_min is not None and e_min is not None and e_min > s_min:
                total += e_min - s_min
        course_minutes[str(day_key)] = total
    st.markdown(_calendar_html(year, month, grid, now.date(), course_minutes), unsafe_allow_html=True)
    st.markdown(_month_task_list_html(all_items, year, month, now), unsafe_allow_html=True)


def render_tasks(settings: Settings) -> None:
    """任务计划：月历 + 当天任务；新建任务（日期 / 时间段 / 内容）、一句话添加与排程都在这里。"""
    now = datetime.now()
    has_drafts = bool(st.session_state.get("task_drafts"))
    open_new = st.session_state.get("new_task_open")
    if open_new is None:
        open_new = has_drafts or _qp("new") == "1"
    with st.expander("＋ 新建任务", expanded=bool(open_new)):
        with st.form("quick_add_form", border=False, clear_on_submit=True):
            c1, c2 = st.columns([5, 1.2], vertical_alignment="bottom")
            with c1:
                st.text_input("一句话添加", key="nl_text", label_visibility="collapsed",
                              placeholder="一句话添加：明天下午三点前交英语作文，大概 40 分钟")
            with c2:
                parsed = st.form_submit_button("添加", width="stretch")
        if parsed:
            _ai_mask("AI 正在解析并计算时间…")
            res = ai_service.ai_parse_task_text(st.session_state.get("nl_text", ""))
            if not res.get("ok"):
                _set_flash("warning", res.get("message") or "没看懂，请换个说法。")
            else:
                drafts = res.get("drafts") or [res.get("draft") or {}]
                st.session_state["draft_nonce"] = st.session_state.get("draft_nonce", 0) + 1
                cleaned_list, error_lines, first_day = _save_drafts(drafts, now)
                if error_lines:
                    st.session_state["task_drafts"] = drafts
                    st.session_state["new_task_open"] = True
                    _set_flash("warning", "未保存：" + "；".join(error_lines))
                    _open_page("tasks", new=1)
                    st.rerun()
                else:
                    st.session_state.pop("nl_text", None)
                    st.session_state["new_task_open"] = False
                    if res.get("mode") == "ai":
                        message = (f"AI 已解析并保存 {len(cleaned_list)} 条任务" if len(cleaned_list) > 1
                                   else f"AI 已解析并保存任务「{cleaned_list[0]['title']}」")
                        _set_flash("success", message + f"，已在日历中定位到 {format_day_cn(first_day)}。")
                    else:
                        base = res.get("message") or "已用本地规则解析并保存，请核对。"
                        _set_flash("info", f"{base} 已保存 {len(cleaned_list)} 条任务" + ("" if len(cleaned_list) > 1 else "。"))
                    _open_page("tasks", ym=first_day[:7], d=first_day)
                    st.rerun()
        _render_draft_form(settings, now)
        with st.expander("更多：AI 拆解大任务", expanded=bool(st.session_state.get("breakdown"))):
            _render_breakdown(now, show_title=False)
    _render_plan_section(settings, now)
    _render_slots_section()
    _render_calendar_view(db.list_tasks(), now)


def _render_plan_section(settings: Settings, now: datetime) -> None:
    """任务计划页：生成计划（学习 / 休息时长）+ 计划时间轴。"""
    study_min, rest_min = db.get_plan_rhythm()
    with st.expander("生成计划（学习 / 休息节奏）", expanded=False):
        st.markdown(
            f'<p class="hint">把未完成的任务按「每学习 {study_min} 分钟 → 休息 {rest_min} 分钟」自动切分填进你的学习时间轴。</p>',
            unsafe_allow_html=True)
        p1, p2, p3 = st.columns([1, 1, 1.4], vertical_alignment="bottom")
        with p1:
            study_in = st.number_input("学习时长（分钟）", min_value=10, max_value=120, step=5,
                                       value=int(study_min), key="plan_study", label_visibility="collapsed")
        with p2:
            rest_in = st.number_input("休息时长（分钟）", min_value=0, max_value=60, step=5,
                                      value=int(rest_min), key="plan_rest", label_visibility="collapsed")
        with p3:
            if st.button("保存时长并生成计划", type="primary", key="gen_plan", width="stretch"):
                _ai_mask("AI 正在计算时间并生成学习计划…")
                current_sem = db.get_current_semester()
                result = ai_service.ai_plan_schedule(db.list_tasks(), db.list_slots(), now=now, settings=settings,
                                                     study_minutes=int(study_in), rest_minutes=int(rest_in),
                                                     courses=db.list_courses(current_sem["id"]),
                                                     semester_start=current_sem["start_date"])
                mode = str(result.get("mode") or "rule")
                db.save_plan(mode, int(result.get("horizon_days") or 7), result.get("blocks") or [],
                             result.get("warnings") or [], str(result.get("fallback_message") or "") if mode == "rule" else "")
                if mode == "empty":
                    _set_flash("warning", "没有未完成的任务，无需生成计划。")
                else:
                    _set_flash("success", f"已保存时长（学习 {study_in} 分钟 / 休息 {rest_in} 分钟）并生成计划："
                                          f"{len(result.get('blocks') or [])} 个学习块。")
                st.rerun()
        plan = db.get_latest_plan()
        if plan:
            plan_blocks = plan.get("blocks") or []
            all_blocks = list(plan_blocks) + rest_blocks_for(plan_blocks, int(rest_in))
            course_map = _plan_course_map(plan, now)
            st.markdown(_plan_blocks_html(all_blocks, now, course_map), unsafe_allow_html=True)


def _render_slots_section() -> None:
    """学习时间轴（每周可学习的时段）：任务只能安排在这些时段内。"""
    slots = db.list_slots()
    with st.expander("学习时间轴（每周可学习的时段）", expanded=False):
        with st.form("slot_form", border=False, clear_on_submit=True):
            s1, s2, s3, s4 = st.columns([1.2, 1.1, 1.1, 1.4], vertical_alignment="bottom")
            with s1:
                weekday_label = st.selectbox("星期", WEEKDAYS, key="slot_day")
            with s2:
                start_time = st.time_input("开始", value=time(19, 0), key="slot_start")
            with s3:
                end_time = st.time_input("结束", value=time(21, 0), key="slot_end")
            with s4:
                add_slot_clicked = st.form_submit_button("添加时段", width="stretch")
        if add_slot_clicked:
            slot_weekday = list(WEEKDAYS).index(weekday_label)
            raw = {"weekday": slot_weekday, "start": start_time.strftime("%H:%M"), "end": end_time.strftime("%H:%M")}
            cleaned, errors = validate_slot(raw)
            if errors:
                _set_flash("warning", " ".join(errors.values()))
            else:
                s_min, e_min = minute_of_day(cleaned["start"]), minute_of_day(cleaned["end"])
                if slot_overlaps(cleaned["weekday"], s_min, e_min, db.list_slots()):
                    _set_flash("warning", f"{WEEKDAYS[cleaned['weekday']]} 的 {cleaned['start']}–{cleaned['end']} 与已有可支配时段重叠，未添加。")
                else:
                    db.add_slot(cleaned["weekday"], cleaned["start"], cleaned["end"])
                    _set_flash("success", f"已添加可支配时段：{WEEKDAYS[cleaned['weekday']]} {cleaned['start']}–{cleaned['end']}。")
            st.rerun()
        if not slots:
            _empty_state("还没有学习时间轴", "")
        else:
            for slot in slots:
                s_min, e_min = minute_of_day(slot.get("start")), minute_of_day(slot.get("end"))
                length = format_minutes((e_min - s_min) if s_min is not None and e_min is not None else 0)
                c1, c2 = st.columns([6, 1])
                with c1:
                    st.markdown(
                        f'<div class="slot-row"><span class="slot-day">{_esc(WEEKDAYS[int(slot["weekday"])])}</span>'
                        f'<span class="slot-time">{_esc(slot["start"])} – {_esc(slot["end"])}</span>'
                        f'<span class="slot-len">{_esc(length)}</span></div>',
                        unsafe_allow_html=True,
                    )
                with c2:
                    if st.button("删除", key=f"delslot_{slot['id']}"):
                        db.delete_slot(int(slot["id"]))
                        _set_flash("info", f"已删除 {WEEKDAYS[int(slot['weekday'])]} {slot['start']}–{slot['end']} 的时段。")
                        st.rerun()



def render_settings(settings: Settings) -> None:
    enabled = settings.deepseek_enabled
    conflicts = st.session_state.get("conflict_tasks") or []
    if conflicts:
        _conflict_modal(conflicts)
    _mini_title("AI 配置")

    with st.form("ai_settings_form", border=False):
        c1, c2 = st.columns([1.5, 1])
        with c1:
            key_input = st.text_input(
                "DEEPSEEK_API_KEY", type="password", value="", key="ai_key_input",
                placeholder="sk-…（留空保持当前）" if enabled else "sk-…（留空保持本地规则模式）",
            )
        with c2:
            model_input = st.text_input("DEEPSEEK_MODEL", value=settings.deepseek_model, key="ai_model_input")
        c3, c4 = st.columns([1.6, 0.8])
        with c3:
            base_input = st.text_input("DEEPSEEK_BASE_URL", value=settings.deepseek_base_url, key="ai_base_input")
        with c4:
            timeout_input = st.number_input("超时（秒）", min_value=8, max_value=60, step=1,
                                            value=int(settings.deepseek_timeout), key="ai_timeout_input")
        saved = st.form_submit_button("保存 AI 设置", type="primary", width="stretch")

    if saved:
        base = (base_input or "").strip().rstrip("/") or "https://api.deepseek.com"
        model = (model_input or "").strip() or "deepseek-chat"
        updates = {
            "DEEPSEEK_BASE_URL": base, "DEEPSEEK_MODEL": model,
            "AI_TIMEOUT": str(max(8, min(60, int(timeout_input)))),
        }
        new_key = (key_input or "").strip()
        if new_key:
            updates["DEEPSEEK_API_KEY"] = new_key
        persist_env(updates)
        active = bool(new_key or settings.deepseek_api_key)
        _set_flash("success", "AI 设置已保存" + ("：将使用 DeepSeek 主路径。" if active else "：当前仍为本地规则模式（未填 Key）。"))
        st.rerun()

    c5, c6 = st.columns([1, 1])
    with c5:
        if st.button("测试 AI 连接", key="test_ai", disabled=not enabled, width="stretch"):
            with st.spinner("正在验证 AI 连接…"):
                _ai_mask("AI 正在计算并返回结果…")
                result = ai_service.test_ai_connection(settings)
            _set_flash("success" if result.get("ok") else "warning", str(result.get("message") or ""))
            st.rerun()
    with c6:
        if st.button("清除 AI Key", key="clear_ai_key", disabled=not enabled, width="stretch"):
            persist_env({"DEEPSEEK_API_KEY": ""})
            _set_flash("info", "已清除 AI Key：AI 功能改用本地规则模式。")
            st.rerun()


    cur_sem = db.get_current_semester()
    _mini_title("课程表抓取")
    preview = st.session_state.get("course_preview")
    with st.form("course_fetch_form", border=False):
        st.text_input("课程表网址", key="course_url", placeholder="课程表网址，例如 https://jw.example.edu.cn/kebiao", label_visibility="collapsed")
        st.text_area("课程表文本", key="course_text", height=120,
                     placeholder="粘贴课表文字或网页源代码（登录教务系统后复制），例如：\n周一 第1-2节 高等数学 教A-201 1-16周\n周三 10:00-11:40 大学英语 B203 1-8周")
        fc1, fc2, fc3 = st.columns([1.25, 1.15, 2.8])
        with fc1:
            fetch_clicked = st.form_submit_button("AI 抓取课程表", width="stretch")
        with fc2:
            parse_clicked = st.form_submit_button("从文本提取", width="stretch")
    if fetch_clicked or parse_clicked:
        url_val = str(st.session_state.get("course_url") or "").strip()
        text_val = str(st.session_state.get("course_text") or "").strip()
        if parse_clicked and not text_val:
            _set_flash("warning", "请先把课表文字 / 表格粘贴到上面的文本框里。")
        elif fetch_clicked and not url_val and not text_val:
            _set_flash("warning", "请先填写课程表网址，或把课表文字粘贴到下面的文本框里。")
        else:
            use_text = text_val if (parse_clicked or not url_val) else ""
            with st.spinner("正在抓取并识别课程…" if not use_text else "正在识别课程…"):
                _ai_mask("AI 正在抓取并识别课程信息…")
                res = ai_service.ai_extract_courses(url="" if use_text else url_val, text=use_text, settings=settings, now=now,
                                                    period_times=timetable_periods(db.get_timetable()))
            if res.get("ok") and res.get("courses"):
                st.session_state["course_preview"] = {"courses": res["courses"], "mode": res.get("mode"), "message": res.get("message") or ""}
                prefix = res.get("message") or ""
                _set_flash("success" if res.get("mode") == "ai" else "info",
                           (prefix + " " if prefix else "") + f"已识别 {len(res['courses'])} 节课程，请在下方核对后导入。")
            elif res.get("ok"):
                st.session_state.pop("course_preview", None)
                _set_flash("warning", res.get("message") or "没有识别到课程。")
            else:
                st.session_state.pop("course_preview", None)
                _set_flash("warning", res.get("message") or "课程识别失败，请检查网址或粘贴课表文本后重试。")
        st.rerun()

    if preview and preview.get("courses"):
        prev_courses = preview["courses"]
        st.markdown('<div id="course-preview">' + _course_preview_html(prev_courses) + "</div>", unsafe_allow_html=True)
        sem_options = db.list_semesters()
        sem_map2 = {int(s["id"]): s for s in sem_options}
        current_id = int(db.get_current_semester()["id"])
        target_sem_id = st.selectbox(
            "导入到学期", options=[int(s["id"]) for s in sem_options],
            index=[int(s["id"]) for s in sem_options].index(current_id),
            format_func=lambda sid: _semester_option_label(sem_map2.get(int(sid))),
            key="course_import_sem", label_visibility="collapsed",
        )
        pc1, pc2, pc3 = st.columns([1.5, 0.8, 2.7])
        with pc1:
            if st.button(f"导入课程（{len(prev_courses)} 节）", key="course_import", type="primary", width="stretch"):
                target_sem = sem_map2.get(int(target_sem_id)) or db.get_current_semester()
                existing = db.list_courses(target_sem["id"])
                merged = normalize_courses(list(existing) + list(prev_courses), timetable_periods(db.get_timetable()))
                db.replace_courses(merged, semester_id=target_sem["id"])
                added = max(0, len(merged) - len(existing))
                # 课程优先级最高：与所有学期课程时段冲突的任务被挤掉
                all_courses_for_conflict = db.list_courses()
                conflicts = course_task_conflicts(all_courses_for_conflict, db.list_tasks(), target_sem["start_date"])
                for c in conflicts:
                    db.delete_task(int(c.get("id") or 0))
                st.session_state.pop("course_preview", None)
                if conflicts:
                    st.session_state["conflict_tasks"] = conflicts
                    _set_flash("warning", f"已添加 {added} 节课程，并移出 {len(conflicts)} 个与课程冲突的任务。")
                else:
                    st.session_state.pop("conflict_tasks", None)
                    _set_flash("success", f"已添加 {added} 节课程到学期「{target_sem['name']}」，该学期现共 {len(merged)} 节（保留原有课程）。")
                st.rerun()
        with pc2:
            if st.button("放弃", key="course_discard", width="stretch"):
                st.session_state.pop("course_preview", None)
                _set_flash("info", "已放弃本次识别结果。")
                st.rerun()

    cur_sem_course_count = db.count_courses()
    if cur_sem_course_count:
        cc1, cc2 = st.columns([1.3, 4.3])
        with cc1:
            if st.button(f"清空当前学期课程（{cur_sem_course_count} 节）", key="course_clear", width="stretch"):
                n = db.clear_courses()
                st.session_state.pop("course_preview", None)
                _set_flash("info", f"已清空当前学期「{cur_sem['name']}」的 {n} 节课程。")
                st.rerun()

    _mini_title("数据")
    c7, c8 = st.columns([1.2, 1.1], vertical_alignment="center")
    with c7:
        st.download_button(
            "导出任务 CSV", data=tasks_to_csv(db.list_tasks()),
            file_name=f"tickplan-tasks-{date.today().isoformat()}.csv", mime="text/csv", key="settings_export",
        )
    with c8:
        confirm = st.checkbox("确认清空全部数据", key="clear_confirm")
    c9, c10 = st.columns([1, 5])
    with c9:
        if st.button("清空全部数据", key="clear_data", disabled=not confirm, width="stretch"):
            result = db.clear_database()
            st.session_state.pop("task_draft", None)
            st.session_state.pop("task_drafts", None)
            st.session_state.pop("breakdown", None)
            _set_flash("success", f"已清空 {result['tasks']} 条任务、{result['slots']} 个可支配时段与 {result.get('courses', 0)} 节课程。")
            st.rerun()


# ---------------------------------------------------------------------------
# 课程总览（AI 抓取课程表）
# ---------------------------------------------------------------------------

def _course_tone(name: str) -> int:
    """课程名 → 12 个预设色之一（0–11）；只用于渲染，不向用户暴露颜色设置。"""
    return course_tone(name)


def _course_top_html(current: dict, week_no: int, week_days: list[date] | None = None) -> str:
    """课程表上方的一行紧凑信息：学期名称 · 第 X 周 · 日期范围（不再有大标题）。"""
    shown_week = max(0, int(week_no))
    range_html = ""
    if week_days and len(week_days) >= 7:
        range_html = (f'<span class="course-weekdot">·</span><span class="course-weekrange">'
                      f'{week_days[0].month}/{week_days[0].day}–{week_days[-1].month}/{week_days[-1].day}</span>')
    return (
        '<div class="course-head course-head-slim">'
        f'<span class="course-weekname">{_esc(current.get("name", ""))}</span>'
        f'<span class="course-weekdot">·</span><span class="course-weekno">第 {shown_week} 周</span>{range_html}</div>'
    )


def _course_grid_html(courses: list[dict], week_days: list[date] | None = None, now: datetime | None = None,
                      empty_text: str = "", period_times: list[tuple[str, str]] | None = None) -> str:
    """课程总览：横轴星期（周一→周日），竖轴严格对应「上课时间」设置的每一节课（等行高）。

    只显示设置里的节次，不再画 06:00–23:00 的额外时间轴；每门课按与节次的重叠范围占满对应行（整格覆盖）。
    当前星期所在列用钴蓝底与「今天」徽标标注；已经上过的课（以当前时间为准：日期早于今天，或今天已下课）置灰。
    """
    now = now or datetime.now()
    today = now.date()
    today_idx: int | None
    if week_days:
        today_idx = None
        for idx, raw in enumerate(list(week_days)[:7]):
            if isinstance(raw, datetime):
                day_value = raw.date()
            elif isinstance(raw, date):
                day_value = raw
            else:
                try:
                    day_value = date.fromisoformat(str(raw)[:10])
                except ValueError:
                    continue
            if day_value == today:
                today_idx = idx
                break
    else:
        today_idx = today.weekday()

    raw_periods = period_times if period_times is not None else timetable_periods()
    periods: list[tuple[int, int]] = []
    for entry in raw_periods or []:
        if isinstance(entry, dict):
            a, b = entry.get("start"), entry.get("end")
        elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
            a, b = entry[0], entry[1]
        else:
            continue
        s, e = minute_of_day(a), minute_of_day(b)
        if s is not None and e is not None and e > s:
            periods.append((s, e))
    if not periods:
        for a, b in timetable_periods():
            s, e = minute_of_day(a), minute_of_day(b)
            if s is not None and e is not None and e > s:
                periods.append((s, e))
    row_count = len(periods)

    time_cells = []
    for idx, (ps, pe) in enumerate(periods):
        start_text, end_text = clock_text(ps), clock_text(pe)
        time_cells.append(
            f'<div class="cg-period-time" title="第{idx + 1}节 {start_text}–{end_text}">'
            f'<b class="cg-period-no">第{idx + 1}节</b>'
            f'<span class="cg-period-clock">{start_text}</span>'
            f'<span class="cg-period-clock">{end_text}</span></div>'
        )

    slots_html = '<div class="cg-slot"></div>' * row_count
    cols = []
    for day in range(1, 8):
        blocks = []
        for c in courses:
            if int(c.get("day") or 0) != day:
                continue
            cs, ce = minute_of_day(c.get("start")), minute_of_day(c.get("end"))
            if cs is None or ce is None or ce <= cs:
                continue
            # 与哪些节次时间重叠：取第一节到最后一节，整格覆盖（不按分钟画出格子外 / 透明小条）
            overlap = [i for i, (ps, pe) in enumerate(periods) if ps < ce and pe > cs]
            if not overlap:
                continue
            first, last = overlap[0], overlap[-1]
            span = last - first + 1
            period_label = f"第{first + 1}节" if span == 1 else f"第{first + 1}-{last + 1}节"
            info = f'{period_label} · {c.get("name", "")} · {c.get("start", "")}–{c.get("end", "")}'
            if c.get("room"):
                info += f' · {c["room"]}'
            if c.get("weeks"):
                info += f' · {c["weeks"]}'
            parts = [f'<strong>{_esc(c.get("name", ""))}</strong>']
            if c.get("room"):
                parts.append(f'<span class="cg-room">{_esc(c["room"])}</span>')
            if c.get("weeks"):
                parts.append(f'<span class="cg-weeks">{_esc(c["weeks"])}</span>')
            past = course_is_past(c, week_days, now)
            if past:
                info += ' · 已上'
            cls = f'cg-block tone-{_course_tone(c.get("name", ""))}' + (' is-past' if past else '')
            blocks.append(
                f'<div class="{cls}" style="top:calc(var(--cg-row) * {first} + 2px);height:calc(var(--cg-row) * {span} - 4px)" '
                f'data-period-start="{first + 1}" data-period-end="{last + 1}" '
                f'title="{_esc(info)}">{"".join(parts)}'
                f'<span class="cg-time-tag">{_esc(c.get("start", ""))}–{_esc(c.get("end", ""))}</span></div>'
            )
        col_cls = "cg-col is-today" if today_idx is not None and day - 1 == today_idx else "cg-col"
        cols.append(f'<div class="{col_cls}" data-day="{day}">{slots_html}{"".join(blocks)}</div>')
    heads = ""
    for idx, label in enumerate(COURSE_DAY_LABELS):
        date_tag = ""
        if week_days and idx < len(week_days):
            date_tag = f'<small class="cg-date">{week_days[idx].month}/{week_days[idx].day}</small>'
        is_today = today_idx is not None and idx == today_idx
        head_cls = "cg-head is-today" if is_today else "cg-head"
        today_tag = '<span class="cg-today-tag">今天</span>' if is_today else ''
        heads += f'<div class="{head_cls}">{_esc(label)}{today_tag}{date_tag}</div>'
    return (
        '<div class="cg-wrap"><div class="cg" role="img" aria-label="课程总览：横轴星期，竖轴节次（按上课时间设置）">'
        f'<div class="cg-headrow"><div class="cg-corner">节次</div>{heads}</div>'
        f'<div class="cg-body"><div class="cg-times" aria-hidden="true">{"".join(time_cells)}</div>'
        f'<div class="cg-cols">{"".join(cols)}</div></div>'
        '</div></div>'
    )


def _course_preview_html(courses: list[dict]) -> str:
    rows = []
    for c in courses:
        day = int(c.get("day") or 1)
        rows.append(
            '<div class="course-row">'
            f'<span class="course-day">{_esc(COURSE_DAY_LABELS[day - 1] if 1 <= day <= 7 else "—")}</span>'
            f'<span class="course-time">{_esc(c.get("start", ""))}–{_esc(c.get("end", ""))}</span>'
            f'<strong class="course-name">{_esc(c.get("name", ""))}</strong>'
            f'<span class="course-room">{_esc(c.get("room") or "教室未注明")}</span>'
            f'<span class="course-weeks">{_esc(c.get("weeks") or "")}</span></div>'
        )
    return (
        f'<div class="course-preview"><div class="mini-title">待导入的课程（{len(courses)} 节）</div>'
        f'{"".join(rows)}</div>'
    )


def _semester_option_label(sem: dict | None) -> str:
    if not sem:
        return ""
    return f"{sem.get('name', '')}（第 1 周：{sem.get('start_date', '')}）"


def _course_settings_dialog(today: date | None = None) -> None:
    """课程页「设置」弹层：学期管理 + 上课时间设置入口（都在悬浮层内完成）。"""
    today = today or date.today()
    if st.button("编辑上课时间（每节课上下课时间）", key="cs_open_timetable", width="stretch"):
        st.session_state["timetable_edit"] = True
        st.session_state["timetable_draft"] = db.get_timetable()
        st.session_state["tt_nonce"] = int(st.session_state.get("tt_nonce", 0)) + 1
        st.session_state.pop("tt_errors", None)
        st.rerun()
    st.markdown('<div class="sem-dialog-sep"></div>', unsafe_allow_html=True)
    _semester_dialog(today)


def _semester_dialog(today: date | None = None) -> None:
    """学期管理悬浮层内容：由 render_courses() 用 st.dialog 打开，不新增路由、不离开课程页。"""
    today = today or date.today()
    semesters = db.list_semesters()
    current = db.get_current_semester()
    sem_map = {int(s["id"]): s for s in semesters}


    st.markdown('<div class="sem-dialog-title">切换学期</div>', unsafe_allow_html=True)
    chosen_id = st.selectbox(
        "选择学期", options=[int(s["id"]) for s in semesters],
        index=[int(s["id"]) for s in semesters].index(int(current["id"])),
        format_func=lambda sid: _semester_option_label(sem_map.get(int(sid))),
        key="sem_dialog_pick", label_visibility="collapsed",
    )
    if st.button("切换到该学期", key="sem_dialog_switch", width="stretch",
                 disabled=int(chosen_id) == int(current["id"])):
        db.set_current_semester(int(chosen_id))
        st.session_state.pop("semester_delete_confirm", None)
        _set_flash("info", f"已切换到学期「{_semester_option_label(sem_map.get(int(chosen_id))).split('（')[0]}」。")
        st.rerun()

    st.markdown('<div class="sem-dialog-sep"></div><div class="sem-dialog-title">新建学期</div>', unsafe_allow_html=True)
    with st.form("semester_new_form", border=False, clear_on_submit=True):
        new_name = st.text_input("学期名称", key="sem_new_name", max_chars=20, placeholder="例如：2026-2027 第一学期")
        nc1, nc2 = st.columns([1.15, 1], vertical_alignment="bottom")
        with nc1:
            new_start = st.date_input("第一周周一", value=today - timedelta(days=today.weekday()), key="sem_new_start")
        with nc2:
            if st.form_submit_button("创建并切换", width="stretch"):
                sem = db.add_semester((new_name or "新学期").strip()[:20] or "新学期", new_start)
                db.set_current_semester(sem["id"])
                st.session_state.pop("semester_delete_confirm", None)
                _set_flash("success", f"已创建学期「{sem['name']}」（第 1 周从 {sem['start_date']} 起），并切换到该学期。")
                st.rerun()

    st.markdown('<div class="sem-dialog-sep"></div><div class="sem-dialog-title">编辑当前学期</div>', unsafe_allow_html=True)
    try:
        cur_start = date.fromisoformat(current["start_date"])
    except ValueError:
        cur_start = today
    with st.form(f"semester_edit_form_{current['id']}", border=False):
        edit_name = st.text_input("学期名称", value=current["name"], key=f"sem_edit_name_{current['id']}", max_chars=20)
        ec1, ec2 = st.columns([1.15, 1], vertical_alignment="bottom")
        with ec1:
            edit_start = st.date_input("第一周周一", value=cur_start, key=f"sem_edit_start_{current['id']}")
        with ec2:
            if st.form_submit_button("保存修改", width="stretch"):
                db.update_semester(current["id"], edit_name, edit_start)
                st.session_state.pop("semester_delete_confirm", None)
                _set_flash("success", f"已更新学期「{(edit_name or current['name']).strip()[:20]}」。")
                st.rerun()

    st.markdown('<div class="sem-dialog-sep"></div>', unsafe_allow_html=True)
    pending_del = st.session_state.get("semester_delete_confirm")
    if pending_del is not None and int(pending_del) == int(current["id"]) and int(pending_del) in sem_map:
        sem = sem_map[int(pending_del)]
        n_courses = len(db.list_courses(int(pending_del)))
        st.markdown(
            f'<div class="alert alert-warning">将删除学期「{_esc(sem["name"])}」以及它名下的全部 {n_courses} 节课程，不可撤销。</div>',
            unsafe_allow_html=True)
        dc1, dc2 = st.columns([1, 1])
        with dc1:
            if st.button("确认删除", key="sem_dialog_delete_yes", width="stretch"):
                removed = db.delete_semester(int(pending_del))
                st.session_state.pop("semester_delete_confirm", None)
                _set_flash("success", f"已删除学期「{sem['name']}」（含 {removed['courses']} 节课程）。")
                st.rerun()
        with dc2:
            if st.button("取消", key="sem_dialog_delete_no", width="stretch"):
                st.session_state.pop("semester_delete_confirm", None)
                st.rerun(scope="fragment")
    else:
        n_current = len(db.list_courses(int(current["id"])))
        st.markdown(
            f'<p class="hint">当前学期「{_esc(current["name"])}」名下有 {n_current} 节课程；删除后不可恢复。</p>',
            unsafe_allow_html=True)
        if st.button("删除当前学期", key="sem_dialog_delete", width="stretch"):
            st.session_state["semester_delete_confirm"] = int(current["id"])
            st.rerun(scope="fragment")


def _render_timetable_settings() -> None:
    """课程页内的时间表设置（课堂节次时间）：名称、上课 / 课间时长、上午下午晚上节数与每节上下课时间。"""
    if "timetable_draft" not in st.session_state:
        st.session_state["timetable_draft"] = db.get_timetable()
    if "tt_nonce" not in st.session_state:
        st.session_state["tt_nonce"] = 0
    draft = st.session_state["timetable_draft"]
    nonce = int(st.session_state.get("tt_nonce", 0))

    def _clock_value(raw: object, fallback_hour: int) -> time:
        mins = minute_of_day(raw)
        if mins is None or mins >= 24 * 60:
            mins = fallback_hour * 60
        return time(mins // 60, mins % 60)

    hc1, hc2 = st.columns([5.2, 1.25], vertical_alignment="bottom")
    with hc1:
        st.markdown(
            '<div class="course-head tt-head"><h1>时间表设置</h1>'
            '<div class="course-weekline">设置每节课上下课时间；抓取或解析只写「第 N 节」的课表时按这份时间表换算</div></div>',
            unsafe_allow_html=True)
    with hc2:
        if st.button("返回课程表", key="tt_back", width="stretch"):
            for key in ("timetable_edit", "timetable_draft", "tt_nonce", "tt_errors"):
                st.session_state.pop(key, None)
            st.rerun()

    errors = st.session_state.pop("tt_errors", None)
    if errors:
        items = "".join(f"<li>{_esc(e)}</li>" for e in errors)
        st.markdown(f'<div class="form-error"><strong>请修正以下问题：</strong><ul>{items}</ul></div>', unsafe_allow_html=True)

    with st.container(border=True, key="tt_basic"):
        c1, c2, c3 = st.columns([1.6, 1.25, 1.25], vertical_alignment="bottom")
        with c1:
            name = st.text_input("时间表名称", value=str(draft.get("name") or "默认时间表"), key=f"tt_name_{nonce}", max_chars=24)
        with c2:
            class_val = st.number_input("每节课上课时长（分钟）", min_value=10, max_value=180, step=5,
                                        value=int(draft.get("class_minutes") or 45), key=f"tt_class_{nonce}")
        with c3:
            break_val = st.number_input("课间休息时长（分钟）", min_value=0, max_value=60, step=5,
                                        value=int(draft.get("break_minutes") or 10), key=f"tt_break_{nonce}")
        draft["name"] = str(name or "").strip()[:24]
        draft["class_minutes"] = int(class_val)
        draft["break_minutes"] = int(break_val)
        rc1, _rc2, _rc3 = st.columns([1.25, 2.5, 1.25], vertical_alignment="center")
        with rc1:
            regen = st.button("按时长重排节次", key=f"tt_regen_{nonce}", width="stretch")
        if regen:
            draft = regenerate_timetable(draft)
            st.session_state["timetable_draft"] = draft
            st.session_state["tt_nonce"] = nonce + 1
            st.rerun()

    for si, sec in enumerate(draft.get("sections") or []):
        key = str(sec.get("key") or f"s{si}")
        label = str(sec.get("label") or key)
        periods = sec.setdefault("periods", [])
        with st.container(border=True, key=f"tt_section_{nonce}_{si}"):
            sc1, sc2 = st.columns([4.0, 1.6], vertical_alignment="center")
            with sc1:
                st.markdown(
                    f'<div class="tt-sec-title"><i class="tt-dot tt-dot-{_esc(key)}"></i><strong>{_esc(label)}课程节数</strong>'
                    f'<span>共 {len(periods)} 节</span></div>', unsafe_allow_html=True)
            with sc2:
                new_count = st.number_input(f"{label}课程节数", min_value=0, max_value=TIMETABLE_MAX_PER_SECTION, step=1,
                                            value=len(periods), key=f"tt_count_{nonce}_{si}", label_visibility="collapsed")
            if int(new_count) != len(periods):
                draft["sections"][si] = resize_timetable_section(sec, int(new_count), draft["class_minutes"], draft["break_minutes"])
                st.session_state["timetable_draft"] = draft
                st.session_state["tt_nonce"] = nonce + 1
                st.rerun()
            if not periods:
                st.markdown('<p class="hint tt-empty-sec">这一段没有课；点右上角的 + 添加一节课。</p>', unsafe_allow_html=True)
                continue
            st.markdown('<div class="tt-period-head"><span>节次</span><span>上课时间</span><span>下课时间</span><span>时长</span></div>',
                        unsafe_allow_html=True)
            base_no = sum(len(s.get("periods") or []) for s in draft["sections"][:si])
            for pi, p in enumerate(periods):
                rc = st.columns([1.4, 1.25, 1.25, 0.9], vertical_alignment="bottom")
                start_min, end_min = minute_of_day(p.get("start")), minute_of_day(p.get("end"))
                with rc[0]:
                    st.markdown(f'<div class="tt-period-label">第 {base_no + pi + 1} 节课</div>', unsafe_allow_html=True)
                with rc[1]:
                    sv = st.time_input("上课时间", value=_clock_value(p.get("start"), 8),
                                       key=f"tt_s_{nonce}_{si}_{pi}", step=300, label_visibility="collapsed")
                with rc[2]:
                    ev = st.time_input("下课时间", value=_clock_value(p.get("end"), 9),
                                       key=f"tt_e_{nonce}_{si}_{pi}", step=300, label_visibility="collapsed")
                with rc[3]:
                    dur = (end_min - start_min) if (start_min is not None and end_min is not None) else 0
                    st.markdown(f'<div class="tt-duration">{dur} 分钟</div>', unsafe_allow_html=True)
                new_s, new_e = sv.strftime("%H:%M"), ev.strftime("%H:%M")
                periods[pi] = {"start": new_s, "end": new_e}
                if pi == 0:
                    sec["start"] = new_s

    st.markdown('<div class="tt-actions-gap"></div>', unsafe_allow_html=True)
    ac1, ac2, _ac3 = st.columns([1.25, 1.0, 3.5])
    with ac1:
        save_clicked = st.button("保存时间表", key=f"tt_save_{nonce}", type="primary", width="stretch")
    with ac2:
        cancel_clicked = st.button("取消", key=f"tt_cancel_{nonce}", width="stretch")
    if cancel_clicked:
        for key in ("timetable_edit", "timetable_draft", "tt_nonce", "tt_errors"):
            st.session_state.pop(key, None)
        st.rerun()
    if save_clicked:
        errs = validate_timetable(draft)
        if errs:
            st.session_state["tt_errors"] = errs
            st.rerun()
        try:
            saved = db.set_timetable(draft)
        except ValueError as exc:
            st.session_state["tt_errors"] = str(exc).split("；")
            st.rerun()
        for key in ("timetable_edit", "timetable_draft", "tt_nonce", "tt_errors"):
            st.session_state.pop(key, None)
        _set_flash("success", f"已保存时间表「{saved['name']}」，共 {len(timetable_periods(saved))} 节课；抓取课程表时将按新的节次时间换算。")
        st.rerun()



def _week_step_callback(key: str, delta: int, week_max: int) -> None:
    cur = int(st.session_state.get(key) or 1)
    st.session_state[key] = max(1, min(int(week_max), cur + int(delta)))


def _week_reset_callback(key: str, target: int) -> None:
    st.session_state[key] = int(target)


def render_courses(settings: Settings) -> None:
    """课程页：可切换周次的课程表（只显示所选周要上的课）；学期管理弹层与页内「上课时间」设置。"""
    if st.session_state.get("timetable_edit"):
        _render_timetable_settings()
        return
    now = datetime.now()
    today = now.date()
    current = db.get_current_semester()
    info = week_info(current["start_date"], today)
    all_courses = db.list_courses(current["id"])
    current_week = max(1, int(info["week"]))
    week_ends: list[int] = []
    for c in all_courses:
        try:
            week_ends.append(int(c.get("week_end") or 16))
        except (TypeError, ValueError):
            pass
    week_max = max(COURSE_WEEK_MAX, current_week, max(week_ends) if week_ends else 16)
    week_key = f"course_week_pick_{current['id']}"
    if not isinstance(st.session_state.get(week_key), int) or not (1 <= int(st.session_state.get(week_key, 0)) <= week_max):
        st.session_state[week_key] = current_week
    selected_week = int(st.session_state[week_key])
    week_days = week_days_for(current["start_date"], selected_week)

    # 顶部一行：学期 / 周信息 + 「设置」按钮（其余功能都收进设置）
    hc1, hc2 = st.columns([5.6, 1], vertical_alignment="center")
    with hc1:
        st.markdown(_course_top_html(current, selected_week, week_days), unsafe_allow_html=True)
    with hc2:
        if st.button("设置", key="course_settings_open", width="stretch"):
            st.session_state.pop("semester_delete_confirm", None)
            st.dialog("课程设置", width="small")(_course_settings_dialog)(today)

    # 周次切换条（贴在课程表上方，占位小）：‹ · 第 N 周 ▾ · › · 回到本周
    wc1, wc2, wc3, wc4 = st.columns([0.9, 1.3, 0.9, 1.3], vertical_alignment="center")
    with wc1:
        st.button("‹", key="course_week_prev", width="stretch", disabled=selected_week <= 1,
                  on_click=_week_step_callback, args=(week_key, -1, week_max))
    with wc2:
        st.selectbox("选择周次", options=list(range(1, week_max + 1)), format_func=lambda n: f"第 {n} 周",
                     key=week_key, label_visibility="collapsed")
    with wc3:
        st.button("›", key="course_week_next", width="stretch", disabled=selected_week >= week_max,
                  on_click=_week_step_callback, args=(week_key, 1, week_max))
    with wc4:
        st.button("回到本周", key="course_week_today", width="stretch", disabled=selected_week == current_week,
                  on_click=_week_reset_callback, args=(week_key, current_week))

    this_week = filter_courses_for_week(all_courses, selected_week)
    st.markdown(_course_grid_html(this_week, week_days=week_days, now=now,
                                  period_times=timetable_periods(db.get_timetable())), unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def main() -> None:
    st.set_page_config(page_title="TickPlan · AI 学习日程助手", page_icon=str(Path(__file__).resolve().parent / "static" / "logo.png"), layout="centered", initial_sidebar_state="collapsed")
    render_css()
    settings = get_settings()
    db.init_db(seed_if_empty=settings.auto_seed)
    page = _qp("page", "home")
    if page not in {key for key, _ in PAGES}:
        page = "home"
    render_header(page)
    render_flash()
    if page == "home":
        render_home(settings)
    elif page == "tasks":
        render_tasks(settings)
    elif page == "courses":
        render_courses(settings)
    else:
        render_settings(settings)
    render_footer()


if __name__ == "__main__":
    main()
