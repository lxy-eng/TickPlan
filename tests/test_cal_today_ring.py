"""日历「今天」标记不改变日期数字轨道高度，保证下方圆环与其他格子同高。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_today_day_label_same_box_height_as_other_days():
    css = (ROOT / "mobile" / "app.css").read_text(encoding="utf-8")
    assert ".cal-day{min-width:24px;height:24px;line-height:24px;justify-content:center;border-radius:50%;box-sizing:border-box}" in css
    assert ".cal-cell{min-height:56px;padding:6px 0 6px}" in css
