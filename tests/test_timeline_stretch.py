"""首页时间轴分段拉长测试：只拉长有任务且需要拉长的段，空白小时段保持紧凑且刻度不紧贴。"""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_static_segment_stretch_wiring():
    js = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")
    assert "function timelineLayout(" in js and "TIMELINE_EMPTY_HOUR_PX = 20" in js
    assert "lay.yAt(lay.ticks[segIdx]).toFixed(2)" in js
    assert "trackH.toFixed(2)" in js


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_timeline_layout_behavior_in_vm():
    script = r"""
const fs = require('fs'), vm = require('vm');
const js = fs.readFileSync(process.argv[1], 'utf8');
const storage = {}, listeners = {}, elements = {};
function el(id) { if (!elements[id]) elements[id] = { id, value: '', innerHTML: '', style: {}, querySelector(){ return null; }, querySelectorAll(){ return []; }, appendChild(){}, removeChild(){} }; return elements[id]; }
el('view'); el('toastHost'); el('modalHost');
const document = { addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); }, getElementById(id) { return elements[id] || null; }, querySelector() { return null; }, querySelectorAll() { return []; }, createElement() { return { style: {} }; }, body: { appendChild() {}, removeChild() {} }, documentElement: { scrollTop: 0 } };
const windowObj = { addEventListener() {}, scrollTo() {}, getSelection() { return { removeAllRanges() {} }; } }; windowObj.window = windowObj;
const sandbox = { window: windowObj, document, console, localStorage: { getItem: k => storage[k] || null, setItem(k, v) { storage[k] = String(v); }, removeItem(k) { delete storage[k]; } }, navigator: {}, location: { href: '' }, setTimeout, clearTimeout };
vm.createContext(sandbox);
vm.runInContext(js.replace(/\}\)\(\);\s*$/, "window.__t = { timelineLayout }; })();"), sandbox);
const T = windowObj.__t;
function assert(c, m) { if (!c) throw new Error(m); }

// 1. 完全无任务：所有段总和等于每小时 20px（17 小时总长 340px），每个小时刻度位置间距均为 20px
const empty = T.timelineLayout([]);
assert(Math.abs(empty.totalH - 340) < 1e-6, '无任务整轴总高度 340px');
const tickY0 = empty.ticks.map(t => empty.yAt(t));
for (let i = 1; i < tickY0.length; i++) assert(Math.abs(tickY0[i] - tickY0[i-1] - 20) < 1e-6, '无任务相邻小时刻度间距精确 20px');

// 2. 孤立不拥挤的单任务：不需要拉长，相邻小时刻度间距仍保持 20px
const one = T.timelineLayout([{ b: { start: '10:00', end: '11:00' } }]);
assert(Math.abs(one.totalH - 340) < 1e-6, '孤立单任务不应拉长整轴，实际 ' + one.totalH);

// 3. 开始时刻拥挤：10:00、10:12、10:24、14:00 -> 相邻开始时刻挂载点间距 >=40px；13-14 点、16 点以后远离拥挤段保持紧凑
const crowd = T.timelineLayout([
  { b: { start: '10:00', end: '10:10' } },
  { b: { start: '10:12', end: '10:22' } },
  { b: { start: '10:24', end: '10:34' } },
  { b: { start: '14:00', end: '15:00' } }
]);
assert(crowd.yAt(612) - crowd.yAt(600) >= 35.99 && crowd.yAt(624) - crowd.yAt(612) >= 35.99, '相邻开始时刻间距 >=36px（28条高+8间隔）');
assert(crowd.totalH < 500, '局部拉长后整轴仍紧凑（小于 500px），实际 ' + crowd.totalH);
const y12a = crowd.yAt(12 * 60), y13a = crowd.yAt(13 * 60);
assert(Math.abs(y13a - y12a - 20) < 0.1, '12 点空白小时段间隔保持 20px');

console.log('TIMELINE_STRETCH_OK');
"""
    proc = subprocess.run(["node", "-e", script, str(ROOT / "mobile" / "app.js")], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and "TIMELINE_STRETCH_OK" in proc.stdout, f"{proc.stdout}\n{proc.stderr}"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_overlap_full_width_stack_no_lane_shift():
    script = r"""
const fs = require('fs'), vm = require('vm');
const js = fs.readFileSync(process.argv[1], 'utf8');
const storage = {}, listeners = {}, elements = {};
function el(id) { if (!elements[id]) elements[id] = { id, value: '', innerHTML: '', style: {}, querySelector(){ return null; }, querySelectorAll(){ return []; }, appendChild(){}, removeChild(){} }; return elements[id]; }
el('view'); el('toastHost'); el('modalHost');
const document = { addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); }, getElementById(id) { return elements[id] || null; }, querySelector() { return null; }, querySelectorAll() { return []; }, createElement() { return { style: {} }; }, body: { appendChild() {}, removeChild() {} }, documentElement: { scrollTop: 0 } };
const windowObj = { addEventListener() {}, scrollTo() {}, getSelection() { return { removeAllRanges() {} }; } }; windowObj.window = windowObj;
const sandbox = { window: windowObj, document, console, localStorage: { getItem: k => storage[k] || null, setItem(k, v) { storage[k] = String(v); }, removeItem(k) { delete storage[k]; } }, navigator: {}, location: { href: '' }, setTimeout, clearTimeout };
vm.createContext(sandbox);
vm.runInContext(js.replace(/\}\)\(\);\s*$/, "window.__t = { dayTimelineHtml }; })();"), sandbox);
const T = windowObj.__t;
function assert(c, m) { if (!c) throw new Error(m); }
const html = T.dayTimelineHtml('2026-12-29', [
  { id: 1, title: '操作系统原理', start: '14:00', end: '15:40', isCourse: true, date: '2026-12-29' },
  { id: 2, title: '小组项目讨论', start: '14:52', end: '15:22', date: '2026-12-29', deadline: '2026-12-29 15:22' },
  { id: 3, title: '晚间代码整理', start: '15:22', end: '16:22', date: '2026-12-29', deadline: '2026-12-29 16:22' }
], '', true);
const re = /class="dt-block[^"]*"[^>]*style="([^"]*)"/g;
let m, boxes = [];
while ((m = re.exec(html))) {
  assert(!m[1].includes('left:calc'), '不应出现横向泳道 left 偏移: ' + m[1]);
  const tm = /top:([0-9.]+)px/.exec(m[1]), hm = /height:([0-9.]+)px/.exec(m[1]);
  boxes.push([parseFloat(tm[1]), parseFloat(hm[1])]);
}
assert(boxes.length === 3, '应渲染 3 个条块，实际 ' + boxes.length);
boxes.sort((a, b) => a[0] - b[0]);
for (let i = 1; i < boxes.length; i++) {
  const gap = boxes[i][0] - (boxes[i - 1][0] + boxes[i - 1][1]);
  assert(gap >= 7.99, '重叠顺移后相邻条间距应 >=8px，实际 ' + gap);
}
assert(html.includes('操作系统原理') && html.includes('小组项目讨论'), '课名与任务名完整输出');
console.log('FULLWIDTH_STACK_OK');
"""
    proc = subprocess.run(["node", "-e", script, str(ROOT / "mobile" / "app.js")], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and "FULLWIDTH_STACK_OK" in proc.stdout, f"{proc.stdout}\n{proc.stderr}"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_overlap_full_width_stack_no_lane_shift():
    script = r"""
const fs = require('fs'), vm = require('vm');
const js = fs.readFileSync(process.argv[1], 'utf8');
const storage = {}, listeners = {}, elements = {};
function el(id) { if (!elements[id]) elements[id] = { id, value: '', innerHTML: '', style: {}, querySelector(){ return null; }, querySelectorAll(){ return []; }, appendChild(){}, removeChild(){} }; return elements[id]; }
el('view'); el('toastHost'); el('modalHost');
const document = { addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); }, getElementById(id) { return elements[id] || null; }, querySelector() { return null; }, querySelectorAll() { return []; }, createElement() { return { style: {} }; }, body: { appendChild() {}, removeChild() {} }, documentElement: { scrollTop: 0 } };
const windowObj = { addEventListener() {}, scrollTo() {}, getSelection() { return { removeAllRanges() {} }; } }; windowObj.window = windowObj;
const sandbox = { window: windowObj, document, console, localStorage: { getItem: k => storage[k] || null, setItem(k, v) { storage[k] = String(v); }, removeItem(k) { delete storage[k]; } }, navigator: {}, location: { href: '' }, setTimeout, clearTimeout };
vm.createContext(sandbox);
vm.runInContext(js.replace(/\}\)\(\);\s*$/, "window.__t = { dayTimelineHtml }; })();"), sandbox);
const T = windowObj.__t;
function assert(c, m) { if (!c) throw new Error(m); }
const html = T.dayTimelineHtml('2026-12-29', [
  { id: 1, title: '操作系统原理', start: '14:00', end: '15:40', isCourse: true, date: '2026-12-29' },
  { id: 2, title: '小组项目讨论', start: '14:52', end: '15:22', date: '2026-12-29', deadline: '2026-12-29 15:22' },
  { id: 3, title: '晚间代码整理', start: '15:22', end: '16:22', date: '2026-12-29', deadline: '2026-12-29 16:22' }
], '', true);
const re = /class="dt-block[^"]*"[^>]*style="([^"]*)"/g;
let m, boxes = [];
while ((m = re.exec(html))) {
  assert(!m[1].includes('left:calc'), '不应出现横向泳道 left 偏移: ' + m[1]);
  const tm = /top:([0-9.]+)px/.exec(m[1]), hm = /height:([0-9.]+)px/.exec(m[1]);
  boxes.push([parseFloat(tm[1]), parseFloat(hm[1])]);
}
assert(boxes.length === 3, '应渲染 3 个条块，实际 ' + boxes.length);
boxes.sort((a, b) => a[0] - b[0]);
for (let i = 1; i < boxes.length; i++) {
  const gap = boxes[i][0] - (boxes[i - 1][0] + boxes[i - 1][1]);
  assert(gap >= 7.99, '重叠顺移后相邻条间距应 >=8px，实际 ' + gap);
}
assert(html.includes('操作系统原理') && html.includes('小组项目讨论'), '课名与任务名完整输出');
console.log('FULLWIDTH_STACK_OK');
"""
    proc = subprocess.run(["node", "-e", script, str(ROOT / "mobile" / "app.js")], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and "FULLWIDTH_STACK_OK" in proc.stdout, f"{proc.stdout}\n{proc.stderr}"


def test_mounting_dot_at_bar_center_equals_start_time():
    css = (ROOT / "mobile" / "app.css").read_text(encoding="utf-8")
    js = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")
    assert ".dt-block::before" in css and "top:50%" in css
    assert "TIMELINE_BAR_H_PX = 28" in js and "TIMELINE_MIN_START_GAP_PX = TIMELINE_BAR_H_PX + 8" in js
    assert "var topVal = center - BAR_H / 2" in js and "center = prevCenter === -Infinity ? cIdeal : Math.max(cIdeal, prevCenter + BAR_H + GAP_PX)" in js


def test_mounting_dot_at_bar_center_equals_start_time():
    css = (ROOT / "mobile" / "app.css").read_text(encoding="utf-8")
    js = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")
    assert ".dt-block::before" in css and "top:50%" in css
    assert "TIMELINE_BAR_H_PX = 28" in js and "TIMELINE_MIN_START_GAP_PX = TIMELINE_BAR_H_PX + 8" in js
    assert "var topVal = center - BAR_H / 2" in js and "center = prevCenter === -Infinity ? cIdeal : Math.max(cIdeal, prevCenter + BAR_H + GAP_PX)" in js


def test_hour_labels_centered_on_ticks_and_end_label_zero_height():
    css = (ROOT / "mobile" / "app.css").read_text(encoding="utf-8")
    assert ".dt-hour span{position:absolute;right:8px;top:0;transform:translateY(-50%);line-height:1}" in css
    assert ".dt-hour.dt-hour-end{height:0!important}" in css


def test_hour_labels_centered_on_ticks_and_end_label_zero_height():
    css = (ROOT / "mobile" / "app.css").read_text(encoding="utf-8")
    assert ".dt-hour span{position:absolute;right:8px;top:0;transform:translateY(-50%);line-height:1}" in css
    assert ".dt-hour.dt-hour-end{height:0!important}" in css
