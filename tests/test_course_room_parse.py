"""课程教室抓取回归测试：本地规则表格映射、多种教室写法、粘连切分、AI 中文字段兼容与重复导入回填教室。"""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_course_prompt_emphasizes_room():
    js = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")
    assert "room：上课教室（务必认真提取！" in js


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_room_extraction_and_backfill_in_vm():
    script = r"""
const fs = require('fs'), vm = require('vm');
const js = fs.readFileSync(process.argv[1], 'utf8');
const store = {};
const document = { documentElement:{scrollTop:0}, addEventListener(){}, getElementById(){ return { innerHTML:'' }; }, querySelector(){ return null; }, querySelectorAll(){ return []; }, body:{appendChild(){},removeChild(){}}, createElement(){ return {style:{}}; } };
const windowObj = { addEventListener(){}, scrollTo(){}, getSelection(){ return { removeAllRanges(){} }; } };
const sandbox = { window: windowObj, document, DOMParser: undefined, console, localStorage:{getItem:k=>store[k]||null,setItem:(k,v)=>store[k]=String(v),removeItem:k=>delete store[k]}, navigator:{}, location:{href:''}, setTimeout:()=>0, clearTimeout(){} };
vm.createContext(sandbox);
vm.runInContext(js.replace(/\}\)\(\);\s*$/, "window.__t = { ruleParseCourses, stripHtmlToText, timetablePeriods, loadTimetable, normalizeCourse, normalizeCourses, courseGridHtml, state }; })();"), sandbox);
const t = windowObj.__t;
const pt = t.timetablePeriods(t.loadTimetable());
function assert(c, m) { if (!c) throw new Error(m); }

// 1. 纯「第N-M节」无 HH:MM 的 HTML 表格（stripHtmlToText 后的管道行）必须映射到对应星期并带出教室
const html = '<table><tr><th>节次</th><th>周一</th><th>周三</th></tr>' +
  '<tr><td>第1-2节</td><td>高等数学<br>教A-201<br>1-16周</td><td>大学英语 B203 1-8周</td></tr>' +
  '<tr><td>第3-4节</td><td>线性代数 理A-302 1-16周</td><td>体育 操场 1-16周</td></tr></table>';
const txt = t.stripHtmlToText(html);
const fromHtml = t.ruleParseCourses(txt, pt);
assert(fromHtml.length === 4, 'HTML 表格应解析出 4 节课，实际 ' + fromHtml.length);
const mon1 = fromHtml.find(c => c.day === 1 && c.start === '08:00');
const wed1 = fromHtml.find(c => c.day === 3 && c.start === '08:00');
assert(mon1 && mon1.name === '高等数学' && mon1.room === '教A-201', '周一第1-2节应识别教室教A-201');
assert(wed1 && wed1.name === '大学英语' && wed1.room === 'B203', '周三第1-2节应识别教室B203');
assert(fromHtml.every(c => c.room), '表格里给了教室的每一节课都不应漏教室');

// 2. 各种常见教室写法（空格、粘连、括号、中文前缀、纯数字、线上）
const cases = [
  ['周一 第1-2节 高等数学（1-16周） 教A-201', '高等数学', '教A-201'],
  ['周一 第1-2节 高等数学教A-201 1-16周', '高等数学', '教A-201'],
  ['周一 第1-2节 大学英语B203 1-8周', '大学英语', 'B203'],
  ['周一 第1-2节 高等数学 301 1-16周', '高等数学', '301'],
  ['周一 第1-2节 高等数学 线上 1-16周', '高等数学', '线上'],
  ['周一 第1-2节 高等数学 教A-201(1-16周)', '高等数学', '教A-201'],
  ['周一 第1-2节 高等数学 教室：教A-305 1-16周', '高等数学', '教A-305']
];
cases.forEach(function (row) {
  const r = t.ruleParseCourses(row[0], pt);
  assert(r.length === 1 && r[0].name === row[1] && r[0].room === row[2], '解析不符合预期：' + row[0] + ' => ' + JSON.stringify(r));
});

// 3. AI 返回中文字段或数组教室时兼容
const aiC = t.normalizeCourse({ name: '高数', day: 1, start: '08:00', end: '09:40', '教室': ['教A-201'] }, pt);
assert(aiC && aiC.room === '教A-201', '中文字段「教室」与数组值应兼容');

// 4. 重复导入时旧无教室记录被新教室回填，且不重复、不覆盖已有教室
const merged = t.normalizeCourses([
  { semesterId: 's1', name: '高等数学', day: 1, start: '08:00', end: '09:40', room: '', weeks: '1-16周' },
  { semesterId: 's1', name: '高等数学', day: 1, start: '08:00', end: '09:40', room: '教A-201', weeks: '1-16周' },
  { semesterId: 's1', name: '高等数学', day: 1, start: '08:00', end: '09:40', room: '别处999', weeks: '1-16周' }
], pt);
assert(merged.length === 1 && merged[0].room === '教A-201', '重复导入应回填缺失教室且不覆盖已填教室');

// 5. 教师字段提取与回填、课表区块完整显示三项内容且行高自适应
const rT1 = t.ruleParseCourses('周一 第1-2节 高等数学 教A-201 1-16周 张三', pt);
assert(rT1[0] && rT1[0].teacher === '张三', '尾部姓名「张三」应提取为 teacher');
const rT2 = t.ruleParseCourses('周一 第1-2节 高等数学 教A-201 教师：李建国 1-16周', pt);
assert(rT2[0] && rT2[0].teacher === '李建国', '带「教师：」标签的老师姓名应提取');
const rT3 = t.ruleParseCourses('周一 第1-2节 大学英语 B203 王老师 1-8周', pt);
assert(rT3[0] && rT3[0].teacher === '王老师', '带「老师」后缀的老师应提取');
const aiT = t.normalizeCourse({ name: '高数', day: 1, start: '08:00', end: '09:40', '教师': '王五' }, pt);
assert(aiT && aiT.teacher === '王五', 'AI 中文字段「教师」应兼容');
const mT = t.normalizeCourses([
  { semesterId: 's1', name: '高数', day: 1, start: '08:00', end: '09:40', room: '教A-201', teacher: '', weeks: '1-16周' },
  { semesterId: 's1', name: '高数', day: 1, start: '08:00', end: '09:40', room: '教A-201', teacher: '张三', weeks: '1-16周' }
], pt);
assert(mT.length === 1 && mT[0].teacher === '张三', '重复导入应回填缺失的老师姓名');

const gridHtml = t.courseGridHtml([
  { name: '高等数学（双语精品课）', day: 1, start: '10:00', end: '10:45', room: '综合教学实验楼A-201', teacher: '欧阳建国' }
], null, '', new Date(2026, 11, 29, 7, 0), pt);
assert(gridHtml.includes('<strong>高等数学（双语精品课）</strong>') && gridHtml.includes('综合教学实验楼A-201') && gridHtml.includes('欧阳建国'), '课名、教室、老师三项都应出现在区块 HTML 中');
const rowMatch = /style="--cg-row:(\d+)px"/.exec(gridHtml);
assert(rowMatch && parseInt(rowMatch[1], 10) > 72, '长文本应自动调大 --cg-row 行高，实际 ' + (rowMatch && rowMatch[1]));

// 6. 更多教师格式：复姓、带职称括号、主讲标签、生僻姓、名字含空格、李老师；以及无教师不误判
const tCases = [
  ['周一 第1-2节 高等数学 教A-201 欧阳建国 1-16周', '欧阳建国'],
  ['周一 第1-2节 高等数学 教A-201 张三（教授） 1-16周', '张三'],
  ['周一 第1-2节 高等数学 教A-201 张三(讲师) 1-16周', '张三'],
  ['周一 第1-2节 高等数学 教A-201 主讲：欧阳明 1-16周', '欧阳明'],
  ['周一 第1-2节 高等数学 教A-201 1-16周 倪晓东', '倪晓东'],
  ['周一 第1-2节 高等数学 教A-201 1-16周 李 明', '李明'],
  ['周一 第1-2节 大学英语 李老师 B203 1-8周', '李老师']
];
tCases.forEach(function (r0) {
  const rr = t.ruleParseCourses(r0[0], pt);
  assert(rr.length === 1 && rr[0].teacher === r0[1], '教师提取失败：' + r0[0] + ' => ' + JSON.stringify(rr));
});
['周一 第3-4节 体育 操场 1-16周', '周一 第3-4节 线性代数 理A-302 1-16周', '周一 第3-4节 物理实验 实验楼B302 1-16周'].forEach(function (s0) {
  const rr = t.ruleParseCourses(s0, pt);
  assert(rr.length === 1 && !rr[0].teacher, '无教师课程不应误判出教师：' + s0 + ' => ' + JSON.stringify(rr));
});

console.log('ROOM_OK');
"""
    proc = subprocess.run(["node", "-e", script, str(ROOT / "mobile" / "app.js")], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and "ROOM_OK" in proc.stdout, f"{proc.stdout}\n{proc.stderr}"

def test_course_block_css_no_ellipsis_or_clamp():
    css = (ROOT / "mobile" / "app.css").read_text(encoding="utf-8")
    tail = css[css.index("/* 课表区块完整显示课名、教室、老师"):]
    assert "-webkit-line-clamp:unset" in tail and "text-overflow:clip" in tail and "white-space:normal" in tail and ".cg-teacher{" in tail
