"""全局防闪屏回归测试：弹窗与日期选择器内部交互不得重建 backdrop/sheet 或重播入场动画。"""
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


def test_static_modal_updates_reuse_sheet_node():
    om = _fn_src("openModal")
    assert "modalHost.querySelector('.sheet')" in om
    assert "existingSheet.innerHTML = html" in om
    assert "existingSheet.scrollTop = opts.keepScroll === false ? 0 : prevY" in om
    # 日期选择器点选/换月/回今天不调用整块重建 renderDatePickerBody()
    day_branch = JS[JS.index("if (action === 'pk-day')"):JS.index("if (action === 'axis-back-from-course')")]
    assert "renderDatePickerBody()" not in day_branch
    assert "updateDatePickerCalendar(" in day_branch
    assert "classList.toggle('is-pick'" in day_branch
    # 日历翻月分支去重，只保留一份
    assert JS.count("if (action === 'cal-prev' || action === 'cal-next' || action === 'cal-today')") == 1
    # 课程设置内部刷新不关闭重开弹窗
    rcsv = _fn_src("refreshCourseSettingsView")
    assert "closeModal" not in rcsv and "openModal(" not in rcsv
    # CSS 局部换月过渡只作用于内部格子
    assert ".pk-cal-pane.pk-cal-next-anim" in CSS


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_no_flash_behavior_in_vm():
    script = r"""
const fs = require('fs'), vm = require('vm');
const js = fs.readFileSync(process.argv[1], 'utf8');
const storage = {}, listeners = {}, elements = {};
function baseEl(id) {
  return { id, value: '', innerHTML: '', textContent: '', className: '', style: {}, scrollTop: 0,
    classList: { _s: {}, toggle(c, on) { this._s[c] = !!on; }, add(c) { this._s[c] = true; }, remove(c) { delete this._s[c]; } },
    setAttribute(k, v) { this[k] = String(v); }, getAttribute(k) { return this[k] == null ? null : this[k]; },
    appendChild() {}, removeChild() {}, querySelector() { return null; }, querySelectorAll() { return []; } };
}
function el(id) { if (!elements[id]) elements[id] = baseEl(id); return elements[id]; }

// modalHost：innerHTML 整体写入时创建一次 sheet 节点，querySelector('.sheet') 返回该节点引用
let sheetNode = null;
const START_TAG = '<div class="sheet" role="dialog" aria-modal="true">';
const modalHost = baseEl('modalHost');
Object.defineProperty(modalHost, 'innerHTML', {
  get() { return sheetNode ? '<div class="modal-backdrop">' + '<div class="sheet" role="dialog" aria-modal="true">' + sheetNode.innerHTML + '</div></div>' : ''; },
  set(v) {
    if (!v) { sheetNode = null; return; }
    const s = v.indexOf(START_TAG);
    const content = s >= 0 ? v.slice(s + START_TAG.length, v.lastIndexOf('</div></div>')) : v;
    sheetNode = baseEl('sheetNode');
    sheetNode.innerHTML = content;
  }
});
modalHost.querySelector = function (sel) { return sel === '.sheet' ? sheetNode : null; };
elements.modalHost = modalHost;

// pickerHost + 日历标题 + 格子容器
const pkTitle = baseEl('pk-cal-title');
const pkWrap = el('pk-cal-wrap');
const dayBtns = [];
for (let d = 1; d <= 31; d++) {
  const b = baseEl('d' + d); b['data-d'] = String(d);
  b.classList._s['is-pick'] = d === 15;
  dayBtns.push(b);
}
pkWrap.querySelectorAll = function (sel) { return sel === '.pk-day' ? dayBtns : []; };
const pickerHost = baseEl('pickerHost');
pickerHost.querySelector = function (sel) { return sel === '.pk-cal-title' ? pkTitle : null; };
elements.pickerHost = pickerHost;

el('view'); el('toastHost');
const document = {
  addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
  getElementById(id) { return elements[id] || null; },
  querySelector() { return null; }, querySelectorAll() { return []; },
  activeElement: null,
  createElement() { return baseEl('tmp'); }, body: { appendChild(c) { elements[c.id || 'pickerHost'] = c; }, removeChild() {} },
  documentElement: { scrollTop: 0 }
};
const windowObj = { addEventListener() {}, scrollTo() {}, getSelection() { return { removeAllRanges() {} }; }, requestAnimationFrame() {} };
windowObj.window = windowObj;
const sandbox = { window: windowObj, document, console, localStorage: {
  getItem(k) { return storage[k] || null; }, setItem(k, v) { storage[k] = String(v); }, removeItem(k) { delete storage[k]; }
}, navigator: {}, location: { href: '' }, setTimeout, clearTimeout };
vm.createContext(sandbox);
vm.runInContext(js.replace(/\}\)\(\);\s*$/, "window.__t = { state, openModal, closeModal, renderCourseSettingsModal, updateDatePickerCalendar, openDatePicker }; })();"), sandbox);
const T = windowObj.__t;
function assert(c, m) { if (!c) throw new Error(m); }

// 1. 连续更新同一个弹窗内容：sheet 节点引用不变、scrollTop 保持、不触发 closeModal
T.openModal('<p>第一屏内容</p>');
const sheet1 = sheetNode;
sheetNode.scrollTop = 180;
T.openModal('<p>第二屏内容</p>');
assert(sheetNode === sheet1, '弹窗内部更新复用同一个 .sheet DOM 节点');
assert(sheetNode.scrollTop === 180, '原地更新保持弹窗滚动位置 180，实际 ' + sheetNode.scrollTop);
assert(sheetNode.innerHTML.indexOf('第二屏内容') >= 0, '新内容已写入复用的 sheet');
T.openModal('<p>第三步新页面</p>', { keepScroll: false });
assert(sheetNode === sheet1 && sheetNode.scrollTop === 0, 'keepScroll:false 仍复用节点并回到顶部');
T.closeModal();
assert(sheetNode === null && modalHost.innerHTML === '', 'closeModal 正常清空弹窗');

// 2. 日期选择器：打开一次后连续换月、回今天、点选日期，标题与格子更新且不动 backdrop/sheet 结构
const targetInput = baseEl('sem-start'); targetInput.value = '2026-11-15';
T.openDatePicker(targetInput, new Date(2026, 10, 15));
const firstWrapHtml = pkWrap.innerHTML;
T.state; // 换月：11月 -> 12月
valuePickerStateMonthNext();
function valuePickerStateMonthNext() {
  // 直接驱动点击事件处理器
  clickAction('pk-month-next');
}
function clickAction(action, extraAttrs) {
  const attrs = Object.assign({ 'data-action': action }, extraAttrs || {});
  const target = { getAttribute(k) { return attrs[k] == null ? null : attrs[k]; } };
  target.closest = function (sel) { return sel === '[data-action]' ? target : null; };
  (listeners.click || []).forEach(fn => fn({ target }));
}
assert(pkTitle.textContent === '2026年12月', '换月后标题更新为 2026年12月，实际 ' + pkTitle.textContent);
assert(pkWrap.innerHTML !== firstWrapHtml && pkWrap.innerHTML.includes('pk-cal-pane'), '换月只更新日历格子容器');
// 点选日期只改类名，不重建格子容器 innerHTML
const wrapHtmlBeforePick = pkWrap.innerHTML;
clickAction('pk-day', { 'data-d': '21' });
assert(pkWrap.innerHTML === wrapHtmlBeforePick, '点击日期不重建格子 DOM');
const picked = dayBtns.filter(b => b.classList._s['is-pick']);
assert(picked.length === 1 && picked[0]['data-d'] === '21', '只有 21 号被高亮选中');

console.log('NO_FLASH_VM_PASS');
"""
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "mobile" / "app.js")],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr
    assert "NO_FLASH_VM_PASS" in proc.stdout
