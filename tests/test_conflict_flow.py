"""冲突温柔提示 + 收起式冲突解决弹窗测试（点「知道了」展示双方，点击任意项展开改时间/内容，保存生效）。"""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_conflict_labels_and_no_copy_modal():
    js = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")
    assert 'data-action="conflict-show-detail">去修改</button>' in js
    assert '<h3>修改任务</h3>' in js and '把事情安放好' not in js
    assert 'showConflictModal' not in js and 'copy-conflict-text' not in js and '一键复制' not in js and 'conflict-text' not in js


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_conflict_flow_in_vm():
    script = r"""
const fs = require('fs'), vm = require('vm');
const js = fs.readFileSync(process.argv[1], 'utf8');
const storage = {}, listeners = {}, elements = {};
function el(id) {
  if (!elements[id]) elements[id] = { id, value: '', innerHTML: '', className: '', style: {}, appendChild() {}, removeChild() {}, querySelector(){ return null; }, querySelectorAll(){ return []; } };
  return elements[id];
}
el('view'); el('toastHost'); el('modalHost');
const document = {
  addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
  getElementById(id) { return elements[id] || null; },
  querySelector() { return null; }, querySelectorAll() { return []; },
  createElement() { return { style: {} }; }, body: { appendChild() {}, removeChild() {} }, documentElement: { scrollTop: 0 }
};
const windowObj = { addEventListener() {}, scrollTo() {}, getSelection() { return { removeAllRanges() {} }; } };
windowObj.window = windowObj;
const sandbox = { window: windowObj, document, console, localStorage: {
  getItem(k) { return storage[k] || null; }, setItem(k, v) { storage[k] = String(v); }, removeItem(k) { delete storage[k]; }
}, navigator: {}, location: { href: '' }, setTimeout, clearTimeout };
vm.createContext(sandbox);
vm.runInContext(js.replace(/\}\)\(\);\s*$/, "window.__t = { state }; })();"), sandbox);
const T = windowObj.__t;
function assert(c, m) { if (!c) throw new Error(m); }
const clickHandlers = listeners.click || [], submitHandlers = listeners.submit || [], inputHandlers = listeners.input || [];
function fakeBtn(action, id, extra) {
  const attrs = Object.assign({ 'data-action': action, 'data-id': id || '' }, extra || {});
  const elObj = { getAttribute(k) { return attrs[k] == null ? null : attrs[k]; }, classList: { toggle() {} }, setAttribute() {}, querySelector() { return null; } };
  return { target: { closest(sel) { return sel === '[data-action]' ? elObj : null; } } };
}
function fireInput(kind, idx, field, value) {
  const attrs = { 'data-cf-kind': kind, 'data-cf-idx': String(idx), 'data-cf-field': field };
  const ev = { target: { getAttribute(k) { return attrs[k] || null; }, value } };
  inputHandlers.forEach(fn => fn(ev));
}
const QUOTE = '你看，两件事挤在一起啦，别逼着自己同时奔赴，你的心力，一次只能好好安放一件事。';

// 场景 1：新建任务撞上已有任务
const now = new Date();
const dTomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
const dKey = dTomorrow.getFullYear() + '-' + String(dTomorrow.getMonth() + 1).padStart(2, '0') + '-' + String(dTomorrow.getDate()).padStart(2, '0');
storage.shixi_tasks_v1 = JSON.stringify([
  { id: 1, title: '晨间阅读', deadline: dKey + ' 11:00', start: '10:00', end: '11:00', minutes: 60, status: 'todo', priority: 'medium', subject: '通识课', kind: 'reading' }
]);
storage.shixi_courses_v1 = JSON.stringify([]);
T.state.page = 'tasks';
clickHandlers.forEach(fn => fn(fakeBtn('toggle-add')));
el('tf-title').value = '英语精听';
el('tf-date').value = dKey;
el('tf-start').value = '10:30';
el('tf-end').value = '11:30';
submitHandlers.forEach(fn => fn({ target: { id: 'task-form' }, preventDefault() {} }));

let mh = el('modalHost').innerHTML;
assert(JSON.parse(storage.shixi_tasks_v1).length === 1, '冲突时不应先直接入库');
assert(mh.includes(QUOTE) && mh.includes('data-action="conflict-show-detail">去修改</button>'), '首次提示应为指定文案和「去修改」按钮');

// 点「知道了」→ 展示想添加与原本安排的任务，且初始全部收起（无编辑输入框）
clickHandlers.forEach(fn => fn(fakeBtn('conflict-show-detail')));
mh = el('modalHost').innerHTML;
assert(mh.includes('<h3>修改任务</h3>') && mh.indexOf('sheet-sub') === -1, '详情弹窗标题应为「修改任务」且无副标题提示');
assert(mh.includes('想添加') && mh.includes('原本安排') && mh.includes('英语精听') && mh.includes('晨间阅读'), '详情弹窗应同时列出双方任务');
assert(mh.indexOf('data-cf-field=') === -1, '一开始列表应收起来（不显示编辑输入框）');

// 点击想添加项展开 → 可修改内容和时间
clickHandlers.forEach(fn => fn(fakeBtn('conflict-toggle', null, { 'data-key': 'p0' })));
mh = el('modalHost').innerHTML;
assert(mh.includes('data-cf-field="title"') && mh.includes('data-cf-field="start"') && mh.includes('data-cf-field="end"'), '点击后应展开任务内容与时间段输入框');
fireInput('p', 0, 'title', '午间英语精听');
fireInput('p', 0, 'start', '11:00');
fireInput('p', 0, 'end', '12:00');
clickHandlers.forEach(fn => fn(fakeBtn('conflict-apply')));

let saved = JSON.parse(storage.shixi_tasks_v1);
assert(saved.length === 2 && el('modalHost').innerHTML === '', '错开后保存应入库 2 条并关闭弹窗');
const addedTask = saved.find(t => t.title === '午间英语精听');
assert(addedTask && addedTask.start === '11:00' && addedTask.end === '12:00', '新任务的标题和时间修改应生效');

// 场景 2：修改已有任务时撞上课程（顺便测试修改原本已存在的另一方任务）
const monday = new Date(now.getFullYear(), now.getMonth(), now.getDate() + ((8 - now.getDay()) % 7 || 7)); // 下周一
const mKey = monday.getFullYear() + '-' + String(monday.getMonth() + 1).padStart(2, '0') + '-' + String(monday.getDate()).padStart(2, '0');
const semStoreNow = JSON.parse(storage.shixi_semesters_v1);
storage.shixi_courses_v1 = JSON.stringify([
  { name: '高等数学', day: 1, start: '10:00', end: '11:00', room: '教A-201', week_start: 1, week_end: 20, week_parity: 'all', semesterId: semStoreNow.currentId }
]);
storage.shixi_tasks_v1 = JSON.stringify([
  { id: 5, title: '晚自习', deadline: mKey + ' 15:00', start: '14:00', end: '15:00', minutes: 60, status: 'todo', priority: 'medium', subject: '专业课', kind: 'homework' }
]);
clickHandlers.forEach(fn => fn(fakeBtn('edit-task', '5')));
el('re-title').value = '晚自习'; el('re-priority').value = 'medium';
el('re-date').value = mKey; el('re-start').value = '10:30'; el('re-end').value = '11:30';
submitHandlers.forEach(fn => fn({ target: { id: 'reschedule-form' }, preventDefault() {} }));
assert(el('modalHost').innerHTML.includes(QUOTE), '撞课程时也应先给温柔提示');

clickHandlers.forEach(fn => fn(fakeBtn('conflict-show-detail')));
mh = el('modalHost').innerHTML;
assert(mh.includes('高等数学') && mh.includes('晚自习') && mh.indexOf('data-cf-field=') === -1, '课程冲突详情应收起展示双方与课程');
// 展开课程项查看
clickHandlers.forEach(fn => fn(fakeBtn('conflict-toggle', null, { 'data-key': 'c0' })));
assert(el('modalHost').innerHTML.includes('课程时间跟随课表'), '点击课程项可展开查看详情');
// 展开修改中的任务改时间到 11:00-12:00
clickHandlers.forEach(fn => fn(fakeBtn('conflict-toggle', null, { 'data-key': 'p0' })));
fireInput('p', 0, 'start', '11:00');
fireInput('p', 0, 'end', '12:00');
clickHandlers.forEach(fn => fn(fakeBtn('conflict-apply')));
saved = JSON.parse(storage.shixi_tasks_v1);
assert(saved.length === 1 && saved[0].start === '11:00' && saved[0].end === '12:00' && el('modalHost').innerHTML === '', '修改任务错开课程后保存成功');

console.log('CONFLICT_OK');
"""
    proc = subprocess.run(["node", "-e", script, str(ROOT / "mobile" / "app.js")], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and "CONFLICT_OK" in proc.stdout, f"{proc.stdout}\n{proc.stderr}"


def test_conflict_delete_choice_static():
    js = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "mobile" / "app.css").read_text(encoding="utf-8")
    assert 'data-action="conflict-mark-delete"' in js and "action === 'conflict-mark-delete'" in js
    assert "if (o._delete) continue;" in js and "if (p0._delete) continue;" in js
    assert ".cf-del-btn" in css and ".cf-item.is-del-marked" in css


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_conflict_delete_choice_in_vm():
    script = r"""
const fs = require('fs'), vm = require('vm');
const js = fs.readFileSync(process.argv[1], 'utf8');
const storage = {}, listeners = {}, elements = {};
function el(id) {
  if (!elements[id]) elements[id] = { id, value: '', innerHTML: '', className: '', style: {}, appendChild() {}, removeChild() {}, querySelector(){ return null; }, querySelectorAll(){ return []; } };
  return elements[id];
}
el('view'); el('toastHost'); el('modalHost');
const document = {
  addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
  getElementById(id) { return elements[id] || null; },
  querySelector() { return null; }, querySelectorAll() { return []; },
  createElement() { return { style: {} }; }, body: { appendChild() {}, removeChild() {} }, documentElement: { scrollTop: 0 }
};
const windowObj = { addEventListener() {}, scrollTo() {}, getSelection() { return { removeAllRanges() {} }; } };
windowObj.window = windowObj;
const sandbox = { window: windowObj, document, console, localStorage: {
  getItem(k) { return storage[k] || null; }, setItem(k, v) { storage[k] = String(v); }, removeItem(k) { delete storage[k]; }
}, navigator: {}, location: { href: '' }, setTimeout, clearTimeout };
vm.createContext(sandbox);
vm.runInContext(js.replace(/\}\)\(\);\s*$/, "window.__t = { state }; })();"), sandbox);
const T = windowObj.__t;
function assert(c, m) { if (!c) throw new Error(m); }
const clickHandlers = listeners.click || [], submitHandlers = listeners.submit || [];
function fakeBtn(action, id, extra) {
  const attrs = Object.assign({ 'data-action': action, 'data-id': id || '' }, extra || {});
  const elObj = { getAttribute(k) { return attrs[k] == null ? null : attrs[k]; }, classList: { toggle() {} }, setAttribute() {}, querySelector() { return null; } };
  return { target: { closest(sel) { return sel === '[data-action]' ? elObj : null; } } };
}
const now = new Date();
const d1 = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
const dKey = d1.getFullYear() + '-' + String(d1.getMonth() + 1).padStart(2, '0') + '-' + String(d1.getDate()).padStart(2, '0');
storage.shixi_courses_v1 = JSON.stringify([]);
function seedOne(title) {
  storage.shixi_tasks_v1 = JSON.stringify([
    { id: 1, title: title || '晨间阅读', deadline: dKey + ' 11:00', start: '10:00', end: '11:00', minutes: 60, status: 'todo', priority: 'medium', subject: '通识课', kind: 'reading' }
  ]);
}
function openConflictAddNew(title, start, end) {
  T.state.page = 'tasks';
  clickHandlers.forEach(fn => fn(fakeBtn('toggle-add')));
  el('tf-title').value = title; el('tf-date').value = dKey;
  el('tf-start').value = start; el('tf-end').value = end;
  submitHandlers.forEach(fn => fn({ target: { id: 'task-form' }, preventDefault() {} }));
  clickHandlers.forEach(fn => fn(fakeBtn('conflict-show-detail')));
}

// A. 删除「原本安排」给新任务让位（不改时间直接保存），课程项无删除按钮
seedOne('晨间阅读');
openConflictAddNew('英语精听', '10:30', '11:30');
clickHandlers.forEach(fn => fn(fakeBtn('conflict-mark-delete', null, { 'data-kind': 'e', 'data-idx': '0' })));
let mh = el('modalHost').innerHTML;
assert(mh.includes('保存后将删除') && mh.includes('>恢复</button>') && mh.includes('is-del-marked'), '原任务被标记删除后显示待删除与恢复按钮');
assert(JSON.parse(storage.shixi_tasks_v1).length === 1, '未点保存调整前不提前删库');
clickHandlers.forEach(fn => fn(fakeBtn('conflict-apply')));
let saved = JSON.parse(storage.shixi_tasks_v1);
assert(saved.length === 1 && saved[0].title === '英语精听' && saved[0].start === '10:30' && el('modalHost').innerHTML === '', '保存后原任务被删，新任务在原冲突时段直接入库');

// B. 新任务标删 → 恢复 → 再标删 → 保存：保留原安排，不加新任务
seedOne('晨间阅读');
openConflictAddNew('英语精听', '10:30', '11:30');
clickHandlers.forEach(fn => fn(fakeBtn('conflict-mark-delete', null, { 'data-kind': 'p', 'data-idx': '0' })));
clickHandlers.forEach(fn => fn(fakeBtn('conflict-mark-delete', null, { 'data-kind': 'p', 'data-idx': '0' })));
assert(el('modalHost').innerHTML.indexOf('is-del-marked') === -1, '点恢复后撤销删除标记');
clickHandlers.forEach(fn => fn(fakeBtn('conflict-mark-delete', null, { 'data-kind': 'p', 'data-idx': '0' })));
clickHandlers.forEach(fn => fn(fakeBtn('conflict-apply')));
saved = JSON.parse(storage.shixi_tasks_v1);
assert(saved.length === 1 && saved[0].title === '晨间阅读' && el('modalHost').innerHTML === '', '删除想添加的新任务后保留原任务且不加新任务');

// C. 修改已有任务撞课程时，选择删除正在修改的任务
const monday = new Date(now.getFullYear(), now.getMonth(), now.getDate() + ((8 - now.getDay()) % 7 || 7));
const mKey = monday.getFullYear() + '-' + String(monday.getMonth() + 1).padStart(2, '0') + '-' + String(monday.getDate()).padStart(2, '0');
const semStore = JSON.parse(storage.shixi_semesters_v1);
storage.shixi_courses_v1 = JSON.stringify([
  { name: '高等数学', day: 1, start: '10:00', end: '11:00', room: '教A-201', week_start: 1, week_end: 20, week_parity: 'all', semesterId: semStore.currentId }
]);
storage.shixi_tasks_v1 = JSON.stringify([
  { id: 5, title: '晚自习', deadline: mKey + ' 15:00', start: '14:00', end: '15:00', minutes: 60, status: 'todo', priority: 'medium', subject: '专业课', kind: 'homework' }
]);
clickHandlers.forEach(fn => fn(fakeBtn('edit-task', '5')));
el('re-title').value = '晚自习'; el('re-priority').value = 'medium';
el('re-date').value = mKey; el('re-start').value = '10:30'; el('re-end').value = '11:30';
submitHandlers.forEach(fn => fn({ target: { id: 'reschedule-form' }, preventDefault() {} }));
clickHandlers.forEach(fn => fn(fakeBtn('conflict-show-detail')));
mh = el('modalHost').innerHTML;
const cCoursePart = mh.slice(mh.indexOf('冲突的课程'));
assert(cCoursePart.indexOf('conflict-mark-delete') === -1, '冲突课程卡片不提供删除按钮');
clickHandlers.forEach(fn => fn(fakeBtn('conflict-mark-delete', null, { 'data-kind': 'p', 'data-idx': '0' })));
clickHandlers.forEach(fn => fn(fakeBtn('conflict-apply')));
saved = JSON.parse(storage.shixi_tasks_v1);
assert(saved.length === 0 && el('modalHost').innerHTML === '', '修改任务撞课程时选择删除，保存后该任务被删除');

console.log('CONFLICT_DELETE_OK');
"""
    proc = subprocess.run(["node", "-e", script, str(ROOT / "mobile" / "app.js")], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and "CONFLICT_DELETE_OK" in proc.stdout, f"{proc.stdout}\n{proc.stderr}"
