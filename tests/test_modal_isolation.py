"""全局弹窗模态隔离回归测试：弹窗开启时背景不可点击、不可滚动、不可聚焦、不可被误关闭。"""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "mobile" / "app.css").read_text(encoding="utf-8")


def test_static_backdrop_not_dismissible_and_isolation_hooks():
    assert "modalHost.innerHTML = '<div class=\"modal-backdrop\"><div class=\"sheet\"" in JS
    assert '<div class="picker-backdrop" data-action=' not in JS
    assert "if (action === 'pk-backdrop') { return;" in JS
    assert "function syncModalIsolation()" in JS
    assert "setNodeInert(shell, !!topC)" in JS
    assert "setNodeInert(modalHost, !!(topC && topC !== modalHost))" in JS
    # 捕获阶段事件拦截挂在 window 上，避免背景收到点击/触摸/键盘/表单提交
    assert "['click', 'dblclick', 'auxclick', 'contextmenu', 'pointerdown', 'mousedown', 'touchstart']" in JS
    assert "event.stopImmediatePropagation()" in JS
    # CSS 锁定背景滚动 + inert 指针禁用 + 滚动链隔离；遮罩不可写 touch-action:none（否则弹窗内也无法滑动）
    assert "body.modal-open{overflow:hidden!important" in CSS
    assert ".app-shell[inert]{pointer-events:none!important" in CSS
    assert "#modalHost[inert]{pointer-events:none!important" in CSS
    assert "touch-action:none" not in CSS[CSS.index(".modal-backdrop,.picker-backdrop{"):CSS.index(".modal-backdrop:focus")]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_isolation_inert_lifecycle_in_vm():
    script = r"""
const fs = require('fs'), vm = require('vm');
const js = fs.readFileSync(process.argv[1], 'utf8');
const storage = {}, listeners = {}, elements = {};
function makeEl(id) {
  const attrs = {};
  return { id, innerHTML: '', value: '', tabIndex: -1, inert: false, style: {},
    attrs,
    setAttribute(k, v) { attrs[k] = String(v); }, getAttribute(k) { return attrs[k] == null ? null : attrs[k]; },
    removeAttribute(k) { delete attrs[k]; },
    classList: { _s: {}, toggle(c, on) { if (on === undefined) on = !this._s[c]; this._s[c] = !!on; return this._s[c]; }, contains(c) { return !!this._s[c]; } },
    appendChild() {}, removeChild() {}, contains(n) { return n && n._parent === this; }, focus() {}, blur() {},
    querySelector(sel) { if (sel === '.sheet') return this._sheet || null; return null; },
    querySelectorAll() { return []; } };
}
function el(id) { if (!elements[id]) elements[id] = makeEl(id); return elements[id]; }
const modalHost = makeEl('modalHost');
modalHost.querySelector = function (sel) { return sel === '.modal-backdrop' ? (this.innerHTML ? { c: 1 } : null) : sel === '.sheet' ? this._sheet : null; };
Object.defineProperty(modalHost, 'innerHTML', {
  get() { return this._h || ''; },
  set(v) { this._h = v; if (v) { const sh = makeEl('sheet'); sh._parent = this; this._sheet = sh; } else this._sheet = null; }
});
elements.modalHost = modalHost;
const shell = makeEl('shell'); el('view'); el('toastHost');
const bodyClasses = {};
const bodyEl = { appendChild(c) { elements[c.id] = c; }, removeChild(c) { delete elements[c.id]; },
  classList: { toggle(c, on) { bodyClasses[c] = on; }, contains(c) { return !!bodyClasses[c]; } } };
const document = {
  body: bodyEl, activeElement: null, documentElement: { scrollTop: 0 },
  addEventListener() {}, getElementById(id) { return elements[id] || null; },
  querySelector(s) { return s === '.app-shell' ? shell : null; }, querySelectorAll() { return []; },
  createElement() { return makeEl('tmp'); }
};
const windowObj = { addEventListener() {}, scrollTo() {}, getSelection() { return { removeAllRanges() {} }; } };
windowObj.window = windowObj;
const sandbox = { window: windowObj, document, console, localStorage: { getItem: k => storage[k] || null, setItem(k, v) { storage[k] = String(v); }, removeItem(k) { delete storage[k]; } }, navigator: {}, location: { href: '' }, setTimeout, clearTimeout };
vm.createContext(sandbox);
vm.runInContext(js.replace(/\}\)\(\);\s*$/, "window.__t = { openModal, closeModal, closeValuePicker, openTimePicker, closeModalOnly: closeModal, state }; })();"), sandbox);
const T = windowObj.__t;
function assert(c, m) { if (!c) throw new Error(m); }

// 打开主弹窗：背景 inert + aria-hidden + body 锁滚
T.openModal('<button>确定</button>');
assert(shell.inert === true && shell.attrs['aria-hidden'] === 'true' && bodyClasses['modal-open'] === true, '主弹窗打开后背景 inert/aria-hidden/滚动锁生效');
assert(modalHost.inert === false, '主弹窗自身不 inert');

// 打开时间选择器（二级弹窗）：背景与底层 modalHost 同时 inert
const tIn = makeEl('tIn'); tIn.value = '10:00';
T.openTimePicker(tIn, 600);
assert(elements.pickerHost && !!elements.pickerHost.innerHTML, '时间选择器已渲染到 pickerHost');
assert(shell.inert === true && modalHost.inert === true, '选择器打开时底层 modalHost 也进入 inert');

// 关闭选择器：底层弹窗恢复可交互，背景仍保持隔离
T.closeValuePicker();
assert(modalHost.inert === false && shell.inert === true && bodyClasses['modal-open'] === true, '关闭选择器后底层弹窗恢复、背景仍隔离');

// 关闭主弹窗：全部解除
T.closeModal();
assert(shell.inert === false && !('aria-hidden' in shell.attrs) && bodyClasses['modal-open'] === false, '关闭主弹窗后 inert 与滚动锁解除');
console.log('ISOLATION_VM_PASS');
"""
    proc = subprocess.run(["node", "-e", script, str(ROOT / "mobile" / "app.js")], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr
    assert "ISOLATION_VM_PASS" in proc.stdout
