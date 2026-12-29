"""课程表一屏七列免横向滑动，同时课名/教室/老师完整无省略回归测试。"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "mobile" / "app.css").read_text(encoding="utf-8")


def test_course_grid_fits_screen_without_horizontal_scroll():
    assert "586px" not in CSS
    assert ".cg.has-wk-ctrl,.cg{width:100%;min-width:0}" in CSS
    assert ".cg-wrap{overflow-x:hidden;" in CSS
    # 紧凑左右轴，把宽度让给 7 天列
    assert ".cg-headrow.has-wk-ctrl{grid-template-columns:40px repeat(7,minmax(0,1fr)) 20px}" in CSS
    assert ".cg.has-wk-ctrl .cg-body{margin-right:20px}" in CSS
    assert ".cg.has-wk-ctrl .cg-times,.cg-times{width:40px}" in CSS


def test_course_blocks_no_ellipsis_and_row_height_estimation():
    block_css = CSS[CSS.index("/* 课程表一屏七列免横滑"):]
    assert "text-overflow:ellipsis" not in block_css
    assert "-webkit-line-clamp" not in block_css
    assert "overflow-wrap:anywhere" in block_css
    fn = JS[JS.index("  function courseGridHtml("):JS.index("  function scrollCourseToday(")]
    assert "estUnits(c.name) / 2.85" in fn and "estUnits(c.room) / 3.35" in fn
    assert "--cg-row:' + cgRow + 'px" in fn


def test_course_palette_matches_notebook_theme():
    pal = CSS[CSS.index("/* 课程色域收敛到程序核心六色"):]
    # 与日历三色一致的草绿/珊瑚红/正天蓝 + 手账黄/青
    for c in ("#2474e0", "#3fa845", "#e35d4c"):
        assert c in pal
    for forbidden in ("#2f5bea", "#7352c7", "#c04a87", "#e8efff"):
        assert forbidden not in pal


def test_course_palette_matches_notebook_theme():
    pal = CSS[CSS.index("/* 课程色域收敛到程序核心六色"):]
    # 与日历三色一致的草绿/珊瑚红/正天蓝 + 手账黄/青
    for c in ("#2474e0", "#3fa845", "#e35d4c"):
        assert c in pal
    for forbidden in ("#2f5bea", "#7352c7", "#c04a87", "#e8efff"):
        assert forbidden not in pal


def test_task_bars_and_rows_have_guaranteed_spacing():
    assert "'top:' + pp.top + 'px;height:' + pp.h + 'px'" in JS
    assert "top:calc(var(--cg-row) * ' + first + ' + 5px);height:calc(var(--cg-row) * ' + span + ' - 10px)" in JS
    assert ".dt-block{min-height:16px;" in CSS
    assert ".task-row,.task-row:not(.is-course){margin:5px -4px;padding:8px 8px;border-radius:5px}" in CSS


def test_task_bar_base_state_colors_defined():
    js = JS
    assert "function taskTimeState(" in js
    for st in ("return 'done'", "return 'expired'", "return 'doing'", "return 'future'"):
        assert st in js
    tail = CSS[CSS.index("/* 任务条基色语义"):]
    # 过期珊瑚红 / 进行暖橘 / 未来草绿 + 左侧 4px 色签
    assert "background-color:#fce8e1" in tail and "border-left:4px solid #e35d4c" in tail
    assert "background-color:#fff0d4" in tail and "border-left:4px solid #e88a26" in tail
    assert "background-color:#ebf5e3" in tail and "border-left:4px solid #3fa845" in tail
    assert "background-color:#f4f1ea" in tail
    # 全宽同轴对齐 + 挂载点落在开始时刻中心，相邻挂载点间距保证 >= 条高+8px（不使用横向泳道）
    assert "laneInfos" not in js and "laneCss" not in js
    assert "prevCenter + BAR_H + GAP_PX" in js and "TIMELINE_MIN_START_GAP_PX" in js
