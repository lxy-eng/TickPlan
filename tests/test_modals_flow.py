"""新建任务与课程表抓取改为弹窗流程的回归测试（不出现内联 details 下拉，流程在弹窗内闭环）。"""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")


def _fn_src(name: str) -> str:
    start = JS.index(f"  function {name}(")
    nxt = JS.find("\n  function ", start + 5)
    return JS[start:] if nxt == -1 else JS[start:nxt]


def test_static_no_inline_dropdowns():
    rt = _fn_src("renderTasks")
    assert "task-form-wrap" not in rt and "<details" not in rt and "data-action=\"toggle-add\"" in rt
    rs = _fn_src("renderSettings")
    assert "courseFetchHtml()" not in rs and "open-course-fetch" in rs
    # 任务表单错误提示容器真正拼进 HTML（原代码漏了 html +=）
    tf = _fn_src("taskFormHtml")
    assert "html += '<div id=\"task-form-error\"></div>'" in tf


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_modal_flows_in_vm():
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
vm.runInContext(js.replace(/\}\)\(\);\s*$/, "window.__t = { state, renderSettings, renderTasks }; })();"), sandbox);
const T = windowObj.__t;
function assert(c, m) { if (!c) throw new Error(m); }
const clickHandlers = listeners.click || [], submitHandlers = listeners.submit || [];
function fakeBtn(action, id, extra) {
  const attrs = Object.assign({ 'data-action': action, 'data-id': id || '' }, extra || {});
  const elObj = { getAttribute(k) { return attrs[k] == null ? null : attrs[k]; }, classList: { toggle() {} }, setAttribute() {}, querySelector() { return null; } };
  elObj.closest = function(sel) { return sel === '[data-action]' ? elObj : null; };
  return { target: elObj };
}

// 1. 日历「新建任务」走弹窗，页面本身不含下拉表单
storage.shixi_tasks_v1 = JSON.stringify([]);
T.state.page = 'tasks';
clickHandlers.forEach(fn => fn(fakeBtn('toggle-add')));
assert(T.state.addModalOpen === true, '点击新建任务应打开弹窗状态');
const addHtml = el('modalHost').innerHTML;
assert(addHtml.includes('id="task-form"') && addHtml.includes('id="cal-nl"') && addHtml.indexOf('<details') === -1, '新建任务弹窗应包含表单且无 details 下拉框');
assert(T.renderTasks().indexOf('task-form-wrap') === -1, '日历页不应内联 task-form-wrap 下拉表单');

// 手动填写弹窗内表单并提交 → 弹窗关闭、任务入库
const tomorrow = new Date(); tomorrow.setDate(tomorrow.getDate() + 1);
const ds = tomorrow.getFullYear() + '-' + String(tomorrow.getMonth() + 1).padStart(2, '0') + '-' + String(tomorrow.getDate()).padStart(2, '0');
el('tf-title').value = '弹窗任务测试';
el('tf-date').value = ds;
el('tf-start').value = '19:00';
el('tf-end').value = '20:00';
submitHandlers.forEach(fn => fn({ target: { id: 'task-form' }, preventDefault() {} }));
assert(el('modalHost').innerHTML === '' && T.state.addModalOpen === false, '保存任务成功后弹窗应关闭');
assert(JSON.parse(storage.shixi_tasks_v1).some(t => t.title === '弹窗任务测试'), '弹窗内保存的任务应写入 localStorage');

// 1b. 清空本机数据：必须先确认；点「取消」不删，点「确定」才删
const cntBeforeClear = JSON.parse(storage.shixi_tasks_v1).length;
assert(cntBeforeClear > 0, '删除前应有测试任务存在');
clickHandlers.forEach(fn => fn(fakeBtn('clear-data')));
assert(el('modalHost').innerHTML.includes('>取消</button>') && el('modalHost').innerHTML.includes('data-action="confirm-clear">确定</button>'), '清空本机数据前必须弹出含「取消」「确定」的确认框');
assert(JSON.parse(storage.shixi_tasks_v1).length === cntBeforeClear, '仅弹出确认框时不应删除任何数据');
// 点击「取消」（close-modal）
clickHandlers.forEach(fn => fn(fakeBtn('close-modal')));
assert(el('modalHost').innerHTML === '' && JSON.parse(storage.shixi_tasks_v1).length === cntBeforeClear, '点击取消后应关闭弹窗且不删除数据');
// 再次打开并点击「确定」→ 真正执行删除
clickHandlers.forEach(fn => fn(fakeBtn('clear-data')));
clickHandlers.forEach(fn => fn(fakeBtn('confirm-clear')));
assert(el('modalHost').innerHTML === '' && JSON.parse(storage.shixi_tasks_v1).length === 0, '点击确定后应执行删除并清空任务');

// 2. 课程表抓取流程走弹窗
T.state.page = 'settings';
el('view').innerHTML = T.renderSettings();
assert(el('view').innerHTML.includes('data-action="open-course-fetch"') && el('view').innerHTML.indexOf('id="course-url"') === -1, '设置页只显示课程抓取入口按钮，不内联抓取表单');
clickHandlers.forEach(fn => fn(fakeBtn('open-course-fetch')));
assert(T.state.courseModalOpen === true && el('modalHost').innerHTML.includes('id="course-url"') && el('modalHost').innerHTML.includes('id="course-text"'), '课程抓取弹窗应打开');

// 在弹窗内粘贴课表并点击「从文本提取」→ 弹窗不关闭，直接在弹窗里展示预览
el('course-text').value = '周一 第1-2节 高等数学 教A-201 张三 1-16周';
clickHandlers.forEach(fn => fn(fakeBtn('course-parse-text')));
return Promise.resolve().then(function(){
  setTimeout(function(){
    try {
      const mh = el('modalHost').innerHTML;
      assert(T.state.courseModalOpen === true && mh.includes('待导入的课程') && mh.includes('教A-201') && mh.includes('张三'), '识别结果应直接在弹窗内预览（含教室与老师）');
      clickHandlers.forEach(fn => fn(fakeBtn('course-import')));
      const courses = JSON.parse(storage.shixi_courses_v1 || '[]');
      assert(T.state.courseModalOpen === false && courses.length === 1 && courses[0].room === '教A-201' && courses[0].teacher === '张三', '点导入后应关闭弹窗并保存含教室与老师的课程');
      console.log('MODAL_OK');
    } catch (e) { console.error(e); process.exit(1); }
  }, 120);
}).catch(function(e){ console.error(e); process.exit(1); });
"""
    script = script.replace("return Promise.resolve().then", "Promise.resolve().then")
    proc = subprocess.run(["node", "-e", script, str(ROOT / "mobile" / "app.js")], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and "MODAL_OK" in proc.stdout, f"{proc.stdout}\n{proc.stderr}"


def test_custom_pickers_wired_and_native_blocked():
    assert "function openValuePicker(" in JS and "function setupLoopWheel(" in JS and "function closeValuePicker(" in JS
    assert 'input[type="date"],input[type="time"]' in JS and "getElementById('pickerHost')" in JS
    assert "pk-confirm" in JS and "pk-day" in JS and "pk-month-prev" in JS and "pk-today" in JS
    css = (ROOT / "mobile" / "app.css").read_text(encoding="utf-8")
    assert "scroll-snap-type:y mandatory" in css and "-webkit-calendar-picker-indicator" in css and ".wheel-center-band" in css
