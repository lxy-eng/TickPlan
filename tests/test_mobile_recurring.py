"""周期任务 / 丰富字段格式解析测试（本地规则展开 + AI 提示词约定 + 冲突跳过批量入库）。"""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")


def test_prompt_mentions_recurring_expansion():
    assert "周期 / 区间重复任务" in JS
    assert "每周一早上十点完成作业" in JS


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_recurring_parse_and_batch_save_in_vm():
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
}, navigator: {}, location: { href: '' }, setTimeout: () => 1, clearTimeout() {} };
vm.createContext(sandbox);
vm.runInContext(js.replace(/\}\)\(\);\s*$/, "window.__t = { ruleParseRecurringTasks, ruleParseTasksText, aiParseTaskText, state }; })();"), sandbox);
const T = windowObj.__t;
function assert(c, m) { if (!c) throw new Error(m); }

const now = new Date(2026, 11, 5, 9, 0); // 2026-12-05 09:00 周六

// 1. 用户原句：中文数字起日 + 阿拉伯数字止日 + 跨年 + 每周一 + 早上十点
const r1 = T.ruleParseRecurringTasks('十二月十日到1月十日，每周的星期一，早上十点完成作业', now);
assert(r1 && r1.drafts.length === 4, '十二月十日到1月十日应展开 4 个周一');
const wantDates = ['2026-12-14', '2026-12-21', '2026-12-28', '2027-01-04'];
assert(r1.drafts.every((d, i) => d.deadline === wantDates[i] + ' 11:00' && d.start === '10:00' && d.end === '11:00'), '四个周一日期与时间必须精确');
assert(r1.drafts[0].title === '完成作业', '标题应为「完成作业」，实际：' + r1.drafts[0].title);

// 2. 多星期 + 中文时长 + 晚上语境
const r2 = T.ruleParseRecurringTasks('12月10日到1月10日 每周一、三、五 晚上7点背单词 40分钟', now);
assert(r2 && r2.ruleLabel === '周一、周三、周五' && r2.drafts.length === 13, '周一三五应 13 次');
assert(r2.drafts[0].title === '背单词' && r2.drafts[0].start === '19:00' && r2.drafts[0].end === '19:40', '晚上7点 40分钟应为 19:00-19:40');

// 3. 工作日 / 周一到周五 / 每天 / 隔天 / 纯晚自习标题 / 省略「周」日期起止
const r3 = T.ruleParseRecurringTasks('从1月5号到1月25号 工作日 早上8点半 晨读半小时', now);
assert(r3.drafts.length === 15 && r3.drafts.every(d => d.start === '08:30' && d.end === '09:00'), '工作日每天数与 8:30 晨读半小时应正确');
const r4 = T.ruleParseRecurringTasks('12月10日至1月10日 周一到周五 19:00-20:00 晚自习', now);
assert(r4.drafts.length === 22 && r4.drafts[0].title === '晚自习', '晚自习标题应保留');
const r5 = T.ruleParseRecurringTasks('1月5日到2月5日 隔天 下午三点 刷题1小时', now);
assert(r5.drafts.length === 16 && r5.drafts[1].deadline.slice(0,10) === '2027-01-07', '隔天应从1月5日起每两天一次');
const r6 = T.ruleParseRecurringTasks('12月15日起每周一早上十点交作业', now);
assert(r6.drafts[0].title === '交作业' && r6.defaultEndNote.indexOf('4 周') >= 0, '未给结束日默认 4 周且标题无「起」残留');

// 4. 非周期中文日期普通任务不回归
const s1 = T.ruleParseTasksText('十二月十日早上十点交英语作文', now);
assert(s1.length === 1 && s1[0].deadline === '2026-12-10 11:00' && s1[0].title === '交英语作文', '非周期中文日期任务解析应正确');

// 5. aiParseTaskText 走本地精确周期展开；模拟 nl-parse 保存跳过撞课日期（按真实当前时间动态取未来 14 天）
const realNow = new Date();
function fmtMD(d) { return (d.getMonth() + 1) + '月' + d.getDate() + '日'; }
const sDay = new Date(realNow.getFullYear(), realNow.getMonth(), realNow.getDate() + 1); // 明天
const eDay = new Date(realNow.getFullYear(), realNow.getMonth(), realNow.getDate() + 14); // 14 天后
const firstHit = new Date(realNow.getFullYear(), realNow.getMonth(), realNow.getDate() + 3); // 3 天后的日期用于定每周重复星期
const wdCn = '日一二三四五六'[firstHit.getDay()];
const rangeTxt = fmtMD(sDay) + '到' + fmtMD(eDay);
const inputTxt = rangeTxt + ' 每周' + wdCn + ' 早上十点做作业';
const rDyn = T.ruleParseRecurringTasks(inputTxt, realNow);
assert(rDyn && rDyn.drafts.length >= 2, '未来 14 天周期应至少 2 次，实际 ' + (rDyn && rDyn.drafts.length));
storage.shixi_semesters_v1 = JSON.stringify({ currentId: 's1', list: [{ id: 's1', name: '秋', startDate: '2026-09-07' }] });
// 给第一个匹配日期放一节同时间课程，让它被跳过，其余保存
const hit0 = rDyn.drafts[0].deadline.slice(0, 10);
storage.shixi_courses_v1 = JSON.stringify([]);
// 只在第一次日期放一条同时间的一次性已有任务 → 应只跳过这一天，其余周正常保存
storage.shixi_tasks_v1 = JSON.stringify([{ id: 99, title: '临时安排', start: '10:00', end: '11:00', deadline: hit0 + ' 11:00', minutes: 60, status: 'todo', priority: 'medium', subject: '其他', kind: 'homework' }]);

T.aiParseTaskText(inputTxt).then(function (res) {
  assert(res.ok && res.recurring === true && res.drafts.length === rDyn.drafts.length, 'aiParseTaskText 应返回 recurring 且与本地展开一致');
  el('cal-nl').value = inputTxt;
  const attrs = { 'data-action': 'nl-parse', 'data-target': 'cal-nl' };
  const elMock = { getAttribute(k) { return attrs[k] || null; }, disabled: false, textContent: '' };
  return new Promise(function (resolve) {
    (listeners.click || []).forEach(fn => fn({ target: { closest(sel) { return sel === '[data-action]' ? elMock : null; } } }));
    setTimeout(function () {
      try {
        const saved = JSON.parse(storage.shixi_tasks_v1);
            const added = saved.filter(t => t.title === '做作业');
            assert(added.length === res.drafts.length - 1, '第一天撞已有安排应跳过，其余全部保存；预期 ' + (res.drafts.length - 1) + ' 实得 ' + added.length);
            assert(!added.some(t => t.deadline.slice(0, 10) === hit0), '冲突日期不应添加新任务');
            assert(added.every(t => t.start === '10:00' && t.end === '11:00'), '保存时间应一致');
        const mh = el('modalHost').innerHTML;
        assert(mh.includes('已添加 ' + (res.drafts.length - 1) + ' 次周期任务') && mh.includes('跳过'), '结果弹窗应展示已加次数与跳过明细');
        console.log('RECUR_OK');
      } catch (e) { console.error(e); process.exit(1); }
    }, 150);
  });
}).catch(function (e) { console.error(e); process.exit(1); });
"""
    proc = subprocess.run(["node", "-e", script, str(ROOT / "mobile" / "app.js")], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and "RECUR_OK" in proc.stdout, f"{proc.stdout}\n{proc.stderr}"
