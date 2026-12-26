"""TickPlan · SQLite 数据访问层：tasks（学习任务）、slots（每周可支配时段）、plans（排程计划）、courses（课程表）。"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from config import get_settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    subject TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'homework',
    priority TEXT NOT NULL DEFAULT 'medium' CHECK (priority IN ('high', 'medium', 'low')),
    minutes INTEGER NOT NULL DEFAULT 60,
    deadline TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'todo' CHECK (status IN ('todo', 'doing', 'done')),
    notes TEXT NOT NULL DEFAULT '',
    start TEXT NOT NULL DEFAULT '',
    end TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    completed_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tasks_status_deadline ON tasks (status, deadline);
CREATE TABLE IF NOT EXISTS slots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    weekday INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start TEXT NOT NULL,
    end TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'rule',
    horizon_days INTEGER NOT NULL DEFAULT 7,
    summary TEXT NOT NULL DEFAULT '',
    blocks TEXT NOT NULL DEFAULT '[]',
    warnings TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS semesters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    start_date TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS courses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    semester_id INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL,
    day INTEGER NOT NULL CHECK (day BETWEEN 1 AND 7),
    start TEXT NOT NULL,
    end TEXT NOT NULL,
    room TEXT NOT NULL DEFAULT '',
    weeks TEXT NOT NULL DEFAULT '',
    week_start INTEGER NOT NULL DEFAULT 1,
    week_end INTEGER NOT NULL DEFAULT 16,
    week_parity TEXT NOT NULL DEFAULT 'all' CHECK (week_parity IN ('all', 'odd', 'even')),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prefs (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_TASK_COLUMNS = {
    "title", "subject", "kind", "priority", "minutes", "deadline",
    "status", "notes", "completed_at", "start", "end",
}


def _db_path(db_path: str | Path | None = None) -> Path:
    return Path(db_path) if db_path else get_settings().db_path


@contextmanager
def _connect(db_path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    path = _db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# 初始化与种子
# ---------------------------------------------------------------------------

def _insert_task(conn: sqlite3.Connection, task: dict[str, Any]) -> int:
    created_at = task.get("created_at") or _now_text()
    cursor = conn.execute(
        """INSERT INTO tasks (title, subject, kind, priority, minutes, deadline, status, notes, start, end, created_at, completed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            task.get("title"), task.get("subject"), task.get("kind", "homework"),
            task.get("priority", "medium"), int(task.get("minutes") or 60),
            task.get("deadline"), task.get("status", "todo"), task.get("notes", ""),
            task.get("start", "") or "", task.get("end", "") or "",
            created_at, task.get("completed_at", ""),
        ),
    )
    return int(cursor.lastrowid)


def _insert_seed(conn: sqlite3.Connection, base_time: datetime | None = None) -> dict[str, int]:
    from seed_data import build_seed_slots, build_seed_tasks

    tasks = build_seed_tasks(base_time)
    for task in tasks:
        _insert_task(conn, task)
    slots = build_seed_slots()
    for slot in slots:
        conn.execute(
            "INSERT INTO slots (weekday, start, end) VALUES (?, ?, ?)",
            (int(slot["weekday"]), slot["start"], slot["end"]),
        )
    return {"tasks": len(tasks), "slots": len(slots)}


def init_db(db_path: str | Path | None = None, base_time: datetime | None = None, seed_if_empty: bool = True) -> None:
    """建表；任务表为空时默认导入种子数据（可用 AUTO_SEED=false 关闭）。"""
    with _connect(db_path) as conn:
        conn.executescript(SCHEMA)
        # 旧库迁移：补 start / end 列（计划时间段，可空）
        cols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()}
        for name in ("start", "end"):
            if name not in cols:
                conn.execute(f"ALTER TABLE tasks ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
        # 旧库迁移：课程表补 semester_id 列；旧课程（无归属）会在读取时归入默认学期
        ccols = {row[1] for row in conn.execute("PRAGMA table_info(courses)").fetchall()}
        if "semester_id" not in ccols:
            conn.execute("ALTER TABLE courses ADD COLUMN semester_id INTEGER NOT NULL DEFAULT 0")
        count = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        if count == 0 and seed_if_empty:
            _insert_seed(conn, base_time)


def reset_database(db_path: str | Path | None = None, base_time: datetime | None = None) -> dict[str, int]:
    """清空任务、时段、计划与课程表，重新导入种子数据。"""
    with _connect(db_path) as conn:
        conn.executescript("DROP TABLE IF EXISTS tasks; DROP TABLE IF EXISTS slots; DROP TABLE IF EXISTS plans; DROP TABLE IF EXISTS courses; DROP TABLE IF EXISTS semesters;")
        conn.executescript(SCHEMA)
        return _insert_seed(conn, base_time)


def clear_database(db_path: str | Path | None = None) -> dict[str, int]:
    """清空全部任务、可支配时段、排程计划与课程表（保留表结构与 AI 配置），返回被清除的条数。"""
    with _connect(db_path) as conn:
        counts = {
            "tasks": int(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]),
            "slots": int(conn.execute("SELECT COUNT(*) FROM slots").fetchone()[0]),
            "plans": int(conn.execute("SELECT COUNT(*) FROM plans").fetchone()[0]),
            "courses": int(conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0]),
        }
        conn.execute("DELETE FROM tasks")
        conn.execute("DELETE FROM slots")
        conn.execute("DELETE FROM plans")
        conn.execute("DELETE FROM courses")
        conn.execute("DELETE FROM semesters")
        conn.execute("DELETE FROM prefs WHERE key = 'current_semester_id'")
    return counts


# ---------------------------------------------------------------------------
# 任务 CRUD
# ---------------------------------------------------------------------------

def add_task(task: dict[str, Any], db_path: str | Path | None = None) -> int:
    with _connect(db_path) as conn:
        return _insert_task(conn, task)


def get_task(task_id: int, db_path: str | Path | None = None) -> dict[str, Any] | None:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
    return dict(row) if row else None


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_tasks(
    *,
    status: str | None = None,
    subject: str | None = None,
    priority: str | None = None,
    keyword: str = "",
    limit: int | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """按状态/科目/优先级/关键词筛选；默认按截止时间升序（最紧迫在前）。"""
    clauses: list[str] = []
    params: list[Any] = []
    for column, value in (("status", status), ("subject", subject), ("priority", priority)):
        if value:
            clauses.append(f"{column} = ?")
            params.append(value)
    for term in str(keyword or "").split()[:6]:
        pattern = f"%{_escape_like(term)}%"
        clauses.append("(title LIKE ? ESCAPE '\\' OR notes LIKE ? ESCAPE '\\' OR subject LIKE ? ESCAPE '\\')")
        params.extend([pattern] * 3)
    sql = "SELECT * FROM tasks"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY CASE WHEN status = 'done' THEN 1 ELSE 0 END, deadline ASC, id ASC"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(max(0, int(limit)))
    with _connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def update_task(task_id: int, fields: dict[str, Any], db_path: str | Path | None = None) -> bool:
    updates = {key: value for key, value in fields.items() if key in _TASK_COLUMNS}
    if not updates:
        return False
    if "status" in updates and updates["status"] not in {"todo", "doing", "done"}:
        raise ValueError("invalid status")
    assignments = ", ".join(f"{key} = ?" for key in updates)
    params = list(updates.values()) + [int(task_id)]
    with _connect(db_path) as conn:
        cursor = conn.execute(f"UPDATE tasks SET {assignments} WHERE id = ?", params)
    return cursor.rowcount > 0


def set_task_status(task_id: int, status: str, db_path: str | Path | None = None) -> bool:
    """切换任务状态；标记完成时写入完成时间，恢复时清空。"""
    if status not in {"todo", "doing", "done"}:
        raise ValueError("invalid status")
    completed_at = _now_text() if status == "done" else ""
    return update_task(task_id, {"status": status, "completed_at": completed_at}, db_path=db_path)


def set_task_priority(task_id: int, priority: str, db_path: str | Path | None = None) -> bool:
    """修改任务的重要程度（high / medium / low）。"""
    if priority not in {"high", "medium", "low"}:
        raise ValueError("invalid priority")
    return update_task(task_id, {"priority": priority}, db_path=db_path)


def delete_task(task_id: int, db_path: str | Path | None = None) -> bool:
    with _connect(db_path) as conn:
        cursor = conn.execute("DELETE FROM tasks WHERE id = ?", (int(task_id),))
    return cursor.rowcount > 0


def count_tasks(db_path: str | Path | None = None) -> int:
    with _connect(db_path) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])


def get_stats(db_path: str | Path | None = None, now: datetime | None = None) -> dict[str, int]:
    """统计：各状态数量、今日到期、已过期、待完成与已完成分钟数。"""
    now = (now or datetime.now()).replace(second=0, microsecond=0)
    day_start = now.strftime("%Y-%m-%d 00:00")
    day_end = now.strftime("%Y-%m-%d 23:59")
    now_text = now.strftime("%Y-%m-%d %H:%M")
    stats = {
        "total": 0, "todo": 0, "doing": 0, "done": 0,
        "due_today": 0, "overdue": 0, "pending_minutes": 0, "done_minutes": 0,
    }
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT status, minutes, deadline FROM tasks").fetchall()
    for row in rows:
        stats["total"] += 1
        status = str(row["status"])
        minutes = int(row["minutes"] or 0)
        deadline = str(row["deadline"] or "")
        if status in stats:
            stats[status] += 1
        if status == "done":
            stats["done_minutes"] += minutes
            continue
        stats["pending_minutes"] += minutes
        if deadline < now_text:
            stats["overdue"] += 1
        elif day_start <= deadline <= day_end:
            stats["due_today"] += 1
    return stats


def subject_counts(db_path: str | Path | None = None) -> dict[str, int]:
    """未完成任务的科目分布（用于首页柱状图）。"""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT subject, COUNT(*) AS n FROM tasks WHERE status != 'done' GROUP BY subject"
        ).fetchall()
    return {row["subject"]: int(row["n"]) for row in rows}


# ---------------------------------------------------------------------------
# 可支配时段
# ---------------------------------------------------------------------------

def list_slots(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM slots ORDER BY weekday ASC, start ASC").fetchall()
    return [dict(row) for row in rows]


def add_slot(weekday: int, start: str, end: str, db_path: str | Path | None = None) -> int:
    with _connect(db_path) as conn:
        cursor = conn.execute(
            "INSERT INTO slots (weekday, start, end) VALUES (?, ?, ?)", (int(weekday), start, end)
        )
        return int(cursor.lastrowid)


def delete_slot(slot_id: int, db_path: str | Path | None = None) -> bool:
    with _connect(db_path) as conn:
        cursor = conn.execute("DELETE FROM slots WHERE id = ?", (int(slot_id),))
    return cursor.rowcount > 0


def count_slots(db_path: str | Path | None = None) -> int:
    with _connect(db_path) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM slots").fetchone()[0])


# ---------------------------------------------------------------------------
# 排程计划
# ---------------------------------------------------------------------------

def save_plan(
    mode: str,
    horizon_days: int,
    blocks: list[dict[str, Any]],
    warnings: list[str] | None = None,
    summary: str = "",
    db_path: str | Path | None = None,
) -> int:
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM plans")
        cursor = conn.execute(
            "INSERT INTO plans (created_at, mode, horizon_days, summary, blocks, warnings) VALUES (?, ?, ?, ?, ?, ?)",
            (
                _now_text(), str(mode or "rule"), int(horizon_days or 7), str(summary or ""),
                json.dumps(blocks or [], ensure_ascii=False), json.dumps(warnings or [], ensure_ascii=False),
            ),
        )
        return int(cursor.lastrowid)


def get_latest_plan(db_path: str | Path | None = None) -> dict[str, Any] | None:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM plans ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return None
    plan = dict(row)
    try:
        plan["blocks"] = json.loads(plan.get("blocks") or "[]")
    except (TypeError, ValueError):
        plan["blocks"] = []
    try:
        plan["warnings"] = json.loads(plan.get("warnings") or "[]")
    except (TypeError, ValueError):
        plan["warnings"] = []
    return plan


def clear_plans(db_path: str | Path | None = None) -> None:
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM plans")


# ---------------------------------------------------------------------------
# 学期与课程表 CRUD
# ---------------------------------------------------------------------------

def _today_monday_iso() -> str:
    today = date.today()
    return (today - timedelta(days=today.weekday())).isoformat()


def _norm_date_text(value: Any) -> str:
    text = str(value or "").strip()[:10]
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return _today_monday_iso()


def _semester_row(row: sqlite3.Row) -> dict[str, Any]:
    return {"id": int(row["id"]), "name": row["name"], "start_date": row["start_date"]}


def _course_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]), "semester_id": int(row["semester_id"] or 0),
        "name": row["name"], "day": int(row["day"]),
        "start": row["start"], "end": row["end"], "room": row["room"], "weeks": row["weeks"],
        "week_start": int(row["week_start"]), "week_end": int(row["week_end"]), "week_parity": row["week_parity"],
    }


def _ensure_default_semester(conn: sqlite3.Connection) -> dict[str, Any]:
    """保证至少有一个学期（默认「当前学期」，第一周从本周一起算），并把无归属旧课程归到该学期。"""
    row = conn.execute("SELECT * FROM semesters ORDER BY id ASC LIMIT 1").fetchone()
    if row is None:
        cur = conn.execute(
            "INSERT INTO semesters (name, start_date, created_at) VALUES (?, ?, ?)",
            ("当前学期", _today_monday_iso(), _now_text()),
        )
        row = conn.execute("SELECT * FROM semesters WHERE id = ?", (int(cur.lastrowid),)).fetchone()
    conn.execute("UPDATE courses SET semester_id = ? WHERE semester_id IS NULL OR semester_id = 0", (int(row["id"]),))
    return _semester_row(row)


def list_semesters(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with _connect(db_path) as conn:
        _ensure_default_semester(conn)
        rows = conn.execute("SELECT * FROM semesters ORDER BY id ASC").fetchall()
    return [_semester_row(r) for r in rows]


def get_current_semester(db_path: str | Path | None = None) -> dict[str, Any]:
    with _connect(db_path) as conn:
        default = _ensure_default_semester(conn)
        pref = conn.execute("SELECT value FROM prefs WHERE key = 'current_semester_id'").fetchone()
        if pref is not None:
            try:
                sid = int(pref["value"])
            except (TypeError, ValueError):
                sid = 0
            row = conn.execute("SELECT * FROM semesters WHERE id = ?", (sid,)).fetchone()
            if row is not None:
                return _semester_row(row)
        return default


def add_semester(name: str, start_date: Any = None, db_path: str | Path | None = None) -> dict[str, Any]:
    label = str(name or "").strip()[:20] or "新学期"
    start = _norm_date_text(start_date)
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO semesters (name, start_date, created_at) VALUES (?, ?, ?)",
            (label, start, _now_text()),
        )
        sid = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM semesters WHERE id = ?", (sid,)).fetchone()
    return _semester_row(row)


def update_semester(semester_id: int, name: str | None = None, start_date: Any = None,
                    db_path: str | Path | None = None) -> bool:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM semesters WHERE id = ?", (int(semester_id),)).fetchone()
        if row is None:
            return False
        new_name = str(name).strip()[:20] if name is not None and str(name).strip() else row["name"]
        new_start = _norm_date_text(start_date) if start_date is not None else row["start_date"]
        conn.execute("UPDATE semesters SET name = ?, start_date = ? WHERE id = ?", (new_name, new_start, int(semester_id)))
    return True


def set_current_semester(semester_id: int, db_path: str | Path | None = None) -> bool:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT id FROM semesters WHERE id = ?", (int(semester_id),)).fetchone()
        if row is None:
            return False
        conn.execute(
            "INSERT INTO prefs (key, value) VALUES ('current_semester_id', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(int(semester_id)),),
        )
    return True


def delete_semester(semester_id: int, db_path: str | Path | None = None) -> dict[str, int]:
    """删除一个学期及其课程；若删的是当前学期，自动切到剩余的第一个（没有则重建默认学期）。"""
    with _connect(db_path) as conn:
        row = conn.execute("SELECT id FROM semesters WHERE id = ?", (int(semester_id),)).fetchone()
        if row is None:
            return {"courses": 0, "semesters": 0}
        courses = int(conn.execute("SELECT COUNT(*) FROM courses WHERE semester_id = ?", (int(semester_id),)).fetchone()[0])
        conn.execute("DELETE FROM courses WHERE semester_id = ?", (int(semester_id),))
        conn.execute("DELETE FROM semesters WHERE id = ?", (int(semester_id),))
        remaining = conn.execute("SELECT id FROM semesters ORDER BY id ASC LIMIT 1").fetchone()
        if remaining is None:
            default = _ensure_default_semester(conn)
            new_id = default["id"]
        else:
            new_id = int(remaining["id"])
            conn.execute("UPDATE courses SET semester_id = ? WHERE semester_id IS NULL OR semester_id = 0", (new_id,))
        conn.execute("DELETE FROM prefs WHERE key = 'current_semester_id'")
        conn.execute(
            "INSERT INTO prefs (key, value) VALUES ('current_semester_id', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(new_id),),
        )
    return {"courses": courses, "semesters": 1}


def _resolve_semester_id(conn: sqlite3.Connection, semester_id: int | None) -> int:
    if semester_id is not None:
        row = conn.execute("SELECT id FROM semesters WHERE id = ?", (int(semester_id),)).fetchone()
        if row is not None:
            return int(row["id"])
    default = _ensure_default_semester(conn)
    pref = conn.execute("SELECT value FROM prefs WHERE key = 'current_semester_id'").fetchone()
    if pref is not None:
        try:
            sid = int(pref["value"])
        except (TypeError, ValueError):
            sid = 0
        row = conn.execute("SELECT id FROM semesters WHERE id = ?", (sid,)).fetchone()
        if row is not None:
            return int(row["id"])
    return int(default["id"])


def list_courses(semester_id: int | None = None, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """列出某个学期的课程（不传则当前学期），按 星期 → 开始时间 → 名称 排序。"""
    with _connect(db_path) as conn:
        sid = _resolve_semester_id(conn, semester_id)
        rows = conn.execute(
            "SELECT * FROM courses WHERE semester_id = ? ORDER BY day ASC, start ASC, name ASC, id ASC",
            (sid,),
        ).fetchall()
    return [_course_row(row) for row in rows]


def count_courses(semester_id: int | None = None, db_path: str | Path | None = None) -> int:
    with _connect(db_path) as conn:
        sid = _resolve_semester_id(conn, semester_id)
        return int(conn.execute("SELECT COUNT(*) FROM courses WHERE semester_id = ?", (sid,)).fetchone()[0])


def replace_courses(courses: list[dict[str, Any]], semester_id: int | None = None,
                    db_path: str | Path | None = None) -> int:
    """整表替换某学期（默认当前学期）的课程，返回该学期写入条数。"""
    created_at = _now_text()
    with _connect(db_path) as conn:
        sid = _resolve_semester_id(conn, semester_id)
        conn.execute("DELETE FROM courses WHERE semester_id = ?", (sid,))
        for c in courses or []:
            conn.execute(
                """INSERT INTO courses (semester_id, name, day, start, end, room, weeks, week_start, week_end, week_parity, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (sid, c.get("name", ""), int(c.get("day") or 1), c.get("start", ""), c.get("end", ""),
                 c.get("room", "") or "", c.get("weeks", "") or "", int(c.get("week_start") or 1),
                 int(c.get("week_end") or 16), c.get("week_parity", "all") or "all", created_at),
            )
        return int(conn.execute("SELECT COUNT(*) FROM courses WHERE semester_id = ?", (sid,)).fetchone()[0])


def clear_courses(semester_id: int | None = None, db_path: str | Path | None = None) -> int:
    with _connect(db_path) as conn:
        sid = _resolve_semester_id(conn, semester_id)
        count = int(conn.execute("SELECT COUNT(*) FROM courses WHERE semester_id = ?", (sid,)).fetchone()[0])
        conn.execute("DELETE FROM courses WHERE semester_id = ?", (sid,))
    return count


# ---------------------------------------------------------------------------
# 偏好设置（排程节奏：学习时长 / 休息时长）
# ---------------------------------------------------------------------------

def get_pref(key: str, default: str = "", db_path: str | Path | None = None) -> str:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT value FROM prefs WHERE key = ?", (str(key),)).fetchone()
    return str(row["value"]) if row is not None else default


def set_pref(key: str, value: str, db_path: str | Path | None = None) -> None:
    with _connect(db_path) as conn:
        conn.execute(
            "INSERT INTO prefs (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(key), str(value)),
        )


def get_plan_rhythm(db_path: str | Path | None = None) -> tuple[int, int]:
    """排程节奏（学习时长分钟, 休息时长分钟）；默认 50 / 10，非法值自动规整。"""
    from core import normalize_rhythm

    study = get_pref("study_minutes", "", db_path)
    rest = get_pref("rest_minutes", "", db_path)
    return normalize_rhythm(study or None, rest or None)


def set_plan_rhythm(study: int, rest: int, db_path: str | Path | None = None) -> tuple[int, int]:
    from core import normalize_rhythm

    clean_study, clean_rest = normalize_rhythm(study, rest)
    set_pref("study_minutes", str(clean_study), db_path)
    set_pref("rest_minutes", str(clean_rest), db_path)
    return clean_study, clean_rest


def get_timetable(db_path: str | Path | None = None) -> dict[str, Any]:
    """课程时间表（时间表名称 / 每节课时长 / 课间休息 / 上午下午晚上节数与每节上下课时间）；未设置时返回默认时间表。"""
    from core import normalize_timetable

    raw = get_pref("timetable", "", db_path)
    try:
        data = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        data = None
    return normalize_timetable(data)


def set_timetable(config: Any, db_path: str | Path | None = None) -> dict[str, Any]:
    """保存时间表；先校验（时长范围、每节结束晚于开始、节次依次不重叠），非法配置抛 ValueError。

    节次时间变化时，自动把现有课程（起止时刻匹配旧节次边界的）映射到新时间表的对应节次，
    这样改完「上课时间」课程时间轴 / 区块立即跟着更新；页面直接给的其他时间不动。
    """
    from core import normalize_timetable, remap_course_to_timetable, timetable_periods, validate_timetable

    errors = validate_timetable(config)
    if errors:
        raise ValueError("；".join(errors))
    clean = normalize_timetable(config)
    with _connect(db_path) as conn:
        old_row = conn.execute("SELECT value FROM prefs WHERE key = 'timetable'").fetchone()
        old_raw = ""
        if old_row is not None:
            old_raw = str(old_row["value"] or "")
        try:
            old_data = json.loads(old_raw) if old_raw else None
        except (TypeError, ValueError):
            old_data = None
        old_clean = normalize_timetable(old_data)
        conn.execute(
            "INSERT INTO prefs (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            ("timetable", json.dumps(clean, ensure_ascii=False)),
        )
        old_times, new_times = timetable_periods(old_clean), timetable_periods(clean)
        if old_times != new_times:
            for row in conn.execute("SELECT * FROM courses").fetchall():
                course = _course_row(row)
                updated = remap_course_to_timetable(course, old_times, new_times)
                if (updated.get("start"), updated.get("end")) != (course.get("start"), course.get("end")):
                    conn.execute("UPDATE courses SET start = ?, end = ? WHERE id = ?",
                                 (updated["start"], updated["end"], int(course["id"])))
    return clean



def get_course_states(db_path: str | Path | None = None) -> dict[str, dict[str, str]]:
    """课程作为任务时的完成状态 / 优先级（按 course_state_key 存储）；未设置返回空字典。"""
    raw = get_pref("course_states", "", db_path)
    try:
        data = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        data = {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for key, value in data.items():
        if not isinstance(value, dict):
            continue
        status = str(value.get("status") or "todo")
        priority = str(value.get("priority") or "medium")
        if status not in ("todo", "doing", "done"):
            status = "todo"
        if priority not in ("high", "medium", "low"):
            priority = "medium"
        out[str(key)] = {"status": status, "priority": priority}
    return out


def set_course_state(key: str, status: str | None = None, priority: str | None = None,
                     db_path: str | Path | None = None) -> dict[str, str]:
    """更新某节课的完成状态 / 优先级（与任务一致：todo/doing/done、high/medium/low），返回更新后的记录。"""
    clean_key = str(key or "").strip()[:240]
    if not clean_key:
        raise ValueError("课程状态标识不能为空。")
    states = get_course_states(db_path)
    current = dict(states.get(clean_key) or {"status": "todo", "priority": "medium"})
    if status is not None:
        if str(status) not in ("todo", "doing", "done"):
            raise ValueError("课程状态只能是 todo / doing / done。")
        current["status"] = str(status)
    if priority is not None:
        if str(priority) not in ("high", "medium", "low"):
            raise ValueError("课程重要程度只能是 high / medium / low。")
        current["priority"] = str(priority)
    states[clean_key] = current
    set_pref("course_states", json.dumps(states, ensure_ascii=False), db_path)
    return current
