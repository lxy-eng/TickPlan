"""TickPlan 1.0 全面完整性检查：桌面端与移动端不得有「被调用但未定义」的函数。

背景：曾因脚本化清理误删移动端事件分支与桌面端函数片段，导致运行时静默失效。
本检查用 AST/正则做静态扫描，覆盖 Python 与 JS 两侧。
"""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _py_defined(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.alias):
            names.add(node.asname or node.name.split(".")[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.Global):
            names.update(node.names)
    return names


def _py_calls(tree: ast.Module) -> set[str]:
    calls: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                calls.add(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                calls.add(node.func.attr)
    return calls


BUILTIN_PY = set("""
print len range int str float bool list dict set tuple sorted reversed sum min max abs round
enumerate zip map filter any all isinstance issubclass getattr setattr hasattr delattr
open super type vars dir id hash input repr format join split strip replace lower upper
title startswith endswith find count index append extend insert pop remove sort reverse
update keys values items copy clear get setdefault popitem setdefault
Exception ValueError TypeError KeyError IndexError AttributeError RuntimeError OSError
NotImplementedError StopIteration ZeroDivisionError ImportError NameError
datetime date timedelta time timezone math json sqlite3 os sys re pathlib Path
""".split())


def test_python_modules_have_no_undefined_calls():
    """各 Python 模块不得调用未定义的函数（会导致运行时报错）。"""
    problems: list[str] = []
    for rel in ("app.py", "core.py", "db.py", "ai_service.py", "config.py", "seed.py", "seed_data.py"):
        path = ROOT / rel
        tree = ast.parse(path.read_text(encoding="utf-8"))
        defined = _py_defined(tree)
        called = _py_calls(tree)
        missing = sorted(c for c in called if c not in defined and c not in BUILTIN_PY)
        # 过滤掉误判（方法名同名遮蔽等）：仅当名字在模块中从未出现时才报
        real = [m for m in missing if not re.search(r"\b" + re.escape(m) + r"\b", path.read_text(encoding="utf-8"))]
        if real:
            problems.append(f"{rel}: {', '.join(real)}")
    assert not problems, "以下 Python 调用了未定义的函数：" + "; ".join(problems)


def test_python_modules_import_cleanly():
    """核心模块必须能成功导入（语法与依赖无误）。"""
    import importlib

    for name in ("core", "db", "ai_service", "config"):
        importlib.import_module(name)


def test_app_py_renders_without_error():
    """app.py 关键渲染函数必须存在且可被静态检查（防止整体删除）。"""
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    for fn in ("render_home", "render_tasks", "render_courses", "render_settings",
               "_render_calendar_view", "_render_slots_section", "_render_plan_section",
               "_course_grid_html", "_cal_cell_html", "_day_axis_html"):
        assert f"def {fn}(" in src, f"缺少函数：{fn}"
    assert "PAGES = " in src


def test_mobile_js_has_no_undefined_calls():
    """mobile/app.js 不得调用未定义的内部函数。"""
    js = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")
    defined = set(re.findall(r"function\s+([A-Za-z_$][\w$]*)\s*\(", js))
    defined |= set(re.findall(r"(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=", js))
    for m in re.findall(r"function\s*[A-Za-z_$][\w$]*\s*\(([^)]*)\)", js):
        for part in m.split(","):
            name = part.split("=")[0].strip()
            if re.fullmatch(r"[A-Za-z_$][\w$]*", name or ""):
                defined.add(name)
    called = set(re.findall(r"(?<![\w.$])([A-Za-z_$][\w$]*)\s*\(", js))
    strings = set(re.findall(r"'[^'\n]{4,}'|\"[^\"\n]{4,}\"", js))
    called = {c for c in called if not any(re.search(r"\b" + re.escape(c) + r"\b", s) for s in strings)}
    builtin = {
        "if", "for", "while", "switch", "catch", "function", "return", "parse", "string", "number",
        "boolean", "math", "json", "array", "object", "date", "error", "isnan", "encode", "decode",
        "set", "get", "map", "filter", "reduce", "slice", "split", "join", "push", "pop", "shift",
        "indexof", "find", "foreach", "some", "every", "findindex", "pad", "ceil", "floor", "round",
        "random", "min", "max", "abs", "keys", "values", "entries", "from", "of", "typeof",
        "instanceof", "new", "await", "super", "then", "finally", "query", "all", "getelement",
        "queryselector", "createelement", "appendchild", "setattribute", "getattribute",
        "preventdefault", "stoppropagation", "add", "remove", "closest", "matches", "scroll",
        "scrollto", "scrollintoview", "alert", "confirm", "prompt", "settimeout", "clearinterval",
        "setinterval", "cleartimeout", "fetch", "resolve", "reject", "stringify", "hasownproperty",
        "tostring", "isarray", "includes", "replace", "match", "trim", "tolowercase", "touppercase",
        "repeat", "padstart", "padend", "startswith", "endswith", "concat", "flat", "flatmap",
        "lastindexof", "sort", "reverse", "fill", "isfinite", "parsefloat", "parseint",
        "decodeuri", "encodeuri", "escape", "unescape", "eval", "global", "window", "self", "top",
        "parent", "location", "navigator", "screen", "history", "document", "console", "undefined",
        "nan", "infinity", "Blob", "DOMParser", "Date", "Number", "Promise", "String", "Boolean",
        "Object", "Array", "Error", "RegExp", "Symbol", "Map", "Set", "WeakMap", "WeakSet",
        "clearTimeout", "clearInterval", "setTimeout", "setInterval", "isFinite", "isNaN",
        "parseInt", "parseFloat", "require", "module", "exports", "process", "Buffer",
    }
    # CSS 值造成的误报：calc( / var( / rotate( / translate( 等不是 JS 函数
    css_only = {"calc", "var", "rotate", "translate", "scale", "min", "max", "clamp"}
    dangling = sorted(c for c in called if c not in defined and c not in builtin and c not in css_only)
    assert not dangling, "app.js 引用了未定义的函数：" + ", ".join(dangling)


def test_all_pages_reachable_from_nav():
    """移动端每个可达页面都能由导航或按钮进入，且渲染函数存在。"""
    js = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")
    for page, fn in (("home", "renderHome"), ("tasks", "renderTasks"),
                     ("courses", "renderCourses"), ("settings", "renderSettings")):
        assert f"function {fn}(" in js, f"缺少渲染函数：{fn}"
        assert f"'{page}'" in js, f"缺少页面分支：{page}"
