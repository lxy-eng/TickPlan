"""TickPlan · AI 服务封装：AI 排程、AI 拆解任务、AI 口语建任务；无 Key 或失败时自动降级。

安全约定：日志只记录异常类型与状态码，不记录密钥、请求头或完整响应。
"""
from __future__ import annotations

import json
import logging
import re
import socket
import time
from datetime import date, datetime, time as dtime, timedelta
from html.parser import HTMLParser
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from openai import OpenAI

from config import Settings, get_settings
from core import (
    DEFAULT_REST_MINUTES, DEFAULT_STUDY_MINUTES, HORIZON_DAYS, KINDS, MAX_BLOCK_MINUTES, MAX_MINUTES,
    MIN_BLOCK_MINUTES, MIN_MINUTES, PRIORITIES, SUBJECTS, WEEKDAYS, build_rule_plan, clock_text, course_busy_by_date, format_day_cn,
    format_deadline_cn, minute_of_day, normalize_courses, normalize_rhythm, parse_datetime, rule_parse_courses,
    rule_parse_task_text, rule_parse_tasks_text, subtract_busy_intervals, task_study_target, task_urgency, template_breakdown, truncate,
)

logger = logging.getLogger(__name__)

MAX_JSON_CALLS = 2
TEMPERATURE = 0.2
MAX_PLAN_BLOCKS = 80


class AIServiceError(RuntimeError):
    """对外安全的 AI 异常，不携带密钥、请求或原始响应。"""


class AIUnavailableError(AIServiceError):
    pass


class AIResponseError(AIServiceError):
    pass


# ---------------------------------------------------------------------------
# JSON 提取与取值归一化（纯函数，便于独立测试）
# ---------------------------------------------------------------------------

def extract_json(text: Any) -> Any:
    """从纯 JSON、Markdown 代码块或夹带说明文字的文本中提取首个合法 JSON 对象/数组。"""
    if isinstance(text, (dict, list)):
        return text
    if not isinstance(text, str):
        raise AIResponseError("invalid_json_type")
    raw = text.lstrip("\ufeff").strip()
    if not raw:
        raise AIResponseError("empty_json")
    candidates = [m.group(1).strip() for m in re.finditer(r"```(?:json)?\s*(.*?)```", raw, flags=re.I | re.S)]
    candidates.append(raw)
    decoder = json.JSONDecoder()
    for candidate in candidates:
        if not candidate:
            continue
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            pass
        for index, char in enumerate(candidate):
            if char not in "[{":
                continue
            try:
                value, _ = decoder.raw_decode(candidate, index)
                if isinstance(value, (dict, list)):
                    return value
            except json.JSONDecodeError:
                continue
    raise AIResponseError("json_not_found")


def _coerce_id(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    match = re.search(r"\d+", str(value))
    return int(match.group()) if match else None


def _clean_text(value: Any, limit: int) -> str:
    if value is None or isinstance(value, (dict, list)):
        return ""
    return truncate(value, limit)


def _normalize_clock(value: Any) -> str:
    minutes = minute_of_day(value)
    if minutes is None:
        return ""
    return clock_text(minutes)


def _normalize_minutes(value: Any, default: int = 60) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return int(max(MIN_MINUTES, min(MAX_MINUTES, round(number / 5.0) * 5)))


_CALL_ERROR_MESSAGES = {
    "auth_failed": "AI Key 无效或没有权限（401/403），请检查 Key。",
    "endpoint_not_found": "接口地址或模型名不可用（404），请检查 Base URL 与模型名。",
    "bad_request": "接口拒绝了请求（400/422），请检查模型名、接口地址或参数。",
    "rate_limited": "AI 接口限流或余额不足（429），请稍后再试。",
    "server_error": "AI 服务端异常（5xx），请稍后再试。",
    "timeout": "AI 请求超时，请检查网络或把超时调大。",
    "network_error": "无法连接 AI 接口，请检查网络或 Base URL。",
}


def _error_code(exc: Exception) -> str:
    status = getattr(exc, "status_code", None)
    name = type(exc).__name__.lower()
    if "timeout" in name:
        return "timeout"
    if status in (401, 403):
        return "auth_failed"
    if status == 404:
        return "endpoint_not_found"
    if status in (400, 422):
        return "bad_request"
    if status == 429:
        return "rate_limited"
    if isinstance(status, int) and status >= 500:
        return "server_error"
    if "connection" in name or "network" in name:
        return "network_error"
    return "chat_call_failed"


def _fallback_info(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, AIUnavailableError):
        return "missing_key", "未配置 DeepSeek Key，无法调用大模型。"
    if isinstance(exc, AIResponseError):
        return "bad_response", "AI 返回格式异常，重试后仍无法使用。"
    code = str(exc) if isinstance(exc, AIServiceError) else ""
    message = _CALL_ERROR_MESSAGES.get(code, "AI 服务暂时不可用（超时、网络或接口异常）。")
    return "api_error", message


def _response_text(response: Any) -> str:
    choices = getattr(response, "choices", None) or []
    if not choices:
        raise AIResponseError("no_choices")
    content = getattr(getattr(choices[0], "message", None), "content", "")
    if isinstance(content, list):
        return "".join(
            str(part.get("text", "")) if isinstance(part, dict) else str(part) for part in content
        )
    return str(content or "")


def _call_json(
    messages: list[dict[str, Any]], *, api_key: str, base_url: str, model: str,
    timeout: float, max_tokens: int,
) -> Any:
    """调用 OpenAI 兼容接口并解析 JSON；最多 2 次调用（含格式重试/兼容重试）。"""
    try:
        client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=0)
    except Exception as exc:  # 不在日志中输出异常消息，避免泄露配置
        logger.warning("AI 客户端初始化失败：%s", type(exc).__name__)
        raise AIServiceError("client_init_failed") from None

    current_messages = list(messages)
    use_response_format = True
    raw = ""
    for attempt in range(MAX_JSON_CALLS):
        kwargs: dict[str, Any] = {
            "model": model, "messages": current_messages, "temperature": TEMPERATURE,
            "max_tokens": max_tokens, "timeout": timeout,
        }
        if use_response_format:
            kwargs["response_format"] = {"type": "json_object"}
        try:
            response = client.chat.completions.create(**kwargs)
            raw = _response_text(response)
            if not raw.strip():
                raise AIResponseError("empty_response")
            return extract_json(raw)
        except AIResponseError as exc:
            logger.warning("AI 返回解析失败（第 %d/%d 次）：%s", attempt + 1, MAX_JSON_CALLS, type(exc).__name__)
            if attempt + 1 >= MAX_JSON_CALLS:
                raise
            current_messages = current_messages + [
                {"role": "assistant", "content": raw[:600]},
                {"role": "user", "content": "你上一次的输出无法解析为合法 JSON。请严格按 system 要求只输出一个 JSON 对象，不要 Markdown 代码块或额外解释。"},
            ]
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            logger.warning(
                "AI 接口调用失败（第 %d/%d 次）：%s%s",
                attempt + 1, MAX_JSON_CALLS, type(exc).__name__, f" status={status}" if status else "",
            )
            if status in (401, 403) or attempt + 1 >= MAX_JSON_CALLS:
                raise AIServiceError(_error_code(exc)) from None
            if use_response_format and status in (400, 404, 422):
                use_response_format = False  # 兼容不支持 response_format 的接口
    raise AIServiceError("chat_call_failed")


# ---------------------------------------------------------------------------
# AI 排程
# ---------------------------------------------------------------------------

PLAN_SYSTEM_PROMPT = """你是「TickPlan」学习日程规划助手。请把未完成的学习任务安排进未来几天的可支配时段，并严格输出 JSON。

硬性规则：
1. 只能使用给定的 task_id；每个 block 必须完全落在某一天某个可支配时段窗口内（start ≥ 窗口开始，end ≤ 窗口结束），且不得与 courses 里的任何固定课程时间重叠；带 start / end 的任务只能排在自己截止日的 start–end 内并同时避开课程；
2. 单个 block 的时长与相邻 block 之间的休息，按下方「本次排程节奏（用户设置）」执行：每学习一段就休息一段，自动交替切分；同一任务可以拆成多个 block 分天或分段完成；
3. 所有 block 之间不得重叠；同一任务所有 block 的分钟数（学习时长）之和不得超过它的 target_study_minutes（没有该字段时用 minutes）；带 start / end 的时间段**包含休息**，minutes 是整段时长，不能当作学习总时长；
4. 尽量在截止时间 deadline 之前完成；优先安排高优先级（high）和截止更近的任务；不要把所有任务堆在同一天，尽量均匀分布；
5. 已过截止时间或窗口不足的任务不要硬塞，放进 notes 说明；
6. reason 不超过 30 字，说清为什么排在这个位置（例如“截止明天 22:00，先做第一段”）；summary 不超过 60 字，总结排程思路与提醒；
7. courses 是用户该学期的固定课程（date / start / end / name）：任何学习 block 都不得与课程时间重叠；撞课时挪到其他空闲时段或缩短 / 放弃该块，并在 notes 说明。

只输出一个 JSON 对象，不要 Markdown 或解释：
{"summary":"排程思路","notes":"提醒或未排入说明，可空","blocks":[{"task_id":1,"date":"YYYY-MM-DD","start":"HH:MM","end":"HH:MM","reason":"原因"}]}"""


def _normalize_busy_map(busy_by_date: Any = None) -> dict[date, list[tuple[int, int, str]]]:
    """把课程占用 {date: [(start,end,name)...]} 规整为 date 键、分钟整数区间；非法条目忽略。"""
    out: dict[date, list[tuple[int, int, str]]] = {}
    for day, items in (busy_by_date or {}).items():
        if isinstance(day, datetime):
            key = day.date()
        elif isinstance(day, date):
            key = day
        else:
            try:
                key = date.fromisoformat(str(day)[:10])
            except ValueError:
                continue
        clean: list[tuple[int, int, str]] = []
        for item in items or []:
            if isinstance(item, dict):
                a, b, name = item.get("start"), item.get("end"), item.get("name")
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                a, b = item[0], item[1]
                name = item[2] if len(item) > 2 else ""
            else:
                continue
            s = a if isinstance(a, int) else minute_of_day(a)
            e = b if isinstance(b, int) else minute_of_day(b)
            if s is not None and e is not None and e > s:
                clean.append((int(s), int(e), str(name or "课程")))
        if clean:
            out[key] = clean
    return out


def _task_payload(task: dict[str, Any], study_minutes: int = DEFAULT_STUDY_MINUTES,
                  rest_minutes: int = DEFAULT_REST_MINUTES, busy: Any = None) -> dict[str, Any]:
    ps, pe = minute_of_day(task.get("start")), minute_of_day(task.get("end"))
    has_period = ps is not None and pe is not None and pe > ps
    minutes = (pe - ps) if has_period else int(task.get("minutes") or 0)
    return {
        "task_id": int(task.get("id") or 0),
        "title": task.get("title", ""),
        "subject": task.get("subject", ""),
        "kind": task.get("kind", "homework"),
        "priority": task.get("priority", "medium"),
        "minutes": int(minutes),
        "target_study_minutes": int(task_study_target(task, study_minutes, rest_minutes, busy)),
        "period_includes_rest": bool(has_period),
        "deadline": task.get("deadline", ""),
        "start": task.get("start") or None,
        "end": task.get("end") or None,
    }


def _horizon_payload(slots: list[dict[str, Any]], now: datetime, horizon_days: int) -> list[dict[str, Any]]:
    """把每周可支配时段展开成未来 N 天的具体日期窗口（只保留今天尚未结束的窗口）。"""
    today = now.date()
    today_minute = now.hour * 60 + now.minute
    days: list[dict[str, Any]] = []
    for offset in range(max(1, int(horizon_days))):
        day = today + timedelta(days=offset)
        windows: list[dict[str, str]] = []
        for slot in slots or []:
            try:
                weekday = int(slot.get("weekday", -1))
            except (TypeError, ValueError):
                continue
            if weekday != day.weekday():
                continue
            start, end = minute_of_day(slot.get("start")), minute_of_day(slot.get("end"))
            if start is None or end is None or end - start < 20:
                continue
            if offset == 0:
                start = max(start, ((today_minute + 4) // 5) * 5)
                if end - start < 15:
                    continue
            windows.append({"start": clock_text(start), "end": clock_text(end)})
        if windows:
            days.append({
                "date": day.isoformat(),
                "weekday": WEEKDAYS[day.weekday()],
                "windows": sorted(windows, key=lambda w: w["start"]),
            })
    return days


def _busy_payload(busy_map: dict[date, list[tuple[int, int, str]]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for day in sorted(busy_map):
        for s, e, name in busy_map[day]:
            out.append({"date": day.isoformat(), "start": clock_text(s), "end": clock_text(e), "name": name})
    return out


def build_plan_messages(
    tasks: list[dict[str, Any]], slots: list[dict[str, Any]], now: datetime, horizon_days: int,
    study_minutes: int = DEFAULT_STUDY_MINUTES, rest_minutes: int = DEFAULT_REST_MINUTES,
    busy_by_date: Any = None,
) -> list[dict[str, str]]:
    study, rest = normalize_rhythm(study_minutes, rest_minutes)
    busy_map = _normalize_busy_map(busy_by_date)
    available = _horizon_payload(slots, now, horizon_days)
    if busy_map:
        # 可支配窗口先扣掉课程占用再交给模型，课程时间绝不能再排学习块
        trimmed: list[dict[str, Any]] = []
        for day_entry in available:
            try:
                day_obj = date.fromisoformat(str(day_entry.get("date") or "")[:10])
            except ValueError:
                continue
            free: list[dict[str, str]] = []
            for w in day_entry.get("windows") or []:
                for a, b in subtract_busy_intervals(w.get("start"), w.get("end"), busy_map.get(day_obj, [])):
                    free.append({"start": clock_text(a), "end": clock_text(b)})
            if free:
                trimmed.append({"date": day_entry["date"], "weekday": day_entry["weekday"], "windows": free})
        available = trimmed
    tasks_payload = []
    for t in tasks or []:
        dl = parse_datetime(t.get("deadline"))
        tasks_payload.append(_task_payload(t, study, rest, busy_map.get(dl.date(), []) if dl else []))
    payload = {
        "now": now.strftime("%Y-%m-%d %H:%M"),
        "horizon_days": int(horizon_days),
        "study_minutes": study,
        "rest_minutes": rest,
        "available": available,
        "courses": _busy_payload(busy_map),
        "tasks": tasks_payload,
    }
    rhythm_note = (
        f"\n\n本次排程节奏（用户设置）：学习时长 {study} 分钟 / 休息时长 {rest} 分钟。\n"
        f"- 单个 block 时长以 {study} 分钟为准，不得超过 {study} 分钟；任务剩余或窗口尾段不足时可以更短，但不少于 {MIN_BLOCK_MINUTES} 分钟；\n"
        f"- 同一任务的相邻 block 之间留出 {rest} 分钟休息；不同任务之间也尽量留出间隔；\n"
        f"- 任务带 start / end 时表示用户给它指定的计划时间段：必须排在它截止日期的 start–end 之内，"
        f"这段时间**包含休息**，按「学习 {study} 分钟 → 休息 {rest} 分钟」交替切分（最后一段可不足 {study} 分钟）；"
        f"学习块分钟数之和不超过 target_study_minutes（不是 minutes，也不是时间段总长），不要把休息时间排成 block；"
        f"同一任务的相邻学习块之间至少间隔 {rest} 分钟。没有 start / end 的任务按 available 窗口排，学习块总和不超过 target_study_minutes。\n"
        f"- 用户输入的 courses 是固定课程（date / start / end / name），available 窗口已扣除课程占用："
        f"任何学习 block 都不得与课程时间重叠；带 start / end 的时间段若撞课，只能排在空出来的时段里，"
        f"target_study_minutes 已按扣除课程占用后的空闲时间计算。\n"
    )
    return [
        {"role": "system", "content": PLAN_SYSTEM_PROMPT + rhythm_note},
        {"role": "user", "content": "请为以下任务排程：\n" + json.dumps(payload, ensure_ascii=False)},
    ]


def parse_plan_response(
    payload: Any,
    tasks: list[dict[str, Any]],
    slots: list[dict[str, Any]],
    now: datetime | None = None,
    horizon_days: int = HORIZON_DAYS,
    study_minutes: int = DEFAULT_STUDY_MINUTES,
    rest_minutes: int = DEFAULT_REST_MINUTES,
    busy_by_date: Any = None,
) -> dict[str, Any]:
    """严格校验模型排程：任务存在、日期在范围内、落在可支配窗口内、时长合法、
    不重叠、同一任务不超预计用时、不排在已过去的时间、不撞固定课程；全部不合法则抛异常交由调用方降级。"""
    now = (now or datetime.now()).replace(second=0, microsecond=0)
    horizon_days = max(1, int(horizon_days))
    data = extract_json(payload)
    entries: Any = None
    summary = ""
    if isinstance(data, dict):
        for key in ("blocks", "plan", "schedule", "items"):
            if isinstance(data.get(key), list):
                entries = data[key]
                break
        summary = _clean_text(data.get("summary"), 60)
    elif isinstance(data, list):
        entries = data
    if not isinstance(entries, list):
        raise AIResponseError("plan_missing")

    task_map = {int(t["id"]): t for t in tasks if t.get("id") is not None}
    today = now.date()
    valid_days = {(today + timedelta(days=i)).isoformat() for i in range(horizon_days)}
    slot_windows: dict[int, list[tuple[int, int]]] = {}
    for slot in slots or []:
        try:
            weekday = int(slot.get("weekday", -1))
        except (TypeError, ValueError):
            continue
        s, e = minute_of_day(slot.get("start")), minute_of_day(slot.get("end"))
        if weekday in range(7) and s is not None and e is not None and e - s >= 20:
            slot_windows.setdefault(weekday, []).append((s, e))

    study, rest = normalize_rhythm(study_minutes, rest_minutes)
    busy_map = _normalize_busy_map(busy_by_date)
    accepted: list[dict[str, Any]] = []
    allocated: dict[int, int] = {}

    for entry in entries:
        if len(accepted) >= MAX_PLAN_BLOCKS:
            break
        if not isinstance(entry, dict):
            continue
        task_id = _coerce_id(entry.get("task_id", entry.get("id")))
        if task_id is None or task_id not in task_map:
            continue
        day_text = str(entry.get("date") or "").strip()
        if day_text not in valid_days:
            continue
        start_text, end_text = _normalize_clock(entry.get("start")), _normalize_clock(entry.get("end"))
        start, end = minute_of_day(start_text), minute_of_day(end_text)
        if start is None or end is None or end <= start:
            continue
        duration = end - start
        task = task_map[task_id]
        ps, pe = minute_of_day(task.get("start")), minute_of_day(task.get("end"))
        has_period = ps is not None and pe is not None and pe > ps
        max_allowed = study if has_period else max(90, study)
        if not MIN_BLOCK_MINUTES <= duration <= max_allowed:
            continue
        day_date = date.fromisoformat(day_text)
        weekday = day_date.weekday()
        if has_period:
            # 时间段任务只排在它自己的计划时间段内（截止日当天），并且时间段含休息
            dl = parse_datetime(task.get("deadline"))
            in_slot = bool(ps is not None and pe is not None and pe > ps and dl is not None
                           and dl.date().isoformat() == day_text and ps <= start and end <= pe)
        else:
            in_slot = any(ws <= start and end <= we for ws, we in slot_windows.get(weekday, []))
        if not in_slot:
            continue
        # 固定课程时间不能被排入任何学习块（包括时间段任务）
        if any(bs < end and start < be for bs, be, _name in busy_map.get(day_date, [])):
            continue
        start_dt = datetime.combine(day_date, dtime(0, 0)) + timedelta(minutes=start)
        if start_dt < now - timedelta(minutes=5):
            continue
        dl_budget = parse_datetime(task.get("deadline"))
        busy_for_budget = busy_map.get(dl_budget.date(), []) if dl_budget else []
        budget = task_study_target(task, study, rest, busy_for_budget)
        if allocated.get(task_id, 0) + duration > budget + 5:
            continue
        if any(b["date"] == day_text and start < b["_end"] and b["_start"] < end for b in accepted):
            continue
        if has_period and rest > 0:
            # 同一任务在计划时间段内的相邻学习块之间必须留出休息；不满足就丢弃这一块
            gap_ok = True
            for b in accepted:
                if int(b["task_id"]) != task_id or b["date"] != day_text:
                    continue
                if start >= b["_end"]:
                    gap = start - b["_end"]
                elif end <= b["_start"]:
                    gap = b["_start"] - end
                else:
                    gap = 0
                if gap < rest:
                    gap_ok = False
                    break
            if not gap_ok:
                continue
        reason = _clean_text(entry.get("reason") or "AI 安排", 30) or "AI 安排"
        allocated[task_id] = allocated.get(task_id, 0) + duration
        accepted.append({
            "task_id": task_id,
            "title": str(task.get("title") or ""),
            "subject": str(task.get("subject") or ""),
            "kind": str(task.get("kind") or "homework"),
            "priority": str(task.get("priority") or "medium"),
            "date": day_text,
            "start": start_text,
            "end": end_text,
            "minutes": duration,
            "reason": reason,
            "_start": start,
            "_end": end,
        })

    if not accepted:
        raise AIResponseError("plan_no_valid_blocks")
    accepted.sort(key=lambda b: (b["date"], b["_start"]))
    blocks = [{k: v for k, v in b.items() if not k.startswith("_")} for b in accepted]
    return {"blocks": blocks, "summary": summary, "allocated": allocated}


def ai_plan_schedule(
    tasks: list[dict[str, Any]],
    slots: list[dict[str, Any]],
    now: datetime | None = None,
    settings: Settings | None = None,
    horizon_days: int = HORIZON_DAYS,
    study_minutes: int = DEFAULT_STUDY_MINUTES,
    rest_minutes: int = DEFAULT_REST_MINUTES,
    courses: Any = None,
    semester_start: Any = None,
) -> dict[str, Any]:
    """AI 排程入口：成功 mode=ai；缺 Key、超时、接口或校验失败时降级为规则排程。

    study_minutes / rest_minutes 为用户设置的排程节奏（默认 50 / 10）：AI Prompt 与规则排程都按它把
    每个时间段切成「学习一段 + 休息一段」。
    """
    now = (now or datetime.now()).replace(second=0, microsecond=0)
    settings = settings or get_settings()
    horizon_days = max(1, int(horizon_days))
    study, rest = normalize_rhythm(study_minutes, rest_minutes)
    busy_map = course_busy_by_date(courses, semester_start, now.date(), now.date() + timedelta(days=horizon_days - 1)) if courses else {}

    def _rule_result(reason_code: str, message: str, started_at: float) -> dict[str, Any]:
        rule = build_rule_plan(tasks, slots, now=now, horizon_days=horizon_days, max_block=study, break_min=rest,
                               courses=courses, semester_start=semester_start)
        rule.update({
            "fallback_reason": reason_code, "fallback_message": message,
            "study_minutes": study, "rest_minutes": rest,
            "elapsed": round(time.perf_counter() - started_at, 2),
        })
        return rule

    active = [t for t in tasks or [] if str(t.get("status")) != "done"]
    if not active:
        started = time.perf_counter()
        return {
            "mode": "empty", "horizon_days": horizon_days, "blocks": [], "warnings": ["没有未完成的任务，无需排程。"],
            "summary": "", "scheduled_minutes": 0, "scheduled_tasks": 0, "pending_tasks": 0,
            "fallback_reason": "no_tasks", "fallback_message": "没有未完成的任务。",
            "study_minutes": study, "rest_minutes": rest,
            "elapsed": round(time.perf_counter() - started, 2),
        }
    # 任务带有计划时间段（start–end）时，即使还没设置「每周空闲时间」也能按时间段排程
    has_period = any(
        (minute_of_day(t.get("start")) is not None and (minute_of_day(t.get("end")) or 0) > (minute_of_day(t.get("start")) or 0))
        for t in active
    )
    if not slots and not has_period:
        started = time.perf_counter()
        return _rule_result("no_slots", "还没有可支配时段，先添加每周可用的学习时间。", started)

    started = time.perf_counter()
    if not settings.deepseek_enabled:
        return _rule_result("missing_key", "未配置 DeepSeek Key。", started)

    try:
        payload = _call_json(
            build_plan_messages(active, slots, now, horizon_days, study_minutes=study, rest_minutes=rest, busy_by_date=busy_map),
            api_key=settings.deepseek_api_key, base_url=settings.deepseek_base_url,
            model=settings.deepseek_model, timeout=settings.deepseek_timeout, max_tokens=2600,
        )
        parsed = parse_plan_response(payload, active, slots, now=now, horizon_days=horizon_days,
                                     study_minutes=study, rest_minutes=rest, busy_by_date=busy_map)
        blocks = parsed["blocks"]
        warnings = _plan_warnings(blocks, active, now, horizon_days, study_minutes=study, rest_minutes=rest, busy_by_date=busy_map)
        return {
            "mode": "ai", "horizon_days": horizon_days, "blocks": blocks, "warnings": warnings,
            "summary": parsed["summary"], "scheduled_minutes": sum(int(b["minutes"]) for b in blocks),
            "scheduled_tasks": len({b["task_id"] for b in blocks}), "pending_tasks": 0,
            "fallback_reason": "", "fallback_message": "",
            "study_minutes": study, "rest_minutes": rest,
            "elapsed": round(time.perf_counter() - started, 2),
        }
    except Exception as exc:
        code, message = _fallback_info(exc)
        logger.warning("AI 排程失败，降级为规则排程：%s", type(exc).__name__)
        return _rule_result(code, message, started)


def _plan_warnings(
    blocks: list[dict[str, Any]], tasks: list[dict[str, Any]], now: datetime, horizon_days: int,
    study_minutes: int = DEFAULT_STUDY_MINUTES, rest_minutes: int = DEFAULT_REST_MINUTES,
    busy_by_date: Any = None,
) -> list[str]:
    """对 AI 排程结果做覆盖度核对：哪些任务没排进去、哪些已过截止时间（时间表/课程占用后的目标容量）。"""
    busy_map = _normalize_busy_map(busy_by_date)
    scheduled: dict[int, int] = {}
    for block in blocks:
        scheduled[int(block["task_id"])] = scheduled.get(int(block["task_id"]), 0) + int(block["minutes"])
    warnings: list[str] = []
    for task in tasks:
        try:
            task_id = int(task["id"])
        except (KeyError, TypeError, ValueError):
            continue
        # 时间段任务：时间段含休息，需要排入的学习总时长按节奏容量计算（与规则排程 / AI 校验一致）；
        # 若该时段撞上固定课程，扣除课程占用后再算还差多少
        deadline = parse_datetime(task.get("deadline"))
        need = task_study_target(task, study_minutes, rest_minutes, busy_map.get(deadline.date(), []) if deadline else [])
        got = scheduled.get(task_id, 0)
        title = str(task.get("title") or "")
        if got >= need:
            continue
        if deadline and deadline <= now:
            warnings.append(f"「{title}」已过截止时间，未排入计划；请先处理或调整截止时间。")
        elif got > 0:
            warnings.append(f"「{title}」已排 {got} 分钟，还差 {need - got} 分钟未排入（AI 排程未覆盖完整）。")
        else:
            warnings.append(f"「{title}」未被 AI 排入计划，可重新排程或检查可支配时段是否足够。")
    return warnings


# ---------------------------------------------------------------------------
# AI 拆解任务
# ---------------------------------------------------------------------------

BREAKDOWN_SYSTEM_PROMPT = """你是「TickPlan」学习任务拆解助手。请把一条学习任务拆成 3–5 个按顺序执行的子任务，并严格输出 JSON。

要求：
- 每个子任务标题 4–30 字，以动词开头，具体可执行；子任务之间按执行顺序排列；
- minutes 为 10–240 的整数；所有子任务 minutes 之和不超过该任务的总预计用时；
- 不要编造任务里没有的信息；不要输出 Markdown、解释或额外字段。

只输出 JSON 对象：{"subtasks":[{"title":"子任务标题","minutes":30}]}"""


def parse_breakdown_response(payload: Any, total_minutes: int) -> list[dict[str, Any]]:
    """校验拆解结果：标题去重、时长合法且总和不超过总预计用时；无有效项则抛异常。"""
    data = extract_json(payload)
    if isinstance(data, dict):
        for key in ("subtasks", "tasks", "steps", "items"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, list):
        raise AIResponseError("breakdown_missing")
    budget = max(MIN_MINUTES, int(total_minutes or 60))
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    used = 0
    for entry in data:
        if len(results) >= 6:
            break
        if isinstance(entry, str):
            entry = {"title": entry}
        if not isinstance(entry, dict):
            continue
        title = _clean_text(entry.get("title") or entry.get("name"), 30)
        if len(title) < 3 or title in seen:
            continue
        raw_minutes = entry.get("minutes", entry.get("duration"))
        try:
            minutes = int(round(float(raw_minutes)))
        except (TypeError, ValueError):
            minutes = 20
        minutes = max(MIN_MINUTES, min(240, round(minutes / 5.0) * 5))
        if used + minutes > budget:
            minutes = budget - used
        if minutes < MIN_MINUTES:
            continue
        results.append({"title": title, "minutes": minutes})
        seen.add(title)
        used += minutes
    if len(results) < 2:
        raise AIResponseError("breakdown_too_few")
    return results


def ai_breakdown_task(
    title: str, minutes: int, kind: str = "homework", settings: Settings | None = None,
) -> dict[str, Any]:
    """任务拆解入口：成功 mode=ai；缺 Key 或失败时降级为模板拆解。"""
    settings = settings or get_settings()
    total = max(MIN_MINUTES, min(MAX_MINUTES, int(minutes or 60)))
    task_title = str(title or "").strip() or "学习任务"
    if settings.deepseek_enabled:
        try:
            payload = _call_json(
                [
                    {"role": "system", "content": BREAKDOWN_SYSTEM_PROMPT},
                    {"role": "user", "content": json.dumps({
                        "title": task_title, "kind": kind, "total_minutes": total,
                    }, ensure_ascii=False)},
                ],
                api_key=settings.deepseek_api_key, base_url=settings.deepseek_base_url,
                model=settings.deepseek_model, timeout=settings.deepseek_timeout, max_tokens=500,
            )
            subtasks = parse_breakdown_response(payload, total)
            return {"mode": "ai", "subtasks": subtasks, "fallback_reason": "", "fallback_message": ""}
        except Exception as exc:
            code, message = _fallback_info(exc)
            logger.warning("AI 拆解失败，使用模板拆解：%s", type(exc).__name__)
            subtasks = template_breakdown(total, kind)
            return {"mode": "template", "subtasks": subtasks, "fallback_reason": code, "fallback_message": message}
    subtasks = template_breakdown(total, kind)
    return {
        "mode": "template", "subtasks": subtasks,
        "fallback_reason": "missing_key", "fallback_message": "未配置 DeepSeek Key，无法调用大模型。",
    }


# ---------------------------------------------------------------------------
# AI 口语建任务
# ---------------------------------------------------------------------------

TASK_TEXT_SYSTEM_PROMPT = """你是「TickPlan」学习日程助手的任务录入助手。请从用户的一句话里提取三样东西：日期、时间段、内容（也就是任务标题），并严格输出 JSON。

用户可能用任何口语、缩写、省略、倒装、方言、英文词、课程简称，甚至只说几个词。你是自然语言理解器，不是模板匹配器：按语义和常识理解，不要限定用户必须用什么句式，也不要要求句子里出现某些关键词（如「到」「开始」「点前」等）——意思到了就算数。

怎么拆任务（以「时间段」为单位，不按任务内容拆分）：
- 凡是用户在说「什么时候做、做到什么时候、哪一段时间用来做什么」（不论什么说法），就是一个时间段，就输出一条任务；同一个时间段里说了几件事、几个动作，必须合并成同一条任务，绝不要按事情拆开；
- 同一件事说了几个时间段，就按时间段拆成几条任务，每条只带自己那个时间段；
- 整句话没有表达任何时间段（只在说截止日期或截止时刻）时，只输出一条任务，把所有内容概括进这一条，绝不按「几件事」拆分；若提到多个截止时间，deadline 取最早的那个；
- 没带时间的短句（如「大概 40 分钟」「还有背单词」）并入相邻的时间段任务，不要单独成条；
- 只给一个时刻的说法（如「上午十点」「周五下午两点」）按语义判断：如果听起来是在说某段时间的开始，就当成时间段，结束时刻按上下文或明说的时长补出（没说明就按 60 分钟）；如果听起来是在说截止或提交的时间点，就填 deadline，start/end 为 null；拿不准时优先当成时间段。

- 整句话可能是一整周或多天的安排，按天连续写（如「12月26日周六，8:00–12:00 …、14:00–17:00 …；12月27日周日，…」或「今天…，明天…」）。每个时间段继承它前面最近的日期（以及最近的上午 / 下午 / 晚上语境），直到出现新的日期；「今天 / 明天 / 后天 / 大后天 / 周X / 下周X / 12月X日」都是日期，一律按当前时间 now 换算成具体日期（今天 = now 当天，明天 = now + 1 天，后天 = now + 2 天……），deadline 必须输出换算后的 YYYY-MM-DD，绝不能原样输出「今天」「明天」；
- 时间段可以用「到、至、-、–、—、~」连接（如 19:30–23:00、8:00–12:00、7:00–8:40），按 24 小时制解析；一天有几个时间段就输出几条任务、有几天就按天分别输出，一条都不能少，也不要把不同时间段合并；时间段之外的内容（如「Linux第3–5章」「Java选择题50道和判断题50道记忆第一遍」）原样保留为该时间段的 title。

每条任务的字段要求：
- title：2–40 字（尽量 6–20 字），就是「内容」——用户要做的事情本身；同一时间段有多件事时用「、」连接并精炼到 40 字内，不要丢掉主要动作；必须去掉口语填充词（大概、左右、必须、然后、还有等）、时间词（今天/明天/下午/三点/2-4点/半小时/1.5小时…）与标点；
- subject：只能是 高等数学、大学英语、程序设计、专业课、通识课、考试冲刺、其他 之一。不确定时按最接近的课程归类，实在没有就是“其他”；
- kind：只能是 homework（作业/报告）、review（复习/背诵/刷题）、preview（预习）、reading（阅读）、project（项目/课设）、exam（考试）之一；
- priority：只能是 high、medium、low 之一。出现“急/尽快/重要/今天就要/马上/必须”用 high；“不急/有空再说/随便”用 low；其余按语义判断；
- minutes：10–480 的整数，按 5 取整。**有时间段时等于该时间段的长度（end − start）**；没有时间段时按用户明说的时长，完全没提就按 60 估；
- deadline：格式 YYYY-MM-DD HH:MM，就是「日期」加截止时刻，按当前时间 now 与用户话里的日期推算（今天/明天/后天/周X/下周X/12月25日/月底/开学前等任何说法都行）。**有时间段时 deadline 取该时间段的结束时刻**；没有时间段时按用户说的时间点：说到时刻就用该时刻，只说到日期用当天 22:00，没提到日期时今天 22:00 未到用今天 22:00，否则用明天 22:00；
- start / end（格式 HH:MM）：**有时间段时必须填写**（end > start，如 start "14:00"、end "16:00"）；没有时间段时填 null。

只输出 JSON 对象，不要 Markdown 或解释：
{"tasks":[{"title":"...","subject":"...","kind":"homework","priority":"medium","minutes":120,"deadline":"YYYY-MM-DD HH:MM","start":"HH:MM 或 null","end":"HH:MM 或 null"}]}"""

MAX_TEXT_TASKS = 40


def _parse_single_task(data: Any, now: datetime) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise AIResponseError("task_not_object")
    title = _clean_text(data.get("title"), 40)
    if len(title) < 2:
        raise AIResponseError("task_title_missing")
    subject = str(data.get("subject") or "").strip()
    kind = str(data.get("kind") or "").strip().lower()
    priority = str(data.get("priority") or "").strip().lower()
    minutes = _normalize_minutes(data.get("minutes"), 60)
    deadline = parse_datetime(str(data.get("deadline") or "").replace("T", " ").strip())
    if deadline is None or deadline <= now:
        deadline = (now + timedelta(days=1)).replace(hour=22, minute=0)

    # 可选时间段：模型填了 start/end 且合法（end > start）才保留；只看 HH:MM（也接受 HH:MM–HH:MM 合写）
    start_raw = str(data.get("start") or data.get("time_start") or "").strip()
    end_raw = str(data.get("end") or data.get("time_end") or "").strip()
    if not (start_raw and end_raw):
        span = str(data.get("time_range") or data.get("span") or data.get("period_time") or "").strip()
        m = re.search(r"(\d{1,2}[:：]\d{2})\s*(?:-|–|—|~|到|至)\s*(\d{1,2}[:：]\d{2})", span)
        if m:
            start_raw, end_raw = m.group(1), m.group(2)
    start_min, end_min = minute_of_day(start_raw), minute_of_day(end_raw)
    plan_start = plan_end = ""
    if start_min is None and end_min is None and start_raw:
        m2 = re.search(r"(\d{1,2})[:：](\d{2})\s*(?:-|–|—|~|到|至)\s*(\d{1,2})[:：](\d{2})", start_raw)
        if m2:
            start_min = int(m2.group(1)) * 60 + int(m2.group(2))
            end_min = int(m2.group(3)) * 60 + int(m2.group(4))
    if start_min is not None and end_min is not None and end_min > start_min:
        plan_start, plan_end = clock_text(start_min), clock_text(end_min)
        # 以时间段为单位：任务时长恒等于时间段长度（end − start），不采信模型另填的 minutes
        minutes = int(max(MIN_MINUTES, min(MAX_MINUTES, round((end_min - start_min) / 5.0) * 5)))
        # 截止时间缺省或不在时间段之后时，取该时间段的结束时刻
        if deadline.strftime("%H:%M") != plan_end or deadline <= now:
            deadline = datetime.combine(deadline.date(), datetime.strptime(plan_end, "%H:%M").time())

    result = {
        "title": title,
        "subject": subject if subject in SUBJECTS else "其他",
        "kind": kind if kind in KINDS else "homework",
        "priority": priority if priority in PRIORITIES else "medium",
        "minutes": minutes,
        "deadline": deadline.strftime("%Y-%m-%d %H:%M"),
    }
    if plan_start:
        result["start"], result["end"] = plan_start, plan_end
    return result


def parse_tasks_text_response(payload: Any, now: datetime | None = None) -> list[dict[str, Any]]:
    """校验模型解析结果：兼容 {"tasks":[...]}、{"task":{...}}、数组或单个对象，返回草稿列表。"""
    now = (now or datetime.now()).replace(second=0, microsecond=0)
    data = extract_json(payload)
    if isinstance(data, dict):
        for key in ("tasks", "items", "plans", "list"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
        else:
            data = [data["task"] if isinstance(data.get("task"), dict) else data]
    if not isinstance(data, list):
        raise AIResponseError("task_not_object")
    drafts: list[dict[str, Any]] = []
    for item in data[:MAX_TEXT_TASKS]:
        if not isinstance(item, dict):
            continue
        try:
            drafts.append(_parse_single_task(item, now))
        except AIResponseError:
            continue
    if not drafts:
        raise AIResponseError("task_title_missing")
    # 以时间段为单位：同一时间段若模型仍拆成多条，合并为一条（标题用「、」连接，超 40 字则保留原概括）
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    ordered: list[dict[str, Any]] = []
    for d in drafts:
        key = (str(d.get("deadline") or "")[:10], str(d.get("start") or ""), str(d.get("end") or ""))
        if key[1] and key[2] and key in merged:
            base = merged[key]
            add = str(d.get("title") or "")
            if add and add not in base["title"]:
                cand = base["title"] + "、" + add
                if len(cand) <= 40:
                    base["title"] = cand
            continue
        if key[1] and key[2]:
            merged[key] = d
        ordered.append(d)
    return ordered


def parse_task_text_response(payload: Any, now: datetime | None = None) -> dict[str, Any]:
    """单任务兼容入口：返回第一条草稿。"""
    return parse_tasks_text_response(payload, now)[0]


def ai_parse_task_text(text: str, now: datetime | None = None, settings: Settings | None = None) -> dict[str, Any]:
    """口语建任务入口：一句话可含多件事，返回 drafts 列表；有 Key 走模型，无 Key/失败自动用本地规则。"""
    now = (now or datetime.now()).replace(second=0, microsecond=0)
    settings = settings or get_settings()
    source = str(text or "").strip()
    if len(source) < 2:
        return {"ok": False, "mode": "rule", "message": "内容太短，请至少写 2 个字。"}

    if settings.deepseek_enabled:
        try:
            payload = _call_json(
                [
                    {"role": "system", "content": TASK_TEXT_SYSTEM_PROMPT},
                    {"role": "user", "content": f"当前时间 now：{now:%Y-%m-%d %H:%M}（{WEEKDAYS[now.weekday()]}）\n口语描述：{source}"},
                ],
                api_key=settings.deepseek_api_key, base_url=settings.deepseek_base_url,
                model=settings.deepseek_model, timeout=settings.deepseek_timeout, max_tokens=1200,
            )
            drafts = parse_tasks_text_response(payload, now)
            return {"ok": True, "mode": "ai", "drafts": drafts, "draft": drafts[0], "message": ""}
        except Exception as exc:
            code, message = _fallback_info(exc)
            logger.warning("AI 口语解析失败，改用规则解析：%s", type(exc).__name__)
            drafts = rule_parse_tasks_text(source, now)
            return {"ok": True, "mode": "rule", "drafts": drafts, "draft": drafts[0], "fallback_reason": code,
                    "message": f"{message} 已用本地规则解析，请核对。"}

    drafts = rule_parse_tasks_text(source, now)
    return {
        "ok": True, "mode": "rule", "drafts": drafts, "draft": drafts[0], "fallback_reason": "missing_key",
        "message": "未配置 DeepSeek Key，已用本地规则解析，请核对。",
    }


def test_ai_connection(settings: Settings | None = None) -> dict[str, Any]:
    """用最小请求验证 Key、Base URL 与模型名是否可用；不在返回值里暴露密钥或原始响应。"""
    settings = settings or get_settings()
    if not settings.deepseek_enabled:
        return {"ok": False, "message": "未配置 DeepSeek Key，当前为本地规则模式。"}
    try:
        _call_json(
            [{"role": "user", "content": '请只输出 JSON：{"ok":true}'}],
            api_key=settings.deepseek_api_key, base_url=settings.deepseek_base_url,
            model=settings.deepseek_model, timeout=min(float(settings.deepseek_timeout), 20.0), max_tokens=24,
        )
        return {"ok": True, "message": f"AI 连接成功：{settings.deepseek_model} 可用。"}
    except Exception as exc:
        _, message = _fallback_info(exc)
        return {"ok": False, "message": f"AI 连接失败：{message}"}


# ---------------------------------------------------------------------------
# AI 抓取课程表：抓网页 → AI 提取 课程名 / 星期 / 上课时间段 / 教室 / 上课周期
# ---------------------------------------------------------------------------

COURSE_TEXT_LIMIT = 16000

COURSE_SYSTEM_PROMPT = """你是「TickPlan」的课程表解析助手。用户会给出一段从教务系统课表页面抓下来的文本（可能带 HTML 残留、表格竖线、重复表头、导航文字等）。请从中提取每一门课的每一次上课安排，严格输出 JSON。

需要提取的字段：
- name：课程名称（如「高等数学」「大学英语（3）」），保留课程名原文，不要带节次 / 教室 / 周次；
- day：星期几，周一 = 1、周二 = 2 … 周日 = 7；
- start / end：上课时间段，24 小时制 HH:MM。页面直接给了时间就直接用；给的是节次（如「第3-4节」「3,4节」）就按常见高校作息换算：1节 08:00–08:45、2节 08:55–09:40、3节 10:00–10:45、4节 10:55–11:40、5节 14:00–14:45、6节 14:55–15:40、7节 16:00–16:45、8节 16:55–17:40、9节 19:00–19:45、10节 19:55–20:40、11节 20:50–21:35、12节 21:40–22:25（「第3-4节」= 08:00–09:40 的连续区间；如果页面自带作息时间表，以页面的时间为准）；
- room：教室（含楼栋 / 门牌，如「教A-201」「一教B203」），没有就填 ""；
- weeks：上课周期的原文（如「1-16周」「1-8,10-16周」「单周」「双周」）；
- week_start / week_end：起止周（整数，如 1 和 16；单周 / 双周也给出覆盖的周范围）；week_parity：all（每周）/ odd（单周）/ even（双周）。

解析规则：
- 课表常见形态是一周一张表：行是节次 / 时间，列是星期，或每行「星期X 第N节 课程名 教室 周次」；请结合表头理解每个格子属于星期几、第几节；格子里的每个时间段分别输出一条；
- 同一门课在不同星期 / 不同时间段 / 不同教室 / 不同周次，各输出一条；
- 一门课列表里出现多个周次段（如 1-8,10-16周）时，weeks 保留原文，week_start 取最早周、week_end 取最晚周；
- 页面里如果列出了作息时间表（如「第1节 08:00-08:45」），请用它来换算节次；
- 忽略导航、按钮、学期说明、考试周、校历等非上课条目；不要编造页面上没有的课；
- 没有识别到任何课程时输出 {"courses":[]}。

只输出 JSON 对象，不要 Markdown 或解释：
{"courses":[{"name":"高等数学","day":1,"start":"08:00","end":"09:40","room":"教A-201","weeks":"1-16周","week_start":1,"week_end":16,"week_parity":"all"}]}"""


def build_course_prompt(period_times: Any = None) -> str:
    """课程表解析提示词；给出用户自定义时间表时，把节次 → 上下课时间写进提示词（优先于默认作息）。"""
    if not period_times:
        return COURSE_SYSTEM_PROMPT
    listed = "、".join(f"第{i}节 {a}–{b}" for i, (a, b) in enumerate(period_times, 1))
    return COURSE_SYSTEM_PROMPT + (
        f"\n\n【用户自定义作息时间表（必须使用）】{listed}。"
        "当课表只给出节次（如「第3-4节」「3,4节」）时，必须用这份时间表换算：开始时间取第 a 节的开始、结束时间取第 b 节的结束，"
        "不要使用上文「常见高校作息」的默认时间。页面直接给了 HH:MM 时间或页面自带作息时间表时，仍以页面为准。"
    )


LOGIN_HINTS = ("用户登录", "统一身份认证", "扫码登录", "微信扫码", "忘记密码", "请先登录",
               "登录超时", "重新登录", "账号登录", "密码登录", "验证码登录", "用户认证")


def looks_like_login_page(text: str) -> bool:
    """判断抓到的网页文本是不是登录页（教务系统未登录时通常只返回登录框 / 扫码登录）。"""
    compact = re.sub(r"\s+", "", str(text or ""))
    if not compact or len(compact) > 800:
        return False
    hits = sum(1 for hint in LOGIN_HINTS if hint in compact)
    if hits >= 2:
        return True
    return hits >= 1 and len(compact) < 220


LOGIN_PAGE_MESSAGE = (
    "抓取到的页面上是教务系统的「登录页」（需要先登录账号才能看到课表），程序无法代替你登录。"
    "请先在浏览器登录教务系统、打开课表页面，然后任选一种方式粘贴到下方文本框再点「从文本提取」：\n"
    "① 在课表页面按 Ctrl+A 全选 → Ctrl+C 复制页面上的课表文字直接粘贴；\n"
    "② 或在课表页面右键「查看网页源代码」（或 F12 → Elements 里复制课表所在的 <table>…</table>）→ 全选复制 HTML 粘贴。"
)


class CourseFetchError(Exception):
    """抓取课程表页面失败（message 为可直接展示的中文原因）。"""


class _TableTextParser(HTMLParser):
    """把网页 HTML 转成便于模型理解的纯文本：表格行保留为「单元格 | 单元格」，块级元素换行。"""

    SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "head", "iframe"}
    BLOCK_TAGS = {"p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "section",
                  "article", "header", "footer", "dt", "dd", "option", "caption", "nav", "table",
                  "thead", "tbody", "tfoot", "form", "button", "select"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0
        self._row: list[str] = []
        self._in_row = False
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in self.SKIP_TAGS:
            self._skip += 1
            return
        if self._skip:
            return
        if tag == "tr":
            self._row = []
            self._in_row = True
        elif tag in ("td", "th"):
            self._cell = []
        elif tag == "br":
            if self._cell is not None:
                self._cell.append(" ")
            else:
                self.parts.append("\n")
        elif tag in self.BLOCK_TAGS:
            if self._cell is not None:
                self._cell.append(" ")
            else:
                self.parts.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self.SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag in ("td", "th"):
            if self._cell is not None:
                text = re.sub(r"\s+", " ", "".join(self._cell)).strip()
                # 空单元格也保留占位，列数才能和表头（星期）对齐
                self._row.append(text)
                self._cell = None
        elif tag == "tr":
            if self._row:
                self.parts.append(" | ".join(self._row) + "\n")
            self._row = []
            self._in_row = False
        elif tag in self.BLOCK_TAGS:
            if self._cell is not None:
                self._cell.append(" ")
            else:
                self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._cell is not None:
            self._cell.append(data)
        elif self._in_row:
            return
        else:
            self.parts.append(data)

    def text(self) -> str:
        lines: list[str] = []
        for raw in "".join(self.parts).splitlines():
            line = re.sub(r"[ \t\u3000]+", " ", raw).strip(" |")
            if line:
                lines.append(line)
        return "\n".join(lines)


def html_to_text(raw: str) -> str:
    """HTML（或纯文本）→ 便于模型阅读的纯文本。"""
    if not raw:
        return ""
    parser = _TableTextParser()
    try:
        parser.feed(raw)
        parser.close()
        return parser.text()
    except Exception:
        return re.sub(r"<[^>]+>", " ", raw)


def _decode_bytes(raw: bytes, charset: str = "") -> str:
    candidates: list[str] = []
    if charset:
        candidates.append(charset)
    head = raw[:4096].decode("ascii", errors="ignore")
    meta = re.search(r"charset\s*=\s*[\"']?([\w-]+)", head, re.I)
    if meta:
        candidates.append(meta.group(1))
    candidates.extend(["utf-8", "gb18030", "big5", "latin-1"])
    for enc in candidates:
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def fetch_url_text(url: str, timeout: float = 15.0, max_bytes: int = 2 * 1024 * 1024) -> str:
    """抓取课程表网页并转为纯文本；失败时抛 CourseFetchError（中文原因）。"""
    target = str(url or "").strip()
    if not target:
        raise CourseFetchError("请先填写课程表网址。")
    parsed = urlparse(target)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise CourseFetchError("网址需要以 http:// 或 https:// 开头，例如 https://jw.example.edu.cn/kebiao")
    request = Request(target, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36 TickPlan/1.9",
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    })
    try:
        with urlopen(request, timeout=timeout) as resp:
            raw = resp.read(max_bytes + 1)
            content_type = (resp.headers.get("Content-Type") or "").lower()
            charset = resp.headers.get_content_charset() or ""
    except HTTPError as exc:
        raise CourseFetchError(f"网页返回错误（HTTP {exc.code}），无法抓取。请确认网址可正常打开。") from None
    except (socket.timeout, TimeoutError):
        raise CourseFetchError("抓取网页超时，请检查网络或稍后再试。") from None
    except URLError as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (socket.timeout, TimeoutError)):
            raise CourseFetchError("抓取网页超时，请检查网络或稍后再试。") from None
        raise CourseFetchError("无法访问该网址（网络不可达或域名错误）。") from None
    except ValueError:
        raise CourseFetchError("网址格式不正确，请检查后重试。") from None
    except Exception:
        raise CourseFetchError("抓取网页失败，请检查网址后重试。") from None
    if len(raw) > max_bytes:
        raw = raw[:max_bytes]
    html = _decode_bytes(raw, charset)
    if "json" in content_type or "text/plain" in content_type:
        text = html.strip()
    else:
        text = html_to_text(html)
    if not text.strip():
        raise CourseFetchError("网页内容为空（可能是需要登录或由脚本动态渲染的页面）。请把课表文本粘贴到下方再提取。")
    return text


def parse_courses_response(payload: Any, period_times: Any = None) -> list[dict[str, Any]]:
    """校验并规范化 AI 返回的课程表 JSON；允许空列表，结构不对抛 AIResponseError。"""
    data = payload
    if isinstance(data, dict):
        picked = None
        for key in ("courses", "items", "list", "data", "lessons", "schedule"):
            if isinstance(data.get(key), list):
                picked = data[key]
                break
        if picked is None and isinstance(data.get("course"), dict):
            picked = [data["course"]]
        if picked is None:
            raise AIResponseError("course_not_object")
        data = picked
    if not isinstance(data, (list, tuple)):
        raise AIResponseError("course_not_object")
    return normalize_courses(list(data), period_times)


def ai_extract_courses(url: str = "", text: str = "", settings: Settings | None = None,
                       now: datetime | None = None, period_times: Any = None) -> dict[str, Any]:
    """从课程表网址（或直接粘贴的文本）里提取课程。返回 {ok, mode, courses, message}。"""
    now = (now or datetime.now()).replace(second=0, microsecond=0)
    settings = settings or get_settings()
    pasted = str(text or "").strip()
    target = str(url or "").strip()
    from_url = False
    if pasted:
        # 粘贴的是网页源代码时先转成纯文本（保留表格行与单元格分隔）
        if re.search(r"<[a-zA-Z][^>]*>", pasted):
            converted = html_to_text(pasted)
            page_text = converted if converted.strip() else pasted
        else:
            page_text = pasted
        source_note = "用户粘贴的课表文本 / 网页源代码"
    elif target:
        if not re.match(r"^https?://[^\s/]+", target, re.I):
            return {"ok": False, "mode": "none", "courses": [],
                    "message": "网址需要以 http:// 或 https:// 开头，例如 https://jw.example.edu.cn/kebiao"}
        try:
            page_text = fetch_url_text(target)
        except CourseFetchError as exc:
            return {"ok": False, "mode": "none", "courses": [], "message": str(exc)}
        source_note = f"从网址抓取的网页文本：{target}"
        from_url = True
    else:
        return {"ok": False, "mode": "none", "courses": [], "message": "请填写课程表网址，或把课表文本粘贴到下方再提取。"}
    if from_url and looks_like_login_page(page_text):
        return {"ok": False, "mode": "none", "courses": [], "message": LOGIN_PAGE_MESSAGE}
    if len(page_text.strip()) < 8:
        return {"ok": False, "mode": "none", "courses": [],
                "message": "网页 / 文本内容太少，没有可识别的课程信息。请确认网址是课表页面；如教务系统需要登录，请登录后复制课表页面内容（或网页源代码）粘贴到文本框再提取。"}
    snippet = page_text[:COURSE_TEXT_LIMIT]
    truncated = len(page_text) > COURSE_TEXT_LIMIT
    user_msg = (f"当前时间 now：{now:%Y-%m-%d %H:%M}（{WEEKDAYS[now.weekday()]}）\n"
                f"来源：{source_note}\n"
                + ("（网页文本较长，以下为前 16000 字）\n" if truncated else "")
                + "课程表内容：\n<<<\n" + snippet + "\n>>>")

    if settings.deepseek_enabled:
        try:
            payload = _call_json(
                [
                    {"role": "system", "content": build_course_prompt(period_times)},
                    {"role": "user", "content": user_msg},
                ],
                api_key=settings.deepseek_api_key, base_url=settings.deepseek_base_url,
                model=settings.deepseek_model, timeout=settings.deepseek_timeout, max_tokens=2400,
            )
            courses = parse_courses_response(payload, period_times)
            if courses:
                return {"ok": True, "mode": "ai", "courses": courses, "message": ""}
            return {"ok": True, "mode": "ai", "courses": [],
                    "message": "AI 没有从页面中识别到课程：该网址可能需要登录，或课表内容由登录后的脚本动态加载。"
                               "请在浏览器登录教务系统后打开课表页，全选复制页面上的课表文字（或复制网页源代码中的课表表格）粘贴到下方再点「从文本提取」。"}
        except Exception as exc:
            code, message = _fallback_info(exc)
            logger.warning("AI 课程表解析失败，改用本地规则：%s", type(exc).__name__)
            courses = rule_parse_courses(page_text, period_times)
            if courses:
                return {"ok": True, "mode": "rule", "courses": courses, "fallback_reason": code,
                        "message": f"{message} 已用本地规则识别课程，请核对。"}
            return {"ok": False, "mode": "none", "courses": [], "fallback_reason": code,
                    "message": f"{message} 未能自动识别课程：若该网址需要登录教务系统，请登录后把课表页面文字（或网页源代码）粘贴到下方再试。"}

    courses = rule_parse_courses(page_text, period_times)
    if courses:
        return {"ok": True, "mode": "rule", "courses": courses, "fallback_reason": "missing_key",
                "message": "未配置 DeepSeek Key，已用本地规则识别课程，请核对。"}
    return {"ok": False, "mode": "none", "courses": [], "fallback_reason": "missing_key",
            "message": "未配置 DeepSeek Key，本地规则也没能从页面中识别出课程：若该网址需要登录教务系统，请登录后把课表页面文字（或网页源代码）粘贴到文本框再试；"
                       "或在设置里填 Key 后重试。"}
