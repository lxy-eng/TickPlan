"""移动端新交互回归测试（日历去掉生成计划 / 全天时间轴 / 课程按日期所属学期显示 / 长按防选中与换任务 / 优先级有色圆点）。"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "mobile" / "app.css").read_text(encoding="utf-8")


def _fn_src(name: str) -> str:
    start = JS.index(f"  function {name}(")
    nxt = JS.find("\n  function ", start + 5)
    return JS[start:] if nxt == -1 else JS[start:nxt]


def test_calendar_removes_plan_generation_and_weekly_slots():
    src = _fn_src("renderTasks")
    assert "planSectionHtml()" not in src and "slotsSectionHtml()" not in src
    assert "fullDayAxisSectionHtml" not in src and "axis-edit" not in src  # 学习时间轴设置移到首页弹窗
    assert "生成计划（学习 / 休息节奏）" not in JS
    assert "slot-form" not in JS
    assert "data-action=\"plan-generate\"" not in JS
    assert "data-action=\"slot-delete\"" not in JS


def test_study_window_is_full_day_axis():
    src = _fn_src("taskInStudyWindow")
    assert "AXIS_START" in src and "AXIS_END" in src and "loadSlots" not in src


def test_home_and_calendar_share_long_press_menu_and_edit_fields():
    assert ".dt,.dt *{-webkit-user-select:none;user-select:none;-webkit-touch-callout:none}" in CSS
    assert "selectstart" in JS and "clearTextSelection()" in JS
    menu = _fn_src("openTaskActionMenu")
    for token in ('data-action="edit-task"', 'data-action="task-delete"', "修改任务", "删除任务"):
        assert token in menu, token
    modal = _fn_src("openRescheduleModal")
    for token in ('id="re-title"', 'id="re-date"', 'id="re-start"', 'id="re-end"', 'id="re-priority"', 'edit-prio-pick', "修改任务"):
        assert token in modal, token
    assert 'id="rs-task"' not in modal  # 不再换任务，专注修改内容与时间
    assert "state.page !== 'tasks' && state.page !== 'home'" in JS  # 首页与日历共用长按菜单
    assert "window.__suppressClick = false;" in _fn_src("closeModal")
    submit_src = JS[JS.index("if (form.id === 'reschedule-form')"):]
    assert "targetTask.priority = rsPrio" in submit_src and "findTaskConflicts(" in submit_src
    assert 'class="task-row' in JS and 'data-id="' in JS


def test_priority_picker_uses_colored_dots():
    picker = _fn_src("openPriorityPicker")
    assert "prio-option" in picker and "prio-dot" in picker
    for color in ("#d9483b", "#e0a020", "#22a35a"):
        assert color in CSS
    assert ".prio-option.p-high .prio-dot{background:#d9483b}" in CSS
    assert ".prio-option.p-medium .prio-dot{background:#e0a020}" in CSS
    assert ".prio-option.p-low .prio-dot{background:#22a35a}" in CSS


NODE_SCRIPT = r"""
const fs = require('fs');
const vm = require('vm');
const js = fs.readFileSync(process.argv[1], 'utf8');

const storage = {};
const listeners = {};
const elements = {};
function el(id) {
  if (!elements[id]) elements[id] = { id, value: '', innerHTML: '', className: '', style: {}, checked: false, disabled: false, appendChild() {}, removeChild() {}, querySelector(){ return null; }, querySelectorAll(){ return []; } };
  return elements[id];
}
el('view'); el('toastHost'); el('modalHost');

const document = {
  innerHTML: '',
  addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
  getElementById(id) { return elements[id] || null; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  createElement() { return { style: {}, click() {}, appendChild() {}, remove() {} }; },
  body: { appendChild() {}, removeChild() {} },
  documentElement: { scrollTop: 0 }
};
const windowObj = {
  addEventListener() {}, pageYOffset: 0, scrollTo() {},
  AndroidBridge: null, getSelection() { return { removeAllRanges() {} }; }
};
windowObj.window = windowObj;
const timerQueue = new Map(); let timerSeq = 1;
function fakeSetTimeout(fn) { const id = timerSeq++; timerQueue.set(id, fn); return id; }
function fakeClearTimeout(id) { timerQueue.delete(id); }
function flushTimers() { const fns = Array.from(timerQueue.values()); timerQueue.clear(); fns.forEach(fn => fn()); }
const sandbox = {
  window: windowObj, document, console, setTimeout: fakeSetTimeout, clearTimeout: fakeClearTimeout, flushTimers,
  localStorage: {
    getItem(k) { return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; },
    setItem(k, v) { storage[k] = String(v); },
    removeItem(k) { delete storage[k]; }
  },
  setInterval, clearInterval, navigator: { userAgent: 'node' }, location: { href: 'file:///android_asset/index.html' }
};
sandbox.global = sandbox;
vm.createContext(sandbox);

// 注入测试导出钩子
const hooked = js.replace(/\}\)\(\);\s*$/, `
  window.__test = {
    state, renderTasks, renderHome, calendarViewHtml, taskInStudyWindow,
    semesterContextForDate, courseOccBySemesterDate, openPriorityPicker, openRescheduleModal,
    dateKey, parseDateOnly
  };
})();`);
vm.runInContext(hooked, sandbox);

const T = windowObj.__test;
const results = {};
function assert(cond, msg) { if (!cond) throw new Error(msg); }

// 准备数据：学期 A（2026-09-07 起，1-16 周高数，20 周实验），学期 B（2027-03-01 起，数学）
// 当前选中学期切到 B —— 旧逻辑会让日历上的 A 课程消失
storage.shixi_semesters_v1 = JSON.stringify({ currentId: 's2', list: [
  { id: 's1', name: '秋季学期', startDate: '2026-09-07' },
  { id: 's2', name: '春季学期', startDate: '2027-03-01' }
]});
storage.shixi_courses_v1 = JSON.stringify([
  { name: '高数A', day: 1, start: '08:00', end: '09:40', room: 'A101', week_start: 1, week_end: 16, week_parity: 'all', semesterId: 's1' },
  { name: '线代A', day: 1, start: '10:00', end: '11:40', room: 'B202', week_start: 1, week_end: 20, week_parity: 'all', semesterId: 's1' },
  { name: '高数B', day: 1, start: '08:00', end: '09:40', room: 'C303', week_start: 1, week_end: 16, week_parity: 'all', semesterId: 's2' }
]);
// 故意残留每周可支配时段（仅周一 19:00-21:00），验证不再限制
storage.shixi_slots_v1 = JSON.stringify([{ id: 1, weekday: 0, start: '19:00', end: '21:00' }]);
storage.shixi_tasks_v1 = JSON.stringify([
  { id: 1, title: '背单词', deadline: '2026-12-21 14:00', start: '13:00', end: '14:00', minutes: 60, status: 'todo', priority: 'high', subject: '大学英语', kind: 'homework' },
  { id: 2, title: '写论文', deadline: '2026-12-22 15:00', start: '14:00', end: '15:00', minutes: 60, status: 'todo', priority: 'low', subject: '专业课', kind: 'project' }
]);

// 1. 课程按日期所属学期显示，与当前选中 B 学期无关
const dec21 = T.parseDateOnly('2026-12-21'); // 周一，A 学期第 16 周
const occDec21 = T.courseOccBySemesterDate(dec21, dec21);
assert((occDec21['2026-12-21'] || []).some(c => c.title === '高数A'), '12/21 应仍显示 A 学期第16周的高数A');
const jan11 = T.parseDateOnly('2027-01-11'); // 周一，A 学期第 19 周（1-16周课已结束，但 1-20 周线代A 还在）
const occJan11 = T.courseOccBySemesterDate(jan11, jan11);
assert((occJan11['2027-01-11'] || []).length === 1 && occJan11['2027-01-11'][0].title === '线代A', '第19周仍有线代A，不显示已结束的1-16周高数A');
const mar1 = T.parseDateOnly('2027-03-01'); // 周一，B 学期第 1 周
const occMar1 = T.courseOccBySemesterDate(mar1, mar1);
assert((occMar1['2027-03-01'] || []).some(c => c.title === '高数B') && !occMar1['2027-03-01'].some(c => c.title === '线代A'), '03/01 起只显示 B 学期课程');

// 日历月视图 HTML 中也包含 12/21 的 A 学期课程，且当前选中学期是 s2
T.state.calYear = 2026; T.state.calMonth = 12;
const calHtml = T.calendarViewHtml();
assert(calHtml.includes('高数A'), '日历月列表应显示 A 学期课程（尽管当前选中 s2）');
assert(!calHtml.includes('高数B'), '12月日历不应混入 2027-03 开学的 B 学期课程');

// 2. 全局限制：不能在当前时间轴范围（默认06:00–23:00）之外添加任务
assert(T.taskInStudyWindow('2026-12-22', 9 * 60, 10 * 60), '09:00–10:00 在范围内允许');
assert(!T.taskInStudyWindow('2026-12-22', 5 * 60, 6 * 60), '05:00 早于时间轴起点，不允许添加');
assert(!T.taskInStudyWindow('2026-12-22', 22 * 60 + 30, 23 * 60 + 30), '22:30–23:30 超出时间轴终点，不允许添加');

// 3. 日历页 HTML 不再有生成计划与每周时段表单
const tasksHtml = T.renderTasks();
assert(!tasksHtml.includes('生成计划（学习 / 休息节奏）'), '日历页不应出现生成计划');
assert(!tasksHtml.includes('data-action="plan-generate"'), '日历页不应有生成计划按钮');
assert(!tasksHtml.includes('id="slot-form"'), '日历页不应有每周时段表单');
assert(!tasksHtml.includes('学习时间轴'), '日历页不再显示学习时间轴块');

// 4. 重要程度弹窗有色圆点
T.openPriorityPicker(1, false);
const prioHtml = el('modalHost').innerHTML;
assert(prioHtml.includes('prio-option p-high') && prioHtml.includes('prio-dot') && prioHtml.includes('p-low'), '重要程度弹窗应包含有色圆点');

// 5. 首页与日历页长按均调用同一「修改 / 删除」菜单；完成圆圈不触发长按
const pointerHandlers = listeners.pointerdown || [];
const clickHandlers = listeners.click || [];
const submitHandlers = listeners.submit || [];
function fakeBtn(action, id, extra) {
  const attrs = Object.assign({ 'data-action': action, 'data-id': id || '' }, extra || {});
  const elObj = { getAttribute(k) { return attrs[k] == null ? null : attrs[k]; }, classList: { toggle() {} }, setAttribute() {}, querySelector() { return null; } };
  return { target: { closest(sel) { return sel === '[data-action]' ? elObj : null; } } };
}
// 首页长按任务条块：直接调用 openTaskActionMenu 弹出与日历相同的菜单
T.state.page = 'home';
el('modalHost').innerHTML = '';
const homeBlockMock = { getAttribute(k) { return k === 'data-id' ? '1' : (k === 'data-course' ? '0' : null); } };
pointerHandlers.forEach(fn => fn({ target: { closest(sel) { return sel === '.dt-block' ? homeBlockMock : null; } }, clientX: 1, clientY: 1 }));
sandbox.flushTimers();
assert(el('modalHost').innerHTML.includes('data-action="edit-task"') && el('modalHost').innerHTML.includes('data-action="task-delete"'), '首页长按任务条应弹出与日历一致的修改/删除菜单');
assert(sandbox.window.__suppressClick === true, '长按后应拦截抬手带来的点击完成');
// 按在首页完成圆圈上不弹长按菜单
el('modalHost').innerHTML = '';
sandbox.window.__suppressClick = false;
const circleMock = { getAttribute() { return null; } };
pointerHandlers.forEach(fn => fn({ target: { closest(sel) { return sel === '.dt-status' ? circleMock : (sel === '.dt-block' ? homeBlockMock : null); } }, clientX: 1, clientY: 1 }));
sandbox.flushTimers();
assert(el('modalHost').innerHTML === '', '长按完成圆圈不应弹出修改删除菜单');
el('modalHost').innerHTML = '';

// 日历页长按任务总览里的 id=1 任务行
T.state.page = 'tasks';
el('modalHost').innerHTML = '';
const rowMock = { getAttribute(k) { return k === 'data-id' ? '1' : null; } };
pointerHandlers.forEach(fn => fn({ target: { closest(sel) { return sel === '.task-row:not(.is-course)' ? rowMock : null; } }, clientX: 1, clientY: 1 }));
sandbox.flushTimers();
const menuHtml = el('modalHost').innerHTML;
assert(menuHtml.includes('data-action="edit-task"') && menuHtml.includes('data-action="task-delete"'), '日历页长按任务行应弹出修改/删除选择菜单');

// 选择「修改」→ 打开修改表单
clickHandlers.forEach(fn => fn(fakeBtn('edit-task', '1')));
const rsHtml = el('modalHost').innerHTML;
assert(rsHtml.includes('id="re-title"') && rsHtml.includes('id="re-priority"') && rsHtml.includes('id="re-date"') && rsHtml.includes('id="re-start"') && rsHtml.includes('id="re-end"'), '修改弹窗应含内容/重要度/日期/起止时间');
assert(rsHtml.includes('edit-prio-pick'), '修改弹窗重要程度应有圆点选择按钮');
el('re-title').value = '背英语单词50个';
el('re-priority').value = 'low';
el('re-date').value = '2026-12-23';
el('re-start').value = '16:00';
el('re-end').value = '17:00';
submitHandlers.forEach(fn => fn({ target: { id: 'reschedule-form' }, preventDefault() {} }));
let savedTasks = JSON.parse(storage.shixi_tasks_v1);
const edited = savedTasks.find(t => t.id === 1);
assert(edited.title === '背英语单词50个' && edited.priority === 'low' && edited.deadline === '2026-12-23 17:00' && edited.start === '16:00' && edited.end === '17:00', '保存后四项修改应全部写入任务数据');

// 长按 → 删除 → 确认删除：任务被移除
pointerHandlers.forEach(fn => fn({ target: { closest(sel) { return sel === '.task-row:not(.is-course)' ? rowMock : null; } }, clientX: 1, clientY: 1 }));
sandbox.flushTimers();
clickHandlers.forEach(fn => fn(fakeBtn('task-delete', '1')));
assert(el('modalHost').innerHTML.includes('确认删除'), '点击删除后应有删除确认');
clickHandlers.forEach(fn => fn(fakeBtn('confirm-task-delete', '1')));
savedTasks = JSON.parse(storage.shixi_tasks_v1);
assert(!savedTasks.some(t => t.id === 1) && savedTasks.length === 1, '确认删除后任务应从列表中移除');

// 6. 首页「学习时间轴」弹窗式修改：只改开始与结束时间，保存后 AXIS 与校验范围更新
T.state.page = 'home';
el('view').innerHTML = T.renderHome();
assert(el('view').innerHTML.includes('axis-chip') && el('view').innerHTML.indexOf('axis-chip') < el('view').innerHTML.indexOf('</div>') && el('view').innerHTML.includes('data-action="axis-edit"'), '首页日期后应显示紧凑学习时间轴胶囊按钮');
el('modalHost').innerHTML = '';
clickHandlers.forEach(fn => fn(fakeBtn('axis-edit', '')));
assert(el('modalHost').innerHTML.includes('id="sw-start"') && el('modalHost').innerHTML.includes('id="sw-end"'), '修改时间轴弹窗应只含开始与结束时间');
el('sw-start').value = '08:00';
el('sw-end').value = '21:30';
submitHandlers.forEach(fn => fn({ target: { id: 'axis-form' }, preventDefault() {} }));
assert(T.taskInStudyWindow('2026-12-22', 6 * 60 + 30, 7 * 60) === false, '当前时间轴已设为 08:00 起，06:30 不允许添加');
assert(T.taskInStudyWindow('2026-12-22', 9 * 60, 10 * 60) === true, '当前时间轴 08:00 起，09:00 允许添加');
assert(JSON.parse(storage['shixi_study_axis_v1']).e === 21 * 60 + 30, '新时段应持久化保存到本机');
assert(el('modalHost').innerHTML === '', '06:00-23:00 内正常时段不应弹出熬夜提醒');
// 设置早于 06:00 开始：先弹含两个按钮的温柔提醒，时间轴在点按钮前绝不更新
clickHandlers.forEach(fn => fn(fakeBtn('axis-edit', '')));
el('sw-start').value = '05:30';
el('sw-end').value = '21:30';
submitHandlers.forEach(fn => fn({ target: { id: 'axis-form' }, preventDefault() {} }));
assert(el('modalHost').innerHTML.includes('别把自己熬成一盏燃尽的灯，你要的是慢慢发光，不是拼命烧完自己。'), '早于06:00开始时应显示温柔提醒文案');
assert(el('modalHost').innerHTML.includes('data-action="axis-reedit-pending"') && el('modalHost').innerHTML.includes('data-action="axis-apply-pending"'), '提醒弹窗应有「重新安排」与「我知道了」两个按钮');
assert(JSON.parse(storage['shixi_study_axis_v1']).s === 8 * 60, '未点两个按钮前时间轴设置必须保持原值不变（仍为08:00）');
// 点「重新安排」→ 回到修改时间轴弹窗并预填 05:30，时间轴仍未更新
clickHandlers.forEach(fn => fn(fakeBtn('axis-reedit-pending')));
assert(el('modalHost').innerHTML.includes('id="axis-form"') && el('sw-start').value === '05:30', '点重新安排应回到修改时间轴弹窗并预填刚才的时间');
assert(JSON.parse(storage['shixi_study_axis_v1']).s === 8 * 60, '重新安排后时间轴仍不变');
// 再次提交触发提醒，点「我知道了」→ 才真正更新时间轴为 05:30
submitHandlers.forEach(fn => fn({ target: { id: 'axis-form' }, preventDefault() {} }));
clickHandlers.forEach(fn => fn(fakeBtn('axis-apply-pending')));
assert(JSON.parse(storage['shixi_study_axis_v1']).s === 5 * 60 + 30 && el('modalHost').innerHTML === '', '点我知道了后才应用新时间轴并关闭弹窗');
// 设置晚于 23:00 结束：同样需点我知道了才更新
el('modalHost').innerHTML = '';
clickHandlers.forEach(fn => fn(fakeBtn('axis-edit', '')));
el('sw-start').value = '06:00';
el('sw-end').value = '23:45';
submitHandlers.forEach(fn => fn({ target: { id: 'axis-form' }, preventDefault() {} }));
assert(el('modalHost').innerHTML.includes('别把自己熬成一盏燃尽的灯'), '晚于23:00结束时也应显示温柔提醒');
assert(JSON.parse(storage['shixi_study_axis_v1']).e === 21 * 60 + 30, '晚23:00未确认前仍保持旧结束时间');
clickHandlers.forEach(fn => fn(fakeBtn('axis-apply-pending')));
assert(JSON.parse(storage['shixi_study_axis_v1']).e === 23 * 60 + 45, '点我知道了后才更新为 23:45');

// 7. 全局「不能在时间轴外添加任务」：先把时间轴设回 06:00–23:00，再验证各入口添加/修改失败
clickHandlers.forEach(fn => fn(fakeBtn('axis-edit', '')));
el('sw-start').value = '06:00'; el('sw-end').value = '23:00';
submitHandlers.forEach(fn => fn({ target: { id: 'axis-form' }, preventDefault() {} }));
assert(el('modalHost').innerHTML === '', '06:00-23:00 直接生效无提醒');

// 7a. 手动新建表单在 05:00–06:00（时间轴外）添加 → 添加失败、不入库
clickHandlers.forEach(fn => fn(fakeBtn('toggle-add')));
var tmr = new Date(); tmr.setDate(tmr.getDate() + 1);
var tdKey = tmr.getFullYear() + '-' + String(tmr.getMonth() + 1).padStart(2, '0') + '-' + String(tmr.getDate()).padStart(2, '0');
var beforeCnt = JSON.parse(storage.shixi_tasks_v1).length;
el('tf-title').value = '凌晨任务测试'; el('tf-date').value = tdKey; el('tf-start').value = '05:00'; el('tf-end').value = '06:00';
el('task-form-error');
submitHandlers.forEach(fn => fn({ target: { id: 'task-form' }, preventDefault() {} }));
assert(JSON.parse(storage.shixi_tasks_v1).length === beforeCnt, '时间轴外手动添加必须失败且不入库');
assert(el('task-form-error').innerHTML.includes('添加失败'), '手动表单应显示添加失败提示');
assert(el('task-form-error').innerHTML.includes('这份时间轴只留了 6:00 到 23:00 的位置，超出的时段，它装不下，我们换个时间安放就好。'), '提示文案应为新的温柔句式');

// 7b. 修改已有任务到时间轴外 → 保存失败、时间不变
el('modalHost').innerHTML = ''; T.state.addModalOpen = false;
var existT = JSON.parse(storage.shixi_tasks_v1)[0];
clickHandlers.forEach(fn => fn(fakeBtn('edit-task', String(existT.id))));
el('re-title').value = existT.title; el('re-priority').value = existT.priority || 'medium';
el('re-date').value = existT.deadline.slice(0, 10); el('re-start').value = '23:30'; el('re-end').value = '23:50';
submitHandlers.forEach(fn => fn({ target: { id: 'reschedule-form' }, preventDefault() {} }));
var afterEditT = JSON.parse(storage.shixi_tasks_v1).find(t => String(t.id) === String(existT.id));
assert(afterEditT.start !== '23:30', '修改到时间轴外必须失败、原时间不变');

// 8. 课程位置保护：当前学期有课时，时间轴起止不能早于/晚于把课程挤出显示范围
el('modalHost').innerHTML = ''; T.state.addModalOpen = false;
storage.shixi_semesters_v1 = JSON.stringify({ currentId: 'sc1', list: [{ id: 'sc1', name: '课程学期', startDate: '2026-09-07' }] });
storage.shixi_courses_v1 = JSON.stringify([
  { semesterId: 'sc1', name: '早课', day: 1, start: '08:30', end: '09:40', week_start: 1, week_end: 20, week_parity: 'all' },
  { semesterId: 'sc1', name: '晚课', day: 3, start: '19:00', end: '20:40', week_start: 1, week_end: 20, week_parity: 'all' }
]);
var axisBeforeCourseCheck = JSON.parse(storage['shixi_study_axis_v1']).s; // 06:00

// 8a. 开始时间设成 09:00（晚于最早课 08:30）→ 修改失败、时间轴不变、弹出指定文案
clickHandlers.forEach(fn => fn(fakeBtn('axis-edit', '')));
el('sw-start').value = '09:00'; el('sw-end').value = '22:00';
submitHandlers.forEach(fn => fn({ target: { id: 'axis-form' }, preventDefault() {} }));
var squeezeHtml = el('modalHost').innerHTML;
assert(squeezeHtml.includes('你满心规划的时间表，还没给课程留位置，别只顾着填满时间，别忘了那些既定的安排也在等你。'), '挤压早课时应显示指定课程文案');
assert(JSON.parse(storage['shixi_study_axis_v1']).s === axisBeforeCourseCheck, '课程保护修改失败后时间轴开始时间不能改变');
// 点「我知道了」回到修改时间轴弹窗并预填 09:00
clickHandlers.forEach(fn => fn(fakeBtn('axis-back-from-course')));
assert(el('modalHost').innerHTML.includes('id="axis-form"') && el('sw-start').value === '09:00', '我知道了应返回修改弹窗并保留刚才输入');

// 8b. 结束时间设成 20:00（早于最晚下课 20:40）→ 修改失败
el('sw-start').value = '07:00'; el('sw-end').value = '20:00';
submitHandlers.forEach(fn => fn({ target: { id: 'axis-form' }, preventDefault() {} }));
assert(el('modalHost').innerHTML.includes('你满心规划的时间表，还没给课程留位置'), '挤压晚课结束时间时也应提示指定文案');
assert(JSON.parse(storage['shixi_study_axis_v1']).e === 23 * 60, '挤压晚课后时间轴结束时间应保持不变');

// 8c. 边界正好等于课程最早/最晚（08:30–20:40）→ 允许修改成功
clickHandlers.forEach(fn => fn(fakeBtn('axis-back-from-course')));
el('sw-start').value = '08:30'; el('sw-end').value = '20:40';
submitHandlers.forEach(fn => fn({ target: { id: 'axis-form' }, preventDefault() {} }));
var axisAfterFit = JSON.parse(storage['shixi_study_axis_v1']);
assert(axisAfterFit.s === 8 * 60 + 30 && axisAfterFit.e === 20 * 60 + 40, '正好覆盖课程边界时应修改成功并保存');

// 恢复默认时间轴以便不影响环境
T.state.page = 'home';



"""

@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_mobile_behavior_with_node_vm():
    script = NODE_SCRIPT + "\nconsole.log('VM_OK');\n"
    proc = subprocess.run(["node", "-e", script, str(ROOT / "mobile" / "app.js")], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"Node VM 行为测试失败：\n{proc.stdout}\n{proc.stderr}"
    assert "VM_OK" in proc.stdout
