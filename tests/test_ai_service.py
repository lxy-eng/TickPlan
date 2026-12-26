"""TickPlan · AI 服务测试：JSON 解析、排程结果严格校验、降级与重试。"""
from __future__ import annotations

from datetime import datetime

import pytest

import ai_service
from config import Settings
from types import SimpleNamespace

NOW = datetime(2026, 12, 19, 13, 0)  # 周六
SLOTS = [
    {"id": 1, "weekday": 5, "start": "14:30", "end": "17:00"},
    {"id": 2, "weekday": 6, "start": "15:00", "end": "17:30"},
]
TASKS = [
    {"id": 1, "title": "高数第三章习题", "subject": "高等数学", "kind": "homework", "priority": "high", "minutes": 90, "deadline": "2026-12-20 22:00", "status": "todo"},
    {"id": 2, "title": "英语作文", "subject": "大学英语", "kind": "homework", "priority": "medium", "minutes": 40, "deadline": "2026-12-20 20:00", "status": "todo"},
    {"id": 3, "title": "已完成的任务", "subject": "其他", "kind": "review", "priority": "low", "minutes": 30, "deadline": "2026-12-19 22:00", "status": "done"},
]
NO_KEY = Settings()


class _FakeCompletions:
    def __init__(self, contents):
        self.contents = list(contents)
        self.calls = 0

    def create(self, **kwargs):
        self.calls += 1
        item = self.contents[min(self.calls - 1, len(self.contents) - 1)]
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=item))])


class _FakeClient:
    def __init__(self, contents):
        self.completions_obj = _FakeCompletions(contents)
        self.chat = SimpleNamespace(completions=self.completions_obj)


def _with_key():
    return Settings(deepseek_api_key="sk-test", deepseek_base_url="https://api.example.com", deepseek_model="deepseek-chat")


# ---------------------------------------------------------------------------
# extract_json
# ---------------------------------------------------------------------------

def test_extract_json_variants():
    assert ai_service.extract_json('{"a": 1}') == {"a": 1}
    assert ai_service.extract_json('```json\n{"summary":"x","blocks":[]}\n```')["summary"] == "x"
    assert ai_service.extract_json('前言文字 {"a": [1,2]} 后记') == {"a": [1, 2]}
    assert ai_service.extract_json({"ok": True}) == {"ok": True}
    with pytest.raises(ai_service.AIResponseError):
        ai_service.extract_json("not json at all")
    with pytest.raises(ai_service.AIResponseError):
        ai_service.extract_json("")


# ---------------------------------------------------------------------------
# 排程结果校验
# ---------------------------------------------------------------------------

def test_parse_plan_keeps_only_valid_blocks():
    payload = {
        "summary": "先紧后松",
        "blocks": [
            {"task_id": 1, "date": "2026-12-19", "start": "14:30", "end": "15:20", "reason": "截止最近，先做第一段"},
            {"task_id": 2, "date": "2026-12-19", "start": "15:30", "end": "16:00", "reason": "紧接着做"},
            {"task_id": 99, "date": "2026-12-19", "start": "16:10", "end": "16:30", "reason": "不存在的任务"},
            {"task_id": 1, "date": "2026-12-19", "start": "14:40", "end": "15:00", "reason": "与第一个重叠"},
            {"task_id": 2, "date": "2026-12-19", "start": "18:00", "end": "18:30", "reason": "不在可支配时段内"},
            {"task_id": 2, "date": "2026-12-26", "start": "15:00", "end": "15:20", "reason": "超出 7 天范围"},
            {"task_id": 2, "date": "2026-12-19", "start": "16:00", "end": "16:03", "reason": "时长太短"},
        ],
    }
    parsed = ai_service.parse_plan_response(payload, TASKS, SLOTS, now=NOW, horizon_days=7)
    assert [b["task_id"] for b in parsed["blocks"]] == [1, 2]
    assert parsed["summary"] == "先紧后松"
    assert parsed["blocks"][0]["start"] == "14:30" and parsed["blocks"][0]["minutes"] == 50
    assert parsed["blocks"][1]["minutes"] == 30


def test_parse_plan_rejects_over_budget_and_empty():
    payload = {"blocks": [
        {"task_id": 2, "date": "2026-12-19", "start": "14:30", "end": "15:30", "reason": "超出该任务 40 分钟的预计用时"},
    ]}
    with pytest.raises(ai_service.AIResponseError):
        ai_service.parse_plan_response(payload, TASKS, SLOTS, now=NOW, horizon_days=7)
    with pytest.raises(ai_service.AIResponseError):
        ai_service.parse_plan_response({"blocks": []}, TASKS, SLOTS, now=NOW, horizon_days=7)
    with pytest.raises(ai_service.AIResponseError):
        ai_service.parse_plan_response({"nope": 1}, TASKS, SLOTS, now=NOW, horizon_days=7)


def test_parse_plan_drops_past_blocks():
    # 今天 13:00 起排，14:30 的块合法；把 now 调到 16:00，则 14:30 的块属于已过去的时间
    payload = {"blocks": [{"task_id": 1, "date": "2026-12-19", "start": "14:30", "end": "15:20", "reason": "过去"}]}
    with pytest.raises(ai_service.AIResponseError):
        ai_service.parse_plan_response(payload, TASKS, SLOTS, now=datetime(2026, 12, 19, 16, 0), horizon_days=7)


# ---------------------------------------------------------------------------
# AI 排程入口
# ---------------------------------------------------------------------------

def test_plan_messages_include_tasks_and_windows():
    messages = ai_service.build_plan_messages(TASKS, SLOTS, NOW, 3)
    assert messages[0]["role"] == "system" and "JSON" in messages[0]["content"]
    user = messages[1]["content"]
    assert "高数第三章习题" in user and "2026-12-19" in user and "14:30" in user
    assert "已完成的任务" in user  # 由调用方过滤，但构造层不隐藏


def test_ai_plan_falls_back_without_key():
    result = ai_service.ai_plan_schedule(TASKS, SLOTS, now=NOW, settings=NO_KEY, horizon_days=7)
    assert result["mode"] == "rule" and result["fallback_reason"] == "missing_key"
    assert result["blocks"] and all(b["task_id"] != 3 for b in result["blocks"])


def test_ai_plan_uses_model_when_available(monkeypatch):
    reply = '{"summary":"先高数后作文","blocks":[{"task_id":1,"date":"2026-12-19","start":"14:30","end":"15:20","reason":"高优先级先做"},' \
            '{"task_id":1,"date":"2026-12-19","start":"15:30","end":"16:10","reason":"继续第二段"},' \
            '{"task_id":2,"date":"2026-12-20","start":"15:00","end":"15:40","reason":"明天下午写作文"}]}'
    monkeypatch.setattr(ai_service, "_call_json", lambda *a, **k: ai_service.extract_json(reply))
    result = ai_service.ai_plan_schedule(TASKS, SLOTS, now=NOW, settings=_with_key(), horizon_days=7)
    assert result["mode"] == "ai" and result["summary"] == "先高数后作文"
    assert result["scheduled_minutes"] == 130 and result["pending_tasks"] == 0
    assert len(result["blocks"]) == 3 and result["warnings"] == []


def test_ai_plan_warns_when_model_skips_task(monkeypatch):
    reply = '{"summary":"只排一个","blocks":[{"task_id":1,"date":"2026-12-19","start":"14:30","end":"15:20","reason":"先做一部分"}]}'
    monkeypatch.setattr(ai_service, "_call_json", lambda *a, **k: ai_service.extract_json(reply))
    result = ai_service.ai_plan_schedule(TASKS, SLOTS, now=NOW, settings=_with_key(), horizon_days=7)
    assert result["mode"] == "ai"
    assert any("高数第三章习题" in w and "未排入" in w for w in result["warnings"])
    assert any("英语作文" in w for w in result["warnings"])


def test_ai_plan_falls_back_when_model_output_invalid(monkeypatch):
    monkeypatch.setattr(ai_service, "_call_json", lambda *a, **k: (_ for _ in ()).throw(ai_service.AIResponseError("bad")))
    result = ai_service.ai_plan_schedule(TASKS, SLOTS, now=NOW, settings=_with_key(), horizon_days=7)
    assert result["mode"] == "rule" and result["fallback_reason"] == "bad_response"
    assert result["blocks"]


def test_ai_plan_handles_no_tasks_or_no_slots():
    empty = ai_service.ai_plan_schedule([], SLOTS, now=NOW, settings=_with_key(), horizon_days=3)
    assert empty["mode"] == "empty" and empty["blocks"] == []
    no_slot = ai_service.ai_plan_schedule(TASKS, [], now=NOW, settings=_with_key(), horizon_days=3)
    assert no_slot["fallback_reason"] == "no_slots"


# ---------------------------------------------------------------------------
# AI 拆解
# ---------------------------------------------------------------------------

def test_breakdown_parsing_and_fallback(monkeypatch):
    payload = {"subtasks": [
        {"title": "梳理第三章知识框架", "minutes": 30},
        {"title": "做完课后习题", "minutes": 60},
        {"title": "整理错题与疑点", "minutes": 25},
        {"title": "梳理第三章知识框架", "minutes": 30},  # 重复标题应丢弃
    ]}
    sub = ai_service.parse_breakdown_response(payload, 120)
    assert [s["minutes"] for s in sub] == [30, 60, 25]
    with pytest.raises(ai_service.AIResponseError):
        ai_service.parse_breakdown_response({"subtasks": [{"title": "唯一", "minutes": 30}]}, 120)

    fallback = ai_service.ai_breakdown_task("复习高数第三章", 120, "review", settings=NO_KEY)
    assert fallback["mode"] == "template" and fallback["fallback_reason"] == "missing_key"
    assert sum(s["minutes"] for s in fallback["subtasks"]) == 120

    monkeypatch.setattr(ai_service, "_call_json", lambda *a, **k: payload)
    ai = ai_service.ai_breakdown_task("复习高数第三章", 120, "review", settings=_with_key())
    assert ai["mode"] == "ai" and len(ai["subtasks"]) == 3


# ---------------------------------------------------------------------------
# AI 口语建任务
# ---------------------------------------------------------------------------

def test_task_text_parsing_and_defaults():
    draft = ai_service.parse_task_text_response(
        {"title": "交英语作文", "subject": "大学英语", "kind": "homework", "priority": "high",
         "minutes": 43, "deadline": "2026-12-20 15:00"}, NOW)
    assert draft["minutes"] == 45 and draft["priority"] == "high" and draft["deadline"] == "2026-12-20 15:00"
    fixed = ai_service.parse_task_text_response(
        {"title": "整理线代错题", "subject": "不存在的科目", "kind": "unknown", "priority": "urgent", "minutes": 9999,
         "deadline": "2020-01-01 00:00"}, NOW)
    assert fixed["subject"] == "其他" and fixed["kind"] == "homework" and fixed["priority"] == "medium"
    assert fixed["minutes"] == 480 and fixed["deadline"] == "2026-12-20 22:00"
    with pytest.raises(ai_service.AIResponseError):
        ai_service.parse_task_text_response({"title": ""}, NOW)


def test_ai_parse_task_text_paths(monkeypatch):
    rule = ai_service.ai_parse_task_text("明天下午三点前交英语作文，大概40分钟", NOW, NO_KEY)
    assert rule["ok"] and rule["mode"] == "rule" and rule["fallback_reason"] == "missing_key"
    assert rule["draft"]["title"] == "交英语作文" and rule["draft"]["deadline"] == "2026-12-20 15:00"
    assert ai_service.ai_parse_task_text("哦", NOW, NO_KEY)["ok"] is False

    monkeypatch.setattr(ai_service, "_call_json", lambda *a, **k: {"title": "交英语作文", "subject": "大学英语",
                                                                 "kind": "homework", "priority": "medium",
                                                                 "minutes": 40, "deadline": "2026-12-20 15:00"})
    ai = ai_service.ai_parse_task_text("明天下午三点前交英语作文", NOW, _with_key())
    assert ai["mode"] == "ai" and ai["draft"]["title"] == "交英语作文"

    monkeypatch.setattr(ai_service, "_call_json", lambda *a, **k: (_ for _ in ()).throw(ai_service.AIServiceError("x")))
    fallback = ai_service.ai_parse_task_text("明天下午三点前交英语作文，大概40分钟", NOW, _with_key())
    assert fallback["mode"] == "rule" and fallback["fallback_reason"] == "api_error"


def test_parse_tasks_text_response_multi():
    payload = {"tasks": [
        {"title": "交英语作文", "subject": "大学英语", "kind": "homework", "priority": "high",
         "minutes": 40, "deadline": "2026-12-20 15:00"},
        {"title": "复习高数第三章", "subject": "高等数学", "kind": "review", "priority": "medium",
         "minutes": 90, "deadline": "2026-12-25 22:00"},
        {"title": "", "subject": "其他"},
        "bad",
    ]}
    drafts = ai_service.parse_tasks_text_response(payload, NOW)
    assert len(drafts) == 2
    assert drafts[0]["title"] == "交英语作文" and drafts[1]["deadline"] == "2026-12-25 22:00"
    # 兼容：裸数组、单个对象、task 包装
    assert len(ai_service.parse_tasks_text_response([{"title": "背单词"}], NOW)) == 1
    wrapped = ai_service.parse_task_text_response({"task": {"title": "整理笔记"}}, NOW)
    assert wrapped["title"] == "整理笔记"


def test_ai_parse_task_text_returns_drafts(monkeypatch):
    payload = {"tasks": [
        {"title": "交英语作文", "subject": "大学英语", "kind": "homework", "priority": "medium",
         "minutes": 40, "deadline": "2026-12-20 15:00"},
        {"title": "复习高数第三章", "subject": "高等数学", "kind": "review", "priority": "high",
         "minutes": 90, "deadline": "2026-12-25 22:00"},
    ]}
    monkeypatch.setattr(ai_service, "_call_json", lambda *a, **k: payload)
    res = ai_service.ai_parse_task_text("两件事的一句话", NOW, _with_key())
    assert res["mode"] == "ai" and len(res["drafts"]) == 2
    assert res["draft"]["title"] == "交英语作文"
    # 无 Key 时规则同样以时间段为单位：两个时间段 → 两条
    rule = ai_service.ai_parse_task_text("明天下午2点到4点交英语作业，晚上7点到8点交数学作业", NOW, NO_KEY)
    assert rule["mode"] == "rule" and len(rule["drafts"]) == 2
    assert [(d["start"], d["end"], d["minutes"]) for d in rule["drafts"]] == [("14:00", "16:00", 120), ("19:00", "20:00", 60)]
    # 没有时间段的多个截止事项：只生成一条
    no_period = ai_service.ai_parse_task_text("明天交英语作业，后天交数学作业", NOW, NO_KEY)
    assert no_period["mode"] == "rule" and len(no_period["drafts"]) == 1


# ---------------------------------------------------------------------------
# _call_json 重试与兼容
# ---------------------------------------------------------------------------

def test_call_json_retries_once_on_bad_output(monkeypatch):
    fake = _FakeClient(["这不是 JSON", '{"ok": true}'])
    monkeypatch.setattr(ai_service, "OpenAI", lambda **kwargs: fake)
    data = ai_service._call_json([{"role": "user", "content": "hi"}], api_key="k", base_url="http://x", model="m", timeout=5, max_tokens=100)
    assert data == {"ok": True}
    assert fake.completions_obj.calls == 2


def test_call_json_gives_up_after_two_bad_outputs(monkeypatch):
    fake = _FakeClient(["坏", "还是坏"])
    monkeypatch.setattr(ai_service, "OpenAI", lambda **kwargs: fake)
    with pytest.raises(ai_service.AIResponseError):
        ai_service._call_json([{"role": "user", "content": "hi"}], api_key="k", base_url="http://x", model="m", timeout=5, max_tokens=100)
    assert fake.completions_obj.calls == 2


def test_call_json_drops_response_format_on_400(monkeypatch):
    class _BadRequest(Exception):
        status_code = 400

    class _CompatCompletions(_FakeCompletions):
        def create(self, **kwargs):
            self.calls += 1
            if "response_format" in kwargs:
                raise _BadRequest("response_format unsupported")
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok":1}'))])

    fake = SimpleNamespace(chat=SimpleNamespace(completions=_CompatCompletions([])))
    monkeypatch.setattr(ai_service, "OpenAI", lambda **kwargs: fake)
    data = ai_service._call_json([{"role": "user", "content": "hi"}], api_key="k", base_url="http://x", model="m", timeout=5, max_tokens=100)
    assert data == {"ok": 1} and fake.chat.completions.calls == 2


# ---------------------------------------------------------------------------
# 错误分类与连接测试
# ---------------------------------------------------------------------------

class _FakeStatusError(Exception):
    def __init__(self, status):
        super().__init__("fake")
        self.status_code = status


def test_error_code_and_fallback_messages():
    assert ai_service._error_code(_FakeStatusError(401)) == "auth_failed"
    assert ai_service._error_code(_FakeStatusError(404)) == "endpoint_not_found"
    assert ai_service._error_code(_FakeStatusError(429)) == "rate_limited"
    assert ai_service._error_code(_FakeStatusError(502)) == "server_error"
    assert ai_service._error_code(_FakeStatusError(400)) == "bad_request"
    code, message = ai_service._fallback_info(ai_service.AIServiceError("auth_failed"))
    assert code == "api_error" and "401" in message
    code, message = ai_service._fallback_info(ai_service.AIServiceError("timeout"))
    assert code == "api_error" and "超时" in message
    code, message = ai_service._fallback_info(ai_service.AIServiceError("chat_call_failed"))
    assert code == "api_error" and "暂时不可用" in message


def test_test_ai_connection_paths(monkeypatch):
    missing = ai_service.test_ai_connection(NO_KEY)
    assert missing["ok"] is False and "未配置" in missing["message"]
    monkeypatch.setattr(ai_service, "_call_json", lambda *a, **k: {"ok": True})
    good = ai_service.test_ai_connection(_with_key())
    assert good["ok"] is True and "连接成功" in good["message"]
    monkeypatch.setattr(ai_service, "_call_json", lambda *a, **k: (_ for _ in ()).throw(ai_service.AIServiceError("auth_failed")))
    bad = ai_service.test_ai_connection(_with_key())
    assert bad["ok"] is False and "401" in bad["message"]


def test_parse_tasks_text_response_time_range():
    payload = {"tasks": [
        {"title": "复习高数", "subject": "高等数学", "kind": "review", "priority": "high",
         "minutes": 60, "deadline": "2026-12-20 17:00", "start": "15:00", "end": "17:00"},
        {"title": "背单词", "subject": "大学英语", "kind": "review", "priority": "medium",
         "minutes": 45, "deadline": "2026-12-20 20:00", "start": "19:00-20:00"},
        {"title": "交作文", "subject": "大学英语", "kind": "homework", "priority": "medium",
         "minutes": 40, "deadline": "2026-12-20 15:00", "start": None, "end": None},
    ]}
    drafts = ai_service.parse_tasks_text_response(payload, NOW)
    # 以时间段为单位：时长恒等于时间段长度，截止取时间段结束时刻
    assert (drafts[0]["start"], drafts[0]["end"], drafts[0]["minutes"], drafts[0]["deadline"]) == ("15:00", "17:00", 120, "2026-12-20 17:00")
    assert (drafts[1]["start"], drafts[1]["end"], drafts[1]["minutes"], drafts[1]["deadline"]) == ("19:00", "20:00", 60, "2026-12-20 20:00")
    assert "start" not in drafts[2]


def test_parse_tasks_text_response_merges_same_period():
    # 同一时间段即使模型仍拆成多条，也合并为一条（标题用「、」连接）
    payload = {"tasks": [
        {"title": "写高数", "subject": "高等数学", "kind": "homework", "priority": "high",
         "minutes": 30, "deadline": "2026-12-20 15:00", "start": "14:00", "end": "16:00"},
        {"title": "背单词", "subject": "大学英语", "kind": "review", "priority": "medium",
         "minutes": 30, "deadline": "2026-12-20 15:00", "start": "14:00", "end": "16:00"},
        {"title": "写英语", "subject": "大学英语", "kind": "homework", "priority": "medium",
         "minutes": 60, "deadline": "2026-12-20 19:00", "start": "18:00", "end": "19:00"},
    ]}
    drafts = ai_service.parse_tasks_text_response(payload, NOW)
    assert len(drafts) == 2
    assert drafts[0]["title"] == "写高数、背单词" and drafts[0]["minutes"] == 120 and drafts[0]["deadline"] == "2026-12-20 16:00"
    assert drafts[1]["title"] == "写英语" and drafts[1]["minutes"] == 60
    # 不同日期但相同时间段（19:30–23:00）不能合并为一条
    multi = {"tasks": [
        {"title": "Linux第1–2章", "subject": "其他", "kind": "review", "priority": "medium",
         "minutes": 210, "deadline": "2026-12-25 23:00", "start": "19:30", "end": "23:00"},
        {"title": "Java选择题50道和判断题50道", "subject": "程序设计", "kind": "review", "priority": "medium",
         "minutes": 210, "deadline": "2026-12-26 23:00", "start": "19:30", "end": "23:00"},
        {"title": "软件工程重点浏览", "subject": "专业课", "kind": "review", "priority": "medium",
         "minutes": 30, "deadline": "2026-12-27 23:00", "start": "22:30", "end": "23:00"},
        {"title": "易忘定义回顾", "subject": "专业课", "kind": "review", "priority": "medium",
         "minutes": 30, "deadline": "2026-12-28 23:00", "start": "22:30", "end": "23:00"},
    ]}
    assert [d["title"] for d in ai_service.parse_tasks_text_response(multi, NOW)] == [
        "Linux第1–2章", "Java选择题50道和判断题50道", "软件工程重点浏览", "易忘定义回顾"]
    # 一句话可容纳 40 条（不再卡 8 条）
    many = {"tasks": [{"title": f"复习第{i}章", "subject": "其他", "kind": "review", "priority": "medium",
                       "minutes": 10, "deadline": "2026-12-26 23:00",
                       "start": f"{8 + (i * 15) // 60:02d}:{(i * 15) % 60:02d}",
                       "end": f"{8 + (i * 15 + 10) // 60:02d}:{(i * 15 + 10) % 60:02d}"}
                      for i in range(24)]}
    assert len(ai_service.parse_tasks_text_response(many, NOW)) == 24


def test_task_text_prompt_forbids_filler_in_title():
    prompt = ai_service.TASK_TEXT_SYSTEM_PROMPT
    assert "口语填充词" in prompt and "时间词" in prompt
    assert "start" in prompt and "end" in prompt
    # 拆分单位是时间段，而不是任务内容
    assert "以「时间段」为单位" in prompt and "不按任务内容拆分" in prompt
    assert "只输出一条任务" in prompt and "绝不要按事情拆开" in prompt
    # 不限定句式：按语义提取日期、时间段、内容，不要求出现特定关键词
    assert "日期、时间段、内容" in prompt
    assert "不要限定用户必须用什么句式" in prompt and "意思到了就算数" in prompt
    assert "不要要求句子里出现某些关键词" in prompt
    # 多天日程与相对日期（今天/明天）按 now 换算
    assert "今天 = now 当天" in prompt and "明天 = now + 1 天" in prompt and "继承它前面最近的日期" in prompt
