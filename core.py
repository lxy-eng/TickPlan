"""TickPlan · 学习日程规划核心逻辑（与界面、数据库无关）。

包含：任务校验、紧急度评分、规则排程算法（无 Key 时的离线降级）、
模板拆解、口语描述规则解析、可支配时段校验与 CSV 导出。
"""
from __future__ import annotations

import csv
import io
import math
import re
from datetime import date, datetime, time, timedelta
from typing import Any

SUBJECTS = ("高等数学", "大学英语", "程序设计", "专业课", "通识课", "考试冲刺", "其他")
KINDS = ("homework", "review", "preview", "reading", "project", "exam")
KIND_LABELS = {"homework": "作业", "review": "复习", "preview": "预习", "reading": "阅读", "project": "项目", "exam": "考试"}
PRIORITIES = ("high", "medium", "low")
PRIORITY_LABELS = {"high": "高", "medium": "中", "low": "低"}
PRIORITY_WEIGHT = {"high": 2.0, "medium": 1.5, "low": 1.0}
STATUSES = ("todo", "doing", "done")
STATUS_LABELS = {"todo": "待开始", "doing": "进行中", "done": "已完成"}
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

MIN_MINUTES, MAX_MINUTES = 10, 480
MAX_BLOCK_MINUTES = 50
BREAK_MINUTES = 10
MIN_BLOCK_MINUTES = 10
# 用户可设置的排程节奏：每学习 study 分钟、休息 rest 分钟（默认 50 / 10）
DEFAULT_STUDY_MINUTES = MAX_BLOCK_MINUTES
DEFAULT_REST_MINUTES = BREAK_MINUTES
STUDY_MINUTES_RANGE = (10, 120)
REST_MINUTES_RANGE = (0, 60)


def normalize_rhythm(study: Any = None, rest: Any = None) -> tuple[int, int]:
    """规范「学习时长 / 休息时长」（分钟）：学习 10–120、休息 0–60，按 5 取整；非法值回落默认 50 / 10。"""
    def _one(value: Any, default: int, lo: int, hi: int) -> int:
        try:
            num = float(value)
        except (TypeError, ValueError):
            num = float(default)
        if num != num:  # NaN
            num = float(default)
        num = max(lo, min(hi, int(round(num / 5.0)) * 5))
        return int(num)

    return (_one(study if study is not None else DEFAULT_STUDY_MINUTES, DEFAULT_STUDY_MINUTES, *STUDY_MINUTES_RANGE),
            _one(rest if rest is not None else DEFAULT_REST_MINUTES, DEFAULT_REST_MINUTES, *REST_MINUTES_RANGE))


def period_study_capacity(start: Any, end: Any, study_minutes: Any = DEFAULT_STUDY_MINUTES,
                          rest_minutes: Any = DEFAULT_REST_MINUTES) -> int:
    """一段时间内按「学习 study → 休息 rest」交替，最多能排多少分钟学习块（末尾可不足 study）。"""
    s = start if isinstance(start, int) else minute_of_day(start)
    e = end if isinstance(end, int) else minute_of_day(end)
    if s is None or e is None or e <= s:
        return 0
    study, rest = normalize_rhythm(study_minutes, rest_minutes)
    cursor, total = int(s), 0
    while cursor + MIN_BLOCK_MINUTES <= e:
        room = min(study, e - cursor)
        if room < MIN_BLOCK_MINUTES:
            break
        total += room
        cursor += room
        if cursor + rest + MIN_BLOCK_MINUTES <= e:
            cursor += rest
        else:
            break
    return int(total)


def task_study_target(task: dict[str, Any], study_minutes: Any = DEFAULT_STUDY_MINUTES,
                      rest_minutes: Any = DEFAULT_REST_MINUTES, busy: Any = None) -> int:
    """任务需要排入的学习块总时长。

    用户给任务指定的计划时间段（start–end）**包含休息**：此时任务总时长是这段时间的长度，
    学习块总时长按节奏扣除休息后取容量，而不是拿 minutes 当作学习时长；没有时间段的普通任务仍用 minutes。
    """
    task = task or {}
    ps, pe = minute_of_day(task.get("start")), minute_of_day(task.get("end"))
    if ps is not None and pe is not None and pe > ps:
        # 该时间段里若撞上固定课程，课程占用时间不能用来学习，扣掉后按剩余空闲区间计算容量
        return sum(period_study_capacity(a, b, study_minutes, rest_minutes)
                   for a, b in subtract_busy_intervals(ps, pe, busy))
    try:
        return max(0, int(task.get("minutes") or 0))
    except (TypeError, ValueError):
        return 0


HORIZON_DAYS = 7
MAX_NOTES = 200

_DEADLINE_FMTS = ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------------------
# 文本与时间基础
# ---------------------------------------------------------------------------

def _inline(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _block(value: Any) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def truncate(text: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if limit <= 0:
        return ""
    return text if len(text) <= limit else text[: limit - 1].rstrip("，。；、,.; ") + "…"


def parse_datetime(value: Any) -> datetime | None:
    """解析表单/数据库中的时间，返回精确到分钟的 naive datetime。"""
    if isinstance(value, datetime):
        return value.replace(second=0, microsecond=0)
    text = str(value or "").strip()
    for fmt in _DEADLINE_FMTS:
        try:
            return datetime.strptime(text, fmt).replace(second=0, microsecond=0)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.replace(tzinfo=None)
    return parsed.replace(second=0, microsecond=0)


def minute_of_day(value: Any) -> int | None:
    """把 "HH:MM" 转为当天分钟数；非法返回 None。"""
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(value or ""))
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour == 24 and minute == 0:
        return 24 * 60
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def clock_text(minutes: int) -> str:
    minutes = max(0, min(24 * 60, int(minutes)))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def format_deadline_cn(value: Any, now: datetime | None = None) -> str:
    parsed = parse_datetime(value)
    if not parsed:
        return str(value or "")
    now = now or datetime.now()
    delta_days = (parsed.date() - now.date()).days
    prefix = {0: "今天 ", 1: "明天 ", 2: "后天 "}.get(delta_days, "")
    if delta_days < 0:
        prefix = "已过期 "
    return f"{prefix}{parsed.month}月{parsed.day}日 {parsed:%H:%M}"


def format_day_cn(day_text: str, now: datetime | None = None) -> str:
    """把 YYYY-MM-DD 转成「12月19日 · 周五 · 今天」。"""
    try:
        day = date.fromisoformat(str(day_text))
    except ValueError:
        return str(day_text or "")
    now = now or datetime.now()
    delta = (day - now.date()).days
    tag = {0: " · 今天", 1: " · 明天", 2: " · 后天"}.get(delta, "")
    return f"{day.month}月{day.day}日 · {WEEKDAYS[day.weekday()]}{tag}"


def format_minutes(minutes: Any) -> str:
    try:
        total = int(minutes)
    except (TypeError, ValueError):
        return ""
    if total < 60:
        return f"{total} 分钟"
    hours, rest = divmod(total, 60)
    return f"{hours} 小时 {rest} 分钟" if rest else f"{hours} 小时"


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

def validate_task(data: dict[str, Any], now: datetime | None = None) -> tuple[dict[str, Any], dict[str, str]]:
    """校验并清洗任务表单；返回 (清洗后的数据, 字段错误映射)。"""
    now = (now or datetime.now()).replace(second=0, microsecond=0)
    errors: dict[str, str] = {}

    title = _inline(data.get("title"))
    if not title:
        errors["title"] = "请填写任务标题。"
    elif not 2 <= len(title) <= 40:
        errors["title"] = "标题长度需为 2–40 个字。"

    subject = _inline(data.get("subject"))
    if subject not in SUBJECTS:
        errors["subject"] = "请选择有效的科目。"

    kind = _inline(data.get("kind")) or "homework"
    if kind not in KINDS:
        errors["kind"] = "请选择有效的任务类型。"

    priority = _inline(data.get("priority")) or "medium"
    if priority not in PRIORITIES:
        errors["priority"] = "请选择有效的优先级。"

    raw_minutes = data.get("minutes")
    minutes = 0
    if isinstance(raw_minutes, bool):
        minutes = 0
    else:
        try:
            minutes = int(round(float(raw_minutes)))
        except (TypeError, ValueError):
            minutes = 0
    if not MIN_MINUTES <= minutes <= MAX_MINUTES:
        errors["minutes"] = f"预计用时需在 {MIN_MINUTES}–{MAX_MINUTES} 分钟之间。"
    elif minutes % 5:
        minutes = int(round(minutes / 5.0)) * 5

    deadline = parse_datetime(data.get("deadline"))
    if deadline is None:
        errors["deadline"] = "请选择截止日期和时间。"
    elif deadline <= now:
        errors["deadline"] = "截止时间需要晚于当前时间。"

    notes = _block(data.get("notes"))
    if len(notes) > MAX_NOTES:
        errors["notes"] = f"备注不超过 {MAX_NOTES} 字。"

    # 可选：计划时间段（用户在句子里说了“3 点到 5 点”之类）。两者都不填则视为未指定。
    plan_start = plan_end = ""
    raw_start, raw_end = _inline(data.get("start")), _inline(data.get("end"))
    if raw_start or raw_end:
        s_min, e_min = minute_of_day(raw_start), minute_of_day(raw_end)
        if s_min is None or e_min is None:
            errors["time"] = "计划时间段格式应为 HH:MM。"
        elif e_min <= s_min:
            errors["time"] = "计划结束时间需要晚于开始时间。"
        else:
            plan_start, plan_end = clock_text(s_min), clock_text(e_min)
            # 时长与时间段一致：用户说了“下午 3 点到 5 点”就按 120 分钟
            minutes = int(max(MIN_MINUTES, min(MAX_MINUTES, round((e_min - s_min) / 5.0) * 5)))

    cleaned = {
        "title": title,
        "subject": subject,
        "kind": kind,
        "priority": priority,
        "minutes": minutes,
        "deadline": deadline.strftime("%Y-%m-%d %H:%M") if deadline else "",
        "notes": notes,
        "start": plan_start,
        "end": plan_end,
    }
    return cleaned, errors


def validate_slot(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """校验可支配时段：星期 0–6、HH:MM、结束晚于开始且至少 20 分钟。"""
    errors: dict[str, str] = {}
    weekday = -1
    raw_weekday = data.get("weekday")
    if not isinstance(raw_weekday, bool):
        try:
            weekday = int(raw_weekday)
        except (TypeError, ValueError):
            weekday = -1
    if weekday not in range(7):
        errors["weekday"] = "请选择星期。"

    start = minute_of_day(data.get("start"))
    end = minute_of_day(data.get("end"))
    if start is None:
        errors["start"] = "开始时间格式应为 HH:MM。"
    if end is None:
        errors["end"] = "结束时间格式应为 HH:MM。"
    if start is not None and end is not None:
        if end <= start:
            errors["end"] = "结束时间需要晚于开始时间。"
        elif end - start < 20:
            errors["end"] = "单个时段至少 20 分钟。"

    cleaned = {
        "weekday": weekday,
        "start": clock_text(start) if start is not None else "",
        "end": clock_text(end) if end is not None else "",
    }
    return cleaned, errors


def _task_span(task: dict[str, Any]) -> tuple[str, int, int] | None:
    """任务的计划时间段 (日期, 开始分钟, 结束分钟)；没设时间段返回 None。"""
    if not isinstance(task, dict):
        return None
    s, e = minute_of_day(task.get("start")), minute_of_day(task.get("end"))
    if s is None or e is None or e <= s:
        return None
    deadline = parse_datetime(task.get("deadline"))
    if deadline is None:
        return None
    return deadline.date().isoformat(), s, e


def find_slot_conflict(
    candidate: dict[str, Any], tasks: list[dict[str, Any]], also: list[dict[str, Any]] | None = None
) -> dict[str, Any] | None:
    """检查 candidate 的计划时间段是否与已有任务的计划时间段冲突（同一天、区间有交集）。
    返回 {"task": 已有任务, "overlap": (start, end)} 或 None；also 为同一批待保存的其它草稿。"""
    span = _task_span(candidate)
    if span is None:
        return None
    day, s, e = span
    for other in list(tasks or []) + list(also or []):
        if other is candidate:
            continue
        ospan = _task_span(other)
        if ospan is None or ospan[0] != day:
            continue
        _, os_, oe = ospan
        overlap_s, overlap_e = max(s, os_), min(e, oe)
        if overlap_s < overlap_e:
            return {"task": other, "overlap": (clock_text(overlap_s), clock_text(overlap_e))}
    return None


def slot_conflict_message(day: str, conflict: dict[str, Any]) -> str:
    other = conflict["task"]
    os_, oe = conflict["overlap"]
    title = str(other.get("title") or "已有任务")
    return f"该时段已被占用：{day} {os_}–{oe} 与「{title}」的 {other.get('start')}–{other.get('end')} 冲突，请换一个时间段。"


def slot_overlaps(weekday: int, start: int, end: int, slots: list[dict[str, Any]]) -> bool:
    """判断新时段是否与同星期的已有可支配时段重叠。"""
    for slot in slots or []:
        try:
            if int(slot.get("weekday", -1)) != int(weekday):
                continue
        except (TypeError, ValueError):
            continue
        s = minute_of_day(slot.get("start"))
        e = minute_of_day(slot.get("end"))
        if s is None or e is None:
            continue
        if start < e and s < end:
            return True
    return False


# ---------------------------------------------------------------------------
# 规则排程（离线降级）
# ---------------------------------------------------------------------------

def task_urgency(task: dict[str, Any], now: datetime) -> float:
    """紧急度 = 优先级权重 × 24 − 距截止小时数。

    权重：高 2.0 / 中 1.5 / 低 1.0，即高优先级约等于比中优先级提前 12 小时，
    中比低再提前 12 小时；数值越大越应先排。距截止小时数只做 ±168/720 的范围保护。
    """
    deadline = parse_datetime(task.get("deadline")) or (now + timedelta(days=HORIZON_DAYS))
    hours = (deadline - now).total_seconds() / 3600.0
    hours = max(-168.0, min(720.0, hours))
    weight = PRIORITY_WEIGHT.get(str(task.get("priority")), 1.5)
    return weight * 24.0 - hours


def _humanize(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes >= 1440:
        days, rest = divmod(minutes, 1440)
        return f"{days} 天" if rest < 60 else f"{days} 天 {rest // 60} 小时"
    if minutes >= 60:
        hours, mins = divmod(minutes, 60)
        return f"{hours} 小时" if mins == 0 else f"{hours} 小时 {mins} 分钟"
    return f"{max(1, minutes)} 分钟"


def _round_up(value: int, step: int = 5) -> int:
    return ((int(value) + step - 1) // step) * step


def _at(day: date, minute: int) -> datetime:
    return datetime.combine(day, time(0, 0)) + timedelta(minutes=int(minute))


def _slot_map(slots: list[dict[str, Any]]) -> dict[int, list[tuple[int, int]]]:
    by_weekday: dict[int, list[tuple[int, int]]] = {}
    for slot in slots or []:
        try:
            weekday = int(slot.get("weekday", -1))
        except (TypeError, ValueError):
            continue
        start, end = minute_of_day(slot.get("start")), minute_of_day(slot.get("end"))
        if weekday not in range(7) or start is None or end is None or end - start < 20:
            continue
        by_weekday.setdefault(weekday, []).append((start, end))
    for key in by_weekday:
        by_weekday[key].sort()
    return by_weekday


def build_rule_plan(
    tasks: list[dict[str, Any]],
    slots: list[dict[str, Any]],
    now: datetime | None = None,
    horizon_days: int = HORIZON_DAYS,
    max_block: int = MAX_BLOCK_MINUTES,
    break_min: int = BREAK_MINUTES,
    courses: Any = None,
    semester_start: Any = None,
) -> dict[str, Any]:
    """规则排程：按紧急度从高到低，把未完成任务切块填进未来 N 天的可支配时段。

    每个任务的时间段（以及普通可支配时段）按「学习 max_block 分钟 → 休息 break_min 分钟」自动交替划分：
    学习块时长默认 50 分钟（可由用户设置 10–120），休息默认 10 分钟（可设置 0–60）；不越过截止时间、
    同一任务总时长不超过预计用时；排不完或来不及的任务写入 warnings。
    """
    now = (now or datetime.now()).replace(second=0, microsecond=0)
    horizon_days = max(1, int(horizon_days))
    today = now.date()
    end_day = today + timedelta(days=horizon_days - 1)
    busy_cache: dict[date, list[tuple[int, int, str]]] = {}

    def _busy_on(day: date) -> list[tuple[int, int, str]]:
        if day not in busy_cache:
            busy_cache[day] = course_busy_by_date(courses, semester_start, day, day).get(day, [])
        return busy_cache[day]

    work: list[dict[str, Any]] = []
    for task in tasks or []:
        if str(task.get("status")) == "done":
            continue
        deadline = parse_datetime(task.get("deadline")) or (now + timedelta(days=HORIZON_DAYS))
        # 时间段任务：这段时间包含休息，排入的学习总时长按节奏扣除休息后的容量计算，而不是 minutes；
        # 若该时间段撞上固定课程，再扣掉课程占用时间
        total = task_study_target(task, max_block, break_min, _busy_on(deadline.date()))
        if total <= 0:
            continue
        work.append({
            "task": task, "total": total, "remaining": total, "scheduled": 0,
            "deadline": deadline, "urgency": task_urgency(task, now), "parts": 0,
            # 指定了时间段的任务先整段排进它自己的时段，排完再参与普通贪心
            "prefixed": bool(minute_of_day(task.get("start")) is not None and (minute_of_day(task.get("end")) or 0) > (minute_of_day(task.get("start")) or 0)),
        })
    work.sort(key=lambda w: (-w["urgency"], w["deadline"], int(w["task"].get("id") or 0)))

    by_weekday = _slot_map(slots)
    blocks: list[dict[str, Any]] = []
    warnings: list[str] = []
    today_minute = now.hour * 60 + now.minute

    day = today
    while day <= end_day and any(w["remaining"] > 0 for w in work):
        busy_today = _busy_on(day)
        # 用户给任务说了具体时间段（start/end）：先在它自己的截止日里排，并避开当天固定课程
        for w in work:
            task = w["task"]
            if w["remaining"] <= 0:
                continue
            ps, pe = minute_of_day(task.get("start")), minute_of_day(task.get("end"))
            if ps is None or pe is None or pe <= ps:
                continue
            if w["deadline"].date() != day:
                continue
            for seg_start, seg_end in subtract_busy_intervals(ps, pe, busy_today):
                cursor2 = seg_start
                if day == today:
                    cursor2 = max(cursor2, _round_up(today_minute, 5))
                while cursor2 + MIN_BLOCK_MINUTES <= seg_end and w["remaining"] > 0:
                    room = min(max_block, w["remaining"], seg_end - cursor2)
                    if room < MIN_BLOCK_MINUTES:
                        break
                    if room >= 15:
                        room = (room // 5) * 5
                    w["parts"] += 1
                    blocks.append({
                        "task_id": int(task.get("id") or 0),
                        "title": str(task.get("title") or ""),
                        "subject": str(task.get("subject") or ""),
                        "kind": str(task.get("kind") or "homework"),
                        "priority": str(task.get("priority") or "medium"),
                        "date": day.isoformat(),
                        "start": clock_text(cursor2), "end": clock_text(cursor2 + room), "minutes": room,
                        "reason": f"按你指定的时间段 {clock_text(ps)}–{clock_text(pe)}",
                    })
                    w["remaining"] -= room
                    w["scheduled"] += room
                    cursor2 += room
                    # 学习结束后休息；若还有剩余但剩余时间不够「休息 + 最短一段学习」，就到此为止，不再硬塞一段
                    if cursor2 + break_min + MIN_BLOCK_MINUTES <= seg_end:
                        cursor2 += break_min
                    elif w["remaining"] > 0:
                        break

        for slot_start, slot_end in by_weekday.get(day.weekday(), []):
            # 可支配时段先扣掉当天课程占用，只在本节课之外的空闲区间里排学习块
            for seg_start, seg_end in subtract_busy_intervals(slot_start, slot_end, busy_today):
                cursor = seg_start
                if day == today:
                    cursor = max(cursor, _round_up(today_minute, 5))
                while cursor + MIN_BLOCK_MINUTES <= seg_end:
                    now_dt = _at(day, cursor)
                    chosen: tuple[dict[str, Any], int] | None = None
                    for w in work:
                        if w["remaining"] <= 0 or w.get("prefixed"):
                            continue
                        room = min(seg_end - cursor, max_block, w["remaining"])
                        dl_room = int((w["deadline"] - now_dt).total_seconds() // 60)
                        room = min(room, dl_room)
                        if room >= MIN_BLOCK_MINUTES:
                            chosen = (w, room)
                            break
                    if chosen is None:
                        break
                    w, room = chosen
                    if room >= 15:
                        room = (room // 5) * 5
                    end_dt = now_dt + timedelta(minutes=room)
                    w["parts"] += 1
                    reason_bits = [
                        f"截止还有 {_humanize(w['deadline'] - now_dt)}",
                        f"{PRIORITY_LABELS.get(str(w['task'].get('priority')), '中')}优先级",
                    ]
                    if w["total"] > max_block:
                        reason_bits.append(f"第 {w['parts']} 段")
                    blocks.append({
                        "task_id": int(w["task"].get("id") or 0),
                        "title": str(w["task"].get("title") or ""),
                        "subject": str(w["task"].get("subject") or ""),
                        "kind": str(w["task"].get("kind") or "homework"),
                        "priority": str(w["task"].get("priority") or "medium"),
                        "date": day.isoformat(),
                        "start": clock_text(cursor),
                        "end": clock_text(cursor + room),
                        "minutes": room,
                        "reason": "；".join(reason_bits),
                    })
                    w["remaining"] -= room
                    w["scheduled"] += room
                    cursor += room
                    if cursor + break_min + MIN_BLOCK_MINUTES <= seg_end:
                        cursor += break_min
                    elif w["remaining"] > 0:
                        break
        day += timedelta(days=1)

    for w in work:
        if w["remaining"] <= 0:
            continue
        title = str(w["task"].get("title") or "")
        if w["deadline"] <= now:
            warnings.append(f"「{title}」已过截止时间，未排入计划；请先处理或调整截止时间。")
        elif w["deadline"] <= _at(end_day, 24 * 60):
            warnings.append(f"「{title}」在截止前还有 {w['remaining']} 分钟排不进去，可增加可支配时段或降低预计用时。")
        else:
            warnings.append(f"「{title}」还有 {w['remaining']} 分钟超出本周期（{horizon_days} 天）范围，未排入。")

    if not blocks and not warnings:
        if not by_weekday:
            warnings.append("还没有可支配时段：先在下方添加每周可用的学习时间，再生成计划。")
        else:
            warnings.append("当前没有需要排程的未完成任务。")

    blocks.sort(key=lambda b: (b["date"], b["start"]))
    return {
        "mode": "rule",
        "horizon_days": horizon_days,
        "blocks": blocks,
        "warnings": warnings,
        "summary": "",
        "scheduled_minutes": sum(int(b["minutes"]) for b in blocks),
        "scheduled_tasks": sum(1 for w in work if w["scheduled"] > 0 and w["remaining"] <= 0),
        "pending_tasks": sum(1 for w in work if w["remaining"] > 0),
        "study_minutes": int(max_block),
        "rest_minutes": int(break_min),
    }


# ---------------------------------------------------------------------------
# 模板拆解 / 规则口语解析
# ---------------------------------------------------------------------------

_BREAKDOWN_RATIOS: dict[str, tuple[tuple[str, float], ...]] = {
    "homework": (("读懂题目与要求", 0.15), ("完成主体部分", 0.60), ("检查、订正并提交", 0.25)),
    "review": (("梳理知识点框架", 0.30), ("做例题与配套练习", 0.45), ("整理错题与疑点", 0.25)),
    "preview": (("通读教材并标出重点", 0.50), ("列出疑问清单", 0.30), ("试做课后基础题", 0.20)),
    "reading": (("通读并划出重点", 0.45), ("整理笔记与摘要", 0.35), ("回顾要点并写出问题", 0.20)),
    "project": (("拆分需求并收集资料", 0.25), ("完成主体实现", 0.50), ("测试、整理与提交", 0.25)),
    "exam": (("过一遍知识清单", 0.35), ("做一套模拟题", 0.45), ("复盘错题与易忘点", 0.20)),
}


def template_breakdown(minutes: Any, kind: str = "homework") -> list[dict[str, Any]]:
    """无 Key 时的模板拆解：按任务类型给出 3 个按比例分配时长的子任务。

    每项至少 10 分钟、按 5 分钟取整，总和严格等于总时长（先按比例，再把差额并入主体项）。
    """
    try:
        total = int(minutes)
    except (TypeError, ValueError):
        total = 60
    total = max(30, min(MAX_MINUTES, total))
    ratios = _BREAKDOWN_RATIOS.get(kind, _BREAKDOWN_RATIOS["homework"])
    alloc = [max(MIN_MINUTES, int(round(total * ratio / 5.0)) * 5) for _, ratio in ratios]
    while sum(alloc) > total:
        idx = max(range(len(alloc)), key=lambda i: alloc[i])
        if alloc[idx] <= MIN_MINUTES:
            break
        alloc[idx] -= min(5, alloc[idx] - MIN_MINUTES)
    diff = total - sum(alloc)
    if diff > 0:
        alloc[1 if len(alloc) > 1 else 0] += diff
    return [{"title": label, "minutes": alloc[i]} for i, (label, _) in enumerate(ratios)]


_WEEKDAY_WORDS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _to_int(token: Any) -> int | None:
    """把阿拉伯数字或简单中文数字（一 … 十、十一 … 二十三）转为整数。"""
    text = str(token or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text in _CN_DIGITS:
        return _CN_DIGITS[text]
    if text == "十":
        return 10
    if text.startswith("十") and len(text) == 2 and text[1] in _CN_DIGITS:
        return 10 + _CN_DIGITS[text[1]]
    if len(text) == 2 and text[1] == "十" and text[0] in _CN_DIGITS:
        return _CN_DIGITS[text[0]] * 10
    if len(text) == 3 and text[1] == "十" and text[0] in _CN_DIGITS and text[2] in _CN_DIGITS:
        return _CN_DIGITS[text[0]] * 10 + _CN_DIGITS[text[2]]
    return None
_PERIOD_DEFAULT_MINUTES = {
    "上午": 9 * 60, "早上": 9 * 60, "早晨": 9 * 60, "中午": 12 * 60,
    "下午": 15 * 60, "傍晚": 18 * 60, "晚上": 20 * 60, "夜里": 21 * 60, "晚": 20 * 60,
}
_SUBJECT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("高等数学", ("高数", "数学", "微积分", "线性代数", "线代", "概率论", "概率", "高代")),
    ("大学英语", ("英语", "四级", "六级", "雅思", "托福", "单词", "听力", "口语")),
    ("程序设计", ("编程", "代码", "python", "java", "c语言", "c++", "算法", "数据结构", "程序", "前端", "网页")),
    ("考试冲刺", ("考试", "期末", "期中", "考研", "模拟考", "测验")),
    ("专业课", ("专业", "操作系统", "计算机网络", "数据库", "组成原理", "编译原理", "电路", "力学")),
    ("通识课", ("通识", "思政", "近代史", "历史", "哲学", "选修", "马原", "毛概")),
)
_KIND_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("exam", ("考试", "期末", "期中", "测验", "模拟考")),
    ("project", ("项目", "大作业", "课程设计", "课设", "开题", "结题")),
    ("review", ("复习", "背", "刷题", "整理", "错题", "巩固")),
    ("preview", ("预习", "提前看")),
    ("reading", ("阅读", "读完", "看书", "文献")),
    ("homework", ("作业", "习题", "练习", "报告", "实验", "论文", "作文", "题")),
)


def _rule_day(text: str, now: datetime) -> date | None:
    """从口语中抽取日期（不含钟点）；没提日期返回 None。"""
    day: date | None = None
    match = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?", text)
    if match:
        month, day_num = int(match.group(1)), int(match.group(2))
        try:
            candidate = date(now.year, month, day_num)
            if candidate < now.date() - timedelta(days=1):
                candidate = date(now.year + 1, month, day_num)
            return candidate
        except ValueError:
            return None
    for word, offset in (("大后天", 3), ("后天", 2), ("明晚", 1), ("明早", 1), ("明天", 1), ("明日", 1),
                         ("今天", 0), ("今日", 0), ("今晚", 0), ("今早", 0)):
        if word in text:
            return now.date() + timedelta(days=offset)
    weeks = re.search(r"(下+)?(?:周|星期|礼拜)([一二三四五六日天])", text)
    if weeks:
        target = _WEEKDAY_WORDS[weeks.group(2)]
        ahead = (target - now.weekday()) % 7
        if weeks.group(1):
            ahead += 7
        return now.date() + timedelta(days=ahead)
    after_days = re.search(r"(\d+)\s*天后", text)
    if after_days:
        return now.date() + timedelta(days=int(after_days.group(1)))
    return None


_CLOCK_RE = re.compile(r"(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*[点时:：]\s*(半|\d{1,2}|[一二三四五六七八九十]{1,2})?")


def _rule_clock_minutes(text: str, period: str) -> int | None:
    m = _CLOCK_RE.search(text)
    if not m:
        return None
    hour = _to_int(m.group(1)) or 0
    minute = 0
    tail = m.group(2)
    if tail == "半":
        minute = 30
    elif tail:
        minute = _to_int(tail) or 0
    if period in ("下午", "傍晚", "晚上", "夜里", "晚") and hour < 12:
        hour += 12
    elif period == "中午" and hour < 11:
        hour += 12
    elif period == "上午" and hour == 12:
        hour = 0
    elif not period and 1 <= hour <= 6:
        # 没写午别也不像凌晨检查：按下午/晚上理解
        hour += 12
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour * 60 + minute
    return None


def _range_fix(s: int, e: int, period: str, source: str) -> tuple[int | None, int | None]:
    """把时间段的起止分钟按午别/常识补全为 24 小时制；不合法返回 (None, None)。"""
    def _adj(value: int, is_end: bool) -> int:
        hour, minute = divmod(value, 60)
        ctx = period
        if not ctx and 1 <= hour <= 6:
            ctx = "下午"
        if ctx in ("下午", "傍晚", "晚上", "夜里", "晚") and hour < 12:
            return (hour + 12) * 60 + minute
        if ctx == "中午" and hour < 11:
            return (hour + 12) * 60 + minute
        if ctx == "上午" and hour == 12:
            return minute
        return value

    s2 = _adj(s, False)
    e2 = _adj(e, True)
    # 「上午 10 点到 12 点」的 12 点指正午 12:00（_adj 把上午 12 点当成 0 点，会让结束早于开始）
    if period == "上午" and e // 60 == 12 and e2 <= s2:
        e2 = 12 * 60 + (e % 60)
    if not (0 <= s2 < e2 <= 1440):
        return None, None
    return s2, e2


def extract_time_range(text: str, now: datetime) -> tuple[int, int] | None:
    """解析口语里的“时间段”：3点到5点 / 3-5点 / 下午三点到五点 / 两点半到四点 / 下午三点开始 / 9点到11点半。

    返回 (开始分钟, 结束分钟)；没有时间段返回 None。只有“开始”没有“结束”时按 60 分钟估。
    """
    source = _inline(text)
    # 全角连接符统一
    source = source.replace("～", "到").replace("~", "到").replace("—", "到").replace("–", "到").replace("-", "-")
    # 「前」表示截止（三点前交 = 截止三点），不参与时间段识别
    source_wo_qian = re.sub(r"(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?\s*(?:之)?前", "", source)
    source_wo_qian = re.sub(r"(\d{1,2})\s*[:：]\s*(\d{2})\s*(?:之)?前", "", source_wo_qian)
    period = ""
    pm = re.search(r"(上午|早上|早晨|中午|下午|傍晚|晚上|夜里|晚)", source_wo_qian)
    if pm:
        period = pm.group(1)

    def _apply_period(minutes: int, anchor: str = "") -> int:
        nonlocal period
        hour, minute = divmod(minutes, 60)
        ctx = period or anchor
        if ctx in ("下午", "傍晚", "晚上", "夜里", "晚") and hour < 12:
            hour += 12
        elif ctx == "中午" and hour < 11:
            hour += 12
        elif ctx == "上午" and hour == 12:
            hour = 0
        return hour * 60 + minute

    # 3 点到 5 点 / 三点到五点 / 3点到5点半
    m = re.search(
        r"(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?\s*(?:到|至|~|－|—|-)\s*"
        r"(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?", source_wo_qian)
    if m:
        s = (_to_int(m.group(1)) or 0) * 60 + (30 if m.group(2) else 0)
        e = (_to_int(m.group(3)) or 0) * 60 + (30 if m.group(4) else 0)
        s2, e2 = _range_fix(s, e, period, source)
        if s2 is not None:
            return s2, e2
        return None

    # 3-5 点 / 3:30-5:00（第二个带冒号）
    m = re.search(
        r"(?<![\d一-九])(\d{1,2})\s*(?:点\s*)?(?:[:：]\s*(\d{2}))?\s*(?:到|至|-|~)\s*"
        r"(\d{1,2})\s*[:：]\s*(\d{2})", source_wo_qian)
    if m:
        s = int(m.group(1)) * 60 + (int(m.group(2)) if m.group(2) else 0)
        e = int(m.group(3)) * 60 + int(m.group(4))
        if 0 <= s < e <= 1440:
            return _apply_period(s), _apply_period(e) if _apply_period(e) > _apply_period(s) else e

    # 3-5 点（“下午3-5点”）
    m = re.search(r"(?<![\d一-九])(\d{1,2})\s*(?:点)?\s*(?:到|至|-|~)\s*(\d{1,2})\s*点", source_wo_qian)
    if m:
        s, e = int(m.group(1)) * 60, int(m.group(2)) * 60
        if 0 <= s < e <= 1440:
            s2 = _apply_period(s)
            e2 = _apply_period(e) if _apply_period(e) > s2 else e
            if 0 <= s2 < e2 <= 1440:
                return s2, e2

    # 只要写了“到/至/-”，哪怕前后只带一个「点」字也认；上面未命中时兜底
    m = re.search(r"(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*[点时:：]?\s*(半)?\s*(?:到|至|~|－|—|-)\s*(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*[点时:：]?\s*(半)?", source)
    if m and ("到" in m.group(0) or "至" in m.group(0) or "-" in m.group(0) or "~" in m.group(0)):
        s = (_to_int(m.group(1)) or 0) * 60 + (30 if m.group(2) else 0)
        e = (_to_int(m.group(3)) or 0) * 60 + (30 if m.group(4) else 0)
        s2, e2 = _apply_period(s), _apply_period(e)
        if e2 <= s2 and period in ("下午", "傍晚", "晚上", "夜里", "晚"):
            e2 += 12 * 60
        if 0 <= s2 < e2 <= 1440:
            return s2, e2

    # 只有开始：3 点开始 / 下午3点开始复习2小时（明说时长时以时长为段长，未说按 60 分钟估）
    m = re.search(r"(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?\s*(?:开始|起|之后|以后|后)", source_wo_qian)
    if m:
        s = (_to_int(m.group(1)) or 0) * 60 + (30 if m.group(2) else 0)
        s = _apply_period(s)
        e = s + (_explicit_duration(source) or 60)
        if 0 <= s < e <= 1440:
            return s, e

    # 只有时段：上午 / 下午 / 晚上 + 单个钟点（“周五下午2点开组会” = 14:00 起 60 分钟）
    # 但若同时明说了时长（“上午10点……需要3小时”），这个钟点是截止时刻而不是时间段，交给时长/截止解析
    if period and _explicit_duration(source) is None:
        one = _CLOCK_RE.search(source_wo_qian)
        if one:
            hour = _to_int(one.group(1)) or 0
            minute = 30 if one.group(2) == "半" else (_to_int(one.group(2)) or 0 if one.group(2) else 0)
            s = hour * 60 + minute
            if period in ("下午", "傍晚", "晚上", "夜里", "晚") and hour < 12:
                s += 12 * 60
            elif period == "中午" and hour < 11:
                s += 12 * 60
            if 0 <= s < 1440:
                return s, min(1440, s + 60)
    return None


_EXPLICIT_DURATION_RE = re.compile(
    r"半小时|个半\s*小时|一个半|(?:\d+(?:\.\d+)?|两|二|三|四|五|六|七|八|九|十|十一|十二)\s*个?\s*半?\s*小时|\d+\s*分钟"
)


def _explicit_duration(text: str) -> int | None:
    """文本是否明说了时长（如“3小时”“半小时”“40分钟”）；有则返回分钟数，没有返回 None。"""
    source = _inline(text)
    if not _EXPLICIT_DURATION_RE.search(source):
        return None
    norm = source.replace("一个半小时", "1.5小时").replace("一个半钟头", "1.5小时").replace("个半小时", ".5小时")
    if "半小时" in norm:
        return 30
    m = re.search(r"(\d+(?:\.\d+)?)\s*个?\s*小时", norm)
    if m:
        return int(round(float(m.group(1)) * 60))
    cm = re.search(r"(一|二|两|三|四|五|六|七|八|九|十|十一|十二)\s*个?\s*(半)?\s*小时", norm)
    if cm:
        return (_to_int(cm.group(1)) or 1) * 60 + (30 if cm.group(2) else 0)
    m = re.search(r"(\d+)\s*分钟", norm)
    if m:
        return int(m.group(1))
    return 60


def _rule_deadline(text: str, now: datetime) -> datetime:
    """从口语中抽取截止时间：日期词（今天/明天/周X/12月20日）+ 时段与钟点。"""
    day: date | None = None
    match = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?", text)
    if match:
        month, day_num = int(match.group(1)), int(match.group(2))
        try:
            candidate = date(now.year, month, day_num)
            if candidate < now.date() - timedelta(days=1):
                candidate = date(now.year + 1, month, day_num)
            day = candidate
        except ValueError:
            day = None
    if day is None:
        for word, offset in (("大后天", 3), ("后天", 2), ("明天", 1), ("明日", 1), ("今天", 0), ("今日", 0), ("今晚", 0), ("今早", 0)):
            if word in text:
                day = now.date() + timedelta(days=offset)
                break
    if day is None:
        weeks = re.search(r"(下+)?(?:周|星期|礼拜)([一二三四五六日天])", text)
        if weeks:
            target = _WEEKDAY_WORDS[weeks.group(2)]
            ahead = (target - now.weekday()) % 7
            if weeks.group(1):
                ahead += 7
            day = now.date() + timedelta(days=ahead)
    if day is None:
        after_days = re.search(r"(\d+)\s*天后", text)
        if after_days:
            day = now.date() + timedelta(days=int(after_days.group(1)))

    period = ""
    period_match = re.search(r"(上午|早上|早晨|中午|下午|傍晚|晚上|夜里|晚)", text)
    if period_match:
        period = period_match.group(1)

    clock: int | None = None
    clock_match = re.search(r"(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*[点时:：]\s*(半|\d{1,2}|[一二三四五六七八九十]{1,2})?", text)
    if clock_match:
        hour = _to_int(clock_match.group(1)) or 0
        minute = 0
        tail = clock_match.group(2)
        if tail == "半":
            minute = 30
        elif tail:
            minute = _to_int(tail) or 0
        if period in ("下午", "傍晚", "晚上", "夜里", "晚") and hour < 12:
            hour += 12
        elif period == "中午" and hour < 11:
            hour += 12
        elif period == "上午" and hour == 12:
            hour = 0
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            clock = hour * 60 + minute
    if clock is None:
        clock = _PERIOD_DEFAULT_MINUTES.get(period, 22 * 60)

    if day is None:
        day = now.date()
        if clock <= now.hour * 60 + now.minute:
            day = day + timedelta(days=1)
    return _at(day, clock)


_TITLE_NOISE_RE = re.compile(
    r"(大概|大约|左右|之前|前|截止|为止|需要|要交|要|得|必须|一定|务必|记得|别忘了|最好|得把|要记得|顺带|顺便|然后|接着|另外|还有|以及|很急|急|尽快|马上|重要)"
)
_TITLE_FILLER_RE = re.compile(r"^(我|我要|我得|我想|我得要|我要把|把|将|去|来|再去|先|先要|今天|明天|后天|今晚|今早|明早|明晚|然后|接着|另外|还有|以及|这个|那个|一下)$")


_TITLE_KEEP_WORDS = (("考前", "\u0001"), ("要点", "\u0002"))


def _clean_title(raw: str) -> str:
    """兜底清理规则解析出来的标题：去掉时间词、时长、口语填充词，只留动作与对象。"""
    text = _inline(raw)
    for word, mark in _TITLE_KEEP_WORDS:
        text = text.replace(word, mark)
    for pattern in (
        r"(今天|今日|明天|明日|后天|大后天|今晚|今早|明早|明晚)",
        r"(下+)?(?:周|星期|礼拜)[一二三四五六日天]",
        r"\d{1,2}\s*月\s*\d{1,2}\s*[日号]?",
        r"\d+\s*天后",
        r"(上午|早上|早晨|中午|下午|傍晚|晚上|夜里|晚)",
        r"(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?\s*(?:到|至|~|－|—|-)\s*(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?",
        r"\d{1,2}\s*(?:点\s*)?(?::\s*\d{2})?\s*(?:到|至|-|~)\s*\d{1,2}\s*[:：]\s*\d{2}",
        r"\d{1,2}\s*(?:点)?\s*(?:到|至|-|~)\s*\d{1,2}\s*点",
        r"(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?\s*(?:开始|起|之后|以后|后)",
        r"(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*[点时:：]\s*(半|\d{1,2}|[一二三四五六七八九十]{1,2})?",
        r"(两|二|三|四|五|六|七|八|九|十|十一|十二)\s*个?\s*半?\s*小时(半)?",
        r"(\d+(?:\.\d+)?\s*(?:个)?\s*小时半?|\d+\s*分钟|半小时|一个半小时|一个半钟头)",
    ):
        text = re.sub(pattern, " ", text)
    text = _TITLE_NOISE_RE.sub(" ", text)
    text = re.sub(r"^(周末|月末|月底|月中|年初|年底|学期末|放学|上课|下课|开学|早八|晚自习)\s*", "", text)
    text = re.sub(r"[，。；、,.;：:！!？?\s]+", " ", text).strip()
    tokens = [tok for tok in text.split() if tok and not _TITLE_FILLER_RE.match(tok)]
    out = " ".join(tokens).strip().strip("–—~～-－ ")
    for word, mark in _TITLE_KEEP_WORDS:
        out = out.replace(mark, word)
    return out.strip("–—~～-－ ")


def rule_parse_task_text(text: str, now: datetime | None = None) -> dict[str, Any]:
    """无 Key 时把口语描述解析为任务草稿：时长、截止时间、科目、类型与优先级。"""
    now = (now or datetime.now()).replace(second=0, microsecond=0)
    source = _inline(text)
    lowered = source.lower()

    minutes = 60
    norm = source.replace("一个半小时", "1.5小时").replace("一个半钟头", "1.5小时").replace("个半小时", ".5小时")
    if "半小时" in source and "半" in source and "1.5小时" not in norm and "个半小时" not in source:
        minutes = 30
    else:
        num_half = re.search(r"(?<![\d.])(\d+)\s*个?\s*半\s*小时", norm)
        dec_hour = re.search(r"(\d+\.5)\s*个?\s*小时", norm)
        cn_hour = re.search(r"(两|二|三|四|五|六|七|八|九|十|十一|十二)\s*个?\s*(半\s*)?小时(半)?", norm)
        hour_match = re.search(r"(\d+(?:\.\d+)?)\s*个?\s*小时", norm)
        min_match = re.search(r"(\d+)\s*分钟", norm)
        if num_half:
            minutes = int(num_half.group(1)) * 60 + 30
        elif dec_hour:
            minutes = int(round(float(dec_hour.group(1)) * 60))
        elif cn_hour:
            minutes = (_to_int(cn_hour.group(1)) or 0) * 60 + (30 if (cn_hour.group(2) or cn_hour.group(3)) else 0)
        elif hour_match:
            minutes = int(round(float(hour_match.group(1)) * 60))
        elif min_match:
            minutes = int(min_match.group(1))
    minutes = int(max(MIN_MINUTES, min(MAX_MINUTES, round(minutes / 5.0) * 5)))

    range_minutes = extract_time_range(source, now)
    deadline = _rule_deadline(source, now)
    has_deadline_before = bool(re.search(r"(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?\s*(?:之)?前", source)) or ("前" in source and re.search(r"(\d{1,2})\s*[:：]\s*(\d{2})\s*前", source) is not None)
    if range_minutes:
        # 以时间段为单位：任务时长恒等于时间段长度；未写“X 点前”这类截止时，截止取时间段结束时刻
        s_min, e_min = range_minutes
        day = _rule_day(source, now)
        if day is None:
            day = now.date()
            if e_min <= now.hour * 60 + now.minute:
                day = day + timedelta(days=1)
        if not has_deadline_before:
            deadline = _at(day, e_min)
        minutes = int(max(MIN_MINUTES, min(MAX_MINUTES, round((e_min - s_min) / 5.0) * 5)))

    subject = "其他"
    for name, words in _SUBJECT_KEYWORDS:
        if any(word in lowered for word in words):
            subject = name
            break

    kind = ""
    for name, words in _KIND_KEYWORDS:
        if any(word in lowered for word in words):
            kind = name
            break
    if not kind:
        kind = "review" if subject == "考试冲刺" else "homework"

    priority = "medium"
    if any(word in source for word in ("急", "尽快", "马上", "重要")):
        priority = "high"
    elif any(word in source for word in ("不急", "有空", "随便", "慢慢")):
        priority = "low"

    title = _clean_title(source)
    title = truncate(title, 40) if len(title) >= 2 else "学习任务"

    result = {
        "title": title,
        "subject": subject,
        "kind": kind,
        "priority": priority,
        "minutes": minutes,
        "deadline": deadline.strftime("%Y-%m-%d %H:%M"),
    }
    if range_minutes:
        result["start"] = clock_text(range_minutes[0])
        result["end"] = clock_text(range_minutes[1])
    return result


MAX_TEXT_TASKS = 40
_DAY_WORD_RE = re.compile(
    r"(今天|今日|明天|明日|后天|大后天|今晚|今早|明早|明晚|下+周|这周|本周|周末|周[一二三四五六日天]|星期[一二三四五六日天]|礼拜[一二三四五六日天]"
    r"|\d{1,2}\s*月\s*\d{1,2}\s*[日号]?|\d+\s*天后)"
)
_PERIOD_WORD_RE = re.compile(r"(上午|早上|早晨|中午|下午|傍晚|晚上|夜里|晚)")
_BEFORE_DEADLINE_RE = re.compile(
    r"(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?\s*(?:之)?前|\d{1,2}\s*[:：]\s*\d{2}\s*前"
)
# 用于在一个标点从句内部发现「多个时间段」（“2-4点写高数 4-6点写英语”）
_RANGE_CONNECTOR = r"(?:到|至|~|～|－|—|–|-)"   # 含 en dash「–」、em dash「—」、全角波浪线
_RANGE_TOKEN_RE = re.compile(
    r"(?:上午|早上|早晨|中午|下午|傍晚|晚上|夜里|晚)?\s*(?:"
    r"(?:\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*半?\s*" + _RANGE_CONNECTOR + r"\s*(?:\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*半?"
    r"|\d{1,2}\s*(?:点\s*)?(?::\s*\d{2})?\s*" + _RANGE_CONNECTOR + r"\s*\d{1,2}\s*[:：]\s*\d{2}"
    r"|\d{1,2}\s*(?:点)?\s*" + _RANGE_CONNECTOR + r"\s*\d{1,2}\s*点"
    r"|(?:\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*半?\s*(?:开始|起|之后|以后|后)"
    r")"
)
# 纯日期小标题（如「12月26日周六」「明天」「今天下午」）：只说明日期，后面紧跟当天的时间段
_DATE_HEADER_RE = re.compile(
    r"^(今天|今日|明天|明日|后天|大后天|今晚|今早|明早|明晚|(下+)?(?:周|星期|礼拜)[一二三四五六日天]"
    r"|\d{1,2}\s*月\s*\d{1,2}\s*[日号]?)(\s*(?:周|星期|礼拜)[一二三四五六日天])?"
    r"\s*(上午|早上|早晨|中午|下午|傍晚|晚上|夜里)?$"
)


def _split_inline_periods(clause: str) -> list[str]:
    """一个标点从句里出现多个时间段时，在后续时间段前切开，使每个时间段各自成段。"""
    matches = list(_RANGE_TOKEN_RE.finditer(clause))
    if len(matches) < 2:
        return [clause]
    pieces: list[str] = []
    for i in range(1, len(matches)):
        piece = clause[matches[i - 1].start() if i > 1 else 0: matches[i].start()].strip("，,、 ")
        if piece:
            pieces.append(piece)
    tail = clause[matches[-1].start():].strip("，,、 ")
    if tail:
        pieces.append(tail)
    return pieces or [clause]


def split_task_segments(text: str) -> list[str]:
    """按「时间段」把一句话切成任务片段（单位是时间段，不是事情内容）。

    - 每个明确的时间段（“下午 2 点到 4 点”“14:00-16:00”“晚上 7-8 点”“三点开始”）各成一条；
    - 同一时间段内说了几件事、或没带时间的从句，都并入该时间段，不再按内容拆；
    - 整句话没有任何时间段时，整句作为唯一一条。
    """
    source = _inline(text)
    clauses: list[str] = []
    for chunk in re.split(r"[；;。\n]+", source):
        for clause in re.split(r"[，,]+", chunk):
            clause = clause.strip()
            if clause:
                clauses.extend(_split_inline_periods(clause))
    if not clauses:
        return []

    def has_period(part: str) -> bool:
        return extract_time_range(part, datetime.now()) is not None

    groups: list[list[str]] = []
    current: list[str] = []

    def flush() -> None:
        nonlocal current
        if current:
            groups.append(current)
        current = []

    for clause in clauses:
        if has_period(clause):
            if any(has_period(c) for c in current):
                flush()
            current.append(clause)
        elif _DATE_HEADER_RE.match(clause):
            # 纯日期小标题（「12月26日周六」「明天」）属于它后面那一天：先收尾上一天
            if any(has_period(c) for c in current):
                flush()
            current.append(clause)
        else:
            current.append(clause)
    if current:
        groups.append(current)
    if not any(any(has_period(c) for c in g) for g in groups):
        return [source]
    return ["，".join(g) for g in groups if g]


def rule_parse_tasks_text(text: str, now: datetime | None = None) -> list[dict[str, Any]]:
    """离线规则：以时间段为单位拆成任务草稿（每个时间段一条；无时间段则整句一条）。"""
    now = (now or datetime.now()).replace(second=0, microsecond=0)
    source = _inline(text)
    drafts: list[dict[str, Any]] = []
    for part in split_task_segments(source):
        cleaned = re.sub(r"^(还有|另外|以及|顺便|然后|接着|并且|加上|同时|之后|再|接下来)[，,、\s]*", "", part).strip("，,、 ")
        if len(cleaned) < 2:
            continue
        draft = rule_parse_task_text(cleaned, now)
        if drafts:
            prev = drafts[-1]
            has_qian = bool(_BEFORE_DEADLINE_RE.search(cleaned))
            # 同一段话里省略午别的后续时间段（“下午 2-4 点…，4-6 点…”）：沿用上一条的下午/晚上语境
            # 只对同一天内、用「点」写且省略午别的后续段生效；带冒号的 24 小时制时刻或写了新日期的段不搬
            if (prev.get("start") and draft.get("start") and draft.get("end")
                    and not _PERIOD_WORD_RE.search(cleaned) and not _DAY_WORD_RE.search(cleaned)
                    and ":" not in cleaned and "：" not in cleaned):
                ps, cs, ce = minute_of_day(prev["start"]), minute_of_day(draft["start"]), minute_of_day(draft["end"])
                if ps is not None and ps >= 720 and cs is not None and ce is not None and ce <= 720 and ce + 720 <= 1440:
                    draft["start"], draft["end"] = clock_text(cs + 720), clock_text(ce + 720)
                    if not has_qian:
                        draft["deadline"] = prev["deadline"][:10] + " " + draft["end"]
            # 本条没写日期：沿用上一条的日期
            if not _DAY_WORD_RE.search(cleaned):
                prev_date = str(prev.get("deadline") or "")[:10]
                if prev_date:
                    if has_qian:
                        t = str(draft.get("deadline") or "")[11:16]
                    else:
                        t = draft.get("end") or str(draft.get("deadline") or "")[11:16]
                    if t:
                        draft["deadline"] = prev_date + " " + t
        drafts.append(draft)
        if len(drafts) >= MAX_TEXT_TASKS:
            break
    return drafts or [rule_parse_task_text(source, now)]


# ---------------------------------------------------------------------------
# 月历网格（任务日历视图）
# ---------------------------------------------------------------------------

_PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}

# 一天的时间轴固定显示 06:00–23:00（17 小时 = 1020 分钟）
DAY_AXIS_START = 6 * 60
DAY_AXIS_END = 23 * 60
DAY_AXIS_MINUTES = DAY_AXIS_END - DAY_AXIS_START
# 月历圆环：颜色映射闲忙（绿=闲、黄=适中、红=忙；由未完成任务时长判定），弧长为当天总任务时长占 06:00–23:00 时间轴的比例
LOAD_LABELS = {"free": "闲", "medium": "适中", "busy": "忙"}


def day_fill_pct(minutes: int) -> int:
    """当天任务总时长占 06:00–23:00 时间轴（1020 分钟）的百分数（用于月历圆环弧长）。

    0 分钟 → 0；非零至少 1%，向上取整，封顶 100%（不直接显示百分数）。
    """
    total = max(0, int(minutes or 0))
    if total <= 0:
        return 0
    return min(100, max(1, int(math.ceil(total * 100.0 / DAY_AXIS_MINUTES - 1e-9))))


def day_occupancy(task_minutes: int, course_minutes: int = 0) -> dict[str, Any]:
    """当天的占用构成（单个圆环上的两段弧）。

    - total_pct：总时长（任务 + 课程）占 06:00–23:00 时间轴的百分数 = 红/绿弧长度
    - course_pct：蓝色课程弧长度 = 总弧长 × 课程时长 ÷（课程 + 任务）总时长
    - busy：总占比是否大于 50%（大于用红色，不大于用绿色）；蓝弧始终绘制在最上层覆盖
    """
    task = max(0, int(task_minutes or 0))
    course = max(0, int(course_minutes or 0))
    total = task + course
    ratio = total / DAY_AXIS_MINUTES
    total_pct = day_fill_pct(total)
    course_pct = 0
    if total > 0 and course > 0:
        course_pct = min(total_pct, int(total_pct * course / total + 0.5))
    return {
        "task_minutes": task,
        "course_minutes": course,
        "total_minutes": total,
        "total_pct": total_pct,
        "course_pct": course_pct,
        "busy": ratio > 0.5,
    }


def day_load(minutes: int) -> tuple[str, int]:
    """按「当天未完成任务总时长 ÷ 时间轴（06:00–23:00）时长」判定闲忙档位。

    0 分钟 → free（闲）；占比 ≤ 50% → medium（适中）；> 50% → busy（忙）。
    返回 (档位, 占时间轴的百分数)：百分数由 day_fill_pct 计算（向上取整，非零至少 1%，封顶 100%）。
    """
    total = max(0, int(minutes or 0))
    if total <= 0:
        return "free", 0
    ratio = total / DAY_AXIS_MINUTES
    return ("busy" if ratio > 0.5 else "medium"), day_fill_pct(total)


def axis_geometry(start: int | None, end: int | None) -> tuple[float, float] | None:
    """把一天的起止分钟折算成 06:00–23:00 时间轴上的 (top%, height%)。

    完整落在轴内的块按真实位置定位；完全在 06:00 之前或 23:00 之后的块贴到轴的顶端 / 底端，
    以至少 20 分钟的可见高度显示；跨越轴端点的块裁到轴内。无效区间返回 None。
    """
    if start is None or end is None:
        return None
    s, e = int(start), int(end)
    if e <= s:
        return None
    if e <= DAY_AXIS_START:
        s, e = DAY_AXIS_START, DAY_AXIS_START + min(max(e - s, 20), DAY_AXIS_MINUTES)
    elif s >= DAY_AXIS_END:
        s, e = DAY_AXIS_END - min(max(e - s, 20), DAY_AXIS_MINUTES), DAY_AXIS_END
    else:
        s, e = max(s, DAY_AXIS_START), min(e, DAY_AXIS_END)
    top = (s - DAY_AXIS_START) / DAY_AXIS_MINUTES * 100.0
    height = max(1, e - s) / DAY_AXIS_MINUTES * 100.0
    if top + height > 100.0:
        top = max(0.0, 100.0 - height)
    return round(top, 3), round(height, 3)


# 时间轴自动拉长：默认桌面 30px/小时、移动 26px/小时；块挤在一起时按最小间距放大每小时高度
AXIS_BASE_HOUR_PX = 30
AXIS_MIN_BLOCK_GAP_PX = 26
AXIS_MAX_HOUR_PX = 150


def axis_hour_px(
    geos: list[tuple[float, float]], base_hour_px: int = AXIS_BASE_HOUR_PX,
    min_gap_px: int = AXIS_MIN_BLOCK_GAP_PX, max_hour_px: int = AXIS_MAX_HOUR_PX,
) -> int:
    """根据当天块的拥挤程度决定每小时的像素高度，让时间轴可以自动拉长、块不重叠。

    geos 为各块的 (top%, height%)。默认高度 = 17 × base_hour_px；若相邻两块的起点间隔
    （在 17 小时轴上的百分比）折算后不足 min_gap_px，就按比例放大每小时高度，
    保证相邻块起点至少相隔 min_gap_px；上限 max_hour_px/小时。
    """
    base = max(1, int(base_hour_px))
    need = 17 * base
    tops = sorted({round(float(t), 3) for t, _h in geos if 0.0 <= float(t) < 100.0})
    for a, b in zip(tops, tops[1:]):
        gap = b - a
        if gap > 0:
            need = max(need, min_gap_px * 100.0 / gap)
    hour = need / 17.0
    # 取到 0.5px，避免出现 47.333 这类零碎高度
    hour = math.ceil(hour * 2 - 1e-9) / 2.0
    hour = max(float(base), min(float(max_hour_px), hour))
    return int(hour) if hour == int(hour) else hour


def build_calendar(
    year: int, month: int, tasks: list[dict[str, Any]], today: date | None = None,
) -> dict[str, Any]:
    """把任务按截止日排进「周一起始」的月历网格。

    网格补齐到整周（4–6 行 × 7 列）；单元格含 date / day / in_month / is_today /
    pending（未完成任务数）/ pending_minutes（未完成任务预计分钟合计）/ load_level
    （free 闲 / medium 适中 / busy 忙）/ load_pct（占 06:00–23:00 时间轴的百分数）/
    tasks（按截止时刻、优先级、id 排序）/ count / done（已完成数）/ minutes。
    统计口径只算本月内的任务。
    """
    today = today or date.today()
    first = date(year, month, 1)
    nxt = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    last = nxt - timedelta(days=1)
    grid_start = first - timedelta(days=first.weekday())
    grid_end = last + timedelta(days=6 - last.weekday())

    by_day: dict[date, list[dict[str, Any]]] = {}
    for task in tasks or []:
        deadline = parse_datetime(task.get("deadline"))
        if deadline is not None:
            by_day.setdefault(deadline.date(), []).append(task)

    def _sort_key(task: dict[str, Any]) -> tuple[str, int, int]:
        return (
            str(task.get("deadline") or ""),
            _PRIORITY_RANK.get(str(task.get("priority")), 1),
            int(task.get("id") or 0),
        )

    weeks: list[list[dict[str, Any]]] = []
    total_tasks = total_minutes = done = pending = 0
    day = grid_start
    while day <= grid_end:
        week: list[dict[str, Any]] = []
        for _ in range(7):
            items = sorted(by_day.get(day, []), key=_sort_key)
            in_month = day.month == month and day.year == year
            pending_minutes = sum(int(x.get("minutes") or 0) for x in items if str(x.get("status")) != "done")
            load_level, load_pct = day_load(pending_minutes)
            done_count = sum(1 for x in items if str(x.get("status")) == "done")
            cell = {
                "date": day.isoformat(),
                "day": day.day,
                "in_month": in_month,
                "is_today": day == today,
                "pending": sum(1 for x in items if str(x.get("status")) != "done"),
                "pending_minutes": pending_minutes,
                "load_level": load_level,
                "load_pct": load_pct,
                "tasks": items,
                "count": len(items),
                "done": done_count,
                "minutes": sum(int(t.get("minutes") or 0) for t in items),
            }
            if in_month:
                total_tasks += len(items)
                total_minutes += cell["minutes"]
                done += sum(1 for t in items if t.get("status") == "done")
                pending += sum(1 for t in items if t.get("status") != "done")
            week.append(cell)
            day += timedelta(days=1)
        weeks.append(week)

    return {
        "year": year,
        "month": month,
        "label": f"{year}年{month}月",
        "weeks": weeks,
        "total_tasks": total_tasks,
        "total_minutes": total_minutes,
        "done": done,
        "pending": pending,
        "first": first.isoformat(),
        "last": last.isoformat(),
        "prev": (first - timedelta(days=1)).strftime("%Y-%m"),
        "next": nxt.strftime("%Y-%m"),
    }


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------

def tasks_to_csv(tasks: list[dict[str, Any]]) -> bytes:
    """导出任务列表，UTF-8 BOM 便于 Excel 正确显示中文。"""
    columns = [
        ("id", "编号"), ("title", "标题"), ("subject", "科目"), ("kind", "类型"),
        ("priority", "优先级"), ("minutes", "预计分钟"), ("deadline", "截止时间"),
        ("status", "状态"), ("notes", "备注"), ("created_at", "创建时间"), ("completed_at", "完成时间"),
    ]
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow([label for _, label in columns])
    for task in tasks:
        row = []
        for key, _ in columns:
            value = task.get(key, "")
            if key == "kind":
                value = KIND_LABELS.get(str(value), str(value))
            elif key == "priority":
                value = PRIORITY_LABELS.get(str(value), str(value))
            elif key == "status":
                value = STATUS_LABELS.get(str(value), str(value))
            row.append(value or "")
        writer.writerow(row)
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


# ---------------------------------------------------------------------------
# 课程表：规范化、离线规则解析（AI 抓取失败 / 无 Key 时兜底）
# ---------------------------------------------------------------------------

COURSE_DAY_LABELS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_COURSE_DAY_WORDS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}
# 常见高校节次时间：把「第 3-4 节」换算为具体时间（网页里直接给了时间则以网页为准）
COURSE_PERIOD_TIMES: tuple[tuple[str, str], ...] = (
    ("08:00", "08:45"), ("08:55", "09:40"), ("10:00", "10:45"), ("10:55", "11:40"),
    ("14:00", "14:45"), ("14:55", "15:40"), ("16:00", "16:45"), ("16:55", "17:40"),
    ("19:00", "19:45"), ("19:55", "20:40"), ("20:50", "21:35"), ("21:40", "22:25"),
)
TIMETABLE_SECTIONS: tuple[tuple[str, str, str], ...] = (("morning", "上午", "08:00"), ("afternoon", "下午", "14:00"), ("evening", "晚上", "19:00"))
TIMETABLE_CLASS_RANGE = (10, 180)
TIMETABLE_BREAK_RANGE = (0, 60)
TIMETABLE_MAX_PER_SECTION = 12
TIMETABLE_MAX_TOTAL = 24
_TIMETABLE_DEFAULT_GROUPS = {"morning": (0, 4), "afternoon": (4, 4), "evening": (8, 4)}


def _timetable_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        num = int(default)
    return max(lo, min(hi, num))


def _timetable_clock(value: Any) -> str | None:
    if value is None or isinstance(value, (bool, dict, list, tuple)):
        return None
    mins = minute_of_day(value)
    return clock_text(mins) if mins is not None else None


def default_timetable() -> dict[str, Any]:
    """默认时间表：保留原有 12 节作息（上午 4 / 下午 4 / 晚上 4），之后可由用户自行修改。"""
    sections = []
    for key, label, start in TIMETABLE_SECTIONS:
        a, n = _TIMETABLE_DEFAULT_GROUPS[key]
        periods = [{"start": s, "end": e} for s, e in COURSE_PERIOD_TIMES[a:a + n]]
        sections.append({"key": key, "label": label, "start": periods[0]["start"] if periods else start,
                         "count": len(periods), "periods": periods})
    return {"name": "默认时间表", "class_minutes": 45, "break_minutes": 10, "sections": sections}


def timetable_generate(start: Any, count: Any, class_minutes: Any = 45, break_minutes: Any = 10) -> list[dict[str, str]]:
    """按「第一节课开始时间 + 上课时长 + 课间休息」生成 count 节课（不超过 24:00）。"""
    cursor = minute_of_day(start)
    if cursor is None:
        cursor = 8 * 60
    try:
        target = max(0, min(TIMETABLE_MAX_PER_SECTION, int(count)))
    except (TypeError, ValueError):
        target = 0
    class_m = _timetable_int(class_minutes, 45, *TIMETABLE_CLASS_RANGE)
    break_m = _timetable_int(break_minutes, 10, *TIMETABLE_BREAK_RANGE)
    out: list[dict[str, str]] = []
    for _ in range(target):
        if cursor + class_m > 24 * 60:
            break
        out.append({"start": clock_text(cursor), "end": clock_text(cursor + class_m)})
        cursor += class_m + break_m
    return out


def resize_timetable_section(section: Any, count: Any, class_minutes: Any = 45,
                              break_minutes: Any = 10) -> dict[str, Any]:
    """把某一段（上午 / 下午 / 晚上）的节数改为 count；减少时从末尾删除，增加时接着最后一节往后排。"""
    sec = dict(section) if isinstance(section, dict) else {}
    key = str(sec.get("key") or "morning")
    label = str(sec.get("label") or next((lb for k, lb, _ in TIMETABLE_SECTIONS if k == key), "上午"))
    default_start = next((st for k, _, st in TIMETABLE_SECTIONS if k == key), "08:00")
    existing: list[dict[str, str]] = []
    for entry in (sec.get("periods") or []):
        if isinstance(entry, dict):
            ps, pe = _timetable_clock(entry.get("start")), _timetable_clock(entry.get("end"))
        elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
            ps, pe = _timetable_clock(entry[0]), _timetable_clock(entry[1])
        else:
            continue
        if ps is not None and pe is not None:
            existing.append({"start": ps, "end": pe})
    try:
        target = max(0, min(TIMETABLE_MAX_PER_SECTION, int(count)))
    except (TypeError, ValueError):
        target = len(existing)
    class_m = _timetable_int(class_minutes, 45, *TIMETABLE_CLASS_RANGE)
    break_m = _timetable_int(break_minutes, 10, *TIMETABLE_BREAK_RANGE)
    base_start = _timetable_clock(sec.get("start")) or (existing[0]["start"] if existing else default_start)
    periods = existing[:target]
    if target > len(existing):
        if existing:
            last_end = minute_of_day(existing[-1]["end"])
            cursor = (last_end + break_m) if last_end is not None else minute_of_day(base_start)
        else:
            cursor = minute_of_day(base_start)
        while len(periods) < target and cursor is not None and cursor + class_m <= 24 * 60:
            periods.append({"start": clock_text(cursor), "end": clock_text(cursor + class_m)})
            cursor += class_m + break_m
    return {**sec, "key": key, "label": label, "start": periods[0]["start"] if periods else base_start,
            "count": len(periods), "periods": periods}


def regenerate_timetable(data: Any) -> dict[str, Any]:
    """按当前上课 / 课间时长，从每段第一节课的开始时间重排该段全部节次；节数不变。"""
    tt = normalize_timetable(data)
    for sec in tt["sections"]:
        start = sec["periods"][0]["start"] if sec["periods"] else sec["start"]
        sec["periods"] = timetable_generate(start, len(sec["periods"]), tt["class_minutes"], tt["break_minutes"])
        sec["count"] = len(sec["periods"])
        sec["start"] = sec["periods"][0]["start"] if sec["periods"] else start
    return tt


def normalize_timetable(data: Any) -> dict[str, Any]:
    """把时间表配置规整为 {name, class_minutes, break_minutes, sections[3]}；缺失 / 非法时回落默认值。"""
    defaults = default_timetable()
    if not isinstance(data, dict):
        return defaults
    name = re.sub(r"\s+", " ", str(data.get("name") or "")).strip()[:24] or "默认时间表"
    class_minutes = _timetable_int(data.get("class_minutes", 45), 45, *TIMETABLE_CLASS_RANGE)
    break_minutes = _timetable_int(data.get("break_minutes", 10), 10, *TIMETABLE_BREAK_RANGE)
    raw_sections = data.get("sections")
    by_key: dict[str, dict[str, Any]] = {}
    if isinstance(raw_sections, dict):
        for key, val in raw_sections.items():
            if isinstance(val, dict):
                by_key[str(key)] = val
    elif isinstance(raw_sections, (list, tuple)):
        for idx, val in enumerate(raw_sections):
            if not isinstance(val, dict):
                continue
            key = str(val.get("key") or "").strip()
            if not key and idx < len(TIMETABLE_SECTIONS):
                key = TIMETABLE_SECTIONS[idx][0]
            if key:
                by_key[key] = val
    sections: list[dict[str, Any]] = []
    default_map = {s["key"]: s for s in defaults["sections"]}
    for key, label, start0 in TIMETABLE_SECTIONS:
        default_sec = default_map[key]
        src = by_key.get(key)
        if src is None:
            sections.append({"key": key, "label": label, "start": default_sec["start"],
                             "count": len(default_sec["periods"]), "periods": [dict(p) for p in default_sec["periods"]]})
            continue
        raw_periods = src.get("periods")
        periods: list[dict[str, str]] = []
        if isinstance(raw_periods, (list, tuple)):
            for entry in list(raw_periods)[:TIMETABLE_MAX_PER_SECTION]:
                if isinstance(entry, dict):
                    ps, pe = _timetable_clock(entry.get("start")), _timetable_clock(entry.get("end"))
                elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
                    ps, pe = _timetable_clock(entry[0]), _timetable_clock(entry[1])
                else:
                    continue
                if ps is not None and pe is not None:
                    periods.append({"start": ps, "end": pe})
        elif src.get("count") is not None:
            sec_start = _timetable_clock(src.get("start")) or start0
            periods = timetable_generate(sec_start, src.get("count"), class_minutes, break_minutes)
        sec_start = _timetable_clock(src.get("start")) or (periods[0]["start"] if periods else start0)
        sections.append({"key": key, "label": label, "start": sec_start, "count": len(periods), "periods": periods})
    return {"name": name, "class_minutes": class_minutes, "break_minutes": break_minutes, "sections": sections}


def validate_timetable(data: Any) -> list[str]:
    """校验时间表：名称、上课 / 休息时长范围、每节 end > start、节次依次不重叠、总节数限制。"""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["时间表数据格式不正确。"]
    name = re.sub(r"\s+", " ", str(data.get("name") or "")).strip()
    if not name:
        errors.append("请填写时间表名称。")
    elif len(name) > 24:
        errors.append("时间表名称不超过 24 个字。")
    for field, label, (lo, hi) in (("class_minutes", "每节课上课时长", TIMETABLE_CLASS_RANGE),
                                   ("break_minutes", "课间休息时长", TIMETABLE_BREAK_RANGE)):
        try:
            num = int(round(float(data.get(field))))
        except (TypeError, ValueError):
            num = None
        if num is None or not (lo <= num <= hi):
            errors.append(f"{label}需在 {lo}–{hi} 分钟之间。")
    sections = data.get("sections")
    if not isinstance(sections, (list, tuple)) or not sections:
        errors.append("至少需要保留一节课。")
        return errors
    flat: list[tuple[int, int, str, int]] = []
    total = 0
    for si, sec in enumerate(sections):
        if not isinstance(sec, dict):
            errors.append("时间表分段数据格式不正确。")
            continue
        label = str(sec.get("label") or sec.get("key") or f"第 {si + 1} 段")
        periods = sec.get("periods")
        if not isinstance(periods, (list, tuple)):
            errors.append(f"「{label}」缺少节次时间。")
            continue
        if len(periods) > TIMETABLE_MAX_PER_SECTION:
            errors.append(f"「{label}」最多 {TIMETABLE_MAX_PER_SECTION} 节课。")
        total += len(periods)
        for pi, entry in enumerate(periods, 1):
            if isinstance(entry, dict):
                s_text, e_text = entry.get("start"), entry.get("end")
            elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
                s_text, e_text = entry[0], entry[1]
            else:
                errors.append(f"「{label}」第 {pi} 节时间格式不正确。")
                continue
            s_min, e_min = minute_of_day(s_text), minute_of_day(e_text)
            if s_min is None or e_min is None:
                errors.append(f"「{label}」第 {pi} 节时间格式应为 HH:MM。")
                continue
            if e_min <= s_min:
                errors.append(f"「{label}」第 {pi} 节的结束时间需晚于开始时间。")
                continue
            flat.append((s_min, e_min, label, pi))
    if total > TIMETABLE_MAX_TOTAL:
        errors.append(f"总节数不能超过 {TIMETABLE_MAX_TOTAL} 节。")
    if not flat and not errors:
        errors.append("至少需要保留一节课。")
    for prev, curr in zip(flat, flat[1:]):
        if curr[0] < prev[1]:
            errors.append(f"「{prev[2]}」第 {prev[3]} 节与「{curr[2]}」第 {curr[3]} 节时间重叠，请调整上下课时间。")
            break
    return errors


def timetable_periods(data: Any = None) -> list[tuple[str, str]]:
    """时间表 → 按顺序展开的 [(start, end), ...]，供节次换算使用。"""
    tt = normalize_timetable(data)
    return [(p["start"], p["end"]) for sec in tt["sections"] for p in sec["periods"]]



def course_day_number(value: Any) -> int | None:
    """把 1–7 / 「周一」/「星期一」/「Mon」统一成 1（周一）…7（周日）。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = int(value)
        return num if 1 <= num <= 7 else None
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return course_day_number(int(text))
    for word, num in (("一", 1), ("二", 2), ("三", 3), ("四", 4), ("五", 5), ("六", 6), ("日", 7), ("天", 7)):
        if re.search(rf"(?:周|星期|礼拜)\s*{word}", text):
            return num
    low = text.lower()
    for key, num in (("mon", 1), ("tue", 2), ("wed", 3), ("thu", 4), ("fri", 5), ("sat", 6), ("sun", 7)):
        if low.startswith(key):
            return num
    return None


def _clean_period_times(period_times: Any = None) -> list[tuple[int, int]]:
    """把时间表 / [(start, end)] 规整为有效的分钟对列表；未给出时使用默认作息。"""
    source = period_times if period_times is not None else COURSE_PERIOD_TIMES
    pairs: list[tuple[int, int]] = []
    for entry in source or []:
        if isinstance(entry, dict):
            a, b = entry.get("start"), entry.get("end")
        elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
            a, b = entry[0], entry[1]
        else:
            continue
        s_min, e_min = minute_of_day(a), minute_of_day(b)
        if s_min is not None and e_min is not None and e_min > s_min:
            pairs.append((s_min, e_min))
    if not pairs and source is not COURSE_PERIOD_TIMES:
        return _clean_period_times(None)
    return pairs


def _period_range(value: Any, period_times: Any = None) -> tuple[int, int] | None:
    """把「第3-4节」「3,4」「第5节」按给定时间表解析为 (开始分钟, 结束分钟)。"""
    pairs = _clean_period_times(period_times)
    if isinstance(value, (list, tuple)):
        nums = [int(v) for v in value if str(v).strip().isdigit()]
    else:
        nums = [int(x) for x in re.findall(r"\d{1,2}", str(value or ""))]
    nums = [n for n in nums if 1 <= n <= len(pairs)]
    if not nums:
        return None
    a, b = min(nums), max(nums)
    s, e = pairs[a - 1][0], pairs[b - 1][1]
    if s is None or e is None or e <= s:
        return None
    return s, e


def remap_course_to_timetable(course: Any, old_times: Any, new_times: Any) -> dict[str, Any]:
    """时间表变更后同步课程时间：按旧时间表的「开始时刻 / 结束时刻」匹配节次，再映射到新时间表。

    只有 start 命中旧节次开始、end 命中旧节次结束的课程才会更新；页面直接给了其他时间的课程保持不变。
    """
    if not isinstance(course, dict):
        return {}
    out = dict(course)
    old_pairs, new_pairs = _clean_period_times(old_times), _clean_period_times(new_times)
    ps, pe = minute_of_day(course.get("start")), minute_of_day(course.get("end"))
    if ps is None or pe is None or not old_pairs or not new_pairs:
        return out
    start_idx = next((i for i, (s, _e) in enumerate(old_pairs) if s == ps), None)
    end_idx = next((i for i, (_s, e) in enumerate(old_pairs) if e == pe), None)
    if start_idx is None or end_idx is None:
        return out
    new_start = new_pairs[min(start_idx, len(new_pairs) - 1)][0]
    new_end = new_pairs[min(end_idx, len(new_pairs) - 1)][1]
    if new_end <= new_start:
        return out
    out["start"], out["end"] = clock_text(new_start), clock_text(new_end)
    return out


def remap_courses_to_timetable(courses: Any, old_times: Any, new_times: Any) -> list[dict[str, Any]]:
    return [remap_course_to_timetable(c, old_times, new_times) for c in (courses or [])]


def normalize_course(data: Any, period_times: Any = None) -> dict[str, Any] | None:
    """把一条课程记录规整为 {name, day, start, end, room, weeks, week_start, week_end, week_parity}；无效返回 None。"""
    if not isinstance(data, dict):
        return None
    name = re.sub(r"\s+", " ", str(data.get("name") or data.get("title") or data.get("course") or "")).strip(" ，,;；|")
    name = name[:40]
    if len(name) < 1:
        return None
    day = course_day_number(data.get("day") if data.get("day") is not None else data.get("weekday"))
    if day is None:
        return None
    sm = minute_of_day(data.get("start"))
    em = minute_of_day(data.get("end"))
    period_val = data.get("periods") if data.get("periods") is not None else data.get("period")
    if (sm is None or em is None) and period_val is not None:
        pr = _period_range(period_val, period_times)
        if pr:
            sm, em = pr
    if sm is None or em is None or em <= sm:
        return None
    room = re.sub(r"\s+", " ", str(data.get("room") or data.get("classroom") or data.get("location") or "")).strip(" ，,;；|")
    room = room[:40]
    weeks = str(data.get("weeks") or "").strip()[:40]
    parity = str(data.get("week_parity") or data.get("parity") or "").strip().lower()
    if parity not in ("all", "odd", "even"):
        parity = "odd" if ("单" in weeks and "双" not in weeks) else "even" if ("双" in weeks and "单" not in weeks) else "all"
    ws_raw, we_raw = data.get("week_start"), data.get("week_end")
    try:
        ws = int(ws_raw) if ws_raw not in (None, "") else None
        we = int(we_raw) if we_raw not in (None, "") else None
    except (TypeError, ValueError):
        ws = we = None
    if ws is None or we is None or ws < 1 or we < 1 or ws > we:
        wm = re.search(r"(\d{1,2})\s*[-–—~～至]\s*(\d{1,2})\s*周", weeks)
        if wm:
            ws, we = sorted((int(wm.group(1)), int(wm.group(2))))
        else:
            wm1 = re.search(r"(\d{1,2})\s*周", weeks)
            if wm1 and ws is None:
                ws = we = int(wm1.group(1))
            ws = ws if ws and ws >= 1 else 1
            we = we if we and we >= ws else max(ws, 16)
    if not weeks:
        weeks = f"{ws}-{we}周"
        if parity == "odd":
            weeks += "（单周）"
        elif parity == "even":
            weeks += "（双周）"
    return {
        "name": name, "day": day, "start": clock_text(sm), "end": clock_text(em),
        "room": room, "weeks": weeks, "week_start": ws, "week_end": we, "week_parity": parity,
    }


def normalize_courses(items: Any, period_times: Any = None) -> list[dict[str, Any]]:
    """规范化一批课程并去重，按 星期 → 开始时间 → 名称 排序。"""
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for item in items or []:
        course = normalize_course(item, period_times)
        if not course:
            continue
        key = (course["name"], course["day"], course["start"], course["end"], course["weeks"])
        if key in seen:
            continue
        seen.add(key)
        out.append(course)
    out.sort(key=lambda c: (c["day"], minute_of_day(c["start"]) or 0, c["name"]))
    return out


def _looks_like_room(token: str) -> bool:
    t = token.strip()
    if not t or len(t) > 24:
        return False
    if re.search(r"(教室|教学楼|实验楼|机房|实验室|报告厅|体育馆|校区|讲堂)", t):
        return True
    if re.search(r"[教楼馆室]", t) and re.search(r"\d", t):
        return True
    if re.search(r"[\u4e00-\u9fff]?[A-Za-z]\s*[-－]\s*\d{1,4}$", t):
        return True
    if re.search(r"(?:[A-Za-z]{1,4}\s*[-－]?\s*)?[A-Za-z]?\d{1,2}[-－]\d{2,4}\b", t):
        return True
    if re.fullmatch(r"[A-Za-z]{1,3}\d{3,4}", t):
        return True
    return False


def _looks_like_name(token: str) -> bool:
    t = token.strip()
    if len(t) < 2:
        return False
    if re.fullmatch(r"[\d\s.,%()（）\-–—/]+", t):
        return False
    if re.search(r"(老师|教授|讲师|助教|学分|学时|人数|选课|考试|考查|必修|选修|限选|任选)$", t):
        return False
    return bool(re.search(r"[\u4e00-\u9fff]{2,}|[A-Za-z]{3,}", t))


def rule_parse_courses(text: str, period_times: Any = None) -> list[dict[str, Any]]:
    """离线规则：从课表文本（表格行 / 每行一门课）中抓取 星期、时间段、课程名、教室、上课周期。"""
    source = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    # 先展开「列是星期」的表格（表头行如「节次 | 周一 | 周三」，下面每行是节次 + 各星期格）
    col_days: dict[int, int] = {}
    lines: list[str] = []
    for raw_line in re.split(r"[\n；;]+", source):
        cells = [re.sub(r"\s+", " ", c).strip() for c in re.split(r"[|｜]", raw_line)]
        if len(cells) >= 2 and not re.search(r"\d{1,2}\s*[:：]\s*\d{2}", raw_line):
            mapped = {}
            for idx, cell in enumerate(cells):
                cm = re.search(r"(?:周|星期|礼拜)\s*([一二三四五六日天])", cell)
                if cm and len(cell) <= 10:
                    mapped[idx] = _COURSE_DAY_WORDS[cm.group(1)]
            first_is_weekday = bool(re.search(r"(?:周|星期|礼拜)\s*[一二三四五六日天]", cells[0] if cells else ""))
            if len(mapped) >= 2 or (len(mapped) >= 1 and not first_is_weekday):
                col_days = mapped
                continue
        if col_days and len(cells) >= 2 and not re.search(r"(?:周|星期|礼拜)\s*[一二三四五六日天]", raw_line):
            first = cells[0]
            for idx, day_num in col_days.items():
                if idx < len(cells) and cells[idx]:
                    lines.append(f"{COURSE_DAY_LABELS[day_num - 1]} {first} {cells[idx]}")
            continue
        lines.append(raw_line)
    raw_items: list[dict[str, Any]] = []
    for raw_line in lines:
        line = re.sub(r"[ \t\u3000]+", " ", raw_line).strip()
        if len(line) < 4:
            continue
        dm = re.search(r"(?:周|星期|礼拜)\s*([一二三四五六日天])", line)
        if not dm:
            continue
        day = _COURSE_DAY_WORDS[dm.group(1)]
        used: list[str] = [dm.group(0)]
        sm = em = None
        tm = re.search(r"(\d{1,2})\s*[:：]\s*(\d{2})\s*(?:[-–—~～至到]+)\s*(\d{1,2})\s*[:：]\s*(\d{2})", line)
        if tm:
            sm = int(tm.group(1)) * 60 + int(tm.group(2))
            em = int(tm.group(3)) * 60 + int(tm.group(4))
            used.append(tm.group(0))
        else:
            pm = re.search(r"(?:第\s*)?(\d{1,2})\s*(?:[-–—~～至到、,]\s*(?:第\s*)?(\d{1,2})\s*)?节", line)
            if pm:
                pr = _period_range([pm.group(1), pm.group(2)] if pm.group(2) else [pm.group(1)], period_times)
                if pr:
                    sm, em = pr
                    used.append(pm.group(0))
        if sm is None or em is None or em <= sm:
            continue
        weeks = ""
        parity = "all"
        ws, we = 1, 16
        wm = re.search(r"(\d{1,2})\s*[-–—~～至]\s*(\d{1,2})\s*周", line)
        if wm:
            ws, we = sorted((int(wm.group(1)), int(wm.group(2))))
            weeks = wm.group(0)
            used.append(wm.group(0))
        else:
            wm1 = re.search(r"(?:第\s*)?(\d{1,2})\s*周", line)
            if wm1:
                ws = we = int(wm1.group(1))
                weeks = wm1.group(0)
                used.append(wm1.group(0))
        tail = line[wm.end(): wm.end() + 10] if wm else line
        head = line[:dm.start()]
        odd_hit = ("单" in tail and "双" not in tail) or ("单周" in head)
        even_hit = ("双" in tail and "单" not in tail) or ("双周" in head)
        if odd_hit and not even_hit:
            parity = "odd"
            weeks = weeks if "单" in weeks else (f"{weeks}（单周）" if weeks else "单周")
        elif even_hit and not odd_hit:
            parity = "even"
            weeks = weeks if "双" in weeks else (f"{weeks}（双周）" if weeks else "双周")
        rest = line
        for piece in used:
            if piece:
                rest = rest.replace(piece, " ")
        rest = re.sub(r"(?:周|星期|礼拜)\s*[一二三四五六日天]", " ", rest)
        rest = re.sub(r"[（(]?\s*(?:单周|双周)\s*[）)]?", " ", rest)
        rest = re.sub(r"[ \t\u3000]+", " ", rest).strip()
        tokens = [tok.strip(" ，,;；|·.、-–—") for tok in re.split(r"[|｜\t ]+", rest)]
        tokens = [tok for tok in tokens if tok]
        room = ""
        name = ""
        for tok in tokens:
            clean = re.sub(r"^(?:教室|上课地点|地点|室)[:：]?\s*", "", tok).strip()
            if not room and clean and _looks_like_room(clean):
                room = clean[:40]
        for tok in tokens:
            if tok == room or tok.startswith("教室") and room and room in tok:
                continue
            if _looks_like_name(tok):
                name = tok[:40]
                break
        if not name:
            continue
        raw_items.append({
            "name": name, "day": day, "start": clock_text(max(0, min(1440, sm))), "end": clock_text(max(0, min(1440, em))),
            "room": room, "weeks": weeks or f"{ws}-{we}周", "week_start": ws, "week_end": we, "week_parity": parity,
        })
    return normalize_courses(raw_items, period_times)


def task_time_label(task: dict[str, Any], fallback: datetime | None = None) -> str:
    """月历下方任务列表展示的时间：有计划时间段（开始–结束）就显示「HH:MM–HH:MM」，否则显示截止时刻 HH:MM。"""
    start = minute_of_day(task.get("start"))
    end = minute_of_day(task.get("end"))
    if start is not None and end is not None and end > start:
        return f"{clock_text(start)}–{clock_text(end)}"
    if fallback is not None:
        return clock_text(fallback.hour * 60 + fallback.minute)
    deadline = parse_datetime(task.get("deadline"))
    if deadline is not None:
        return clock_text(deadline.hour * 60 + deadline.minute)
    return ""


# ---------------------------------------------------------------------------
# 学期与「本周课程」
# ---------------------------------------------------------------------------

COURSE_WEEK_MAX = 30


def week_days_for(start_date: Any, week_no: Any) -> list[date]:
    """学期第 week_no 周的 7 天（周一→周日）；week_no < 1 返回空列表。第一周从 start_date 所在周的周一开始。"""
    if isinstance(start_date, datetime):
        base_day = start_date.date()
    elif isinstance(start_date, date):
        base_day = start_date
    else:
        try:
            base_day = date.fromisoformat(str(start_date or "").strip()[:10])
        except ValueError:
            base_day = date.today()
    base_monday = base_day - timedelta(days=base_day.weekday())
    try:
        n = int(week_no)
    except (TypeError, ValueError):
        return []
    if n < 1:
        return []
    ws = base_monday + timedelta(days=(n - 1) * 7)
    return [ws + timedelta(days=i) for i in range(7)]


def week_info(start_date: Any, today: date | None = None) -> dict[str, Any]:
    """按学期「第一周周一」算本周：返回 {week, start, end, days}；还没开学时 week <= 0、days 为空。

    start_date 可以是 date / datetime / 'YYYY-MM-DD'；不是周一时会自动对齐到那一周的周一。
    """
    today = today or date.today()
    if isinstance(start_date, datetime):
        start = start_date.date()
    elif isinstance(start_date, date):
        start = start_date
    else:
        try:
            start = date.fromisoformat(str(start_date or "").strip()[:10])
        except ValueError:
            start = today - timedelta(days=today.weekday())
    start_monday = start - timedelta(days=start.weekday())
    week_no = (today - start_monday).days // 7 + 1
    if week_no < 1:
        return {"week": week_no, "start": start_monday, "end": start_monday + timedelta(days=6), "days": []}
    week_start = start_monday + timedelta(days=(week_no - 1) * 7)
    days = [week_start + timedelta(days=i) for i in range(7)]
    return {"week": week_no, "start": week_start, "end": week_start + timedelta(days=6), "days": days}


def course_in_week(course: dict[str, Any], week_no: int) -> bool:
    """课程在第 week_no 周是否要上（看起止周与单双周）。"""
    try:
        ws = int(course.get("week_start") or 1)
        we = int(course.get("week_end") or 16)
    except (TypeError, ValueError):
        ws, we = 1, 16
    if ws > we:
        ws, we = we, ws
    if week_no < ws or week_no > we:
        return False
    parity = str(course.get("week_parity") or "all")
    if parity == "odd" and week_no % 2 == 0:
        return False
    if parity == "even" and week_no % 2 == 1:
        return False
    return True


def filter_courses_for_week(courses: Any, week_no: int) -> list[dict[str, Any]]:
    """只保留本周要上的课（按 星期 → 开始时间 排序）。"""
    out = [c for c in (courses or []) if isinstance(c, dict) and course_in_week(c, int(week_no))]
    out.sort(key=lambda c: (int(c.get("day") or 1), minute_of_day(c.get("start")) or 0, str(c.get("name") or "")))
    return out


COURSE_TONE_COUNT = 12


def course_tone(name: Any) -> int:
    """按课程名稳定分配 12 个预设色之一（0–11）：同名同色，不保存颜色、不向用户暴露设置。"""
    h = 0
    for ch in str(name or "").strip():
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return h % COURSE_TONE_COUNT


def course_is_past(course: dict[str, Any], week_days: Any = None, now: datetime | None = None) -> bool:
    """本周课程是否已经上过：上课日期早于今天，或今天上课且下课时间不晚于当前时刻。"""
    now = now or datetime.now()
    today = now.date()
    try:
        day = int((course or {}).get("day") or 0)
    except (TypeError, ValueError):
        return False
    if day < 1 or day > 7:
        return False
    course_date: date | None = None
    if week_days and len(week_days) >= day:
        raw = week_days[day - 1]
        if isinstance(raw, datetime):
            course_date = raw.date()
        elif isinstance(raw, date):
            course_date = raw
        elif raw:
            try:
                course_date = date.fromisoformat(str(raw)[:10])
            except ValueError:
                course_date = None
    if course_date is None:
        course_date = today - timedelta(days=today.weekday()) + timedelta(days=day - 1)
    if course_date < today:
        return True
    if course_date > today:
        return False
    end = minute_of_day((course or {}).get("end"))
    if end is None:
        return False
    now_minutes = now.hour * 60 + now.minute + now.second / 60.0
    return end <= now_minutes



# ---------------------------------------------------------------------------
# 课程 → 排程占用（排程避开上课时间）
# ---------------------------------------------------------------------------

def semester_week_no(start_date: Any, day: Any) -> int:
    """某一天是学期第几周（第一周从 start_date 所在周的周一开始；未开学 < 1）。"""
    if isinstance(start_date, datetime):
        base_day = start_date.date()
    elif isinstance(start_date, date):
        base_day = start_date
    else:
        try:
            base_day = date.fromisoformat(str(start_date or "").strip()[:10])
        except ValueError:
            base_day = date.today()
    if isinstance(day, datetime):
        target = day.date()
    elif isinstance(day, date):
        target = day
    else:
        try:
            target = date.fromisoformat(str(day or "").strip()[:10])
        except ValueError:
            return 0
    monday = base_day - timedelta(days=base_day.weekday())
    return (target - monday).days // 7 + 1


def _busy_ranges(busy: Any) -> list[tuple[int, int]]:
    """把占用（(start, end[, name]) / dict / 时间字符串）规整成已合并、按开始排序的分钟区间。"""
    raw: list[tuple[int, int]] = []
    for item in busy or []:
        if isinstance(item, dict):
            a, b = item.get("start"), item.get("end")
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            a, b = item[0], item[1]
        else:
            continue
        s = a if isinstance(a, int) else minute_of_day(a)
        e = b if isinstance(b, int) else minute_of_day(b)
        if s is not None and e is not None and e > s:
            raw.append((int(s), int(e)))
    raw.sort()
    merged: list[tuple[int, int]] = []
    for s, e in raw:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def subtract_busy_intervals(start: Any, end: Any, busy: Any = None) -> list[tuple[int, int]]:
    """[start,end] 去掉占用区间（课程）后剩下的可排空闲区间。"""
    s0 = start if isinstance(start, int) else minute_of_day(start)
    e0 = end if isinstance(end, int) else minute_of_day(end)
    if s0 is None or e0 is None or e0 <= s0:
        return []
    free: list[tuple[int, int]] = []
    cursor = int(s0)
    for bs, be in _busy_ranges(busy):
        if be <= cursor:
            continue
        if bs >= e0:
            break
        if bs > cursor:
            free.append((cursor, min(bs, int(e0))))
        cursor = max(cursor, be)
        if cursor >= e0:
            break
    if cursor < e0:
        free.append((cursor, int(e0)))
    return free


def course_busy_by_date(courses: Any, semester_start: Any, start_day: Any, end_day: Any) -> dict[date, list[tuple[int, int, str]]]:
    """把课程按学期周次展开成 {date: [(开始分钟, 结束分钟, 课程名), ...]}（只含 [start_day, end_day] 内实际要上的课）。

    semester_start=None 时不看周次范围 / 单双周，每个匹配星期的课程都算占用（便于直接传课程列表的调用）。
    """
    if not courses or start_day is None or end_day is None:
        return {}
    if isinstance(start_day, datetime):
        start_day = start_day.date()
    if isinstance(end_day, datetime):
        end_day = end_day.date()
    if not isinstance(start_day, date) or not isinstance(end_day, date) or end_day < start_day:
        return {}
    out: dict[date, list[tuple[int, int, str]]] = {}
    day = start_day
    while day <= end_day:
        week_no: int | None = None
        if semester_start is not None:
            week_no = semester_week_no(semester_start, day)
            if week_no < 1:
                day += timedelta(days=1)
                continue
        busy: list[tuple[int, int, str]] = []
        for c in courses:
            if not isinstance(c, dict):
                continue
            try:
                course_day = int(c.get("day") or 0)
            except (TypeError, ValueError):
                continue
            if course_day != day.isoweekday():
                continue
            if week_no is not None and not course_in_week(c, week_no):
                continue
            s, e = minute_of_day(c.get("start")), minute_of_day(c.get("end"))
            if s is not None and e is not None and e > s:
                busy.append((s, e, str(c.get("name") or "课程")))
        if busy:
            busy.sort(key=lambda x: (x[0], x[1]))
            out[day] = busy
        day += timedelta(days=1)
    return out



def course_occurrences_by_date(courses: Any, semester_start: Any, start_day: Any, end_day: Any) -> dict[date, list[dict[str, Any]]]:
    """把课程按学期周次展开成 {date: [课程副本（含 date / start / end / week_no）, ...]}（仅实际要上的课）。

    首页今日安排、日历、排程页都用它把课程时间同步到任务视图；semester_start=None 时忽略周次过滤。
    """
    if not courses or start_day is None or end_day is None:
        return {}
    if isinstance(start_day, datetime):
        start_day = start_day.date()
    if isinstance(end_day, datetime):
        end_day = end_day.date()
    if not isinstance(start_day, date) or not isinstance(end_day, date) or end_day < start_day:
        return {}
    out: dict[date, list[dict[str, Any]]] = {}
    day = start_day
    while day <= end_day:
        week_no: int | None = None
        if semester_start is not None:
            week_no = semester_week_no(semester_start, day)
            if week_no < 1:
                day += timedelta(days=1)
                continue
        items: list[dict[str, Any]] = []
        for c in courses:
            if not isinstance(c, dict):
                continue
            try:
                course_day = int(c.get("day") or 0)
            except (TypeError, ValueError):
                continue
            if course_day != day.isoweekday():
                continue
            if week_no is not None and not course_in_week(c, week_no):
                continue
            s, e = minute_of_day(c.get("start")), minute_of_day(c.get("end"))
            if s is None or e is None or e <= s:
                continue
            item = dict(c)
            item.update({"date": day.isoformat(), "start": clock_text(s), "end": clock_text(e), "week_no": week_no})
            items.append(item)
        if items:
            items.sort(key=lambda x: (minute_of_day(x.get("start")) or 0, str(x.get("name") or "")))
            out[day] = items
        day += timedelta(days=1)
    return out



def course_subject(name: Any) -> str:
    """把课程名归到任务科目的 7 类之一，让课程在首页 / 日历 / 排程中沿用任务科目的配色逻辑。"""
    text = str(name or "").strip().lower()
    rules = (
        ("大学英语", ("英语", "英文", "english", "外语")),
        ("程序设计", ("程序", "编程", "计算机", "数据结构", "算法", "操作系统", "网络", "软件", "编译", "数据库", "java", "python", "c语言")),
        ("高等数学", ("高等数学", "高数", "数学", "线性代数", "线代", "概率", "统计", "离散", "微积分", "物理", "化学")),
        ("通识课", ("语文", "历史", "思政", "马克思", "毛概", "体育", "艺术", "音乐", "心理", "职业", "形势")),
    )
    for subject, words in rules:
        if any(w in text for w in words):
            return subject
    return "专业课"


def course_state_key(course: Any) -> str:
    """课程 + 日期 的稳定标识（用于记住课程作为任务时的完成状态 / 优先级）。"""
    c = course if isinstance(course, dict) else {}
    return "|".join(str(c.get(k) or "") for k in ("date", "title", "start", "end")) if c.get("title") else "|".join(str(c.get(k) or "") for k in ("date", "name", "start", "end"))


# ---------------------------------------------------------------------------
# 1.0：学习时间轴校验 / 课程最高优先级 / 计时器事件
# ---------------------------------------------------------------------------

def task_slot_ok(day_text: Any, start: Any, end: Any, slots: list[dict[str, Any]]) -> bool:
    """任务时间段是否完整落在「学习时间轴」（每周空闲时段）内。

    还没有配置任何空闲时段时不做限制（返回 True），避免用户未配置就无法添加任务。
    """
    try:
        day = date.fromisoformat(str(day_text)[:10])
    except (ValueError, TypeError):
        return True
    s, e = minute_of_day(start), minute_of_day(end)
    if s is None or e is None or e <= s:
        return True
    ranges: list[tuple[int, int]] = []
    for slot in slots or []:
        try:
            weekday = int(slot.get("weekday"))
        except (TypeError, ValueError):
            continue
        if weekday != day.weekday():
            continue
        ss, se = minute_of_day(slot.get("start")), minute_of_day(slot.get("end"))
        if ss is not None and se is not None and se > ss:
            ranges.append((ss, se))
    if not ranges:
        return True
    return any(ss <= s and e <= se for ss, se in ranges)


def task_slot_message(day_text: Any, start: Any, end: Any, slots: list[dict[str, Any]]) -> str:
    """任务落在休息时间时的提示语（劳逸结合）。"""
    if task_slot_ok(day_text, start, end, slots):
        return ""
    try:
        day = date.fromisoformat(str(day_text)[:10])
    except (ValueError, TypeError):
        return ""
    return (f"{day.month}月{day.day}日 {clock_text(minute_of_day(start) or 0)}–{clock_text(minute_of_day(end) or 0)} "
            f"不在学习时间轴内。休息时间不要安排计划哦，注意劳逸结合。")


def course_task_conflicts(courses: Any, tasks: Any, semester_start: Any,
                          horizon_days: int = 60) -> list[dict[str, Any]]:
    """课程最高优先级：找出与课程时段冲突、会被课程挤掉的任务。"""
    if not courses or not tasks:
        return []
    # 按任务所在日期逐日取课程占用（覆盖历史与未来日期）
    wanted: set[date] = set()
    for t in tasks or []:
        dl = parse_datetime(t.get("deadline"))
        if dl is not None:
            wanted.add(dl.date())
    if not wanted:
        return []
    busy: dict[str, list[tuple[int, int, str]]] = {}
    for day in sorted(wanted):
        occ = course_occurrences_by_date(courses, semester_start, day, day)
        ranges: list[tuple[int, int, str]] = []
        for c in (occ.get(day) or []):
            cs, ce = minute_of_day(c.get("start")), minute_of_day(c.get("end"))
            if cs is not None and ce is not None and ce > cs:
                ranges.append((cs, ce, str(c.get("name") or c.get("title") or "")))
        if ranges:
            busy[day.isoformat()] = ranges
    out: list[dict[str, Any]] = []
    for t in tasks or []:
        ts, te = minute_of_day(t.get("start")), minute_of_day(t.get("end"))
        if ts is None or te is None or te <= ts:
            continue
        dl = parse_datetime(t.get("deadline"))
        if dl is None:
            continue
        for cs, ce, cname in busy.get(dl.date().isoformat(), []):
            if ts < ce and te > cs:
                item = dict(t)
                item["conflict_course"] = cname
                item["conflict_start"] = clock_text(cs)
                item["conflict_end"] = clock_text(ce)
                out.append(item)
                break
    return out


def task_course_conflict_message(courses: Any, task: Any, semester_start: Any) -> str:
    """课程优先级最高：任务时段与上课时间冲突时给出「添加失败」提示。

    返回空字符串表示没有冲突；否则返回可直接展示给用户的中文提示。
    """
    if not courses or not task:
        return ""
    hits = course_task_conflicts(courses, [task], semester_start)
    if not hits:
        return ""
    hit = hits[0]
    name = str(hit.get("conflict_course") or "课程")
    return (f"添加失败：与课程「{name}」（{hit.get('conflict_start')}–{hit.get('conflict_end')}）时段冲突，"
            f"课程优先级最高，不能在这段时间安排任务。请换个时间或调整课程。")


def conflict_report_text(tasks: Any) -> str:
    """被挤掉任务的文本（日期 + 时间段 + 内容），供一键复制后交给 AI 重新排。"""
    lines: list[str] = []
    for t in tasks or []:
        dl = parse_datetime(t.get("deadline"))
        day_text = dl.strftime("%Y-%m-%d") if dl else str(t.get("date") or "")
        span = f"{t.get('start', '')}–{t.get('end', '')}".strip("–")
        lines.append(f"{day_text} {span} {t.get('title', '')}".strip())
    return "\n".join(lines)


def rest_blocks_for(blocks: Any, rest_min: int) -> list[dict[str, Any]]:
    """按学习块之间的空档生成休息块，让时间轴显示休息时间。"""
    rest = max(0, int(rest_min or 0))
    if rest <= 0:
        return []
    groups: dict[str, list[dict[str, Any]]] = {}
    for b in blocks or []:
        groups.setdefault(str(b.get("date") or ""), []).append(b)
    out: list[dict[str, Any]] = []
    for day, items in groups.items():
        items.sort(key=lambda b: minute_of_day(b.get("start")) or 0)
        for prev, nxt in zip(items, items[1:]):
            ps, pe = minute_of_day(prev.get("end")), minute_of_day(nxt.get("start"))
            if ps is None or pe is None or pe - ps < max(5, rest):
                continue
            out.append({
                "task_id": 0, "title": "休息", "subject": "", "kind": "rest",
                "date": day, "start": clock_text(ps), "end": clock_text(pe),
                "minutes": pe - ps, "is_rest": True,
            })
    return out





