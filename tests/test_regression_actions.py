"""TickPlan 1.0 回归防护：确保移动端事件委托的每个 data-action 都有对应实现分支。

背景：曾因脚本化清理误删事件处理器中的一批分支（toggle-add / cal-prev / task-status 等），
导致 tab 切换与所有按钮完全无响应。此测试锁定「界面用到的 action ↔ 实现的分支」的一致性。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "mobile" / "index.html").read_text(encoding="utf-8")

BUILTIN = set("""
if for while switch catch function return parse string number boolean math json array object date error
isnan encode decode set get map filter reduce slice split join push pop shift unshift indexof find foreach some every
findindex pad ceil floor round random min max abs keys values entries from of typeof instanceof new await super then
finally query all getelement queryselector createelement appendchild setattribute getattribute preventdefault
stoppropagation add remove closest matches scroll scrollto scrollintoview alert confirm prompt settimeout clearinterval
setinterval cleartimeout fetch resolve reject stringify hasownproperty tostring isarray includes replace match trim
tolowercase touppercase repeat padstart padend startswith endswith concat flat flatmap sort reverse fill lastindexof
isfinite parsefloat parseint decodeuri encodeuri escape unescape eval global window self top parent location navigator
screen history document console undefined nan infinity Blob DOMParser Date Number Promise String Boolean Object Array
Error RegExp Symbol WeakMap WeakSet Map Set clearTimeout clearInterval setTimeout setInterval isFinite isNaN
parseInt parseFloat require module exports process Buffer console""".split())


def _collect_impl() -> set[str]:
    return set(re.findall(r"action === '([a-z\-]+)'", JS))


def _collect_used() -> set[str]:
    used = set(re.findall(r"data-action=[\"']([a-z\-]+)[\"']", JS))
    used |= set(re.findall(r"data-action=[\"']([a-z\-]+)[\"']", HTML))
    return used


def test_every_data_action_has_a_handler():
    """界面用到的每个 data-action 都必须在 click 委托里有实现分支。"""
    impl = _collect_impl()
    used = _collect_used()
    missing = sorted(used - impl)
    assert not missing, "缺少事件处理分支（按钮将完全无响应）：" + ", ".join(missing)


def test_core_navigation_actions_exist():
    """关键导航与操作分支必须存在（这些是曾经被误删的一批）。"""
    impl = _collect_impl()
    for action in (
        "nav", "nav-home", "toggle-add", "cal-prev", "cal-next", "cal-today", "cal-select",
        "nl-parse", "plan-generate", "ai-test", "export-csv", "task-status", "task-delete",
        "task-priority", "set-priority", "course-fetch", "course-import", "slot-delete",
    ):
        assert action in impl, f"缺少关键分支：{action}"


def test_no_dangling_function_references():
    """JS 内不得出现「被调用但未定义」的内部函数（会导致运行时报错、功能静默失效）。"""
    defined = set(re.findall(r"function\s+([A-Za-z_$][\w$]*)\s*\(", JS))
    defined |= set(re.findall(r"(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*function", JS))
    defined |= set(re.findall(r"(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*\(", JS))
    defined |= set(re.findall(r"([A-Za-z_$][\w$]*)\s*:\s*function", JS))
    # 局部变量与形参
    defined |= set(re.findall(r"(?:var|let|const)\s+([A-Za-z_$][\w$]*)", JS))
    for m in re.findall(r"function\s*[A-Za-z_$][\w$]*\s*\(([^)]*)\)", JS):
        for part in m.split(","):
            name = part.split("=")[0].strip()
            if re.fullmatch(r"[A-Za-z_$][\w$]*", name or ""):
                defined.add(name)
    called = set(re.findall(r"(?<![\w.$])([A-Za-z_$][\w$]*)\s*\(", JS))
    # 排除字符串字面量与 CSS 值（calc( / rotate( / var( 等）造成的误报：
    # 只在「标识符前是代码位置」时才算调用——即前面不是引号、不是 CSS 片段。
    strings = set(re.findall(r"'[^'\n]{4,}'|\"[^\"\n]{4,}\"", JS))
    called = {c for c in called if not any(re.search(r"\b" + re.escape(c) + r"\b", s) for s in strings)}
    called -= {"calc", "rotate", "var", "min", "max", "clamp", "translate", "scale"}
    dangling = sorted(c for c in called if c not in defined and c not in BUILTIN)
    assert not dangling, "引用了未定义的函数：" + ", ".join(dangling)


def test_apk_assets_match_source():
    """APK 内置的 app.js / index.html / app.css 必须与 mobile/ 源码一致（否则装的是旧包）。"""
    import zipfile
    apk = ROOT / "apk" / "tickplan-1.0.0.apk"
    if not apk.exists():
        return
    with zipfile.ZipFile(apk) as z:
        names = set(z.namelist())
        if "assets/app.js" not in names:
            return
        for asset, src in (
            ("assets/app.js", ROOT / "mobile" / "app.js"),
            ("assets/index.html", ROOT / "mobile" / "index.html"),
            ("assets/app.css", ROOT / "mobile" / "app.css"),
        ):
            packed = z.read(asset).decode("utf-8").replace("\r\n", "\n")
            local = src.read_text(encoding="utf-8").replace("\r\n", "\n")
            assert packed == local, f"APK 内 {asset} 与源码不一致，需重新构建 APK"


def test_bottom_nav_columns_match_tab_count():
    """底部导航栏的栅格列数必须与实际 tab 数量一致（删页后残留 4 列会导致按钮挤在左侧）。"""
    import re as _re
    html = (ROOT / "mobile" / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "mobile" / "app.css").read_text(encoding="utf-8")
    tab_count = len(_re.findall(r'class="tab"[^>]*data-page=', html))
    assert tab_count == 3, f"预期 3 个 tab（首页 / 日历 / 课程），实际 {tab_count}"
    cols = _re.search(r"\.tabbar\{[^}]*grid-template-columns:repeat\((\d+),1fr\)", css)
    assert cols, "未找到 .tabbar 的栅格列定义"
    assert int(cols.group(1)) == tab_count, (
        f"底部导航栏列数 {cols.group(1)} 与 tab 数量 {tab_count} 不一致，会导致按钮挤在一侧"
    )


def test_no_removed_page_leftovers():
    """已移除的计时器页面不应在移动端留下任何入口或样式。"""
    html = (ROOT / "mobile" / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "mobile" / "app.css").read_text(encoding="utf-8")
    js = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")
    for token in ('data-page="timer"', "function renderTimer(", "function clockSvg(",
                  "function timerPlanBlocks(", "function timerEventsFor(",
                  ".clock-svg", ".timer-clock", ".block-alert-mask"):
        assert token not in html, f"index.html 残留：{token}"
        assert token not in css, f"app.css 残留：{token}"
        assert token not in js, f"app.js 残留：{token}"
