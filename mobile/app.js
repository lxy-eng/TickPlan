/* TickPlan Android 移动版 · 离线逻辑与 AI 桥接
 * 数据保存在本机 localStorage；AI 请求经 AndroidBridge.postJson 发出，避开 WebView CORS。
 * 未配置 Key 或调用失败时自动降级为本地规则排程与规则解析，不引入任何外部依赖。
 */
(function () {
  'use strict';

  // ------------------------------------------------------------------ 常量
  var SUBJECTS = ['高等数学', '大学英语', '程序设计', '专业课', '通识课', '考试冲刺', '其他'];
  var KINDS = ['homework', 'review', 'preview', 'reading', 'project', 'exam'];
  var KIND_LABELS = { homework: '作业', review: '复习', preview: '预习', reading: '阅读', project: '项目', exam: '考试' };
  var PRIORITIES = ['high', 'medium', 'low'];
  var PRIORITY_LABELS = { high: '高', medium: '中', low: '低' };
  var PRIORITY_WEIGHT = { high: 2, medium: 1.5, low: 1 };
  var STATUS_LABELS = { todo: '待开始', doing: '进行中', done: '已完成' };
  var WEEKDAYS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
  var KEYS = { tasks: 'shixi_tasks_v1', slots: 'shixi_slots_v1', plan: 'shixi_plan_v1', settings: 'shixi_settings_v1', courses: 'shixi_courses_v1', prefs: 'shixi_prefs_v1', semesters: 'shixi_semesters_v1', timetable: 'shixi_timetable_v1', courseStates: 'shixi_course_states_v1' };
  var MAX_BLOCK = 50, BREAK_MIN = 10, MIN_BLOCK = 10, HORIZON_DAYS = 7;
  var DEFAULT_STUDY = 50, DEFAULT_REST = 10;
  // 排程节奏：每学习 study 分钟 → 休息 rest 分钟（学习 10–120、休息 0–60，按 5 取整）
  function normalizeRhythm(study, rest) {
    function one(v, def, lo, hi) {
      var n = Number(v);
      if (!isFinite(n)) n = def;
      n = Math.round(n / 5) * 5;
      return Math.max(lo, Math.min(hi, n));
    }
    return { study: one(study, DEFAULT_STUDY, 10, 120), rest: one(rest, DEFAULT_REST, 0, 60) };
  }
  // 计划时间段包含休息：按「学习 study → 休息 rest」交替，最多能排多少分钟学习块（与 core.period_study_capacity 一致）
  function periodStudyCapacity(startMin, endMin, studyMin, restMin) {
    var rhythm = normalizeRhythm(studyMin, restMin);
    if (startMin == null || endMin == null || endMin <= startMin) return 0;
    var cursor = startMin, total = 0;
    while (cursor + MIN_BLOCK <= endMin) {
      var room = Math.min(rhythm.study, endMin - cursor);
      if (room < MIN_BLOCK) break;
      total += room;
      cursor += room;
      if (cursor + rhythm.rest + MIN_BLOCK <= endMin) cursor += rhythm.rest;
      else break;
    }
    return total;
  }
  // 任务需要排入的学习总时长：带 start/end 时按时间段（含休息）的节奏容量计算，否则用 minutes
  function taskStudyTarget(t, studyMin, restMin, busy) {
    t = t || {};
    var ps = minuteOf(t.start), pe = minuteOf(t.end);
    if (ps != null && pe != null && pe > ps) {
      // 时间段里若撞上固定课程，课程占用时间不能用来学习；扣掉后按各空闲区间分别算容量
      var total = 0;
      subtractBusyIntervals(ps, pe, busy).forEach(function (seg) {
        total += periodStudyCapacity(seg[0], seg[1], studyMin, restMin);
      });
      return total;
    }
    return Math.max(0, parseInt(t.minutes, 10) || 0);
  }


  function loadPrefs() {
    var raw = readStore(KEYS.prefs, null) || {};
    return normalizeRhythm(raw.studyMinutes, raw.restMinutes);
  }
  function savePrefs(study, rest) {
    var p = normalizeRhythm(study, rest);
    writeStore(KEYS.prefs, { studyMinutes: p.study, restMinutes: p.rest });
    return p;
  }
  function planPrompt(study, rest) {
    return '你是「TickPlan」学习日程规划助手。请把未完成的学习任务安排进未来几天的可支配时段，并严格输出 JSON。\n\n' +
      '硬性规则：\n' +
      '1. 只能使用给定的 task_id；每个 block 必须完全落在某一天某个可支配时段窗口内（start ≥ 窗口开始，end ≤ 窗口结束），且不得与 courses 里的任何固定课程时间重叠；如果任务带有 start/end（用户给该任务指定的计划时间段），则必须落在它截止日期的 start–end 之内并同时避开课程；\n' +
      '2. 本次排程节奏（用户设置）：学习时长 ' + study + ' 分钟 / 休息时长 ' + rest + ' 分钟。单个 block 时长以 ' + study + ' 分钟为准、不超过 ' + study + ' 分钟（任务剩余或尾段不足时可更短，但不少于 10 分钟）；同一任务的相邻 block 之间留 ' + rest + ' 分钟休息；带 start/end 的时间段**包含休息**，按「学习 ' + study + ' 分钟 → 休息 ' + rest + ' 分钟」自动交替切分（最后一段可不足 ' + study + ' 分钟），不要把休息时间排成 block；\n' +
      '3. 所有 block 之间不得重叠；同一任务所有 block 的分钟数（学习时长）之和不得超过它的 target_study_minutes（没有该字段时用 minutes）；带 start/end 时 minutes 是整段时长（含休息），不能当作学习总时长；\n' +
      '4. 尽量在截止时间 deadline 之前完成；优先安排高优先级（high）和截止更近的任务；不要把所有任务堆在同一天，尽量均匀分布；\n' +
      '5. 已过截止时间或窗口不足的任务不要硬塞，放进 notes 说明；\n' +
      '6. reason 不超过 30 字，说清为什么排在这个位置（例如“截止明天 22:00，先做第一段”）；summary 不超过 60 字，总结排程思路与提醒；\n' +
      '7. courses 是用户该学期的固定课程（date / start / end / name）：任何学习 block 都不得与课程时间重叠；撞课时挪到其他空闲时段或缩短 / 放弃该块，并在 notes 说明。\n\n' +
      '只输出一个 JSON 对象，不要 Markdown 或解释：\n' +
      '{"summary":"排程思路","notes":"提醒或未排入说明，可空","blocks":[{"task_id":1,"date":"YYYY-MM-DD","start":"HH:MM","end":"HH:MM","reason":"原因"}]}';
  }
  var TASK_TEXT_PROMPT =     '你是「TickPlan」学习日程助手的任务录入助手。请从用户的一句话里提取三样东西：日期、时间段、内容（也就是任务标题），并严格输出 JSON。\n' +
    '\n' +
    '用户可能用任何口语、缩写、省略、倒装、方言、英文词、课程简称，甚至只说几个词。你是自然语言理解器，不是模板匹配器：按语义和常识理解，不要限定用户必须用什么句式，也不要要求句子里出现某些关键词（如「到」「开始」「点前」等）——意思到了就算数。\n' +
    '\n' +
    '怎么拆任务（以「时间段」为单位，不按任务内容拆分）：\n' +
    '- 凡是用户在说「什么时候做、做到什么时候、哪一段时间用来做什么」（不论什么说法），就是一个时间段，就输出一条任务；同一个时间段里说了几件事、几个动作，必须合并成同一条任务，绝不要按事情拆开；\n' +
    '- 同一件事说了几个时间段，就按时间段拆成几条任务，每条只带自己那个时间段；\n' +
    '- 整句话没有表达任何时间段（只在说截止日期或截止时刻）时，只输出一条任务，把所有内容概括进这一条，绝不按「几件事」拆分；若提到多个截止时间，deadline 取最早的那个；\n' +
    '- 没带时间的短句（如「大概 40 分钟」「还有背单词」）并入相邻的时间段任务，不要单独成条；\n' +
    '- 只给一个时刻的说法（如「上午十点」「周五下午两点」）按语义判断：如果听起来是在说某段时间的开始，就当成时间段，结束时刻按上下文或明说的时长补出（没说明就按 60 分钟）；如果听起来是在说截止或提交的时间点，就填 deadline，start/end 为 null；拿不准时优先当成时间段。\n' +
    '- 整句话可能是一整周或多天的安排，按天连续写（如「12月26日周六，8:00–12:00 …、14:00–17:00 …；12月27日周日，…」或「今天…，明天…」）。每个时间段继承它前面最近的日期（以及最近的上午 / 下午 / 晚上语境），直到出现新的日期；「今天 / 明天 / 后天 / 大后天 / 周X / 下周X / 12月X日」都是日期，一律按当前时间 now 换算成具体日期（今天 = now 当天，明天 = now + 1 天，后天 = now + 2 天……），deadline 必须输出换算后的 YYYY-MM-DD，绝不能原样输出「今天」「明天」；\n' +
    '- 时间段可以用「到、至、-、–、—、~」连接（如 19:30–23:00、8:00–12:00、7:00–8:40），按 24 小时制解析；一天有几个时间段就输出几条任务、有几天就按天分别输出，一条都不能少，也不要把不同时间段合并；时间段之外的内容（如「Linux第3–5章」「Java选择题50道和判断题50道记忆第一遍」）原样保留为该时间段的 title。\n' +
    '\n' +
    '每条任务的字段要求：\n' +
    '- title：2–40 字（尽量 6–20 字），就是「内容」——用户要做的事情本身；同一时间段有多件事时用「、」连接并精炼到 40 字内，不要丢掉主要动作；必须去掉口语填充词（大概、左右、然后、还有等）、时间词（今天/明天/下午/三点/2-4点/半小时/1.5小时…）与标点；\n' +
    '- subject：只能是 高等数学、大学英语、程序设计、专业课、通识课、考试冲刺、其他 之一；\n' +
    '- kind：只能是 homework、review、preview、reading、project、exam 之一；\n' +
    '- priority：只能是 high、medium、low 之一；出现“急/尽快/重要/今天就要”用 high；“不急/随便”用 low；\n' +
    '- minutes：10–480 的整数，按 5 取整；有时间段时等于该时间段的长度（end − start）；没有时间段时按明说的时长，未说明按 60 估；\n' +
    '- deadline：格式 YYYY-MM-DD HH:MM，就是「日期」加截止时刻，按当前时间 now 与用户话里的日期推算；有时间段时取该时间段的结束时刻；没有时间段时按截止词推算：只说到时刻就用该时刻，只说到日期用当天 22:00，没提到日期时今天 22:00 未到用今天 22:00，否则用明天 22:00；\n' +
    '- start / end（格式 HH:MM）：有时间段时必须填（end > start）；没有时间段时填 null。\n' +
    '- 周期 / 区间重复任务（如「12月10日到1月10日，每周一早上十点完成作业」「1月5日到1月20日每天背英语 30 分钟」）：按规则展开成每个具体日期一条任务，每条的 deadline 为当天 end（或截止时刻），start / end 填当天时间段；日期全部换算成 YYYY-MM-DD，范围可达整月或跨月，逐条列全（单条任务别漏，也别把整段周期塞进同一天）；\n' +
    '\n' +
    '只输出 JSON 对象，不要 Markdown 或解释：\n' +
    '{"tasks":[{"title":"...","subject":"...","kind":"homework","priority":"medium","minutes":120,"deadline":"YYYY-MM-DD HH:MM","start":"HH:MM 或 null","end":"HH:MM 或 null"}]}';

  var BREAKDOWN_SYSTEM_PROMPT = '你是「TickPlan」学习任务拆解助手。请把一条学习任务拆成 3–5 个按顺序执行的子任务，并严格输出 JSON。\n\n' +
    '要求：\n' +
    '- 每个子任务标题 4–30 字，以动词开头，具体可执行；子任务之间按执行顺序排列；\n' +
    '- minutes 为 10–240 的整数；所有子任务 minutes 之和不超过该任务的总预计用时；\n' +
    '- 不要编造任务里没有的信息；不要输出 Markdown、解释或额外字段。\n\n' +
    '只输出 JSON 对象：{"subtasks":[{"title":"子任务标题","minutes":30}]}';
  // 模板拆解比例（与桌面端 core.py 保持一致，按任务类型给出 3 个子任务）
  var BREAKDOWN_RATIOS = {
    homework: [['读懂题目与要求', 0.15], ['完成主体部分', 0.60], ['检查、订正并提交', 0.25]],
    review: [['梳理知识点框架', 0.30], ['做例题与配套练习', 0.45], ['整理错题与疑点', 0.25]],
    preview: [['通读教材并标出重点', 0.50], ['列出疑问清单', 0.30], ['试做课后基础题', 0.20]],
    reading: [['通读并划出重点', 0.45], ['整理笔记与摘要', 0.35], ['回顾要点并写出问题', 0.20]],
    project: [['拆分需求并收集资料', 0.25], ['完成主体实现', 0.50], ['测试、整理与提交', 0.25]],
    exam: [['过一遍知识清单', 0.35], ['做一套模拟题', 0.45], ['复盘错题与易忘点', 0.20]]
  };

  // ------------------------------------------------------------------ 状态
  var VERSION = '1.0.0';
  var MAX_TEXT_TASKS = 40;
  var state = {
    page: 'home',
    horizon: 7,
    drafts: [],
    breakdown: null,
    bdForm: null,
    showAddForm: false,
    slotsOpen: false,
    busy: '',
    calYear: 0,
    calMonth: 0,
    calDay: '',
    coursePreview: null,
    courseBusy: '',
    courseUrl: '',
    courseText: '',
    courseInputLabel: '',
    timetableDraft: null,
    courseTimetableOpen: false,
    timetableErrors: [],
    courseWeek: null,
    taskForm: null,
    planOpen: false
  };
  var view = null, toastHost = null, modalHost = null, pendingReqs = {}, reqSeq = 0;

  // ------------------------------------------------------------------ 小工具
  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }
  function pad(n) { return n < 10 ? '0' + n : '' + n; }
  function nowDT() { var d = new Date(); d.setSeconds(0, 0); return d; }
  function fmtDT(d) {
    return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  }
  function parseDT(s) {
    var m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/.exec(String(s == null ? '' : s));
    if (!m) return null;
    return new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], 0, 0);
  }
  function dateKey(d) { return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()); }
  function addDays(d, n) { return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n); }
  function weekdayIndex(d) { return (d.getDay() + 6) % 7; }
  function minuteOf(s) {
    var m = /^\s*(\d{1,2}):(\d{2})\s*$/.exec(String(s == null ? '' : s));
    if (!m) return null;
    var h = parseInt(m[1], 10), mi = parseInt(m[2], 10);
    if (h === 24 && mi === 0) return 1440;
    if (h < 0 || h > 23 || mi < 0 || mi > 59) return null;
    return h * 60 + mi;
  }
  function clockText(mins) { mins = Math.max(0, Math.min(1440, Math.round(mins))); return pad(Math.floor(mins / 60)) + ':' + pad(mins % 60); }
  function at(day, minute) { return new Date(day.getFullYear(), day.getMonth(), day.getDate(), 0, 0, 0, 0).getTime() + minute * 60000; }
  function atDate(day, minute) { return new Date(at(day, minute)); }
  function truncate(text, limit) {
    var t = String(text == null ? '' : text).replace(/\s+/g, ' ').trim();
    if (limit <= 0) return '';
    if (t.length <= limit) return t;
    return t.slice(0, limit - 1).replace(/[，。；、,.; ]+$/, '') + '…';
  }
  function fmtMin(minutes) {
    var total = parseInt(minutes, 10) || 0;
    if (total < 60) return total + ' 分钟';
    var h = Math.floor(total / 60), m = total % 60;
    return m ? h + ' 小时 ' + m + ' 分钟' : h + ' 小时';
  }
  function fmtDeadline(dl) {
    if (!(dl instanceof Date) || isNaN(dl.getTime())) return '';
    var prefix = dl.getTime() < new Date().getTime() ? '已过期 ' : '';
    return prefix + (dl.getMonth() + 1) + '月' + dl.getDate() + '日 ' + pad(dl.getHours()) + ':' + pad(dl.getMinutes());
  }
  function taskTimeLabel(t, dl) {
    var s = minuteOf(t && t.start), e = minuteOf(t && t.end);
    if (s != null && e != null && e > s) return clockText(s) + '–' + clockText(e);
    return dl ? pad(dl.getHours()) + ':' + pad(dl.getMinutes()) : '';
  }
  function dayLabel(dateStr) {
    var p = String(dateStr || '').split('-');
    if (p.length !== 3) return String(dateStr || '');
    var d = new Date(parseInt(p[0], 10), parseInt(p[1], 10) - 1, parseInt(p[2], 10));
    var tag = dateKey(d) === dateKey(new Date()) ? ' · 今天' : '';
    return (d.getMonth() + 1) + '月' + d.getDate() + '日 ' + WEEKDAYS[weekdayIndex(d)] + tag;
  }
  function humanize(ms) {
    var mins = Math.floor(ms / 60000);
    if (mins >= 1440) { var dd = Math.floor(mins / 1440), r = mins % 1440; return r < 60 ? dd + ' 天' : dd + ' 天 ' + Math.floor(r / 60) + ' 小时'; }
    if (mins >= 60) { var h = Math.floor(mins / 60), m = mins % 60; return m === 0 ? h + ' 小时' : h + ' 小时 ' + m + ' 分钟'; }
    return Math.max(1, mins) + ' 分钟';
  }
  function padId(id) { var n = parseInt(id, 10) || 0; return n < 10 ? '0' + n : '' + n; }
  // 日时间轴固定 06:00–23:00（17 小时 = 1020 分钟）；月历圆环弧长按「当天任务总时长 ÷ 1020」、颜色按未完成任务的闲忙档位
  var AXIS_START = 6 * 60, AXIS_END = 23 * 60, AXIS_SPAN = AXIS_END - AXIS_START;
  var AXIS_STORE_KEY = 'shixi_study_axis_v1';
  function loadAxisWindow() {
    var raw = readStore(AXIS_STORE_KEY, null) || {};
    var s = Number(raw.s), e = Number(raw.e);
    if (!isFinite(s) || !isFinite(e) || s < 0 || e > 1440 || e - s < 30) return { s: 6 * 60, e: 23 * 60 };
    return { s: Math.round(s), e: Math.round(e) };
  }
  function setAxisWindow(s, e) {
    s = Math.max(0, Math.round(s)); e = Math.min(1440, Math.round(e));
    if (!(e > s)) { s = 6 * 60; e = 23 * 60; }
    AXIS_START = s; AXIS_END = e; AXIS_SPAN = e - s;
  }
  (function () { var w = loadAxisWindow(); setAxisWindow(w.s, w.e); })();
  var LOAD_LABELS = { free: '闲', medium: '适中', busy: '忙' };
  // 当天任务总时长占 06:00–23:00 时间轴的百分数（圆环弧长）：非零至少 1%，向上取整，封顶 100%
  function dayFillPct(minutes) {
    var total = Math.max(0, parseInt(minutes, 10) || 0);
    if (total <= 0) return 0;
    return Math.min(100, Math.max(1, Math.ceil(total * 100 / AXIS_SPAN - 1e-9)));
  }
  // 蓝弧 = 课程时长 ÷（课程 + 任务计划）总时长；红/绿弧 =（课程 + 任务计划）÷ 总时间轴
  // 调用方传入的 taskMinutes 必须是不含课程的净任务时长，否则课程会被重复计入。
  function dayOccupancy(taskMinutes, courseMinutes) {
    var task = Math.max(0, parseInt(taskMinutes, 10) || 0);
    var course = Math.max(0, parseInt(courseMinutes, 10) || 0);
    var total = task + course;
    var totalPct = dayFillPct(total);
    var coursePct = 0;
    if (total > 0 && course > 0) coursePct = Math.min(totalPct, Math.round(totalPct * course / total));
    return {
      taskMinutes: task, courseMinutes: course, totalMinutes: total,
      totalPct: totalPct, coursePct: coursePct,
      busy: (total / AXIS_SPAN) > 0.5
    };
  }

  function dayLoad(minutes) {
    var total = Math.max(0, parseInt(minutes, 10) || 0);
    if (total <= 0) return { level: 'free', pct: 0 };
    var ratio = total / AXIS_SPAN;
    return { level: ratio > 0.5 ? 'busy' : 'medium', pct: dayFillPct(total) };
  }
  function axisGeometry(s, e) {
    if (s == null || e == null || e <= s) return null;
    var a = s, b = e, dur = b - a;
    if (b <= AXIS_START) { a = AXIS_START; b = AXIS_START + Math.min(Math.max(dur, 20), AXIS_SPAN); }
    else if (a >= AXIS_END) { a = AXIS_END - Math.min(Math.max(dur, 20), AXIS_SPAN); b = AXIS_END; }
    else { a = Math.max(a, AXIS_START); b = Math.min(b, AXIS_END); }
    var top = (a - AXIS_START) / AXIS_SPAN * 100;
    var height = Math.max(1, b - a) / AXIS_SPAN * 100;
    if (top + height > 100) top = Math.max(0, 100 - height);
    return { top: top, height: height };
  }
  // 时间轴自动拉长：默认 26px/小时（移动）；块挤在一起时按相邻块起点的最小间距放大每小时高度
  var AXIS_BASE_HOUR_PX = 26, AXIS_MIN_BLOCK_GAP_PX = 22, AXIS_MAX_HOUR_PX = 150;
  function axisHourPx(geos, baseHourPx, minGapPx, maxHourPx) {
    var base = baseHourPx || AXIS_BASE_HOUR_PX, minGap = minGapPx || AXIS_MIN_BLOCK_GAP_PX, maxHour = maxHourPx || AXIS_MAX_HOUR_PX;
    var spanH = AXIS_SPAN / 60, need = spanH * base;
    var tops = [];
    (geos || []).forEach(function (g) {
      if (g && g.top >= 0 && g.top < 100) {
        var r = Math.round(g.top * 1000) / 1000;
        if (tops.indexOf(r) < 0) tops.push(r);
      }
    });
    tops.sort(function (a, b) { return a - b; });
    for (var i = 1; i < tops.length; i++) {
      var gap = tops[i] - tops[i - 1];
      if (gap > 0) need = Math.max(need, minGap * 100 / gap);
    }
    var hour = Math.ceil((need / spanH) * 2 - 1e-9) / 2;
    hour = Math.max(base, Math.min(maxHour, hour));
    return hour === Math.floor(hour) ? Math.floor(hour) : hour;
  }

  // ------------------------------------------------------------------ 存储
  function readStore(key, fallback) {
    try { var raw = localStorage.getItem(key); return raw === null ? fallback : JSON.parse(raw); } catch (e) { return fallback; }
  }
  function writeStore(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) {}
  }
  // 兼容用户填「https://host/v1」或直接粘贴完整「.../chat/completions」地址
  function chatCompletionsUrl(base) {
    var b = String(base || '').trim().replace(/\/+$/, '');
    return /\/chat\/completions$/i.test(b) ? b : b + '/chat/completions';
  }
  function getSettings() {
    var s = readStore(KEYS.settings, null) || {};
    return {
      deepseekKey: String(s.deepseekKey || ''),
      base: String(s.base || 'https://api.deepseek.com').replace(/\/+$/, ''),
      model: String(s.model || 'deepseek-chat'),
      timeoutMs: Math.max(8000, Math.min(60000, Number(s.timeoutMs) || 25000))
    };
  }
  function saveSettings(s) { writeStore(KEYS.settings, s); }
  function loadTasks() { return readStore(KEYS.tasks, []); }
  function saveTasks(list) { writeStore(KEYS.tasks, list); }
  function loadSlots() { return readStore(KEYS.slots, []); }
  function saveSlots(list) { writeStore(KEYS.slots, list); }
  function loadPlan() { return readStore(KEYS.plan, null); }
  function savePlanObj(plan) { if (plan) writeStore(KEYS.plan, plan); else { try { localStorage.removeItem(KEYS.plan); } catch (e) {} } }
  function deepseekEnabled() { var s = getSettings(); return !!(s.deepseekKey && s.base && s.model); }

  // ------------------------------------------------------------------ 旧版演示数据迁移（一次性）
  // 旧自动灌入的 16 条任务与 11 个时段；同包名升级时 localStorage 会保留这些数据，
  // 正式版首次运行自动移除它们，但保留用户自己添加的任务、时段与计划。
  var OLD_DEMO_TITLES = [
    '背 50 个四级核心词', '高数第三章习题（3.1–3.4）', '英语作文 My Campus Life',
    '操作系统作业：进程调度', '预习数据结构：树与二叉树', '英语听力精听一篇',
    '程序设计实验报告：排序算法', '预习概率论第二章', '读《人类简史》第 3 章并做笔记',
    '高数期中复习：极限与连续', '数据结构课程设计：链表通讯录', '整理线代错题本',
    '近代史纲要知识清单', '整理一周课堂笔记', '线代第二章课后题', '英语阅读两篇'
  ];
  var OLD_DEMO_SLOTS = [
    '0|19:00|21:30', '1|14:00|16:00', '1|19:00|21:30', '2|19:00|21:30',
    '3|14:00|16:00', '3|19:00|21:30', '4|19:00|21:00', '5|09:30|11:30',
    '5|14:30|17:00', '6|15:00|17:30', '6|19:00|21:00'
  ];
  var MIGRATION_FLAG = 'shixi_demo_cleanup_v1';

  function migrateLegacyDemo() {
    try { if (localStorage.getItem(MIGRATION_FLAG)) return; } catch (e) { return; }

    var tasks = loadTasks(), slots = loadSlots();
    var removedIds = {};
    var keptTasks = tasks.filter(function (task) {
      if (OLD_DEMO_TITLES.indexOf(String(task.title || '').trim()) >= 0) {
        removedIds[String(task.id)] = 1;
        return false;
      }
      return true;
    });
    var keptSlots = slots.filter(function (slot) {
      var key = String(slot.weekday) + '|' + slot.start + '|' + slot.end;
      return OLD_DEMO_SLOTS.indexOf(key) < 0;
    });

    if (keptTasks.length !== tasks.length || keptSlots.length !== slots.length) {
      saveTasks(keptTasks);
      saveSlots(keptSlots);
      var plan = loadPlan();
      if (plan) {
        plan.blocks = (plan.blocks || []).filter(function (b) { return !removedIds[String(b.taskId)]; });
        plan.warnings = (plan.warnings || []).filter(function (w) {
          var text = String(w);
          return !OLD_DEMO_TITLES.some(function (title) { return text.indexOf(title) >= 0; });
        });
        savePlanObj(plan);
      }
    }
    try { localStorage.setItem(MIGRATION_FLAG, '1'); } catch (e) {}
  }


  // ------------------------------------------------------------------ 紧急度与规则排程（离线降级）
  function urgency(task, now) {
    var dl = parseDT(task.deadline) || new Date(now.getTime() + HORIZON_DAYS * 86400000);
    var hours = (dl.getTime() - now.getTime()) / 3600000;
    hours = Math.max(-168, Math.min(720, hours));
    var weight = PRIORITY_WEIGHT[task.priority] || 1.5;
    return weight * 24 - hours;
  }

  function buildRulePlan(tasks, slots, now, horizonDays, studyMin, restMin, courses, semesterStart) {
    var rhythm = normalizeRhythm(studyMin, restMin);
    var maxBlock = rhythm.study, breakMin = rhythm.rest;
    horizonDays = Math.max(1, parseInt(horizonDays, 10) || HORIZON_DAYS);
    var today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var endDay = addDays(today, horizonDays - 1);
    var busyMap = courseBusyByDate(courses, semesterStart, today, endDay);
    var work = [];
    (tasks || []).forEach(function (t) {
      if (t.status === 'done') return;
      var dl = parseDT(t.deadline) || new Date(now.getTime() + HORIZON_DAYS * 86400000);
      // 时间段任务含休息且要避开课程：按该任务截止日扣除课程占用后的空闲时间计算学习总时长
      var total = taskStudyTarget(t, maxBlock, breakMin, busyForDate(busyMap, dl, courses, semesterStart));
      if (total <= 0) return;
      var pfx = minuteOf(t.start) != null && minuteOf(t.end) != null && minuteOf(t.end) > minuteOf(t.start);
      work.push({ task: t, total: total, remaining: total, scheduled: 0, deadline: dl, urgency: urgency(t, now), parts: 0, prefixed: pfx });
    });
    work.sort(function (a, b) {
      return (b.urgency - a.urgency) || (a.deadline.getTime() - b.deadline.getTime()) || ((a.task.id || 0) - (b.task.id || 0));
    });

    var byWeekday = {};
    (slots || []).forEach(function (s) {
      var wd = parseInt(s.weekday, 10);
      var st = minuteOf(s.start), en = minuteOf(s.end);
      if (!(wd >= 0 && wd <= 6) || st === null || en === null || en - st < 20) return;
      (byWeekday[wd] = byWeekday[wd] || []).push([st, en]);
    });
    Object.keys(byWeekday).forEach(function (k) { byWeekday[k].sort(function (a, b) { return a[0] - b[0]; }); });

    var blocks = [], warnings = [];
    var todayMinute = now.getHours() * 60 + now.getMinutes();
    var todayKey = dateKey(today);
    var day = new Date(today.getTime());
    while (day.getTime() <= endDay.getTime() && work.some(function (w) { return w.remaining > 0; })) {
      var dayKey = dateKey(day);
      var busyToday = busyForDate(busyMap, day, courses, semesterStart);
      // 用户给任务说了具体时间段（如“下午 3 点到 5 点”）：先在它的时间段里排，并避开当天课程
      work.forEach(function (w) {
        if (w.remaining <= 0 || !w.task.start || !w.task.end) return;
        var dlDay = dateKey(w.deadline);
        if (dlDay !== dayKey) return;
        var ps = minuteOf(w.task.start), pe = minuteOf(w.task.end);
        if (ps == null || pe == null || pe <= ps) return;
        subtractBusyIntervals(ps, pe, busyToday).forEach(function (seg) {
          var segEnd = seg[1];
          var cursor2 = seg[0];
          if (dayKey === todayKey) cursor2 = Math.max(cursor2, Math.ceil(todayMinute / 5) * 5);
          while (cursor2 + MIN_BLOCK <= segEnd && w.remaining > 0) {
            var room2 = Math.min(maxBlock, w.remaining, segEnd - cursor2);
            if (room2 < MIN_BLOCK) break;
            if (room2 >= 15) room2 = Math.floor(room2 / 5) * 5;
            w.parts += 1;
            blocks.push({
              taskId: w.task.id, title: w.task.title, subject: w.task.subject, kind: w.task.kind || 'homework',
              priority: w.task.priority || 'medium', date: dayKey, start: clockText(cursor2), end: clockText(cursor2 + room2),
              minutes: room2, reason: '按你指定的时间段 ' + clockText(ps) + '–' + clockText(pe)
            });
            w.remaining -= room2; w.scheduled += room2; cursor2 += room2;
            if (cursor2 + breakMin + MIN_BLOCK <= segEnd) cursor2 += breakMin;
            else if (w.remaining > 0) break;
          }
        });
      });
      var ranges = byWeekday[weekdayIndex(day)] || [];
      for (var ri = 0; ri < ranges.length; ri++) {
        var slotStart = ranges[ri][0], slotEnd = ranges[ri][1];
        subtractBusyIntervals(slotStart, slotEnd, busyToday).forEach(function (seg) {
          var segEnd = seg[1];
          var cursor = seg[0];
          if (dateKey(day) === todayKey) cursor = Math.max(cursor, Math.ceil(todayMinute / 5) * 5);
          while (cursor + MIN_BLOCK <= segEnd) {
            var nowMs = at(day, cursor);
            var chosen = null;
            for (var wi = 0; wi < work.length; wi++) {
              var w = work[wi];
              if (w.remaining <= 0 || w.prefixed) continue;
              var room = Math.min(segEnd - cursor, maxBlock, w.remaining);
              var dlRoom = Math.floor((w.deadline.getTime() - nowMs) / 60000);
              room = Math.min(room, dlRoom);
              if (room >= MIN_BLOCK) { chosen = { w: w, room: room }; break; }
            }
            if (!chosen) break;
            var cw = chosen.w, croom = chosen.room;
            if (croom >= 15) croom = Math.floor(croom / 5) * 5;
            cw.parts += 1;
            var bits = ['截止还有 ' + humanize(cw.deadline.getTime() - nowMs), (PRIORITY_LABELS[cw.task.priority] || '中') + '优先级'];
            if (cw.total > maxBlock) bits.push('第 ' + cw.parts + ' 段');
            blocks.push({
              taskId: cw.task.id, title: cw.task.title, subject: cw.task.subject, kind: cw.task.kind || 'homework',
              priority: cw.task.priority || 'medium', date: dateKey(day), start: clockText(cursor), end: clockText(cursor + croom),
              minutes: croom, reason: bits.join('；')
            });
            cw.remaining -= croom;
            cw.scheduled += croom;
            cursor += croom;
            if (cursor + breakMin + MIN_BLOCK <= segEnd) cursor += breakMin;
            else if (cw.remaining > 0) break;
          }
        });
      }
      day = addDays(day, 1);
    }

    var endBoundary = at(endDay, 1440);
    work.forEach(function (w) {
      if (w.remaining <= 0) return;
      var title = w.task.title || '';
      if (w.deadline.getTime() <= now.getTime()) {
        warnings.push('「' + title + '」已过截止时间，未排入计划；请先处理或调整截止时间。');
      } else if (w.deadline.getTime() <= endBoundary) {
        warnings.push('「' + title + '」在截止前还有 ' + w.remaining + ' 分钟排不进去，可增加可支配时段或降低预计用时。');
      } else {
        warnings.push('「' + title + '」还有 ' + w.remaining + ' 分钟超出本周期（' + horizonDays + ' 天）范围，未排入。');
      }
    });
    if (!blocks.length && !warnings.length) {
      warnings.push(Object.keys(byWeekday).length ? '当前没有需要排程的未完成任务。' : '还没有可支配时段：先在下方添加每周可用的学习时间，再生成计划。');
    }
    blocks.sort(function (a, b) { return a.date === b.date ? (a.start < b.start ? -1 : 1) : (a.date < b.date ? -1 : 1); });
    var scheduledMinutes = blocks.reduce(function (n, b) { return n + b.minutes; }, 0);
    return {
      mode: 'rule', horizonDays: horizonDays, blocks: blocks, warnings: warnings, summary: '',
      scheduledMinutes: scheduledMinutes,
      scheduledTasks: work.filter(function (w) { return w.scheduled > 0 && w.remaining <= 0; }).length,
      pendingTasks: work.filter(function (w) { return w.remaining > 0; }).length,
      studyMinutes: maxBlock, restMinutes: breakMin
    };
  }

  // ------------------------------------------------------------------ 规则口语解析（离线降级）
  var CN_DIGITS = { '零': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9 };
  function cnToInt(token) {
    var t = String(token == null ? '' : token).trim();
    if (!t) return null;
    if (/^\d+$/.test(t)) return parseInt(t, 10);
    if (CN_DIGITS.hasOwnProperty(t)) return CN_DIGITS[t];
    if (t === '十') return 10;
    if (t.length === 2) {
      if (t.charAt(0) === '十' && CN_DIGITS.hasOwnProperty(t.charAt(1))) return 10 + CN_DIGITS[t.charAt(1)];
      if (t.charAt(1) === '十' && CN_DIGITS.hasOwnProperty(t.charAt(0))) return CN_DIGITS[t.charAt(0)] * 10;
    }
    if (t.length === 3 && t.charAt(1) === '十' && CN_DIGITS.hasOwnProperty(t.charAt(0)) && CN_DIGITS.hasOwnProperty(t.charAt(2))) {
      return CN_DIGITS[t.charAt(0)] * 10 + CN_DIGITS[t.charAt(2)];
    }
    return null;
  }
  var PERIOD_DEFAULT = { '上午': 540, '早上': 540, '早晨': 540, '中午': 720, '下午': 900, '傍晚': 1080, '晚上': 1200, '夜里': 1260, '晚': 1200 };
  function ruleDeadline(text, now) {
    var day = null;
    var m = /([0-9一二两三四五六七八九十]{1,3})\s*月\s*([0-9一二两三四五六七八九十]{1,3})\s*[日号]?/.exec(text);
    if (m) {
      var mm = cnToInt(m[1]) || 0, dd = cnToInt(m[2]) || 0;
      var cand = new Date(now.getFullYear(), mm - 1, dd);
      if (cand.getMonth() === mm - 1 && cand.getDate() === dd) {
        var today0 = new Date(now.getFullYear(), now.getMonth(), now.getDate());
        if (cand.getTime() < today0.getTime() - 86400000) cand = new Date(now.getFullYear() + 1, mm - 1, dd);
        day = cand;
      }
    }
    if (!day) {
      var words = [['大后天', 3], ['后天', 2], ['明晚', 1], ['明早', 1], ['明天', 1], ['明日', 1], ['今天', 0], ['今日', 0], ['今晚', 0], ['今早', 0]];
      for (var i = 0; i < words.length; i++) {
        if (text.indexOf(words[i][0]) >= 0) { day = addDays(now, words[i][1]); break; }
      }
    }
    if (!day) {
      var wk = /(下+)?(?:周|星期|礼拜)([一二三四五六日天])/.exec(text);
      if (wk) {
        var target = wk[2] === '天' ? 6 : '一二三四五六日'.indexOf(wk[2]);
        var ahead = (target - weekdayIndex(now) + 7) % 7;
        if (wk[1]) ahead += 7;
        day = addDays(now, ahead);
      }
    }
    if (!day) {
      var ad = /(\d+)\s*天后/.exec(text);
      if (ad) day = addDays(now, parseInt(ad[1], 10));
    }
    var period = '';
    var pm = /(上午|早上|早晨|中午|下午|傍晚|晚上|夜里|晚)/.exec(text);
    if (pm) period = pm[1];
    var clock = null;
    var cm = /(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*[点时:：]\s*(半|\d{1,2}|[一二三四五六七八九十]{1,2})?/.exec(text);
    if (cm) {
      var hour = cnToInt(cm[1]) || 0, minute = 0, tail = cm[2];
      if (tail === '半') minute = 30; else if (tail) minute = cnToInt(tail) || 0;
      if (period === '下午' || period === '傍晚' || period === '晚上' || period === '夜里' || period === '晚') { if (hour < 12) hour += 12; }
      else if (period === '中午' && hour < 11) hour += 12;
      else if (period === '上午' && hour === 12) hour = 0;
      if (hour >= 0 && hour <= 23 && minute >= 0 && minute <= 59) clock = hour * 60 + minute;
    }
    if (clock === null) clock = PERIOD_DEFAULT.hasOwnProperty(period) ? PERIOD_DEFAULT[period] : 22 * 60;
    if (!day) {
      day = new Date(now.getFullYear(), now.getMonth(), now.getDate());
      if (clock <= now.getHours() * 60 + now.getMinutes()) day = addDays(day, 1);
    }
    return atDate(day, clock);
  }
  function ruleDayOf(text, now) {
    var m = /([0-9一二两三四五六七八九十]{1,3})\s*月\s*([0-9一二两三四五六七八九十]{1,3})\s*[日号]?/.exec(text);
    if (m) {
      var mm = cnToInt(m[1]) || 0, dd = cnToInt(m[2]) || 0;
      var cand = new Date(now.getFullYear(), mm - 1, dd);
      if (cand.getMonth() === mm - 1 && cand.getDate() === dd) {
        var today0 = new Date(now.getFullYear(), now.getMonth(), now.getDate());
        if (cand.getTime() < today0.getTime() - 86400000) cand = new Date(now.getFullYear() + 1, mm - 1, dd);
        return cand;
      }
    }
    var words = [['大后天', 3], ['后天', 2], ['明晚', 1], ['明早', 1], ['明天', 1], ['明日', 1], ['今天', 0], ['今日', 0], ['今晚', 0], ['今早', 0]];
    for (var i = 0; i < words.length; i++) { if (text.indexOf(words[i][0]) >= 0) return addDays(now, words[i][1]); }
    var wk = /(下+)?(?:周|星期|礼拜)([一二三四五六日天])/.exec(text);
    if (wk) {
      var target = wk[2] === '天' ? 6 : '一二三四五六日'.indexOf(wk[2]);
      var ahead = (target - weekdayIndex(now) + 7) % 7;
      if (wk[1]) ahead += 7;
      return addDays(now, ahead);
    }
    var ad = /(\d+)\s*天后/.exec(text);
    if (ad) return addDays(now, parseInt(ad[1], 10));
    return null;
  }
  function rangeFix(s, e, period, isClock) {
    function adj(v) {
      var hour = Math.floor(v / 60), minute = v % 60, ctx = period;
      // 「3-5点」这类不带午别的口语才猜下午；带冒号的 24 小时时刻（6:30–7:10、8:00–12:00）按原样解析
      if (!ctx && !isClock && hour >= 1 && hour <= 6) ctx = '下午';
      if ((ctx === '下午' || ctx === '傍晚' || ctx === '晚上' || ctx === '夜里' || ctx === '晚') && hour < 12) return (hour + 12) * 60 + minute;
      if (ctx === '中午' && hour < 11) return (hour + 12) * 60 + minute;
      if (ctx === '上午' && hour === 12) return minute;
      return v;
    }
    var s2 = adj(s), e2 = adj(e);
    // 「上午 10 点到 12 点」的 12 点指正午 12:00
    if (period === '上午' && Math.floor(e / 60) === 12 && e2 <= s2) e2 = 12 * 60 + (e % 60);
    if (!(s2 >= 0 && s2 < e2 && e2 <= 1440)) return null;
    return [s2, e2];
  }
  var EXPLICIT_DURATION_RE = /半小时|个半\s*小时|(?:\d+(?:\.\d+)?|两|二|三|四|五|六|七|八|九|十|十一|十二)\s*个?\s*半?\s*小时|\d+\s*分钟/;
  // 是否明说了时长（“3小时”“半小时”“40分钟”）；有则返回分钟数，没有返回 null
  function explicitDuration(text) {
    var src = String(text == null ? '' : text);
    if (!EXPLICIT_DURATION_RE.test(src)) return null;
    var norm = src.replace(/一个半小时|一个半钟头/g, '1.5小时').replace(/个半小时/g, '.5小时');
    if (norm.indexOf('半小时') >= 0) return 30;
    var m = /(\d+(?:\.\d+)?)\s*个?\s*小时/.exec(norm);
    if (m) return Math.round(parseFloat(m[1]) * 60);
    var cm = /(一|二|两|三|四|五|六|七|八|九|十|十一|十二)\s*个?\s*(半)?\s*小时/.exec(norm);
    if (cm) return (cnToInt(cm[1]) || 1) * 60 + (cm[2] ? 30 : 0);
    m = /(\d+)\s*分钟/.exec(norm);
    if (m) return parseInt(m[1], 10);
    return 60;
  }
  // 解析口语里的时间段：3点到5点 / 3点-5点 / 15:00-17:00 / 3-5点 / 下午三点开始 / 周五下午2点
  function extractTimeRange(text, now) {
    var source = String(text == null ? '' : text).replace(/～|~|~|—|–/g, '到');
    var woQian = source.replace(/(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?\s*(?:之)?前/g, '');
    var pm = /(上午|早上|早晨|中午|下午|傍晚|晚上|夜里|晚)/.exec(woQian);
    var period = pm ? pm[1] : '';
    var dur = explicitDuration(source);
    var m = /(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?\s*(?:到|至|~|－|—|-)\s*(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?/.exec(woQian);
    if (m) {
      var s = (cnToInt(m[1]) || 0) * 60 + (m[2] ? 30 : 0);
      var e = (cnToInt(m[3]) || 0) * 60 + (m[4] ? 30 : 0);
      return rangeFix(s, e, period);
    }
    m = /(\d{1,2})\s*(?:点\s*)?(?::\s*(\d{2}))?\s*(?:到|至|-|~)\s*(\d{1,2})\s*:\s*(\d{2})/.exec(woQian);
    if (m) {
      var s2 = parseInt(m[1], 10) * 60 + (m[2] ? parseInt(m[2], 10) : 0);
      var e2 = parseInt(m[3], 10) * 60 + parseInt(m[4], 10);
      var fx = rangeFix(s2, e2, period, true);
      if (fx) return fx;
    }
    m = /(\d{1,2})\s*(?:点)?\s*(?:到|至|-|~)\s*(\d{1,2})\s*点/.exec(woQian);
    if (m) {
      var fx2 = rangeFix(parseInt(m[1], 10) * 60, parseInt(m[2], 10) * 60, period);
      if (fx2) return fx2;
    }
    m = /(\d{1,2})\s*[点时:]?\s*(半)?\s*(?:到|至|~|－|—|-)\s*(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*[点时:]?\s*(半)?/.exec(woQian);
    if (m && /到|至|-|~/.test(m[0])) {
      var fx3 = rangeFix((parseInt(m[1], 10) || 0) * 60 + (m[2] ? 30 : 0), (cnToInt(m[3]) || 0) * 60 + (m[4] ? 30 : 0), period);
      if (fx3) return fx3;
    }
    // 只有开始：3 点开始 / 下午3点开始复习2小时（明说时长时以时长为段长，未说按 60 分钟估）
    m = /(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?\s*(?:开始|起|之后|以后|后)/.exec(woQian);
    if (m) {
      var s4 = (cnToInt(m[1]) || 0) * 60 + (m[2] ? 30 : 0);
      if ((period === '下午' || period === '傍晚' || period === '晚上' || period === '夜里' || period === '晚') && s4 < 720) s4 += 12 * 60;
      var e4 = s4 + (dur == null ? 60 : dur);
      if (s4 >= 0 && s4 < e4 && e4 <= 1440) return [s4, e4];
    }
    // 只有时段：上午 / 下午 / 晚上 + 单个钟点（“周五下午2点开组会” = 14:00 起 60 分钟）；
    // 但若同时明说了时长（“上午10点……需要3小时”），这个钟点是截止时刻而不是时间段
    if (period && dur == null) {
      var one = /(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*[点时:：]\s*(半|\d{1,2}|[一二三四五六七八九十]{1,2})?/.exec(woQian);
      if (one) {
        var hour = cnToInt(one[1]) || 0;
        var minute = one[2] === '半' ? 30 : (one[2] ? (cnToInt(one[2]) || 0) : 0);
        var s3 = hour * 60 + minute;
        if ((period === '下午' || period === '傍晚' || period === '晚上' || period === '夜里' || period === '晚') && hour < 12) s3 += 12 * 60;
        else if (period === '中午' && hour < 11) s3 += 12 * 60;
        if (s3 >= 0 && s3 < 1440) return [s3, Math.min(1440, s3 + 60)];
      }
    }
    return null;
  }
  var SUBJECT_KEYWORDS = [
    ['高等数学', ['高数', '数学', '微积分', '线性代数', '线代', '概率论', '概率', '高代']],
    ['大学英语', ['英语', '四级', '六级', '雅思', '托福', '单词', '听力', '口语']],
    ['程序设计', ['编程', '代码', 'python', 'java', 'c语言', 'c++', '算法', '数据结构', '程序', '前端', '网页']],
    ['考试冲刺', ['考试', '期末', '期中', '考研', '模拟考', '测验']],
    ['专业课', ['专业', '操作系统', '计算机网络', '数据库', '组成原理', '编译原理', '电路', '力学']],
    ['通识课', ['通识', '思政', '近代史', '历史', '哲学', '选修', '马原', '毛概']]
  ];
  var KIND_KEYWORDS = [
    ['exam', ['考试', '期末', '期中', '测验', '模拟考']],
    ['project', ['项目', '大作业', '课程设计', '课设', '开题', '结题']],
    ['review', ['复习', '背', '刷题', '整理', '错题', '巩固']],
    ['preview', ['预习', '提前看']],
    ['reading', ['阅读', '读完', '看书', '文献']],
    ['homework', ['作业', '习题', '练习', '报告', '实验', '论文', '作文', '题']]
  ];
  var TITLE_NOISE_RE = /(大概|大约|左右|之前|前|截止|为止|需要|要交|要|得|必须|一定|务必|记得|别忘了|最好|得把|要记得|顺带|顺便|然后|接着|另外|还有|以及|很急|急|尽快|马上|重要)/g;
  var TITLE_FILLER_RE = /^(我|我要|我得|我想|我得要|我要把|把|将|去|来|再去|先|先要|今天|明天|后天|今晚|今早|明早|明晚|然后|接着|另外|还有|以及|这个|那个|一下)$/;
  function cleanTitle(raw) {
    var text = String(raw == null ? '' : raw).replace(/\s+/g, ' ').trim();
    text = text.replace(/考前/g, '\u0001').replace(/要点/g, '\u0002').replace(/晚自习/g, '\u0003');
    [/(今天|今日|明天|明日|后天|大后天|今晚|今早|明早|明晚)/g,
      /(下+)?(?:周|星期|礼拜)[一二三四五六日天]/g,
      /[0-9一二两三四五六七八九十]{1,3}\s*月\s*[0-9一二两三四五六七八九十]{1,3}\s*[日号]?/g,
      /\d+\s*天后/g,
      /(上午|早上|早晨|中午|下午|傍晚|晚上|夜里|晚)/g,
      /(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?\s*(?:到|至|~|～|－|—|–|-)\s*(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?/g,
      /\d{1,2}\s*(?:点\s*)?(?::\s*\d{2})?\s*(?:到|至|~|～|－|—|–|-)\s*\d{1,2}\s*[:：]\s*\d{2}/g,
      /\d{1,2}\s*(?:点)?\s*(?:到|至|~|～|－|—|–|-)\s*\d{1,2}\s*点/g,
      /(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?\s*(?:开始|起|之后|以后|后)/g,
      /(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*[点时:：]\s*(半|\d{1,2}|[一二三四五六七八九十]{1,2})?/g,
      /(两|二|三|四|五|六|七|八|九|十|十一|十二)\s*个?\s*半?\s*小时(半)?/g,
      /(\d+(?:\.\d+)?\s*(?:个)?\s*小时半?|\d+\s*分钟|半小时|一个半小时|一个半钟头)/g
    ].forEach(function (re) { text = text.replace(re, ' '); });
    text = text.replace(TITLE_NOISE_RE, ' ');
    text = text.replace(/^(周末|月末|月底|月中|年初|年底|学期末|放学|上课|下课|开学|早八|晚自习)(?=\S)/, '');
    text = text.replace(/[，。；、,.;：:！!？?\s]+/g, ' ').trim();
    var tokens = text.split(' ').filter(function (tok) { return tok && !TITLE_FILLER_RE.test(tok); });
    var out = tokens.join(' ').trim().replace(/^[–—~～\-－ ]+|[–—~～\-－ ]+$/g, '').replace(/\u0001/g, '考前').replace(/\u0002/g, '要点').replace(/\u0003/g, '晚自习').replace(/^[–—~～\-－ ]+|[–—~～\-－ ]+$/g, '');
    if (out.length < 2) out = '学习任务';
    if (out.length > 40) out = out.slice(0, 39) + '…';
    return out;
  }
  function ruleParseTaskText(text, now) {
    var source = String(text == null ? '' : text).replace(/\s+/g, ' ').trim();
    var lowered = source.toLowerCase();
    var minutes = 60;
    var norm = source.replace(/一个半小时/g, '1.5小时').replace(/一个半钟头/g, '1.5小时').replace(/个半小时/g, '.5小时');
    if (source.indexOf('半小时') >= 0 && norm.indexOf('1.5小时') < 0 && source.indexOf('个半小时') < 0) {
      minutes = 30;
    } else {
      var mNumHalf = /(\d+)\s*个?\s*半\s*小时/.exec(norm);
      var mDec = /(\d+\.5)\s*个?\s*小时/.exec(norm);
      var mCnH = /(两|二|三|四|五|六|七|八|九|十|十一|十二)\s*个?\s*(半\s*)?小时(半)?/.exec(norm);
      var mHour = /(\d+(?:\.\d+)?)\s*个?\s*小时/.exec(norm);
      var mMin = /(\d+)\s*分钟/.exec(norm);
      if (mNumHalf) minutes = parseInt(mNumHalf[1], 10) * 60 + 30;
      else if (mDec) minutes = Math.round(parseFloat(mDec[1]) * 60);
      else if (mCnH) minutes = (cnToInt(mCnH[1]) || 0) * 60 + ((mCnH[2] || mCnH[3]) ? 30 : 0);
      else if (mHour) minutes = Math.round(parseFloat(mHour[1]) * 60);
      else if (mMin) minutes = parseInt(mMin[1], 10);
    }
    minutes = Math.max(10, Math.min(480, Math.round(minutes / 5) * 5));

    var range = extractTimeRange(source, now);
    var deadline = ruleDeadline(source, now);
    if (range) {
      // 以时间段为单位：任务时长恒等于时间段长度；未写“X 点前”这类截止时，截止取时间段结束时刻
      var day0 = ruleDayOf(source, now);
      if (!day0) {
        day0 = new Date(now.getFullYear(), now.getMonth(), now.getDate());
        if (range[1] <= now.getHours() * 60 + now.getMinutes()) day0 = addDays(day0, 1);
      }
      var hasBefore = /(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?\s*(?:之)?前/.test(source) || /\d{1,2}:\d{2}\s*前/.test(source);
      if (!hasBefore) deadline = atDate(day0, range[1]);
      minutes = Math.max(10, Math.min(480, Math.round((range[1] - range[0]) / 5) * 5));
    }

    var subject = '其他', i;
    for (i = 0; i < SUBJECT_KEYWORDS.length; i++) {
      var sw = SUBJECT_KEYWORDS[i][1], hit = false;
      for (var k = 0; k < sw.length; k++) { if (lowered.indexOf(sw[k]) >= 0) { hit = true; break; } }
      if (hit) { subject = SUBJECT_KEYWORDS[i][0]; break; }
    }
    var kind = '';
    for (i = 0; i < KIND_KEYWORDS.length; i++) {
      var kw = KIND_KEYWORDS[i][1], hit2 = false;
      for (var k2 = 0; k2 < kw.length; k2++) { if (lowered.indexOf(kw[k2]) >= 0) { hit2 = true; break; } }
      if (hit2) { kind = KIND_KEYWORDS[i][0]; break; }
    }
    if (!kind) kind = subject === '考试冲刺' ? 'review' : 'homework';

    var priority = 'medium';
    if (/急|尽快|马上|重要/.test(source)) priority = 'high';
    else if (/不急|有空|随便|慢慢/.test(source)) priority = 'low';

    var title = cleanTitle(source);

    var result = { title: title, subject: subject, kind: kind, priority: priority, minutes: minutes, deadline: fmtDT(deadline) };
    if (range) { result.start = clockText(range[0]); result.end = clockText(range[1]); }
    return result;
  }

  var RANGE_TOKEN = /(?:上午|早上|早晨|中午|下午|傍晚|晚上|夜里|晚)?\s*(?:(?:\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*半?\s*(?:到|至|~|～|－|—|–|-)\s*(?:\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*半?|\d{1,2}\s*(?:点\s*)?(?::\s*\d{2})?\s*(?:到|至|~|～|－|—|–|-)\s*\d{1,2}\s*[:：]\s*\d{2}|\d{1,2}\s*(?:点)?\s*(?:到|至|~|～|－|—|–|-)\s*\d{1,2}\s*点|(?:\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*半?\s*(?:开始|起|之后|以后|后))/g;
  var DAY_WORD_RE = /(今天|今日|明天|明日|后天|大后天|今晚|今早|明早|明晚|下+周|这周|本周|周末|周[一二三四五六日天]|星期[一二三四五六日天]|礼拜[一二三四五六日天]|\d{1,2}\s*月\s*\d{1,2}\s*[日号]?|\d+\s*天后)/;
  var PERIOD_WORD_RE = /(上午|早上|早晨|中午|下午|傍晚|晚上|夜里|晚)/;
  var BEFORE_DEADLINE_RE = /(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?\s*(?:之)?前|\d{1,2}:\d{2}\s*前/;
  // 纯日期小标题（「12月26日周六」「明天」「今天下午」）：只说明日期，属于它后面的时间段
  var DAY_HEADER_RE = /^(今天|今日|明天|明日|后天|大后天|今晚|今早|明早|明晚|(下+)?(?:周|星期|礼拜)[一二三四五六日天]|\d{1,2}\s*月\s*\d{1,2}\s*[日号]?)(\s*(?:周|星期|礼拜)[一二三四五六日天])?\s*(上午|早上|早晨|中午|下午|傍晚|晚上|夜里)?$/;

  // 一个标点从句里出现多个时间段（“2-4点写高数 4-6点写英语”）时，在后续时间段前切开
  function splitInlinePeriods(clause) {
    var idx = [], m;
    RANGE_TOKEN.lastIndex = 0;
    while ((m = RANGE_TOKEN.exec(clause)) !== null) {
      idx.push(m.index);
      if (m.index === RANGE_TOKEN.lastIndex) RANGE_TOKEN.lastIndex++;
    }
    if (idx.length < 2) return [clause];
    var pieces = [];
    for (var i = 1; i < idx.length; i++) {
      var piece = clause.slice(i === 1 ? 0 : idx[i - 1], idx[i]).replace(/^[，,、\s]+|[，,、\s]+$/g, '');
      if (piece) pieces.push(piece);
    }
    var tail = clause.slice(idx[idx.length - 1]).replace(/^[，,、\s]+|[，,、\s]+$/g, '');
    if (tail) pieces.push(tail);
    return pieces.length ? pieces : [clause];
  }

  // 按「时间段」把一句话切成任务片段：每个明确时间段各成一条；无时间段的从句并入相邻时间段；
  // 整句没有任何时间段时，整句作为唯一一条。
  function splitTaskSegments(text) {
    var source = String(text == null ? '' : text).replace(/\s+/g, ' ').trim();
    var clauses = [];
    source.split(/[；;。\n]+/).forEach(function (chunk) {
      chunk.split(/[，,]+/).forEach(function (clause) {
        clause = clause.trim();
        if (clause) splitInlinePeriods(clause).forEach(function (p) { if (p) clauses.push(p); });
      });
    });
    if (!clauses.length) return [];
    var probe = new Date();
    function hasPeriod(str) { return extractTimeRange(str, probe) !== null; }
    var groups = [], current = [];
    clauses.forEach(function (clause) {
      if (hasPeriod(clause)) {
        if (current.some(hasPeriod)) { groups.push(current); current = [clause]; }
        else current.push(clause);
      } else if (DAY_HEADER_RE.test(clause)) {
        // 纯日期小标题属于它后面那一天：先收尾上一天
        if (current.some(hasPeriod)) { groups.push(current); current = [clause]; }
        else current.push(clause);
      } else {
        current.push(clause);
      }
    });
    if (current.length) groups.push(current);
    if (!groups.some(function (g) { return g.some(hasPeriod); })) return [source];
    return groups.map(function (g) { return g.join('，'); });
  }

  function ruleParseTasksText(text, now) {
    var source = String(text == null ? '' : text).replace(/\s+/g, ' ').trim();
    var drafts = [];
    splitTaskSegments(source).forEach(function (part) {
      if (drafts.length >= MAX_TEXT_TASKS) return;
      var cleaned = part.replace(/^(还有|另外|以及|顺便|然后|接着|并且|加上|同时|之后|再|接下来)[，,、\s]*/, '').replace(/^[，,、\s]+|[，,、\s]+$/g, '');
      if (cleaned.length < 2) return;
      var draft = ruleParseTaskText(cleaned, now);
      if (drafts.length) {
        var prev = drafts[drafts.length - 1];
        var hasQian = BEFORE_DEADLINE_RE.test(cleaned);
        // 同一段话里省略午别的后续时间段（“下午 2-4 点…，4-6 点…”）：沿用上一条的下午/晚上语境
        // 只对同一天内、用「点」写且省略午别的后续段生效；带冒号的 24 小时制或写了新日期的段不搬
        if (prev.start && draft.start && draft.end && !PERIOD_WORD_RE.test(cleaned) && !DAY_WORD_RE.test(cleaned) && cleaned.indexOf(':') < 0 && cleaned.indexOf('：') < 0) {
          var ps = minuteOf(prev.start), cs = minuteOf(draft.start), ce = minuteOf(draft.end);
          if (ps !== null && ps >= 720 && cs !== null && ce !== null && ce <= 720 && ce + 720 <= 1440) {
            draft.start = clockText(cs + 720);
            draft.end = clockText(ce + 720);
            if (!hasQian) draft.deadline = String(prev.deadline || '').slice(0, 10) + ' ' + draft.end;
          }
        }
        // 本条没写日期：沿用上一条的日期
        if (!DAY_WORD_RE.test(cleaned)) {
          var prevDate = String(prev.deadline || '').slice(0, 10);
          if (prevDate) {
            var t = hasQian ? String(draft.deadline || '').slice(11, 16) : (draft.end || String(draft.deadline || '').slice(11, 16));
            if (t) draft.deadline = prevDate + ' ' + t;
          }
        }
      }
      drafts.push(draft);
    });
    return drafts.length ? drafts : [ruleParseTaskText(source, now)];
  }



  // ------------------------------------------------------------------ 周期 / 日期范围口语解析（本地精确展开日期）
  var MAX_REPEAT_TASKS = 60;
  var DATE_TOK_SRC = '(?:\\d{4}\\s*年\\s*[0-9一二两三四五六七八九十]{1,3}\\s*月\\s*[0-9一二两三四五六七八九十]{1,3}\\s*[日号]?|\\d{4}[-\\/.]\\d{1,2}[-\\/.]\\d{1,2}|[0-9一二两三四五六七八九十]{1,3}\\s*月\\s*[0-9一二两三四五六七八九十]{1,3}\\s*[日号]?|\\d{1,2}[\\/.]\\d{1,2}|大后天|后天|明天|明日|今天|今日|[0-9一二两三四五六七八九十]{1,3}\\s*天后|下+(?:周|星期|礼拜)[一二三四五六日天])';
  var DATE_RANGE_RE = new RegExp('(从|自)?\\s*(' + DATE_TOK_SRC + ')\\s*(?:开始)?\\s*(?:到|至|—|–|~|～|－|-)\\s*(' + DATE_TOK_SRC + ')');

  // 解析单个日期片段（支持 2027年1月5日 / 十二月十日 / 1月十号 / 12-31 / 明天 / 3天后 / 下周一）；refYear 指定参考年份
  function parseOneDateToken(tok, now, refYear) {
    var t = String(tok || '').replace(/\s+/g, '');
    if (!t) return null;
    var y = null, m = null, d = null, mm;
    mm = /^(\d{4})(?:年|[-\/.])(\d{1,2})(?:月|[-\/.])(\d{1,2})[日号]?$/.exec(t);
    if (mm) { y = parseInt(mm[1], 10); m = parseInt(mm[2], 10); d = parseInt(mm[3], 10); }
    if (y == null) {
      mm = /^([0-9一二两三四五六七八九十]{1,3})月([0-9一二两三四五六七八九十]{1,3})[日号]?$/.exec(t) || /^(\d{1,2})[\/\.](\d{1,2})$/.exec(t);
      if (mm) { m = cnToInt(mm[1]); d = cnToInt(mm[2]); }
    }
    if (m != null && d != null) {
      var baseY = y != null ? y : (refYear != null ? refYear : now.getFullYear());
      var cand = new Date(baseY, m - 1, d);
      if (cand.getMonth() !== m - 1 || cand.getDate() !== d || m < 1 || m > 12) return null;
      if (y == null && refYear == null) {
        var today0 = new Date(now.getFullYear(), now.getMonth(), now.getDate());
        if (cand.getTime() < today0.getTime() - 86400000) cand = new Date(baseY + 1, m - 1, d);
      }
      return cand;
    }
    var words = [['大后天', 3], ['后天', 2], ['明晚', 1], ['明早', 1], ['明天', 1], ['明日', 1], ['今天', 0], ['今日', 0], ['今晚', 0], ['今早', 0]];
    for (var i = 0; i < words.length; i++) {
      if (t === words[i][0]) return new Date(now.getFullYear(), now.getMonth(), now.getDate() + words[i][1]);
    }
    var ad = /^([0-9一二两三四五六七八九十]{1,3})天后$/.exec(t);
    if (ad) return new Date(now.getFullYear(), now.getMonth(), now.getDate() + (cnToInt(ad[1]) || 0));
    var wk = /^(下+)(?:周|星期|礼拜)([一二三四五六日天])$/.exec(t);
    if (wk) {
      var target = wk[2] === '天' ? 6 : '一二三四五六日'.indexOf(wk[2]);
      var ahead = (target - weekdayIndex(now) + 7) % 7 + wk[1].length * 7;
      var base = new Date(now.getFullYear(), now.getMonth(), now.getDate());
      return addDays(base, ahead);
    }
    return null;
  }
  function day0Of(d) { return new Date(d.getFullYear(), d.getMonth(), d.getDate()); }

  // 提取日期范围（如「十二月十日到1月十日」「从明天起到1月20日」「2026-12-10至2027-01-10」）
  function parseRecurDateRange(text, now) {
    var m = DATE_RANGE_RE.exec(text);
    if (!m) return null;
    var startD = parseOneDateToken(m[2], now, null);
    if (!startD) return null;
    var endTok = m[3], endD = null;
    var hasExplicitYear = /^\d{4}/.test(endTok.replace(/\s+/g, ''));
    if (hasExplicitYear || /今天|明天|明日|今日|后天|大后天|天后|下周|下个/.test(endTok)) {
      endD = parseOneDateToken(endTok, now, startD.getFullYear());
    } else {
      endD = parseOneDateToken(endTok, now, startD.getFullYear());
      if (!endD) return null;
      // 跨年区间：1月结束晚于12月开始 → 结束年份顺延一年
      if (endD.getTime() < startD.getTime()) endD = new Date(startD.getFullYear() + 1, endD.getMonth(), endD.getDate());
    }
    if (!endD || endD.getTime() < startD.getTime()) return null;
    return { startDay: day0Of(startD), endDay: day0Of(endD), raw: m[0] };
  }

  function wkCharToNum(ch) {
    ch = String(ch || '');
    if (ch === '日' || ch === '天') return 7;
    if (/^[1-7]$/.test(ch)) return parseInt(ch, 10);
    return '一二三四五六'.indexOf(ch) >= 0 ? '一二三四五六'.indexOf(ch) + 1 : null;
  }
  // 提取每周重复规则：每天 / 隔天 / 工作日 / 周末 / 周一到周五 / 每周一、三、五 / 每周（未指定星期则用开始日期的星期）
  function parseWeeklyDays(text, startDay) {
    if (/工作日/.test(text)) return { mode: 'weekly', days: [1, 2, 3, 4, 5], label: '工作日' };
    if (/(?:每)?周末/.test(text) && !/周[一二三四五六日天]/.test(text)) return { mode: 'weekly', days: [6, 7], label: '周末' };
    if (/隔天|每两天|每2天/.test(text)) return { mode: 'daily', interval: 2, label: '每两天' };
    if (/每天|每日|天天/.test(text)) return { mode: 'daily', interval: 1, label: '每天' };
    var rangeM = /(?:周|星期|礼拜)([一二三四五六日天1-7])\s*(?:到|至|—|–|~|－|-)\s*(?:周|星期|礼拜)?([一二三四五六日天1-7])/.exec(text);
    if (rangeM) {
      var a = wkCharToNum(rangeM[1]), b = wkCharToNum(rangeM[2]);
      if (a && b) {
        var days = [], cur = a;
        for (var guard = 0; guard < 7; guard++) { days.push(cur); if (cur === b) break; cur = cur === 7 ? 1 : cur + 1; }
        return { mode: 'weekly', days: days, label: rangeM[0] };
      }
    }
    var found = [], m;
    var reUnit = /(?:周|星期|礼拜)([一二三四五六日天1-7])/g;
    while ((m = reUnit.exec(text)) !== null) { var n1 = wkCharToNum(m[1]); if (n1 && found.indexOf(n1) < 0) found.push(n1); }
    if (/每周|每星期|每礼拜/.test(text)) {
      // 兼容「每周一、三、五」里省略「周」的后续数字
      var tailRe = /[、,，和跟与]\s*([一二三四五六日天1-7])(?![0-9月日号点:])/g;
      while ((m = tailRe.exec(text)) !== null) { var n2 = wkCharToNum(m[1]); if (n2 && found.indexOf(n2) < 0) found.push(n2); }
      if (!found.length) {
        var wd0 = weekdayIndex(startDay) + 1;
        return { mode: 'weekly', days: [wd0], label: '每周' + WEEKDAYS[wd0 - 1] };
      }
      found.sort(function (x, y) { return x - y; });
      return { mode: 'weekly', days: found, label: found.map(function (d) { return WEEKDAYS[d - 1]; }).join('、') };
    }
    if (found.length >= 2) return { mode: 'weekly', days: found, label: found.map(function (d) { return WEEKDAYS[d - 1]; }).join('、') };
    return null;
  }

  // 去掉周期句里的时间表达后，把日期、星期短语也清掉，提取干净的任务标题
  function cleanRecurTitle(text, rangeRaw) {
    var t = String(text || '');
    if (rangeRaw) t = t.replace(rangeRaw, ' ');
    t = t.replace(/(?:每(?:周|星期|礼拜)|周|星期|礼拜)(?:的)?\s*[一二三四五六日天1-7](?:\s*(?:[、,，和跟与到至]|—|–|-)\s*(?:周|星期|礼拜)?\s*[一二三四五六日天1-7])*/g, ' ');
    t = t.replace(/每(?:周|星期|礼拜)(?:的)?(?=\s*(?:早上|上午|下午|晚上|晚上|中午|早|晚|[0-9]|[，,。]|$))/g, ' ');
    t = t.replace(/每天|每日|天天|工作日|每周末|周末|隔天|每两天|每\s*\d+\s*天|单周|双周|隔周/g, ' ');
    t = t.replace(/(^|[\s，,、])(从|自|开始)(?=[\s，,、]|$)/g, ' ');
    return cleanTitle(t).replace(/^起\s+/, '').trim() || cleanTitle(t);
  }

  // 周期任务的时间段：优先明确起止范围；单个钟点（早上十点 / 19:30）视为开始时刻，时长取明说的时长（默认 60 分钟）
  function extractRecurTime(text) {
    var s = String(text || '').replace(/～|~|—|–|－/g, '-');
    // 明确的钟点区间（含冒号如 10:00-11:30，或「十点 到 十一点半」）
    var hasColonRange = /(\d{1,2}):(\d{2})\s*(?:到|至|-|~)\s*(\d{1,2}):(\d{2})/.test(s);
    var hasDianRange = /(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半)?\s*(?:到|至|-)\s*(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点/.test(s);
    if (hasColonRange || hasDianRange) {
      var r = extractTimeRange(s, new Date());
      if (r) return { s: r[0], e: r[1] };
    }
    var pm = /(上午|早上|早晨|中午|下午|傍晚|晚上|夜里|晚)/.exec(s);
    var period = pm ? pm[1] : '';
    var one = /(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*点\s*(半|\d{1,2}|[一二三四五六七八九十]{1,2})?|(\d{1,2}):(\d{2})/.exec(s);
    var stMin = null;
    if (one) {
      var h, mnt = 0;
      if (one[3] != null) { h = parseInt(one[3], 10); mnt = parseInt(one[4], 10) || 0; }
      else { h = cnToInt(one[1]) || 0; mnt = one[2] === '半' ? 30 : (one[2] ? (cnToInt(one[2]) || 0) : 0); }
      if (period === '下午' || period === '傍晚' || period === '晚上' || period === '夜里' || period === '晚') { if (h < 12) h += 12; }
      else if (period === '中午' && h < 11) h += 12;
      else if (period === '上午' && h === 12) h = 0;
      if (h >= 0 && h < 24 && mnt >= 0 && mnt < 60) stMin = h * 60 + mnt;
    }
    if (stMin == null) {
      stMin = period ? PERIOD_DEFAULT[period] : 19 * 60;
    }
    var dur = explicitDuration(s);
    if (dur == null) dur = 60;
    dur = Math.max(10, Math.min(480, Math.round(dur / 5) * 5));
    return { s: stMin, e: Math.min(1440, stMin + dur) };
  }

  // 识别并展开「日期范围 + 周期规则 + 时间 + 内容」；不是周期句式返回 null
  function ruleParseRecurringTasks(text, now) {
    var src = String(text || '').replace(/\s+/g, ' ').trim();
    // 周期特征词：每周 / 每星期 / 每天 / 隔天 / 工作日，或「周X到周X」「每周…」
    if (!/(每周|每星期|每礼拜|每天|每日|天天|隔天|每两天|每2天|工作日|周[一二三四五六日天1-7]\s*(?:到|至))/.test(src)) return null;
    var range = parseRecurDateRange(src, now);
    var startDay, endDay, defaultEndNote = '';
    if (range) {
      startDay = range.startDay; endDay = range.endDay;
    } else {
      // 没写结束日期时：找「从X开始」，否则从今天/明天起默认 4 周（28 天）并明确告知
      startDay = ruleDayOf(src, now) || new Date(now.getFullYear(), now.getMonth(), now.getDate());
      startDay = day0Of(startDay);
      if (startDay.getTime() < day0Of(now).getTime()) startDay = new Date(now.getFullYear(), now.getMonth(), now.getDate());
      endDay = addDays(startDay, 27);
      defaultEndNote = '未指定结束日期，默认连续 4 周';
    }
    var wdRule = parseWeeklyDays(src, startDay);
    if (!wdRule) return null;
    var timeSpan = extractRecurTime(src);
    var title = cleanRecurTitle(src, range ? range.raw : '');
    if (title.length < 2) title = '学习任务';
    // 推断科目 / 类型 / 优先级：复用关键词规则
    var probe = ruleParseTaskText(title, now);
    var day = new Date(startDay.getTime()), daysCount = Math.round(daysBetween(startDay, endDay)) + 1;
    var mondayStart = addDays(startDay, -weekdayIndex(startDay));
    var drafts = [], matchedTotal = 0, truncated = false;
    for (var i = 0; i < daysCount && i < 370; i++) {
      var cur = addDays(day, i);
      var wno = weekdayIndex(cur) + 1;
      var hit = false;
      if (wdRule.mode === 'weekly') hit = wdRule.days.indexOf(wno) >= 0;
      else hit = (i % wdRule.interval) === 0;
      if (!hit) continue;
      matchedTotal++;
      if (drafts.length >= MAX_REPEAT_TASKS) { truncated = true; continue; }
      var sTxt = clockText(timeSpan.s), eTxt = clockText(timeSpan.e);
      var deadline = atDate(cur, timeSpan.e);
      drafts.push({
        title: title, subject: probe.subject || '其他', kind: probe.kind || 'homework', priority: probe.priority || 'medium',
        minutes: Math.max(10, Math.min(480, Math.round((timeSpan.e - timeSpan.s) / 5) * 5)),
        deadline: fmtDT(deadline), start: sTxt, end: eTxt
      });
    }
    if (!matchedTotal) return null;
    return {
      matched: true, drafts: drafts, matchedTotal: matchedTotal, truncated: truncated,
      ruleLabel: wdRule.label, rangeText: dateKey(startDay) + ' 至 ' + dateKey(endDay), defaultEndNote: defaultEndNote
    };
  }

  // ------------------------------------------------------------------ 课程表（AI 抓取 / 课程总览）
  var TIMETABLE_SECTIONS = [['morning', '上午', '08:00'], ['afternoon', '下午', '14:00'], ['evening', '晚上', '19:00']];
  var TIMETABLE_CLASS_RANGE = [10, 180], TIMETABLE_BREAK_RANGE = [0, 60];
  var TIMETABLE_MAX_PER_SECTION = 12, TIMETABLE_MAX_TOTAL = 24;
  function ttInt(value, def, lo, hi) {
    var n = Math.round(Number(value));
    if (!isFinite(n) || (value === '' && def != null)) n = def;
    return Math.max(lo, Math.min(hi, n));
  }
  function ttClock(value) {
    if (value == null || typeof value === 'object' || typeof value === 'boolean') return null;
    var m = minuteOf(value);
    return m === null ? null : clockText(m);
  }
  function defaultTimetable() {
    var groups = { morning: [0, 4], afternoon: [4, 4], evening: [8, 4] };
    var sections = TIMETABLE_SECTIONS.map(function (meta) {
      var g = groups[meta[0]], periods = [];
      for (var i = g[0]; i < g[0] + g[1] && i < COURSE_PERIOD_TIMES.length; i++) periods.push({ start: COURSE_PERIOD_TIMES[i][0], end: COURSE_PERIOD_TIMES[i][1] });
      return { key: meta[0], label: meta[1], start: periods.length ? periods[0].start : meta[2], count: periods.length, periods: periods };
    });
    return { name: '默认时间表', class_minutes: 45, break_minutes: 10, sections: sections };
  }
  // 按「第一节课开始 + 上课时长 + 课间休息」生成 count 节课（不越过 24:00）
  function timetableGenerate(start, count, classMin, breakMin) {
    var cursor = minuteOf(start); if (cursor == null) cursor = 8 * 60;
    var target = Math.max(0, Math.min(TIMETABLE_MAX_PER_SECTION, parseInt(count, 10) || 0));
    var cm = ttInt(classMin, 45, TIMETABLE_CLASS_RANGE[0], TIMETABLE_CLASS_RANGE[1]);
    var bm = ttInt(breakMin, 10, TIMETABLE_BREAK_RANGE[0], TIMETABLE_BREAK_RANGE[1]);
    var out = [];
    for (var i = 0; i < target; i++) {
      if (cursor + cm > 24 * 60) break;
      out.push({ start: clockText(cursor), end: clockText(cursor + cm) });
      cursor += cm + bm;
    }
    return out;
  }
  function defaultSectionStart(key) {
    for (var i = 0; i < TIMETABLE_SECTIONS.length; i++) if (TIMETABLE_SECTIONS[i][0] === key) return TIMETABLE_SECTIONS[i][2];
    return '08:00';
  }
  // 调整某一段（上午 / 下午 / 晚上）的节数：减少从末尾删，增加接着最后一节往后排
  function resizeTimetableSection(sec, count, classMin, breakMin) {
    sec = sec || {};
    var key = sec.key || 'morning';
    var label = sec.label || (function () { for (var i = 0; i < TIMETABLE_SECTIONS.length; i++) if (TIMETABLE_SECTIONS[i][0] === key) return TIMETABLE_SECTIONS[i][1]; return '上午'; })();
    var defStart = defaultSectionStart(key);
    var existing = [];
    (sec.periods || []).forEach(function (p) {
      var ps = ttClock(p && p.start), pe = ttClock(p && p.end);
      if (ps && pe) existing.push({ start: ps, end: pe });
    });
    var target = Math.max(0, Math.min(TIMETABLE_MAX_PER_SECTION, parseInt(count, 10) || 0));
    var cm = ttInt(classMin, 45, TIMETABLE_CLASS_RANGE[0], TIMETABLE_CLASS_RANGE[1]);
    var bm = ttInt(breakMin, 10, TIMETABLE_BREAK_RANGE[0], TIMETABLE_BREAK_RANGE[1]);
    var baseStart = ttClock(sec.start) || (existing.length ? existing[0].start : defStart);
    var periods = existing.slice(0, target);
    if (target > existing.length) {
      var cursor = existing.length ? (minuteOf(existing[existing.length - 1].end) + bm) : minuteOf(baseStart);
      if (cursor == null) cursor = minuteOf(defStart);
      while (periods.length < target && cursor != null && cursor + cm <= 24 * 60) {
        periods.push({ start: clockText(cursor), end: clockText(cursor + cm) });
        cursor += cm + bm;
      }
    }
    return { key: key, label: label, start: periods.length ? periods[0].start : baseStart, count: periods.length, periods: periods };
  }
  function normalizeTimetable(data) {
    var defaults = defaultTimetable();
    if (!data || typeof data !== 'object') return defaults;
    var name = String(data.name == null ? '' : data.name).trim().replace(/\s+/g, ' ').slice(0, 24) || '默认时间表';
    var cm = ttInt(data.class_minutes, 45, TIMETABLE_CLASS_RANGE[0], TIMETABLE_CLASS_RANGE[1]);
    var bm = ttInt(data.break_minutes, 10, TIMETABLE_BREAK_RANGE[0], TIMETABLE_BREAK_RANGE[1]);
    var raw = data.sections, byKey = {};
    if (raw && Object.prototype.toString.call(raw) === '[object Array]') {
      raw.forEach(function (sec, idx) {
        if (!sec || typeof sec !== 'object') return;
        var key = String(sec.key || (idx < TIMETABLE_SECTIONS.length ? TIMETABLE_SECTIONS[idx][0] : '')).trim();
        if (key) byKey[key] = sec;
      });
    } else if (raw && typeof raw === 'object') {
      Object.keys(raw).forEach(function (key) { if (raw[key] && typeof raw[key] === 'object') byKey[String(key)] = raw[key]; });
    }
    var sections = TIMETABLE_SECTIONS.map(function (meta, idx) {
      var key = meta[0], defSec = defaults.sections[idx], src = byKey[key];
      if (!src) return defSec;
      var periods = [];
      if (Object.prototype.toString.call(src.periods) === '[object Array]') {
        src.periods.slice(0, TIMETABLE_MAX_PER_SECTION).forEach(function (entry) {
          var ps, pe;
          if (entry && typeof entry === 'object' && Object.prototype.toString.call(entry) !== '[object Array]') { ps = ttClock(entry.start); pe = ttClock(entry.end); }
          else if (Object.prototype.toString.call(entry) === '[object Array]' && entry.length >= 2) { ps = ttClock(entry[0]); pe = ttClock(entry[1]); }
          if (ps && pe) periods.push({ start: ps, end: pe });
        });
      } else if (src.count != null) {
        periods = timetableGenerate(ttClock(src.start) || meta[2], src.count, cm, bm);
      }
      return { key: key, label: meta[1], start: ttClock(src.start) || (periods.length ? periods[0].start : meta[2]), count: periods.length, periods: periods };
    });
    return { name: name, class_minutes: cm, break_minutes: bm, sections: sections };
  }
  // 校验时间表；返回中文错误列表（空数组 = 合法）
  function validateTimetable(data) {
    var errors = [];
    if (!data || typeof data !== 'object') return ['时间表数据格式不正确。'];
    var name = String(data.name == null ? '' : data.name).trim();
    if (!name) errors.push('请填写时间表名称。');
    else if (name.length > 24) errors.push('时间表名称不超过 24 个字。');
    [['class_minutes', '每节课上课时长', TIMETABLE_CLASS_RANGE], ['break_minutes', '课间休息时长', TIMETABLE_BREAK_RANGE]].forEach(function (spec) {
      var v = Number(data[spec[0]]);
      if (data[spec[0]] === '' || data[spec[0]] == null || !isFinite(v) || Math.round(v) < spec[2][0] || Math.round(v) > spec[2][1]) errors.push(spec[1] + '需在 ' + spec[2][0] + '–' + spec[2][1] + ' 分钟之间。');
    });
    var sections = data.sections;
    if (Object.prototype.toString.call(sections) !== '[object Array]' || !sections.length) { errors.push('至少需要保留一节课。'); return errors; }
    var flat = [], total = 0;
    sections.forEach(function (sec, si) {
      if (!sec || typeof sec !== 'object') { errors.push('时间表分段数据格式不正确。'); return; }
      var label = String(sec.label || sec.key || ('第 ' + (si + 1) + ' 段'));
      var periods = sec.periods;
      if (Object.prototype.toString.call(periods) !== '[object Array]') { errors.push('「' + label + '」缺少节次时间。'); return; }
      if (periods.length > TIMETABLE_MAX_PER_SECTION) errors.push('「' + label + '」最多 ' + TIMETABLE_MAX_PER_SECTION + ' 节课。');
      total += periods.length;
      periods.forEach(function (entry, pi) {
        var sText = entry && entry.start, eText = entry && entry.end;
        var sm = minuteOf(sText), em = minuteOf(eText);
        if (sm === null || em === null) { errors.push('「' + label + '」第 ' + (pi + 1) + ' 节时间格式应为 HH:MM。'); return; }
        if (em <= sm) { errors.push('「' + label + '」第 ' + (pi + 1) + ' 节的结束时间需晚于开始时间。'); return; }
        flat.push([sm, em, label, pi + 1]);
      });
    });
    if (total > TIMETABLE_MAX_TOTAL) errors.push('总节数不能超过 ' + TIMETABLE_MAX_TOTAL + ' 节。');
    if (!flat.length && !errors.length) errors.push('至少需要保留一节课。');
    for (var i = 1; i < flat.length; i++) {
      if (flat[i][0] < flat[i - 1][1]) { errors.push('「' + flat[i - 1][2] + '」第 ' + flat[i - 1][3] + ' 节与「' + flat[i][2] + '」第 ' + flat[i][3] + ' 节时间重叠，请调整上下课时间。'); break; }
    }
    return errors;
  }
  function regenerateTimetable(data) {
    var tt = normalizeTimetable(data);
    tt.sections.forEach(function (sec) {
      var start = sec.periods.length ? sec.periods[0].start : sec.start;
      sec.periods = timetableGenerate(start, sec.periods.length, tt.class_minutes, tt.break_minutes);
      sec.count = sec.periods.length;
      sec.start = sec.periods.length ? sec.periods[0].start : start;
    });
    return tt;
  }
  function timetablePeriods(config) {
    var tt = normalizeTimetable(config), out = [];
    tt.sections.forEach(function (sec) { sec.periods.forEach(function (p) { out.push([p.start, p.end]); }); });
    return out;
  }
  function loadTimetable() { return normalizeTimetable(readStore(KEYS.timetable, null)); }
  function saveTimetable(config) { var clean = normalizeTimetable(config); writeStore(KEYS.timetable, clean); return clean; }
  function coursePrompt(periodTimes) {
    if (!periodTimes || !periodTimes.length) return COURSE_PROMPT;
    var listed = periodTimes.map(function (p, i) { return '第' + (i + 1) + '节 ' + p[0] + '–' + p[1]; }).join('、');
    return COURSE_PROMPT + '\n\n【用户自定义作息时间表（必须使用）】' + listed + '。当课表只给出节次（如「第3-4节」「3,4节」）时，必须用这份时间表换算：开始时间取第 a 节的开始、结束时间取第 b 节的结束，不要使用上文「常见高校作息」的默认时间。页面直接给了 HH:MM 时间或页面自带作息时间表时，仍以页面为准。';
  }


  var COURSE_WEEK_MAX = 30;
  function weekDaysFor(startDate, weekNo) {
    var base = parseDateOnly(startDate) || new Date();
    base = new Date(base.getFullYear(), base.getMonth(), base.getDate());
    var monday = addDays(base, -weekdayIndex(base));
    var n = parseInt(weekNo, 10) || 0;
    if (n < 1) return [];
    var ws = addDays(monday, (n - 1) * 7), out = [];
    for (var i = 0; i < 7; i++) out.push(addDays(ws, i));
    return out;
  }
  // 时间表节次时间变化后，把起止时刻匹配旧节次边界的课程同步映射到新时间表
  function remapCoursesToTimetable(courses, oldTt, newTt) {
    var oldTimes = timetablePeriods(oldTt), newTimes = timetablePeriods(newTt);
    var list = (courses || []).slice();
    if (!oldTimes.length || !newTimes.length) return list;
    return list.map(function (c) {
      if (!c || typeof c !== 'object') return c;
      var ps = minuteOf(c.start), pe = minuteOf(c.end), si = -1, ei = -1;
      oldTimes.forEach(function (p, i) {
        if (si < 0 && minuteOf(p[0]) === ps) si = i;
        if (ei < 0 && minuteOf(p[1]) === pe) ei = i;
      });
      if (si < 0 || ei < 0) return c;
      var np1 = newTimes[Math.min(si, newTimes.length - 1)], np2 = newTimes[Math.min(ei, newTimes.length - 1)];
      if (!np1 || !np2 || minuteOf(np2[1]) <= minuteOf(np1[0])) return c;
      var out = {};
      for (var k in c) if (Object.prototype.hasOwnProperty.call(c, k)) out[k] = c[k];
      out.start = np1[0]; out.end = np2[1];
      return out;
    });
  }

  var COURSE_PROMPT =     '你是「TickPlan」的课程表解析助手。用户会给出一段从教务系统课表页面抓下来的文本（可能带 HTML 残留、表格竖线、重复表头、导航文字等）。请从中提取每一门课的每一次上课安排，严格输出 JSON。\n' +
    '\n' +
    '需要提取的字段：\n' +
    '- name：课程名称（如「高等数学」「大学英语（3）」），保留课程名原文，不要带节次 / 教室 / 周次；\n' +
    '- day：星期几，周一 = 1、周二 = 2 … 周日 = 7；\n' +
    '- start / end：上课时间段，24 小时制 HH:MM。页面直接给了时间就直接用；给的是节次（如「第3-4节」「3,4节」）就按常见高校作息换算：1节 08:00–08:45、2节 08:55–09:40、3节 10:00–10:45、4节 10:55–11:40、5节 14:00–14:45、6节 14:55–15:40、7节 16:00–16:45、8节 16:55–17:40、9节 19:00–19:45、10节 19:55–20:40、11节 20:50–21:35、12节 21:40–22:25（「第3-4节」= 08:00–09:40 的连续区间；如果页面自带作息时间表，以页面的时间为准）；\n' +
    '- room：上课教室（务必认真提取！含楼栋名与门牌号，如「教A-201」「一教B203」「博学楼301」「3教405」，网页里写「教室/上课地点/地点」或课程名下方/旁边紧跟的房间号都是教室；线上课填「线上」。页面上明确给了教室就绝不能留空，也不要把教室混进 name 或 weeks；页面确实完全没给教室时才填 ""；\n' +
    '- teacher：任课教师姓名（重要字段，页面上出现的「教师：张三」「主讲：李四」「任课教师 王五」「张三（副教授）」以及课程名/教室前后的人名都要提取！支持 2–4 个汉字及复姓如「欧阳建国」，去掉「（教授）」「（讲师）」「教师：」这类标签，只留姓名如「张三」「李建国」「欧阳建国」；绝不把教师姓名混进 name 或 room；页面上确实完全没有教师时才填 ""）；\n' +
    '- weeks：上课周期的原文（如「1-16周」「1-8,10-16周」「单周」「双周」）；\n' +
    '- week_start / week_end：起止周（整数，如 1 和 16；单周 / 双周也给出覆盖的周范围）；week_parity：all（每周）/ odd（单周）/ even（双周）。\n' +
    '\n' +
    '解析规则：\n' +
    '- 课表常见形态是一周一张表：行是节次 / 时间，列是星期，或每行「星期X 第N节 课程名 教室 周次」；请结合表头理解每个格子属于星期几、第几节；格子里的每个时间段分别输出一条；\n' +
    '- 同一门课在不同星期 / 不同时间段 / 不同教室 / 不同周次，各输出一条；\n' +
    '- 一门课列表里出现多个周次段（如 1-8,10-16周）时，weeks 保留原文，week_start 取最早周、week_end 取最晚周；\n' +
    '- 页面里如果列出了作息时间表（如「第1节 08:00-08:45」），请用它来换算节次；\n' +
    '- 忽略导航、按钮、学期说明、考试周、校历等非上课条目；不要编造页面上没有的课；\n' +
    '- 没有识别到任何课程时输出 {"courses":[]}。\n' +
    '\n' +
    '只输出 JSON 对象，不要 Markdown 或解释：\n' +
    '{"courses":[{"name":"高等数学","day":1,"start":"08:00","end":"09:40","room":"教A-201","teacher":"张三","weeks":"1-16周","week_start":1,"week_end":16,"week_parity":"all"}]}';
  var COURSE_DAY_LABELS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
  var COURSE_PERIOD_TIMES = [['08:00', '08:45'], ['08:55', '09:40'], ['10:00', '10:45'], ['10:55', '11:40'], ['14:00', '14:45'], ['14:55', '15:40'], ['16:00', '16:45'], ['16:55', '17:40'], ['19:00', '19:45'], ['19:55', '20:40'], ['20:50', '21:35'], ['21:40', '22:25']];

  function courseDayNumber(v) {
    if (v == null || typeof v === 'boolean') return null;
    if (typeof v === 'number') { var n = Math.floor(v); return n >= 1 && n <= 7 ? n : null; }
    var s = String(v).trim();
    if (!s) return null;
    if (/^\d+$/.test(s)) return courseDayNumber(parseInt(s, 10));
    var m = /(?:周|星期|礼拜)\s*([一二三四五六日天])/.exec(s);
    if (m) return '一二三四五六日天'.indexOf(m[1]) + 1;
    var low = s.toLowerCase(), keys = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];
    for (var i = 0; i < keys.length; i++) if (low.indexOf(keys[i]) === 0) return i + 1;
    return null;
  }
  function periodRange(value, periodTimes) {
    var rawTimes = (periodTimes && periodTimes.length) ? periodTimes : COURSE_PERIOD_TIMES;
    var times = [];
    rawTimes.forEach(function (entry) {
      var a, b;
      if (entry && typeof entry === 'object' && Object.prototype.toString.call(entry) !== '[object Array]') { a = entry.start; b = entry.end; }
      else if (Object.prototype.toString.call(entry) === '[object Array]' && entry.length >= 2) { a = entry[0]; b = entry[1]; }
      var s = minuteOf(a), e = minuteOf(b);
      if (s != null && e != null && e > s) times.push([s, e]);
    });
    if (!times.length) times = COURSE_PERIOD_TIMES.map(function (p) { return [minuteOf(p[0]), minuteOf(p[1])]; });
    var nums = [];
    if (Object.prototype.toString.call(value) === '[object Array]') {
      value.forEach(function (v) { if (/^\d+$/.test(String(v).trim())) nums.push(parseInt(v, 10)); });
    } else {
      var re = /\d{1,2}/g, m, str = String(value == null ? '' : value);
      while ((m = re.exec(str)) !== null) nums.push(parseInt(m[0], 10));
    }
    nums = nums.filter(function (n) { return n >= 1 && n <= times.length; });
    if (!nums.length) return null;
    var a = Math.min.apply(null, nums), b = Math.max.apply(null, nums);
    var s = times[a - 1][0], e = times[b - 1][1];
    if (s == null || e == null || e <= s) return null;
    return [s, e];
  }
  function normalizeCourse(data, periodTimes) {
    if (!data || typeof data !== 'object') return null;
    var name = String(data.name || data.title || data.course || '').replace(/\s+/g, ' ').replace(/^[ ，,;；|]+|[ ，,;；|]+$/g, '').slice(0, 40);
    if (!name) return null;
    var day = courseDayNumber(data.day != null ? data.day : data.weekday);
    if (day == null) return null;
    var sm = minuteOf(data.start), em = minuteOf(data.end);
    if ((sm == null || em == null) && (data.periods != null || data.period != null)) {
      var pr = periodRange(data.periods != null ? data.periods : data.period, periodTimes);
      if (pr) { sm = pr[0]; em = pr[1]; }
    }
    if (sm == null || em == null || em <= sm) return null;
    var rawRoom = data.room != null ? data.room : (data.classroom != null ? data.classroom : (data.location != null ? data.location : (data['教室'] != null ? data['教室'] : (data['上课地点'] != null ? data['上课地点'] : data['地点']))));
    if (Object.prototype.toString.call(rawRoom) === '[object Array]') rawRoom = rawRoom.join(' ');
    var room = String(rawRoom || '').replace(/\s+/g, ' ').replace(/^[ ，,;；|]+|[ ，,;；|()（）]+$/g, '').slice(0, 40);
    var weeks = String(data.weeks || '').trim().slice(0, 40);
    var parity = String(data.week_parity || data.parity || '').trim().toLowerCase();
    if (['all', 'odd', 'even'].indexOf(parity) < 0) {
      parity = (weeks.indexOf('单') >= 0 && weeks.indexOf('双') < 0) ? 'odd' : ((weeks.indexOf('双') >= 0 && weeks.indexOf('单') < 0) ? 'even' : 'all');
    }
    var ws = parseInt(data.week_start, 10), we = parseInt(data.week_end, 10);
    if (isNaN(ws) || isNaN(we) || ws < 1 || we < 1 || ws > we) {
      var wm = /(\d{1,2})\s*[-–—~～至]\s*(\d{1,2})\s*周/.exec(weeks);
      if (wm) { ws = Math.min(parseInt(wm[1], 10), parseInt(wm[2], 10)); we = Math.max(parseInt(wm[1], 10), parseInt(wm[2], 10)); }
      else {
        var w1 = /(\d{1,2})\s*周/.exec(weeks);
        if (isNaN(ws) && w1) { ws = parseInt(w1[1], 10); we = ws; }
        if (isNaN(ws) || ws < 1) ws = 1;
        if (isNaN(we) || we < ws) we = Math.max(ws, 16);
      }
    }
    var rawTeacher = data.teacher != null ? data.teacher : (data.teacher_name != null ? data.teacher_name : (data.teacherName != null ? data.teacherName : (data['教师'] != null ? data['教师'] : (data['授课教师'] != null ? data['授课教师'] : (data['教师姓名'] != null ? data['教师姓名'] : data['老师'])))));
    if (Object.prototype.toString.call(rawTeacher) === '[object Array]') rawTeacher = rawTeacher.join('、');
    var teacher = String(rawTeacher || '').replace(/^(?:任课教师|主讲教师|教师|老师)\s*[:：]\s*/, '').replace(/\s+/g, ' ').replace(/^[ ，,;；|]+|[ ，,;；|]+$/g, '').slice(0, 24);
    if (!weeks) weeks = ws + '-' + we + '周' + (parity === 'odd' ? '（单周）' : parity === 'even' ? '（双周）' : '');
    var semId = data.semesterId != null ? String(data.semesterId) : (data.semester_id != null ? String(data.semester_id) : '');
    return { semesterId: semId, name: name, day: day, start: clockText(sm), end: clockText(em), room: room, teacher: teacher, weeks: weeks, week_start: ws, week_end: we, week_parity: parity };
  }
  function normalizeCourses(items, periodTimes) {
    var out = [], seen = {}, byKey = {};
    (items || []).forEach(function (it) {
      var c = normalizeCourse(it, periodTimes);
      if (!c) return;
      var key = [c.semesterId || '', c.name, c.day, c.start, c.end, c.weeks].join('|');
      if (seen[key]) {
        // 同一节课重复导入时，若旧记录缺少教室则回填新抓到的教室（不覆盖已有教室）
        var prevC = byKey[key];
        if (prevC && !prevC.room && c.room) prevC.room = c.room;
        if (prevC && !prevC.teacher && c.teacher) prevC.teacher = c.teacher;
        return;
      }
      seen[key] = true;
      byKey[key] = c;
      out.push(c);
    });
    out.sort(function (a, b) {
      if (a.day !== b.day) return a.day - b.day;
      var sa = minuteOf(a.start) || 0, sb = minuteOf(b.start) || 0;
      if (sa !== sb) return sa - sb;
      return a.name < b.name ? -1 : (a.name > b.name ? 1 : 0);
    });
    return out;
  }
  function loadCourses() { var raw = readStore(KEYS.courses, []); return normalizeCourses(Array.isArray(raw) ? raw : [], timetablePeriods(loadTimetable())); }
  function saveCourses(list) { writeStore(KEYS.courses, normalizeCourses(list || [], timetablePeriods(loadTimetable()))); }

  // ---- 学期与本周课程 ----
  function defaultSemesterStart() { var now = new Date(); return dateKey(addDays(now, -weekdayIndex(now))); }
  function parseDateOnly(s) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(s == null ? '' : s));
    return m ? new Date(parseInt(m[1], 10), parseInt(m[2], 10) - 1, parseInt(m[3], 10)) : null;
  }
  function daysBetween(a, b) {
    return Math.round((Date.UTC(b.getFullYear(), b.getMonth(), b.getDate()) - Date.UTC(a.getFullYear(), a.getMonth(), a.getDate())) / 86400000);
  }
  function copyCourse(c, sid) {
    var o = {};
    for (var k in c) if (Object.prototype.hasOwnProperty.call(c, k)) o[k] = c[k];
    o.semesterId = sid;
    return o;
  }
  function loadSemesters() {
    var store = readStore(KEYS.semesters, null);
    var list = store && Object.prototype.toString.call(store.list) === '[object Array]'
      ? store.list.filter(function (s) { return s && s.id && s.name; }).map(function (s) { return { id: String(s.id), name: String(s.name).slice(0, 20), startDate: String(s.startDate || defaultSemesterStart()).slice(0, 10) }; })
      : [];
    if (!list.length) {
      list = [{ id: 's' + Date.now(), name: '当前学期', startDate: defaultSemesterStart() }];
      store = { currentId: list[0].id, list: list };
      writeStore(KEYS.semesters, store);
    } else if (!store || store.currentId == null) {
      store = { currentId: list[0].id, list: list };
      writeStore(KEYS.semesters, store);
    }
    // 迁移旧课程：没有学期归属的归到第一个学期
    var rawCourses = readStore(KEYS.courses, []);
    if (Object.prototype.toString.call(rawCourses) === '[object Array]' && rawCourses.length) {
      var changed = false, firstId = list[0].id;
      var fixed = rawCourses.map(function (c) {
        if (c && !c.semesterId && !c.semester_id) { changed = true; return copyCourse(c, firstId); }
        return c;
      });
      if (changed) writeStore(KEYS.courses, fixed);
    }
    var cur = store.currentId;
    if (!list.some(function (s) { return s.id === cur; })) cur = list[0].id;
    if (store.currentId !== cur) { store = { currentId: cur, list: list }; writeStore(KEYS.semesters, store); }
    return store;
  }
  function saveSemesters(store) { writeStore(KEYS.semesters, store); }
  function currentSemester() {
    var st = loadSemesters();
    for (var i = 0; i < st.list.length; i++) if (st.list[i].id === st.currentId) return st.list[i];
    return st.list[0];
  }
  function semesterCourses(semId) {
    var sid = String(semId == null ? currentSemester().id : semId);
    return loadCourses().filter(function (c) { return String(c.semesterId || '') === sid; });
  }
  function weekInfo(startDate, now) {
    now = now || new Date();
    var start = parseDateOnly(startDate) || new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var sm = addDays(start, -weekdayIndex(start));
    var today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var weekNo = Math.floor(daysBetween(sm, today) / 7) + 1;
    if (weekNo < 1) return { week: weekNo, start: sm, end: addDays(sm, 6), days: [] };
    var ws = addDays(sm, (weekNo - 1) * 7);
    var days = [];
    for (var i = 0; i < 7; i++) days.push(addDays(ws, i));
    return { week: weekNo, start: ws, end: addDays(ws, 6), days: days };
  }
  function courseInWeek(c, weekNo) {
    var ws = parseInt(c.week_start, 10); if (!isFinite(ws)) ws = 1;
    var we = parseInt(c.week_end, 10); if (!isFinite(we)) we = 16;
    if (ws > we) { var tmp = ws; ws = we; we = tmp; }
    if (weekNo < ws || weekNo > we) return false;
    var parity = String(c.week_parity || 'all');
    if (parity === 'odd' && weekNo % 2 === 0) return false;
    if (parity === 'even' && weekNo % 2 === 1) return false;
    return true;
  }
  // ---- 课程 → 排程占用（排程避开上课时间，与 core.course_busy_by_date 一致） ----
  function busyRanges(busy) {
    var raw = [];
    (busy || []).forEach(function (item) {
      var a = null, b = null;
      if (item && typeof item === 'object' && !(item instanceof Array)) { a = item.start; b = item.end; }
      else if (item instanceof Array && item.length >= 2) { a = item[0]; b = item[1]; }
      else return;
      var s = typeof a === 'number' ? a : minuteOf(a), e = typeof b === 'number' ? b : minuteOf(b);
      if (s != null && e != null && e > s) raw.push([s, e]);
    });
    raw.sort(function (x, y) { return (x[0] - y[0]) || (x[1] - y[1]); });
    var merged = [];
    raw.forEach(function (p) {
      if (merged.length && p[0] <= merged[merged.length - 1][1]) merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], p[1]);
      else merged.push([p[0], p[1]]);
    });
    return merged;
  }
  function subtractBusyIntervals(start, end, busy) {
    var s0 = typeof start === 'number' ? start : minuteOf(start), e0 = typeof end === 'number' ? end : minuteOf(end);
    if (s0 == null || e0 == null || e0 <= s0) return [];
    var free = [], cursor = s0;
    busyRanges(busy).forEach(function (p) {
      if (p[1] <= cursor || p[0] >= e0) return;
      if (p[0] > cursor) free.push([cursor, Math.min(p[0], e0)]);
      cursor = Math.max(cursor, p[1]);
    });
    if (cursor < e0) free.push([cursor, e0]);
    return free;
  }
  function semesterWeekNo(startDate, day) {
    var base = parseDateOnly(startDate) || new Date();
    base = new Date(base.getFullYear(), base.getMonth(), base.getDate());
    var monday = addDays(base, -weekdayIndex(base));
    var target = day instanceof Date ? new Date(day.getFullYear(), day.getMonth(), day.getDate()) : (parseDateOnly(day) || new Date());
    return Math.floor(daysBetween(monday, target) / 7) + 1;
  }
  function courseBusyByDate(courses, semesterStart, startDay, endDay) {
    var out = {};
    if (!(courses instanceof Array) || !courses.length || !startDay || !endDay) return out;
    var day = new Date(startDay.getFullYear(), startDay.getMonth(), startDay.getDate());
    var end = new Date(endDay.getFullYear(), endDay.getMonth(), endDay.getDate());
    while (day.getTime() <= end.getTime()) {
      var wn = semesterStart ? semesterWeekNo(semesterStart, day) : null;
      if (wn !== null && wn < 1) { day = addDays(day, 1); continue; }
      var busy = [];
      courses.forEach(function (c) {
        if (!c) return;
        if (parseInt(c.day, 10) !== weekdayIndex(day) + 1) return;
        if (wn !== null && !courseInWeek(c, wn)) return;
        var s = minuteOf(c.start), e = minuteOf(c.end);
        if (s != null && e != null && e > s) busy.push([s, e, c.name || '课程']);
      });
      if (busy.length) {
        busy.sort(function (x, y) { return (x[0] - y[0]) || (x[1] - y[1]); });
        out[dateKey(day)] = busy;
      }
      day = addDays(day, 1);
    }
    return out;
  }
  function busyForDate(busyMap, day, courses, semesterStart) {
    var key = dateKey(day);
    if (busyMap && busyMap[key]) return busyMap[key];
    if (!courses || !courses.length) return [];
    return courseBusyByDate(courses, semesterStart, day, day)[key] || [];
  }

  // 把当前学期课程按周次展开成 {dateKey: [课程时间块]}，供首页今日 / 日历 / 排程页同步显示
  function courseOccurrencesByDate(courses, semesterStart, startDay, endDay) {
    var out = {};
    if (!(courses instanceof Array) || !courses.length || !startDay || !endDay) return out;
    var day = new Date(startDay.getFullYear(), startDay.getMonth(), startDay.getDate());
    var end = new Date(endDay.getFullYear(), endDay.getMonth(), endDay.getDate());
    if (end.getTime() < day.getTime()) return out;
    while (day.getTime() <= end.getTime()) {
      var wn = semesterStart ? semesterWeekNo(semesterStart, day) : null;
      if (wn !== null && wn < 1) { day = addDays(day, 1); continue; }
      var items = [], key = dateKey(day), states = loadCourseStates();
      courses.forEach(function (c) {
        if (!c) return;
        if (parseInt(c.day, 10) !== weekdayIndex(day) + 1) return;
        if (wn !== null && !courseInWeek(c, wn)) return;
        var s = minuteOf(c.start), e = minuteOf(c.end);
        if (s == null || e == null || e <= s) return;
        var title = c.name || '课程', sTxt = clockText(s), eTxt = clockText(e);
        var stKey = [key, title, sTxt, eTxt].join('|');
        var st = states[stKey] && typeof states[stKey] === 'object' ? states[stKey] : {};
        // 课程不需要点击完成：过了下课时间就自动视为已完成（灰色）
        var endStamp = day.getTime() + e * 60000;
        items.push({
          id: stKey, courseKey: stKey, date: key, start: sTxt, end: eTxt, s: s, e: e,
          title: title, subject: courseSubject(title), room: c.room || '',
          isCourse: true, is_course: true,
          status: endStamp <= Date.now() ? 'done' : 'todo',
          priority: ['high', 'medium', 'low'].indexOf(st.priority) >= 0 ? st.priority : 'medium'
        });
      });
      if (items.length) {
        items.sort(function (a, b) { return (a.s - b.s) || (a.title < b.title ? -1 : (a.title > b.title ? 1 : 0)); });
        out[key] = items;
      }
      day = addDays(day, 1);
    }
    return out;
  }

  // 按日期确定该天属于哪个学期（不受「当前切换到哪个学期」影响）：
  // 日期在某学期有效周次内（至少 16 周，或课程最大结课周）即视为学期仍在；多学期重叠时取开学日期更晚的那个
  function semesterContextForDate(day) {
    var d = day instanceof Date ? new Date(day.getFullYear(), day.getMonth(), day.getDate()) : parseDateOnly(day);
    if (!d) return { semId: '', courses: [], startDate: '' };
    var store = loadSemesters(), all = loadCourses();
    var best = null, bestStartMs = -1;
    store.list.forEach(function (s) {
      var st = parseDateOnly(s.startDate);
      if (!st || st.getTime() > d.getTime()) return;
      var wn = semesterWeekNo(s.startDate, d);
      if (wn < 1) return;
      var maxW = 16, sc = [];
      all.forEach(function (c) {
        if (c && String(c.semesterId || '') === String(s.id)) {
          sc.push(c);
          var we = parseInt(c.week_end, 10) || 16;
          if (we > maxW) maxW = we;
        }
      });
      if (wn > maxW) return;
      if (st.getTime() >= bestStartMs) {
        best = { semId: String(s.id), courses: sc, startDate: s.startDate };
        bestStartMs = st.getTime();
      }
    });
    return best || { semId: '', courses: [], startDate: '' };
  }
  // 日历 / 首页 / 时间轴统一入口：按每一天的日期展开对应学期课程
  function courseOccBySemesterDate(startDay, endDay) {
    var out = {};
    if (!startDay || !endDay) return out;
    var day = new Date(startDay.getFullYear(), startDay.getMonth(), startDay.getDate());
    var end = new Date(endDay.getFullYear(), endDay.getMonth(), endDay.getDate());
    if (end.getTime() < day.getTime()) return out;
    var buckets = [], bySem = {};
    while (day.getTime() <= end.getTime()) {
      var ctx = semesterContextForDate(day);
      var b = bySem[ctx.semId];
      if (!b) { b = { ctx: ctx, days: [] }; bySem[ctx.semId] = b; buckets.push(b); }
      b.days.push(new Date(day.getTime()));
      day = addDays(day, 1);
    }
    buckets.forEach(function (b) {
      if (!b.ctx.courses.length) return;
      b.days.forEach(function (d) {
        var m = courseOccurrencesByDate(b.ctx.courses, b.ctx.startDate, d, d);
        var k = dateKey(d);
        if (m[k] && m[k].length) out[k] = m[k];
      });
    });
    return out;
  }

  function coursesForWeek(courses, weekNo) {
    return (courses || []).filter(function (c) { return c && courseInWeek(c, weekNo); }).slice().sort(function (a, b) {
      if (a.day !== b.day) return a.day - b.day;
      var sa = minuteOf(a.start) || 0, sb = minuteOf(b.start) || 0;
      if (sa !== sb) return sa - sb;
      return a.name < b.name ? -1 : (a.name > b.name ? 1 : 0);
    });
  }

  function looksLikeCourseRoom(t) {
    var s = String(t || '').trim(); if (!s || s.length > 24) return false;
    if (/^(线上|网课|在线教学|线上教学|腾讯会议|操场|运动场|体育场)$/.test(s)) return true;
    if (/^\d{3}$/.test(s)) return true;
    if (/教室|教学楼|实验楼|机房|实验室|报告厅|体育馆|校区|讲堂/.test(s)) return true;
    if (/[教楼馆室]/.test(s) && /\d/.test(s)) return true;
    if (/[\u4e00-\u9fff]?[A-Za-z]\s*[-－]\s*\d{1,4}$/.test(s)) return true;
    if (/(?:[A-Za-z]{1,4}\s*[-－]?\s*)?[A-Za-z]?\d{1,2}[-－]\d{2,4}$/.test(s)) return true;
    if (/^[A-Za-z]{1,3}\d{3,4}$/.test(s)) return true;
    return false;
  }
  function looksLikeCourseName(t) {
    var s = String(t || '').trim(); if (s.length < 2) return false;
    if (/^[\d\s.,%()（）\-–—\/]+$/.test(s)) return false;
    if (/(老师|教授|讲师|助教|学分|学时|人数|选课|考试|考查|必修|选修|限选|任选)$/.test(s)) return false;
    return /[\u4e00-\u9fff]{2,}|[A-Za-z]{3,}/.test(s);
  }
  function ruleParseCourses(text, periodTimes) {
    var source = String(text == null ? '' : text).replace(/\r\n?/g, '\n');
    var colDays = {}, colCount = 0, lines = [];
    source.split(/[\n；;]+/).forEach(function (rawLine) {
      if (!rawLine.trim()) return;
      var cells = rawLine.split(/[|｜]/).map(function (c) { return c.replace(/\s+/g, ' ').trim(); });
      // 去掉由「… |」结尾产生的末尾空单元格，保留中间空列以维持星期索引对齐
      while (cells.length > 1 && cells[cells.length - 1] === '' && /[|｜]\s*$/.test(rawLine)) cells.pop();
      var mapped = {}, cnt = 0;
      cells.forEach(function (cell, idx) {
        var cm = /^(?:周|星期|礼拜)\s*([一二三四五六日天])$/.exec(cell);
        if (cm) { mapped[idx] = '一二三四五六日天'.indexOf(cm[1]) + 1; cnt++; }
      });
      // 真正的星期表头行（≥2 个纯「周一/星期X」表头，或首格就是星期且无时刻）：记录列→星期映射
      if (cnt >= 2 || (cnt >= 1 && !/\d{1,2}\s*[:：]\s*\d{2}/.test(rawLine) && cells.length <= cnt + 1 && /^(节次|时间|第\d+节)?$/.test(cells[0] || ''))) {
        colDays = mapped; colCount = cnt;
        return;
      }
      // 已识别表头后的数据行：按列索引映射到对应星期（纯「第1-2节」无时刻的行也必须走这里！）
      if (colCount && cells.length >= 2) {
        var first = cells[0];
        Object.keys(colDays).forEach(function (idx) {
          var i = parseInt(idx, 10);
          if (i < cells.length && cells[i]) lines.push(COURSE_DAY_LABELS[colDays[i] - 1] + ' ' + first + ' ' + cells[i]);
        });
        return;
      }
      lines.push(rawLine);
    });
    var out = [];
    lines.forEach(function (rawLine) {
      var line = rawLine.replace(/[ \t\u3000]+/g, ' ').trim();
      line = line.replace(/([\u4e00-\u9fff]{2,4})\s*[（(]\s*(?:教授|副教授|讲师|助教|博士|硕士|高级讲师)\s*[）)]/g, '$1');
      line = line.replace(/[（(]\s*(?:教授|副教授|讲师|助教|博士|硕士)\s*[）)]/g, ' ');
      if (line.length < 4) return;
      var dm = /(?:周|星期|礼拜)\s*([一二三四五六日天])/.exec(line); if (!dm) return;
      var day = '一二三四五六日天'.indexOf(dm[1]) + 1;
      var used = [dm[0]], sm = null, em = null;
      var tm = /(\d{1,2})\s*[:：]\s*(\d{2})\s*(?:[-–—~～至到]+)\s*(\d{1,2})\s*[:：]\s*(\d{2})/.exec(line);
      if (tm) { sm = parseInt(tm[1], 10) * 60 + parseInt(tm[2], 10); em = parseInt(tm[3], 10) * 60 + parseInt(tm[4], 10); used.push(tm[0]); }
      else {
        var pm = /(?:第\s*)?(\d{1,2})\s*(?:[-–—~～至到、,]\s*(?:第\s*)?(\d{1,2})\s*)?节/.exec(line);
        if (pm) { var pr = periodRange(pm[2] ? [pm[1], pm[2]] : [pm[1]], periodTimes); if (pr) { sm = pr[0]; em = pr[1]; used.push(pm[0]); } }
      }
      if (sm == null || em == null || em <= sm) return;
      // 先整块移除带括号的周次（如「（1-16周）」「(1-8,10-16周)」），避免留下半个括号
      var wm = /[（(]\s*(\d{1,2})\s*[-–—~～至]\s*(\d{1,2})\s*周[^（）()]*[）)]/.exec(line) || /(\d{1,2})\s*[-–—~～至]\s*(\d{1,2})\s*周/.exec(line);
      var w1 = null;
      var weeks = '', parity = 'all', ws = 1, we = 16;
      if (wm) {
        ws = Math.min(parseInt(wm[1], 10), parseInt(wm[2], 10)); we = Math.max(parseInt(wm[1], 10), parseInt(wm[2], 10));
        weeks = wm[0].replace(/^[（(]|[）)]$/g, '');
        used.push(wm[0]);
      } else {
        w1 = /[（(]\s*(?:第\s*)?(\d{1,2})\s*周[^（）()]*[）)]/.exec(line) || /(?:第\s*)?(\d{1,2})\s*周/.exec(line);
        if (w1) { ws = we = parseInt(w1[1], 10); weeks = w1[0].replace(/^[（(]|[）)]$/g, ''); used.push(w1[0]); }
      }
      var afterWeeks = wm ? line.slice(wm.index + wm[0].length, wm.index + wm[0].length + 12) : line;
      var head = line.slice(0, dm.index);
      var oddHit = (/单/.test(afterWeeks) && !/双/.test(afterWeeks)) || /单周/.test(head);
      var evenHit = (/双/.test(afterWeeks) && !/单/.test(afterWeeks)) || /双周/.test(head);
      if (oddHit && !evenHit) { parity = 'odd'; weeks = weeks.indexOf('单') >= 0 ? weeks : (weeks ? weeks + '（单周）' : '单周'); }
      else if (evenHit && !oddHit) { parity = 'even'; weeks = weeks.indexOf('双') >= 0 ? weeks : (weeks ? weeks + '（双周）' : '双周'); }
      var rest = line;
      used.forEach(function (p) { if (p) rest = rest.replace(p, ' '); });
      rest = rest.replace(/(?:周|星期|礼拜)\s*[一二三四五六日天]/g, ' ').replace(/[（(]?\s*(?:单周|双周|单|双)\s*[）)]?/g, function (m0) { return m0.replace(/单|双/g, '') || ' '; });
      rest = rest.replace(/[（(]\s*[）)]/g, ' ').replace(/[ \t\u3000]+/g, ' ').trim();
      var rawTokens = rest.split(/[|｜\t /]+/).map(function (t2) {
        return t2.replace(/^(?:教室|上课地点|地点)[:：]?/, '').replace(/^[ ，,;；|·.、\-–—()（）]+|[ ，,;；|·.、\-–—()（）]+$/g, '');
      }).filter(function (t2) { return t2 && t2 !== '室'; });
      // 课名与教室连在一起没空格时（如「高等数学教A-201」「大学英语B203」），逐 token 拆成课名与教室两个片段
      var tokens = [];
      rawTokens.forEach(function (tok) {
        var gm = /^([\u4e00-\u9fff]{2,}?)(?:教室[:：])?([A-Za-z]*教[A-Za-z]{0,2}[-－]?\d{2,4}(?:[-－][A-Za-z0-9]{1,4})?|[A-Za-z]{1,3}\d{3,4})$/.exec(tok);
        if (gm && !/教学|楼|馆|校区/.test(gm[1]) && looksLikeCourseName(gm[1]) && looksLikeCourseRoom(gm[2])) {
          tokens.push(gm[1], gm[2]);
        } else {
          tokens.push(tok);
        }
      });
      var room = '', name = '', nameIdx = -1;
      tokens.forEach(function (tok) {
        var clean = tok.replace(/^(?:教室|上课地点|地点)[:：]?/, '').trim();
        if (!room && clean && looksLikeCourseRoom(clean)) room = clean.slice(0, 40);
      });
      // 课名优先选「最像课程名」的 token：避免把教师姓名（紧跟在课程后的人名）或纯位置词当课名
      for (var ni = 0; ni < tokens.length; ni++) {
        var tname = tokens[ni];
        if (tname === room || looksLikeCourseRoom(tname)) continue;
        if (!looksLikeCourseName(tname)) continue;
        if (/^(?:[张王李赵刘陈杨黄周吴徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭]{1}[一-龥]{1,2})$/.test(tname) && name) continue;
        name = tname; nameIdx = ni; break;
      }
      if (!name) return;
      name = name.replace(/[（(【\[]+$/, '').trim();
      if (name.length < 2) return;
      var teacher = '';
      var tLabel = /(?:任课教师|授课教师|教师|主讲教师|主讲|老师)\s*[:：]\s*([\u4e00-\u9fff](?:\s?[\u4e00-\u9fff]){1,3})/.exec(line) ||
        /(?:任课教师|授课教师|教师|主讲教师|主讲)\s+([\u4e00-\u9fff]{2,4})(?=[\s，,;；|]|$)/.exec(line);
      if (tLabel) {
        teacher = tLabel[1].replace(/\s+/g, '');
        if (!/^[\u4e00-\u9fff]{2,4}$/.test(teacher)) teacher = '';
      }
      if (!teacher) {
        // 先去掉「老师/教授/讲师」后缀得到纯姓名候选；同时把相邻单字（如「李」「明」）合并考虑
        var candList = [];
        for (var ci2 = 0; ci2 < tokens.length; ci2++) {
          var tk = tokens[ci2];
          if (tk === name || tk === room || looksLikeCourseRoom(tk)) continue;
          if (looksLikeCourseRoom(tk)) continue;
          if (ci2 === nameIdx && tk === name) continue;
          // 仅接受与 name 不同的剩余 token；跳过课程名、教室、纯职称词与非姓名教学词
          var bare = tk.replace(/(?:教授|副教授|讲师|助教)$/, '');
          if (!bare) continue;
          candList.push({ text: bare, orig: tk, single: bare.length === 1 && /^[\u4e00-\u9fff]$/.test(bare) });
        }
        var notNameRe = /^(?:实验|上机|习题|辅导|讨论|必修|选修|限选|任选|学分|学时|考查|考试|讲课|授课|班级|本科|研究生|教授|副教授|讲师|助教|单周|双周|周次|地点|教室|课程|教师|老师)$/;
        for (var k2 = 0; k2 < candList.length; k2++) {
          var item = candList[k2], pick = item.text;
          if (item.single && k2 + 1 < candList.length && candList[k2 + 1].single) pick = item.text + candList[k2 + 1].text;
          if (notNameRe.test(pick) || pick === name) continue;
          if (!/^[\u4e00-\u9fff]{2,4}$/.test(pick)) continue;
          // 避开明显以课程/学科字结尾的词（如「口语」「听力」「实验」等可能是被拆碎的课程名片段）
          if (/[周节班课]$/.test(pick)) continue;
          teacher = pick;
          break;
        }
      }
      out.push({ name: name, day: day, start: clockText(sm), end: clockText(em), room: room, teacher: teacher.slice(0, 24), weeks: weeks || (ws + '-' + we + '周'), week_start: ws, week_end: we, week_parity: parity });
    });
    return normalizeCourses(out, periodTimes);
  }

  function parseCourseList(payload, periodTimes) {
    var data = payload;
    if (data && typeof data === 'object' && !(data instanceof Array)) {
      var keys = ['courses', 'items', 'list', 'data', 'lessons', 'schedule'], picked = null;
      for (var i = 0; i < keys.length; i++) if (data[keys[i]] instanceof Array) { picked = data[keys[i]]; break; }
      if (!picked && data.course && typeof data.course === 'object') picked = [data.course];
      if (!picked) throw 'bad_response';
      data = picked;
    }
    if (!(data instanceof Array)) throw 'bad_response';
    return normalizeCourses(data, periodTimes);
  }
  var LOGIN_HINTS = ['用户登录', '统一身份认证', '扫码登录', '微信扫码', '忘记密码', '请先登录', '登录超时', '重新登录', '账号登录', '密码登录', '验证码登录', '用户认证'];
  var LOGIN_PAGE_MESSAGE = '该网址需要先登录教务系统。已为你打开应用内网页，登录后进入课表页，点顶部「抓取当前页」即可由 AI 自动识别课程；也可在浏览器登录后把课表文字或网页源代码粘贴到下面点「从文本提取」。';
  function looksLikeLoginPage(text) {
    var compact = String(text == null ? '' : text).replace(/\s+/g, '');
    if (!compact || compact.length > 800) return false;
    var hits = 0;
    LOGIN_HINTS.forEach(function (h) { if (compact.indexOf(h) >= 0) hits++; });
    if (hits >= 2) return true;
    return hits >= 1 && compact.length < 220;
  }
  var HTML_SKIP_TAGS = /^(script|style|noscript|template|svg|head|iframe)$/;
  var HTML_BLOCK_TAGS = /^(p|div|li|ul|ol|h[1-6]|section|article|header|footer|tr|td|th|table|tbody|thead|nav|form|button|option|dt|dd|caption)$/;
  function htmlNodeText(root) {
    var parts = [];
    (function walk(node) {
      if (!node) return;
      if (node.nodeType === 3) { parts.push(node.nodeValue || ''); return; }
      if (node.nodeType !== 1) return;
      var tag = String(node.tagName || '').toLowerCase();
      if (HTML_SKIP_TAGS.test(tag)) return;
      if (tag === 'br') { parts.push('\n'); return; }
      var block = HTML_BLOCK_TAGS.test(tag);
      if (block) parts.push(' ');
      for (var i = 0; i < node.childNodes.length; i++) walk(node.childNodes[i]);
      if (block) parts.push(' ');
    })(root);
    return parts.join('').replace(/[ \t\u3000]+/g, ' ').replace(/ ?\n ?/g, '\n').replace(/\n{2,}/g, '\n').trim();
  }
  function stripHtmlToText(html) {
    var s = String(html == null ? '' : html);
    if (/<[a-z][\s\S]*>/i.test(s)) {
      try {
        if (typeof DOMParser === 'function') {
          var doc = new DOMParser().parseFromString(s, 'text/html');
          if (doc && doc.body) {
            [].slice.call(doc.querySelectorAll('script,style,noscript,template,svg,head,iframe')).forEach(function (n) { if (n.parentNode) n.parentNode.removeChild(n); });
            var rows = [];
            [].slice.call(doc.querySelectorAll('tr')).forEach(function (tr) {
              var cells = [];
              [].slice.call(tr.querySelectorAll('td,th')).forEach(function (td) { cells.push(htmlNodeText(td).replace(/\s+/g, ' ')); });
              if (cells.some(function (c) { return c; })) rows.push(cells.join(' | '));
            });
            if (rows.length) return rows.join('\n');
            return htmlNodeText(doc.body).replace(/\s+/g, ' ').trim();
          }
        }
      } catch (e) {}
      s = s.replace(/<script[\s\S]*?<\/script>/gi, ' ').replace(/<style[\s\S]*?<\/style>/gi, ' ').replace(/<br\s*\/?>/gi, ' ').replace(/<\/(td|th)>/gi, ' | ').replace(/<\/tr>/gi, '\n').replace(/<\/div>|<\/p>/gi, ' ').replace(/<[^>]+>/g, ' ');
    }
    return s.replace(/[ \t\u3000]+/g, ' ').replace(/\n{2,}/g, '\n').trim();
  }
  function getTextUrl(url, timeoutMs) {
    return new Promise(function (resolve, reject) {
      var target = String(url || '').trim();
      if (!/^https?:\/\//i.test(target)) { reject('bad_url'); return; }
      timeoutMs = timeoutMs || 15000;
      if (window.AndroidBridge && window.AndroidBridge.getText) {
        var id = 'g' + (++reqSeq) + '_' + Date.now();
        var timer = setTimeout(function () { if (pendingReqs[id]) { delete pendingReqs[id]; reject('timeout'); } }, timeoutMs + 4000);
        pendingReqs[id] = {
          resolve: function (res) {
            clearTimeout(timer);
            if (res && res.ok) resolve(String(res.body == null ? '' : res.body));
            else if (res && res.error === 'timeout') reject('timeout');
            else if (res && res.status) reject('http:' + res.status);
            else reject('network');
          },
          reject: reject, timer: timer
        };
        try { window.AndroidBridge.getText(id, target, timeoutMs); } catch (e) { clearTimeout(timer); delete pendingReqs[id]; reject('network'); }
        return;
      }
      if (typeof fetch === 'function') {
        var timer2 = setTimeout(function () { reject('timeout'); }, timeoutMs + 2000);
        fetch(target, { method: 'GET' }).then(function (r) {
          return r.text().then(function (txt) { clearTimeout(timer2); if (!r.ok) reject('http:' + r.status); else resolve(txt); });
        }).catch(function () { clearTimeout(timer2); reject('network'); });
        return;
      }
      reject('network');
    });
  }
  function extractCoursesFromText(text) {
    var now = new Date();
    var src = String(text == null ? '' : text);
    var periodTimes = timetablePeriods(loadTimetable());
    var fromUrl = String(state.courseInputLabel || '').indexOf('从网址抓取') === 0;
    // 粘贴的是网页源代码（含 HTML 标签）时先转成纯文本，保留表格行
    if (/<[a-zA-Z][^>]*>/.test(src)) {
      var converted = stripHtmlToText(src);
      if (converted) src = converted;
    }
    if (fromUrl && looksLikeLoginPage(src)) return Promise.resolve({ mode: 'none', courses: [], message: LOGIN_PAGE_MESSAGE });
    function byRule(code) {
      var cs = ruleParseCourses(src, periodTimes);
      var prefix = (!code || code === 'missing_key') ? '未配置 DeepSeek Key，' : (fallbackInfo(code)[1] + ' ');
      if (cs.length) return { mode: 'rule', courses: cs, message: prefix + '已用本地规则识别课程，请核对。' };
      return { mode: 'none', courses: [], message: prefix + '未能识别到课程：若网址需要登录教务系统，请登录后把课表页面文字（或网页源代码）粘贴到文本框再试。' };
    }
    if (!deepseekEnabled()) return Promise.resolve(byRule('missing_key'));
    if (src.length < 8) return Promise.resolve({ mode: 'none', courses: [], message: '网页 / 文本内容太少，没有可识别的课程信息。请登录教务系统后复制课表页面内容（或网页源代码）粘贴到文本框再提取。' });
    var user = '当前时间 now：' + fmtDT(now) + '（' + WEEKDAYS[weekdayIndex(now)] + '）\n来源：' + (state.courseInputLabel || '用户粘贴的课表文字') + '\n'
      + (src.length > 16000 ? '（网页文本较长，以下为前 16000 字）\n' : '') + '课程表内容：\n<<<\n' + src.slice(0, 16000) + '\n>>>';
    return aiChat(coursePrompt(periodTimes), user, 2400).then(function (payload) {
      var list = parseCourseList(payload, periodTimes);
      if (list.length) return { mode: 'ai', courses: list, message: '' };
      return { mode: 'ai', courses: [], message: 'AI 没有从页面中识别到课程：该网址可能需要登录，或课表由登录后的脚本动态加载。请在浏览器登录后打开课表页，全选复制页面上的课表文字（或复制网页源代码中的课表表格）粘贴到下面再点「从文本提取」。' };
    }).catch(function (err) {
      return byRule(typeof err === 'string' ? err : 'api_error');
    });
  }
  // 12 个预设课程色（与桌面端一致）：只按课程名稳定分配，不在界面提供颜色设置
  function subjectTone(subject) {
    var i = (SUBJECTS || []).indexOf(String(subject == null ? '' : subject));
    return i < 0 ? Math.max(0, (SUBJECTS || []).length - 1) : i;
  }
  // 课程归到任务科目的 7 类之一（与 core.course_subject 一致），沿用任务配色
  function courseSubject(name) {
    var t = String(name == null ? '' : name).trim().toLowerCase();
    var rules = [
      ['大学英语', ['英语', '英文', 'english', '外语']],
      ['程序设计', ['程序', '编程', '计算机', '数据结构', '算法', '操作系统', '网络', '软件', '编译', '数据库', 'java', 'python', 'c语言']],
      ['高等数学', ['高等数学', '高数', '数学', '线性代数', '线代', '概率', '统计', '离散', '微积分', '物理', '化学']],
      ['通识课', ['语文', '历史', '思政', '马克思', '毛概', '体育', '艺术', '音乐', '心理', '职业', '形势']]
    ];
    for (var i = 0; i < rules.length; i++) {
      for (var j = 0; j < rules[i][1].length; j++) if (t.indexOf(rules[i][1][j]) >= 0) return rules[i][0];
    }
    return '专业课';
  }
  function courseStateKey(c) {
    c = c || {};
    return [c.date || '', c.title || c.name || '', c.start || '', c.end || ''].join('|');
  }
  function loadCourseStates() {
    var raw = readStore(KEYS.courseStates, {});
    return raw && typeof raw === 'object' && !(raw instanceof Array) ? raw : {};
  }
  function saveCourseState(key, patch) {
    var states = loadCourseStates();
    var cur = states[key] && typeof states[key] === 'object' ? states[key] : { status: 'todo', priority: 'medium' };
    cur = { status: cur.status || 'todo', priority: cur.priority || 'medium' };
    patch = patch || {};
    if (['todo', 'doing', 'done'].indexOf(patch.status) >= 0) cur.status = patch.status;
    if (['high', 'medium', 'low'].indexOf(patch.priority) >= 0) cur.priority = patch.priority;
    states[key] = cur;
    writeStore(KEYS.courseStates, states);
    return cur;
  }
  function courseTone(name) {
    var s = String(name == null ? '' : name).trim(), h = 0;
    for (var i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
    return h % 12;
  }
  // 已经上过：上课日期早于今天，或今天已下课
  function courseIsPast(c, weekDays, now) {
    now = now || new Date();
    c = c || {};
    var day = parseInt(c.day, 10) || 0;
    if (day < 1 || day > 7) return false;
    var today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var cdate;
    if (weekDays && weekDays.length >= day && weekDays[day - 1]) {
      var wd = weekDays[day - 1];
      cdate = new Date(wd.getFullYear(), wd.getMonth(), wd.getDate());
    } else {
      cdate = addDays(today, day - 1 - weekdayIndex(today));
    }
    if (cdate.getTime() < today.getTime()) return true;
    if (cdate.getTime() > today.getTime()) return false;
    var end = minuteOf(c.end);
    if (end == null) return false;
    return end <= now.getHours() * 60 + now.getMinutes() + now.getSeconds() / 60;
  }
  // 竖轴严格取「上课时间」设置里的节次：返回 [[开始分钟, 结束分钟], ...]，不画设置之外的时间
  function gridPeriodMinutes(periodTimes) {
    var source = periodTimes && periodTimes.length ? periodTimes : timetablePeriods(defaultTimetable());
    var out = [];
    (source || []).forEach(function (p) {
      var a = p instanceof Array ? p[0] : (p && p.start), b = p instanceof Array ? p[1] : (p && p.end);
      var s = minuteOf(a), e = minuteOf(b);
      if (s != null && e != null && e > s) out.push([s, e]);
    });
    if (!out.length) {
      timetablePeriods(defaultTimetable()).forEach(function (p) {
        var s = minuteOf(p[0]), e = minuteOf(p[1]);
        if (s != null && e != null && e > s) out.push([s, e]);
      });
    }
    return out;
  }
  function courseGridHtml(courses, weekDays, emptyNote, now, periodTimes) {
    courses = courses || [];
    now = now || new Date();
    var periods = gridPeriodMinutes(periodTimes);
    var rowCount = periods.length;
    var todayIdx = null, i, d;
    if (weekDays && weekDays.length) {
      for (i = 0; i < weekDays.length && i < 7; i++) {
        var wd = weekDays[i];
        if (wd && wd.getFullYear() === now.getFullYear() && wd.getMonth() === now.getMonth() && wd.getDate() === now.getDate()) { todayIdx = i; break; }
      }
    } else {
      todayIdx = weekdayIndex(now);
    }
    var slots = '';
    for (var r = 0; r < rowCount; r++) slots += '<div class="cg-slot"></div>';
    var cols = '';
    for (var day = 1; day <= 7; day++) {
      var blocks = '';
      courses.forEach(function (c) {
        if (parseInt(c.day, 10) !== day) return;
        var cs = minuteOf(c.start), ce = minuteOf(c.end);
        if (cs == null || ce == null || ce <= cs) return;
        // 找到与课程时间重叠的节次范围：从第一节到最后節，区块整格覆盖这些行
        var first = -1, last = -1;
        for (var pi = 0; pi < rowCount; pi++) {
          if (periods[pi][0] < ce && periods[pi][1] > cs) { if (first < 0) first = pi; last = pi; }
        }
        if (first < 0 || last < first) return;
        var span = last - first + 1;
        var tone = courseTone(c.name), past = courseIsPast(c, weekDays, now);
        var periodLabel = span === 1 ? ('第' + (first + 1) + '节') : ('第' + (first + 1) + '-' + (last + 1) + '节');
        var info = periodLabel + ' · ' + c.name + ' · ' + c.start + '–' + c.end + (c.room ? ' · ' + c.room : '') + (c.weeks ? ' · ' + c.weeks : '') + (past ? ' · 已上' : '');
        blocks += '<div class="cg-block tone-' + tone + (past ? ' is-past' : '') + '" style="top:calc(var(--cg-row) * ' + first + ' + 5px);height:calc(var(--cg-row) * ' + span + ' - 10px)" data-period-start="' + (first + 1) + '" data-period-end="' + (last + 1) + '" title="' + esc(info) + '">' +
          '<strong>' + esc(c.name) + '</strong>' + (c.room ? '<span class="cg-room">' + esc(c.room) + '</span>' : '') + (c.teacher ? '<span class="cg-teacher">' + esc(c.teacher) + '</span>' : '') +
          (c.weeks ? '<span class="cg-weeks">' + esc(c.weeks) + '</span>' : '') + '<span class="cg-time-tag">' + esc(c.start) + '–' + esc(c.end) + '</span></div>';
      });
      cols += '<div class="cg-col' + (todayIdx === day - 1 ? ' is-today' : '') + '" data-day="' + day + '">' + slots + blocks + '</div>';
    }
    var heads = '', times = '';
    for (d = 0; d < 7; d++) {
      var dtag = '';
      if (weekDays && weekDays[d]) dtag = '<small class="cg-date">' + (weekDays[d].getMonth() + 1) + '/' + weekDays[d].getDate() + '</small>';
      var isToday = todayIdx === d;
      heads += '<div class="cg-head' + (isToday ? ' is-today' : '') + '"><span class="cg-day-top"><span class="cg-day-label">' + COURSE_DAY_LABELS[d] + '</span>' + (isToday ? '<span class="cg-today-tag">今天</span>' : '') + '</span>' + dtag + '</div>';
    }
    for (var pidx = 0; pidx < rowCount; pidx++) {
      var sTxt = clockText(periods[pidx][0]), eTxt = clockText(periods[pidx][1]);
      times += '<div class="cg-period-time" title="第' + (pidx + 1) + '节 ' + sTxt + '–' + eTxt + '">' +
        '<b class="cg-period-no">第' + (pidx + 1) + '节</b>' +
        '<span class="cg-period-clock">' + sTxt + '</span><span class="cg-period-clock">' + eTxt + '</span></div>';
    }
    var wkNum = parseInt(state.courseViewWeek, 10) || 0;
    var ctrlOn = wkNum > 0;
    var maxWk = parseInt(state.courseMaxWeek, 10) || wkNum;
    var cornerHtml = ctrlOn
      ? '<div class="cg-corner has-week">' +
        '<button class="cg-wk-arrow" type="button" data-action="course-week-prev" aria-label="上一周"' + (wkNum <= 1 ? ' disabled' : '') + '>‹</button>' +
        '<button class="cg-week-num" type="button" data-action="course-week-num" title="双击回到本周" aria-label="第 ' + wkNum + ' 周，双击回到本周"><b>' + wkNum + '</b><small>周</small></button></div>'
      : '<div class="cg-corner">节次</div>';
    var nextHtml = ctrlOn
      ? '<div class="cg-axis-side"><button class="cg-wk-arrow" type="button" data-action="course-week-next" aria-label="下一周"' + (wkNum >= maxWk ? ' disabled' : '') + '>›</button></div>'
      : '';
    // 自适应行高：估算「课名 + 教室 + 老师」自然换行后的所需高度，按块跨越节数分摊行高，绝不用省略号截断
    function estUnits(str) {
      var n = 0, s2 = String(str || '');
      for (var ci = 0; ci < s2.length; ci++) n += s2.charCodeAt(ci) > 255 ? 1 : 0.56;
      return n;
    }
    var cgRow = 72;
    courses.forEach(function (c) {
      var cs2 = minuteOf(c.start), ce2 = minuteOf(c.end);
      if (cs2 == null || ce2 == null || ce2 <= cs2) return;
      var f0 = -1, l0 = -1;
      for (var pi2 = 0; pi2 < rowCount; pi2++) {
        if (periods[pi2][0] < ce2 && periods[pi2][1] > cs2) { if (f0 < 0) f0 = pi2; l0 = pi2; }
      }
      if (f0 < 0) return;
      var sp = l0 - f0 + 1;
      // 一屏七列窄栏（约 32px 文字净宽）：课名 10px 约 2.85 字/行，教室与老师 8.5px 约 3.35 字/行；按此保守估高避免截断
      var lName = Math.ceil(estUnits(c.name) / 2.85), lRoom = c.room ? Math.ceil(estUnits(c.room) / 3.35) : 0, lTea = c.teacher ? Math.ceil(estUnits(c.teacher) / 3.35) : 0;
      var needPx = lName * 12.5 + lRoom * 10.6 + lTea * 10.6 + (lRoom ? 2 : 0) + (lTea ? 2 : 0) + 12;
      var rowNeed = Math.ceil((needPx + 6) / sp);
      if (rowNeed > cgRow) cgRow = rowNeed;
    });
    cgRow = Math.max(72, Math.min(260, cgRow));
    var clsMod = ctrlOn ? ' has-wk-ctrl' : '';
    return '<div class="cg-wrap"><div class="cg' + clsMod + '" style="--cg-row:' + cgRow + 'px" role="group" aria-label="课程表：横轴星期，竖轴节次">' +
      '<div class="cg-headrow' + clsMod + '">' + cornerHtml + heads + nextHtml + '</div>' +
      '<div class="cg-body"><div class="cg-times" aria-hidden="true">' + times + '</div><div class="cg-cols">' + cols + '</div></div>' +
      '</div></div>';
  }
  // 课表已改为七列一屏完整展示（不横向滑动）：保留函数作兼容，不再做横向滚动定位
  function scrollCourseToday() {
    var wrap = document.querySelector('.cg-wrap');
    if (wrap && wrap.scrollLeft) wrap.scrollLeft = 0;
  }
  function semesterOptionsHtml(store, currentId) {
    return store.list.map(function (s) {
      return '<option value="' + esc(s.id) + '"' + (s.id === currentId ? ' selected' : '') + '>' + esc(s.name) + '（第 1 周 ' + esc(s.startDate) + '）</option>';
    }).join('');
  }
  function courseFetchHtml() {
    var sem = currentSemester();
    var html = '<div class="sec-head"><h2>课程表抓取</h2></div>';
    html += '<div class="card course-box">' +
      '<input id="course-url" type="url" inputmode="url" autocomplete="off" placeholder="课程表网址，例如 https://jw.example.edu.cn/kebiao" aria-label="课程表网址" value="' + esc(state.courseUrl || '') + '">' +
      '<div class="btn-row"><button class="btn primary" type="button" data-action="course-fetch">AI 抓取课程表</button>' +
      (window.AndroidBridge && window.AndroidBridge.openCourseLogin ? '<button class="btn" type="button" data-action="course-open-login">打开网页登录并抓取</button>' : '') + '</div>' +
      '<textarea id="course-text" placeholder="粘贴课表文字或网页源代码（登录教务系统后复制），例如：&#10;周一 第1-2节 高等数学 教A-201 1-16周&#10;周三 10:00-11:40 大学英语 B203 1-8周" aria-label="课程表文本">' + esc(state.courseText || '') + '</textarea>' +
      '<div class="btn-row"><button class="btn" type="button" data-action="course-parse-text">从文本提取</button></div></div>';
    if (state.courseBusy) html += '<p class="course-hint" role="status">' + esc(state.courseBusy) + '</p>';
    var prev = state.coursePreview;
    if (prev && prev.courses && prev.courses.length) {
      html += '<div class="course-preview"><div class="sec-head"><h2>待导入的课程</h2><small>' + prev.courses.length + ' 节</small></div>' +
        prev.courses.map(function (c) {
          return '<div class="course-row"><span class="course-day">' + COURSE_DAY_LABELS[c.day - 1] + '</span><span class="course-time">' + esc(c.start) + '–' + esc(c.end) + '</span><strong class="course-name">' + esc(c.name) + '</strong><span class="course-room">' + esc(c.room || '教室未注明') + (c.teacher ? '<br>' + esc(c.teacher) : '') + '</span></div>';
        }).join('') +
        '<div class="field"><label for="course-import-sem">导入到学期</label><select id="course-import-sem">' +
        semesterOptionsHtml(loadSemesters(), sem.id) + '</select></div>' +
        '<div class="btn-row"><button class="btn primary" type="button" data-action="course-import">导入课程（' + prev.courses.length + ' 节）</button><button class="btn" type="button" data-action="course-discard">放弃</button></div></div>';
    }
    var count = semesterCourses(sem.id).length;
    if (count) {
      html += '<div class="btn-row"><button class="btn small" type="button" data-action="course-clear">清空当前学期课程（' + count + ' 节）</button></div>';
    }
    return html;
  }
  function syncTimetableDraftFromDom() {
    var d = state.timetableDraft;
    var root = document.getElementById('ttSettings');
    if (!d || !root) return;
    var nameEl = root.querySelector('[data-tt-field="name"]');
    if (nameEl) d.name = String(nameEl.value || '').trim().slice(0, 24);
    var cmEl = root.querySelector('[data-tt-field="class_minutes"]');
    if (cmEl) d.class_minutes = Number(cmEl.value);
    var bmEl = root.querySelector('[data-tt-field="break_minutes"]');
    if (bmEl) d.break_minutes = Number(bmEl.value);
    $$('[data-tt-period="1"]', root).forEach(function (el) {
      var si = parseInt(el.getAttribute('data-tt-si'), 10), pi = parseInt(el.getAttribute('data-tt-pi'), 10);
      var sec = d.sections[si];
      if (!sec || !sec.periods[pi]) return;
      var which = el.getAttribute('data-tt-which') === 'end' ? 'end' : 'start';
      var val = String(el.value || '').slice(0, 5);
      if (val) sec.periods[pi][which] = val;
      if (pi === 0 && which === 'start') sec.start = sec.periods[pi].start;
    });
  }
  function timetableBodyHtml(inModal) {
    var d = state.timetableDraft || loadTimetable();
    var html = '';
    if (state.timetableErrors && state.timetableErrors.length) {
      html += '<div class="form-error"><strong>请修正以下问题：</strong><ul>' +
        state.timetableErrors.map(function (e) { return '<li>' + esc(e) + '</li>'; }).join('') + '</ul></div>';
    }
    html += '<div class="tt-card tt-basic">' +
      '<div class="field"><label for="tt-name">时间表名称</label><input id="tt-name" data-tt-field="name" type="text" maxlength="24" value="' + esc(d.name) + '"></div>' +
      '<div class="tt-duration-line"><span>每节课上课时长</span><span class="tt-num"><input data-tt-field="class_minutes" type="number" min="10" max="180" step="5" value="' + esc(d.class_minutes) + '" inputmode="numeric" aria-label="每节课上课时长（分钟）"><em>min</em></span></div>' +
      '<div class="tt-duration-line"><span>课间休息时长</span><span class="tt-num"><input data-tt-field="break_minutes" type="number" min="0" max="60" step="5" value="' + esc(d.break_minutes) + '" inputmode="numeric" aria-label="课间休息时长（分钟）"><em>min</em></span></div>' +
      '<button class="btn small tt-regen" type="button" data-action="timetable-regenerate">按当前时长重排各节时间</button>' +
      '</div>';
    var periodNo = 0;
    (d.sections || []).forEach(function (sec, si) {
      var count = (sec.periods || []).length;
      html += '<div class="tt-card tt-section-card">' +
        '<div class="tt-sec-head"><div class="tt-sec-title"><i class="tt-dot tt-dot-' + esc(sec.key) + '"></i><strong>' + esc(sec.label) + '课程节数</strong></div>' +
        '<div class="tt-stepper"><button class="tt-step" type="button" data-action="tt-count-dec" data-si="' + si + '" aria-label="减少' + esc(sec.label) + '课程节数">−</button>' +
        '<span>' + count + '</span>' +
        '<button class="tt-step" type="button" data-action="tt-count-inc" data-si="' + si + '" aria-label="增加' + esc(sec.label) + '课程节数">＋</button></div></div>';
      if (!count) html += '<p class="course-hint tt-empty">这一段没有课。</p>';
      (sec.periods || []).forEach(function (p, pi) {
        periodNo += 1;
        html += '<div class="tt-period-row"><span class="tt-period-name">第 ' + periodNo + ' 节课</span>' +
          '<input type="time" data-tt-period="1" data-tt-si="' + si + '" data-tt-pi="' + pi + '" data-tt-which="start" value="' + esc(p.start) + '" aria-label="第 ' + periodNo + ' 节上课时间">' +
          '<span class="tt-dash">–</span>' +
          '<input type="time" data-tt-period="1" data-tt-si="' + si + '" data-tt-pi="' + pi + '" data-tt-which="end" value="' + esc(p.end) + '" aria-label="第 ' + periodNo + ' 节下课时间">' +
          '</div>';
      });
      html += '</div>';
    });
    html += '<div class="btn-row tt-actions"><button class="btn primary block" type="button" data-action="timetable-save">保存时间表</button>' +
      (inModal ? '' : '<button class="btn" type="button" data-action="timetable-back">取消</button>') + '</div>';
    return html;
  }
  function renderTimetableSettings() {
    var html = '<div id="ttSettings">';
    html += '<div class="course-head tt-head"><div class="course-head-row"><h1>时间表设置</h1>' +
      '<button class="btn small" type="button" data-action="timetable-back">返回课程表</button></div>' +
      '<div class="course-weekline">设置每节课上下课时间；抓取或解析只写「第 N 节」的课表时按这份时间表换算</div></div>';
    html += timetableBodyHtml(false);
    html += '</div>';
    return html;
  }
  // 学期管理正文（切换 / 新建 / 编辑 / 删除），供独立弹窗与综合设置弹窗共用
  function semesterBodyHtml() {
    var store = loadSemesters(), sem = currentSemester();
    var html = '<form id="semester-switch-form" class="form-stack sem-block">' +
      '<div class="field"><label for="semester-select">切换学期</label><select id="semester-select">' + semesterOptionsHtml(store, sem.id) + '</select></div>' +
      '<button class="btn" type="submit">切换到所选学期</button></form>';
    html += '<form id="semester-new-form" class="form-stack sem-block">' +
      '<h4>新建学期</h4>' +
      '<div class="field"><label for="sem-name">学期名称</label><input id="sem-name" type="text" maxlength="20" placeholder="例如：2026-2027 第一学期" value=""></div>' +
      '<div class="field"><label for="sem-start">第一周周一</label><input id="sem-start" type="date" value="' + defaultSemesterStart() + '"></div>' +
      '<button class="btn" type="submit">创建并切换</button></form>';
    html += '<form id="semester-edit-form" class="form-stack sem-block">' +
      '<h4>编辑当前学期</h4>' +
      '<div class="field"><label for="sem-edit-name">学期名称</label><input id="sem-edit-name" type="text" maxlength="20" value="' + esc(sem.name) + '"></div>' +
      '<div class="field"><label for="sem-edit-start">第一周周一</label><input id="sem-edit-start" type="date" value="' + esc(String(sem.startDate || '').slice(0, 10)) + '"></div>' +
      '<button class="btn" type="submit">保存修改</button></form>';
    html += '<div class="sem-block sem-danger"><button class="btn small danger" type="button" data-action="semester-delete">删除当前学期</button></div>';
    return html;
  }
  // 课程页三线「设置」直接打开综合弹窗：上面上课时间、下面学期管理，不再经过二选一选择弹窗
  function renderCourseSettingsModal() {
    if (!state.timetableDraft) state.timetableDraft = loadTimetable();
    var html = '<h3>课程设置</h3>' +
      '<div class="cs-sec-title">上课时间</div>' +
      '<div id="ttSettings">' + timetableBodyHtml(true) + '</div>' +
      '<div class="cs-sec-title cs-sem-title">学期管理</div>' +
      semesterBodyHtml() +
      '<div class="btn-row cs-close-row"><button class="btn block" type="button" data-action="close-modal">关闭</button></div>';
    openModal(html);
  }
  function openCourseSettingsModal() {
    state.courseSettingsModalOpen = true;
    state.courseTimetableOpen = false;
    state.timetableDraft = loadTimetable();
    state.timetableErrors = [];
    renderCourseSettingsModal();
  }
  // 在综合设置弹窗内刷新：原地替换 sheet 内容（不重播弹窗动画、不丢滚动位置），同时更新底层课程页
  function refreshCourseSettingsView() {
    if (state.courseSettingsModalOpen) {
      renderCourseSettingsModal();
      render();
    } else {
      renderKeepScroll();
    }
  }

  function openSemesterModal(confirmDelete) {
    var store = loadSemesters(), sem = currentSemester();
    if (confirmDelete) {
      var cnt = semesterCourses(sem.id).length;
      openModal('<h3>删除学期「' + esc(sem.name) + '」？</h3><div class="sheet-sub">将同时删除该学期名下的 ' + cnt + ' 节课程，不可撤销；若删除后没有学期会自动创建一个「当前学期」。</div><div class="btn-row"><button class="btn danger" type="button" data-action="confirm-semester-delete">确认删除</button><button class="btn" type="button" data-action="semester-delete-cancel">取消</button></div>', { keepScroll: false });
      return;
    }
    var html = '<div class="sheet-head"><h3>学期管理</h3><button class="sheet-close" type="button" data-action="close-modal">关闭</button></div>';
    html += semesterBodyHtml();
    openModal(html, { keepScroll: false });
  }
  function renderCourses() {
    var sem = currentSemester(), now = new Date();
    var all = semesterCourses(sem.id);
    var info = weekInfo(sem.startDate, now);
    var currentWeek = Math.max(1, parseInt(info.week, 10) || 1);
    var weekMax = COURSE_WEEK_MAX;
    all.forEach(function (c) { var we = parseInt(c.week_end, 10) || 16; if (we > weekMax) weekMax = we; });
    if (currentWeek > weekMax) weekMax = currentWeek;
    var selectedWeek = state.courseWeek == null ? currentWeek : (parseInt(state.courseWeek, 10) || currentWeek);
    selectedWeek = Math.max(1, Math.min(weekMax, selectedWeek));
    var weekDays = weekDaysFor(sem.startDate, selectedWeek);
    var selectedCourses = coursesForWeek(all, selectedWeek);
    var currentCount = coursesForWeek(all, currentWeek).length;
    var range = weekDays.length ? (weekDays[0].getMonth() + 1) + '/' + weekDays[0].getDate() + '–' + (weekDays[6].getMonth() + 1) + '/' + weekDays[6].getDate() : '';
    // 顶栏只保留一行：三线设置图标在学期名前；换周箭头放到课表横轴两端，周数替换左上角「节次」，双击周数回到本周
    var html = '<div class="course-top-bar">' +
      '<button class="course-menu-btn" type="button" data-action="course-settings" aria-label="课程设置" title="课程设置">' +
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M4.5 7h15M4.5 12h15M4.5 17h15"/></svg>' +
      '</button>' +
      '<span class="course-weekname" title="' + esc(sem.name) + '">' + esc(sem.name) + '</span>' +
      '</div>';
    state.courseViewWeek = selectedWeek;
    state.courseCurWeek = currentWeek;
    state.courseMaxWeek = weekMax;
    html += courseGridHtml(selectedCourses, weekDays, '', now, timetablePeriods(loadTimetable()));
    return html;
  }

  // ------------------------------------------------------------------ 原生桥接与 AI 调用

  window.__nativeCoursePageHtml = function (html) {
    var src = String(html || '');
    if (!src) { toast('当前页面没有读取到内容，请重试。', 'warning'); return; }
    state.courseInputLabel = '登录后的课表页';
    state.courseBusy = '正在用 AI 识别当前页课程…';
    state.coursePreview = null;
    if (state.courseModalOpen) renderCourseFetchModal(); else render();
    extractCoursesFromText(src).then(function (res) {
      state.courseBusy = '';
      if (res.courses && res.courses.length) {
        state.coursePreview = res;
        toast(res.message || '已从课表页识别到课程，请核对后导入。', 'info');
      } else toast(res.message || '没有从当前页识别到课程。', 'warning');
      if (state.courseModalOpen) renderCourseFetchModal(); else render();
    }).catch(function () {
      state.courseBusy = '';
      toast('识别当前页课程失败，请稍后重试。', 'warning');
      if (state.courseModalOpen) renderCourseFetchModal(); else render();
    });
  };
  window.__nativeHttpResult = function (id, payload) {
    var entry = pendingReqs[id];
    if (!entry) return;
    delete pendingReqs[id];
    clearTimeout(entry.timer);
    var res;
    try { res = JSON.parse(payload); } catch (e) { res = { ok: false, status: 0, error: 'bad_payload' }; }
    entry.resolve(res);
  };
  function postJson(url, headers, body, timeoutMs) {
    return new Promise(function (resolve, reject) {
      timeoutMs = timeoutMs || 20000;
      if (window.AndroidBridge && window.AndroidBridge.postJson) {
        var id = 'r' + (++reqSeq) + '_' + Date.now();
        var timer = setTimeout(function () {
          if (pendingReqs[id]) { delete pendingReqs[id]; reject('timeout'); }
        }, timeoutMs + 4000);
        pendingReqs[id] = { resolve: resolve, reject: reject, timer: timer };
        try {
          window.AndroidBridge.postJson(id, url, JSON.stringify(headers || {}), JSON.stringify(body || {}), timeoutMs);
        } catch (e) {
          clearTimeout(timer); delete pendingReqs[id]; reject('bridge_error');
        }
        return;
      }
      if (typeof fetch === 'function') {
        var timer2 = setTimeout(function () { reject('timeout'); }, timeoutMs + 2000);
        fetch(url, { method: 'POST', headers: headers || {}, body: JSON.stringify(body || {}) })
          .then(function (r) { return r.text().then(function (t) { clearTimeout(timer2); resolve({ ok: r.ok, status: r.status, body: t }); }); })
          .catch(function () { clearTimeout(timer2); reject('network'); });
        return;
      }
      reject('no_transport');
    });
  }
  function extractJson(text) {
    if (text && typeof text === 'object') return text;
    var s = String(text == null ? '' : text).trim();
    if (!s) throw 'bad_json';
    try { return JSON.parse(s); } catch (e1) {}
    var fence = /```(?:json)?\s*([\s\S]*?)```/i.exec(s);
    if (fence) { try { return JSON.parse(fence[1]); } catch (e2) {} }
    var start = s.indexOf('{'), end = s.lastIndexOf('}');
    if (start >= 0 && end > start) { try { return JSON.parse(s.slice(start, end + 1)); } catch (e3) {} }
    throw 'bad_json';
  }
  function fallbackInfo(code) {
    if (code === 'missing_key') return ['missing_key', '未配置 DeepSeek Key，无法调用大模型。'];
    if (code === 'bad_json' || code === 'bad_response') return ['bad_response', 'AI 返回格式异常，无法使用。'];
    if (code === 'auth_failed') return ['api_error', 'AI Key 无效或没有权限（401/403），请检查 Key。'];
    if (code === 'endpoint_not_found') return ['api_error', '接口地址或模型名不可用（404），请检查 Base URL 与模型名。'];
    if (code === 'bad_request') return ['api_error', '接口拒绝了请求（400/422），请检查模型名与接口地址。'];
    if (code === 'rate_limited') return ['api_error', 'AI 接口限流或余额不足（429），请稍后再试。'];
    if (code === 'timeout') return ['api_error', 'AI 请求超时，请检查网络或把超时调大。'];
    return ['api_error', 'AI 服务暂时不可用（超时、网络或接口异常）。'];
  }
  function aiChat(system, user, maxTokens) {
    var s = getSettings();
    if (!deepseekEnabled()) return Promise.reject('missing_key');
    var url = chatCompletionsUrl(s.base);
    function attempt(useFormat) {
      var body = { model: s.model, messages: [{ role: 'system', content: system }, { role: 'user', content: user }], temperature: 0.2, max_tokens: maxTokens };
      if (useFormat) body.response_format = { type: 'json_object' };
      return postJson(url, { 'Authorization': 'Bearer ' + s.deepseekKey, 'Content-Type': 'application/json; charset=utf-8' }, body, s.timeoutMs)
        .then(function (res) {
          if (!res || !res.ok) {
            var status = res ? res.status : 0;
            if (useFormat && (status === 400 || status === 404 || status === 422)) return attempt(false);
            if (status === 401 || status === 403) throw 'auth_failed';
            if (status === 404) throw 'endpoint_not_found';
            if (status === 400 || status === 422) throw 'bad_request';
            if (status === 429) throw 'rate_limited';
            throw 'api_error';
          }
          var data;
          try { data = JSON.parse(res.body || '{}'); } catch (e) { throw 'bad_response'; }
          var content = data && data.choices && data.choices[0] && data.choices[0].message && data.choices[0].message.content;
          if (content && typeof content !== 'string') content = JSON.stringify(content);
          return extractJson(content);
        });
    }
    return attempt(true);
  }

  function horizonPayload(slots, now, horizonDays) {
    var today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var todayMinute = now.getHours() * 60 + now.getMinutes();
    var days = [];
    for (var i = 0; i < horizonDays; i++) {
      var day = addDays(today, i);
      var wd = weekdayIndex(day);
      var windows = [];
      (slots || []).forEach(function (s) {
        if (parseInt(s.weekday, 10) !== wd) return;
        var st = minuteOf(s.start), en = minuteOf(s.end);
        if (st === null || en === null || en - st < 20) return;
        if (i === 0) { st = Math.max(st, Math.ceil(todayMinute / 5) * 5); if (en - st < 15) return; }
        windows.push({ start: clockText(st), end: clockText(en) });
      });
      if (windows.length) {
        windows.sort(function (a, b) { return a.start < b.start ? -1 : 1; });
        days.push({ date: dateKey(day), weekday: WEEKDAYS[wd], windows: windows });
      }
    }
    return days;
  }
  function parsePlanPayload(payload, tasks, slots, now, horizonDays, studyMin, restMin, busyByDate) {
    var rhythm = normalizeRhythm(studyMin, restMin);
    var data = payload, entries = null, summary = '';
    if (data && typeof data === 'object' && !(data instanceof Array)) {
      var keys = ['blocks', 'plan', 'schedule', 'items'];
      for (var ki = 0; ki < keys.length; ki++) { if (data[keys[ki]] instanceof Array) { entries = data[keys[ki]]; break; } }
      if (typeof data.summary === 'string') summary = truncate(data.summary, 60);
    } else if (data instanceof Array) entries = data;
    if (!(entries instanceof Array)) throw 'bad_response';

    var taskMap = {};
    (tasks || []).forEach(function (t) { taskMap[String(t.id)] = t; });
    var today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var validDays = {};
    for (var i = 0; i < horizonDays; i++) validDays[dateKey(addDays(today, i))] = true;
    var slotWindows = {};
    (slots || []).forEach(function (s) {
      var wd = parseInt(s.weekday, 10);
      var st = minuteOf(s.start), en = minuteOf(s.end);
      if (wd >= 0 && wd <= 6 && st !== null && en !== null && en - st >= 20) (slotWindows[wd] = slotWindows[wd] || []).push([st, en]);
    });

    var accepted = [], allocated = {};
    for (var e = 0; e < entries.length && accepted.length < 80; e++) {
      var entry = entries[e];
      if (!entry || typeof entry !== 'object') continue;
      var tid = entry.task_id != null ? entry.task_id : entry.id;
      var task = taskMap[String(tid)];
      if (!task) continue;
      var dayText = String(entry.date || '').trim();
      if (!validDays[dayText]) continue;
      var startText = clockTextOrEmpty(entry.start), endText = clockTextOrEmpty(entry.end);
      var st2 = minuteOf(startText), en2 = minuteOf(endText);
      if (st2 === null || en2 === null || en2 <= st2) continue;
      var dur = en2 - st2;
      var psT = minuteOf(task.start), peT = minuteOf(task.end), hasPeriodT = psT != null && peT != null && peT > psT;
      var maxDurT = hasPeriodT ? rhythm.study : Math.max(90, rhythm.study);
      if (dur < MIN_BLOCK || dur > maxDurT) continue;
      var dp = dayText.split('-');
      var dayDate = new Date(parseInt(dp[0], 10), parseInt(dp[1], 10) - 1, parseInt(dp[2], 10));
      var wd2 = weekdayIndex(dayDate);
      var inside = false;
      if (hasPeriodT) {
        // 时间段任务只排在自己的计划时间段内（截止日当天）；时间段的长度包含休息
        var tdl = parseDT(task.deadline);
        inside = !!(tdl && dateKey(tdl) === dayText && st2 >= psT && en2 <= peT);
      } else {
        (slotWindows[wd2] || []).forEach(function (wnd) { if (st2 >= wnd[0] && en2 <= wnd[1]) inside = true; });
      }
      if (!inside) continue;
      // 固定课程时间不能排入任何学习块（包括时间段任务）
      var busyDay = busyByDate && busyByDate[dayText] ? busyByDate[dayText] : [];
      var hitsBusy = false;
      for (var cb = 0; cb < busyDay.length; cb++) {
        if (busyDay[cb][0] < en2 && st2 < busyDay[cb][1]) { hitsBusy = true; break; }
      }
      if (hitsBusy) continue;
      if (at(dayDate, st2) < now.getTime() - 5 * 60000) continue;
      var dlBudget = parseDT(task.deadline);
      var busyBudget = dlBudget && busyByDate ? (busyByDate[dateKey(dlBudget)] || []) : [];
      var budget = taskStudyTarget(task, rhythm.study, rhythm.rest, busyBudget);
      var used = allocated[String(tid)] || 0;
      if (used + dur > budget + 5) continue;
      var conflict = false;
      for (var a = 0; a < accepted.length; a++) {
        var b = accepted[a];
        if (b.date === dayText && st2 < b._end && b._start < en2) { conflict = true; break; }
      }
      if (conflict) continue;
      if (hasPeriodT && rhythm.rest > 0) {
        // 同一任务在计划时间段内的相邻学习块之间必须留出休息；不满足就丢弃这一块
        var gapBad = false;
        for (var ga = 0; ga < accepted.length; ga++) {
          var gb = accepted[ga];
          if (gb.taskId !== task.id || gb.date !== dayText) continue;
          var gap = st2 >= gb._end ? (st2 - gb._end) : (en2 <= gb._start ? (gb._start - en2) : 0);
          if (gap < rhythm.rest) { gapBad = true; break; }
        }
        if (gapBad) continue;
      }
      var reason = truncate(entry.reason || 'AI 安排', 30) || 'AI 安排';
      allocated[String(tid)] = used + dur;
      accepted.push({
        taskId: task.id, title: task.title, subject: task.subject || '', kind: task.kind || 'homework',
        priority: task.priority || 'medium', date: dayText, start: startText, end: endText, minutes: dur, reason: reason,
        _start: st2, _end: en2
      });
    }
    if (!accepted.length) throw 'bad_response';
    accepted.sort(function (a, b) { return a.date === b.date ? (a._start - b._start) : (a.date < b.date ? -1 : 1); });
    var blocks = accepted.map(function (b) {
      return { taskId: b.taskId, title: b.title, subject: b.subject, kind: b.kind, priority: b.priority, date: b.date, start: b.start, end: b.end, minutes: b.minutes, reason: b.reason };
    });
    return { blocks: blocks, summary: summary };
  }
  function clockTextOrEmpty(value) {
    var m = minuteOf(value);
    return m === null ? '' : clockText(m);
  }
  function planWarnings(blocks, tasks, now, studyMin, restMin, busyByDate) {
    var scheduled = {}, warnings = [];
    blocks.forEach(function (b) { scheduled[String(b.taskId)] = (scheduled[String(b.taskId)] || 0) + b.minutes; });
    (tasks || []).forEach(function (t) {
      // 时间段任务含休息、且要避开课程：需要排入的学习总时长按节奏容量（扣除课程占用）计算
      var dl = parseDT(t.deadline);
      var busyNeed = dl && busyByDate ? (busyByDate[dateKey(dl)] || []) : [];
      var need = taskStudyTarget(t, studyMin != null ? studyMin : DEFAULT_STUDY, restMin != null ? restMin : DEFAULT_REST, busyNeed);
      var got = scheduled[String(t.id)] || 0, title = t.title || '';
      if (got >= need) return;
      if (dl && dl.getTime() <= now.getTime()) warnings.push('「' + title + '」已过截止时间，未排入计划；请先处理或调整截止时间。');
      else if (got > 0) warnings.push('「' + title + '」已排 ' + got + ' 分钟，还差 ' + (need - got) + ' 分钟未排入（AI 排程未覆盖完整）。');
      else warnings.push('「' + title + '」未被 AI 排入计划，可重新排程或检查可支配时段是否足够。');
    });
    return warnings;
  }

  function aiPlanSchedule(tasks, slots, now, horizonDays, studyMin, restMin, courses, semesterStart) {
    var started = Date.now();
    var rhythm = normalizeRhythm(studyMin, restMin);
    var today0 = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var busyMap = courseBusyByDate(courses, semesterStart, today0, addDays(today0, Math.max(1, parseInt(horizonDays, 10) || HORIZON_DAYS) - 1));
    function ruleFallback(code, message) {
      var r = buildRulePlan(tasks, slots, now, horizonDays, rhythm.study, rhythm.rest, courses, semesterStart);
      r.fallbackReason = code; r.fallbackMessage = message; r.elapsed = (Date.now() - started) / 1000;
      r.studyMinutes = rhythm.study; r.restMinutes = rhythm.rest;
      return r;
    }
    var active = (tasks || []).filter(function (t) { return t.status !== 'done'; });
    if (!active.length) {
      return Promise.resolve({
        mode: 'empty', horizonDays: horizonDays, blocks: [], warnings: ['没有未完成的任务，无需排程。'], summary: '',
        scheduledMinutes: 0, scheduledTasks: 0, pendingTasks: 0, fallbackReason: 'no_tasks', fallbackMessage: '没有未完成的任务。',
        studyMinutes: rhythm.study, restMinutes: rhythm.rest, elapsed: 0
      });
    }
    // 任务带有计划时间段（start–end）时，即使还没设置「每周空闲时间」也能按时间段排程
    var hasPeriod = active.some(function (t) { var s = minuteOf(t.start), e = minuteOf(t.end); return s != null && e != null && e > s; });
    if ((!slots || !slots.length) && !hasPeriod) return Promise.resolve(ruleFallback('no_slots', '还没有可支配时段，先添加每周可用的学习时间。'));
    if (!deepseekEnabled()) return Promise.resolve(ruleFallback('missing_key', '未配置 DeepSeek Key。'));

    var hp = horizonPayload(slots, now, horizonDays);
    if (!hp.length && !hasPeriod) return Promise.resolve(ruleFallback('no_slots', '未来几天没有可用的可支配时段。'));
    if (Object.keys(busyMap).length) {
      // 可支配窗口先扣掉课程占用再交给模型，课程时间绝不能再排学习块
      var trimmed = [];
      hp.forEach(function (d) {
        var b = busyMap[d.date] || [];
        if (!b.length) { trimmed.push(d); return; }
        var wins = [];
        (d.windows || []).forEach(function (wnd) {
          subtractBusyIntervals(wnd.start, wnd.end, b).forEach(function (seg) { wins.push({ start: clockText(seg[0]), end: clockText(seg[1]) }); });
        });
        if (wins.length) trimmed.push({ date: d.date, weekday: d.weekday, windows: wins });
      });
      hp = trimmed;
    }
    var busyList = [];
    Object.keys(busyMap).sort().forEach(function (k) {
      busyMap[k].forEach(function (b) { busyList.push({ date: k, start: clockText(b[0]), end: clockText(b[1]), name: b[2] || '课程' }); });
    });
    var user = '请为以下任务排程：\n' + JSON.stringify({
      now: fmtDT(now), horizon_days: horizonDays, study_minutes: rhythm.study, rest_minutes: rhythm.rest, available: hp, courses: busyList,
      tasks: active.map(function (t) {
        var ps = minuteOf(t.start), pe = minuteOf(t.end), hp = ps != null && pe != null && pe > ps;
        var dlT = parseDT(t.deadline);
        var busyT = dlT ? busyForDate(busyMap, dlT, courses, semesterStart) : [];
        return { task_id: t.id, title: t.title, subject: t.subject, kind: t.kind, priority: t.priority,
          minutes: hp ? (pe - ps) : parseInt(t.minutes, 10) || 0,
          target_study_minutes: taskStudyTarget(t, rhythm.study, rhythm.rest, busyT), period_includes_rest: !!hp,
          deadline: t.deadline, start: t.start || null, end: t.end || null };
      })
    });
    return aiChat(planPrompt(rhythm.study, rhythm.rest), user, 2600).then(function (payload) {
      var parsed = parsePlanPayload(payload, active, slots, now, horizonDays, rhythm.study, rhythm.rest, busyMap);
      var blocks = parsed.blocks;
      return {
        mode: 'ai', horizonDays: horizonDays, blocks: blocks, warnings: planWarnings(blocks, active, now, rhythm.study, rhythm.rest, busyMap),
        summary: parsed.summary, scheduledMinutes: blocks.reduce(function (n, b) { return n + b.minutes; }, 0),
        scheduledTasks: Object.keys(blocks.reduce(function (m, b) { m[b.taskId] = 1; return m; }, {})).length,
        pendingTasks: 0, fallbackReason: '', fallbackMessage: '', studyMinutes: rhythm.study, restMinutes: rhythm.rest,
        elapsed: (Date.now() - started) / 1000
      };
    }).catch(function (code) {
      var info = fallbackInfo(code);
      return ruleFallback(info[0], info[1]);
    });
  }

  function parseTaskTextPayload(payload, now) {
    var data = payload;
    if (data && typeof data === 'object' && data.task && typeof data.task === 'object') data = data.task;
    if (!data || typeof data !== 'object') throw 'bad_response';
    var title = truncate(data.title, 40);
    if (title.length < 2) throw 'bad_response';
    var subject = SUBJECTS.indexOf(data.subject) >= 0 ? data.subject : '其他';
    var kind = KINDS.indexOf(String(data.kind || '').toLowerCase()) >= 0 ? String(data.kind).toLowerCase() : 'homework';
    var priority = PRIORITIES.indexOf(String(data.priority || '').toLowerCase()) >= 0 ? String(data.priority).toLowerCase() : 'medium';
    var minutes = Math.round(Number(data.minutes));
    if (!isFinite(minutes) || minutes <= 0) minutes = 60;
    minutes = Math.max(10, Math.min(480, Math.round(minutes / 5) * 5));
    var deadline = parseDT(String(data.deadline || '').replace('T', ' '));
    if (!deadline || deadline.getTime() <= now.getTime()) {
      deadline = addDays(now, 1); deadline = new Date(deadline.getFullYear(), deadline.getMonth(), deadline.getDate(), 22, 0, 0, 0);
    }
    var out = { title: title, subject: subject, kind: kind, priority: priority, minutes: minutes, deadline: fmtDT(deadline) };
    var startRaw = String(data.start || data.time_start || '').trim();
    var endRaw = String(data.end || data.time_end || '').trim();
    if (!(startRaw && endRaw)) {
      var span = String(data.time_range || data.span || '').trim();
      var mm = /(\d{1,2}):(\d{2})\s*(?:-|–|—|~|到|至)\s*(\d{1,2}):(\d{2})/.exec(span);
      if (mm) { startRaw = mm[1] + ':' + mm[2]; endRaw = mm[3] + ':' + mm[4]; }
    }
    var sm = minuteOf(startRaw), em = minuteOf(endRaw);
    if (sm != null && em != null && em > sm) {
      out.start = clockText(sm); out.end = clockText(em);
      // 以时间段为单位：任务时长恒等于时间段长度（end − start），不采信模型另填的 minutes
      out.minutes = Math.max(10, Math.min(480, Math.round((em - sm) / 5) * 5));
      // 截止时间缺省或不在时间段之后时，取该时间段的结束时刻
      if (fmtDT(deadline).slice(11, 16) !== out.end) {
        deadline = new Date(deadline.getFullYear(), deadline.getMonth(), deadline.getDate(), Math.floor(em / 60), em % 60, 0, 0);
        out.deadline = fmtDT(deadline);
      }
    }
    return out;
  }
  function parseTaskTextList(payload, now) {
    var data = payload;
    if (data && typeof data === 'object' && !Array.isArray(data)) {
      var keys = ['tasks', 'items', 'plans', 'list'], picked = null;
      for (var i = 0; i < keys.length; i++) {
        if (Array.isArray(data[keys[i]])) { picked = data[keys[i]]; break; }
      }
      if (picked) data = picked;
      else if (data.task && typeof data.task === 'object') data = [data.task];
      else data = [data];
    }
    if (!Array.isArray(data)) throw 'bad_response';
    var drafts = [];
    for (var k = 0; k < data.length && drafts.length < MAX_TEXT_TASKS; k++) {
      if (!data[k] || typeof data[k] !== 'object') continue;
      try { drafts.push(parseTaskTextPayload(data[k], now)); } catch (e) { /* 无效条目直接跳过 */ }
    }
    if (!drafts.length) throw 'bad_response';
    // 以时间段为单位：同一时间段若模型仍拆成多条，合并为一条（标题用「、」连接，超 40 字则保留原概括）
    var mergedMap = {}, ordered = [];
    drafts.forEach(function (d) {
      var key = (d.start && d.end) ? (String(d.deadline || '').slice(0, 10) + '|' + d.start + '|' + d.end) : '';
      if (key && mergedMap[key]) {
        var base = mergedMap[key];
        if (d.title && base.title.indexOf(d.title) < 0) {
          var cand = base.title + '、' + d.title;
          if (cand.length <= 40) base.title = cand;
        }
        return;
      }
      if (key) mergedMap[key] = d;
      ordered.push(d);
    });
    return ordered;
  }
  function aiParseTaskText(text) {
    var now = nowDT();
    var src = String(text == null ? '' : text).trim();
    if (src.length < 2) return Promise.resolve({ ok: false, mode: 'rule', message: '内容太短，请至少写 2 个字。' });
    // 周期任务（日期范围 + 每周/每天等）优先用本地日历规则精确展开，日期与星期绝不交给模型估算
    var recur = ruleParseRecurringTasks(src, now);
    if (recur) {
      return Promise.resolve({ ok: true, mode: 'rule', recurring: true, drafts: recur.drafts, draft: recur.drafts[0], recurInfo: recur, message: '' });
    }
    if (!deepseekEnabled()) {
      var rd = ruleParseTasksText(src, now);
      return Promise.resolve({ ok: true, mode: 'rule', drafts: rd, draft: rd[0], fallbackReason: 'missing_key', message: '未配置 DeepSeek Key，已用本地规则解析，请核对。' });
    }
    var user = '当前时间 now：' + fmtDT(now) + '（' + WEEKDAYS[weekdayIndex(now)] + '）\n口语描述：' + src;
    return aiChat(TASK_TEXT_PROMPT, user, 1200).then(function (payload) {
      var drafts = parseTaskTextList(payload, now);
      return { ok: true, mode: 'ai', drafts: drafts, draft: drafts[0], message: '' };
    }).catch(function (code) {
      var info = fallbackInfo(code);
      var drafts = ruleParseTasksText(src, now);
      return { ok: true, mode: 'rule', drafts: drafts, draft: drafts[0], fallbackReason: info[0], message: info[1] + ' 已用本地规则解析，请核对。' };
    });
  }

  // ------------------------------------------------------------------ 业务读写
  // ------------------------------------------------------------------ AI 拆解大任务
  // 与桌面端 core.template_breakdown 对齐：Python round() 为银行家舍入，这里显式模拟
  function pyRound(x) {
    var f = Math.floor(x), d = x - f;
    if (d > 0.5) return f + 1;
    if (d < 0.5) return f;
    return f % 2 === 0 ? f : f + 1;
  }
  function templateBreakdown(minutes, kind) {
    var total = parseInt(minutes, 10);
    if (!isFinite(total)) total = 60;
    total = Math.max(30, Math.min(480, total));
    var ratios = BREAKDOWN_RATIOS[kind] || BREAKDOWN_RATIOS.homework;
    var alloc = ratios.map(function (r) { return Math.max(10, pyRound(total * r[1] / 5) * 5); });
    function sum(arr) { return arr.reduce(function (n, v) { return n + v; }, 0); }
    while (sum(alloc) > total) {
      var idx = 0;
      for (var i = 1; i < alloc.length; i++) if (alloc[i] > alloc[idx]) idx = i;
      if (alloc[idx] <= 10) break;
      alloc[idx] -= Math.min(5, alloc[idx] - 10);
    }
    var diff = total - sum(alloc);
    if (diff > 0) alloc[ratios.length > 1 ? 1 : 0] += diff;
    return ratios.map(function (r, i) { return { title: r[0], minutes: alloc[i] }; });
  }
  function parseBreakdownResponse(payload, totalMinutes) {
    var data = payload;
    if (data && typeof data === 'object' && !Array.isArray(data)) {
      var keys = ['subtasks', 'tasks', 'steps', 'items'];
      for (var ki = 0; ki < keys.length; ki++) {
        if (Array.isArray(data[keys[ki]])) { data = data[keys[ki]]; break; }
      }
    }
    if (!Array.isArray(data)) throw 'bad_response';
    var budget = Math.max(10, parseInt(totalMinutes, 10) || 60);
    var results = [], seen = {}, used = 0;
    for (var i = 0; i < data.length; i++) {
      if (results.length >= 6) break;
      var entry = data[i];
      if (typeof entry === 'string') entry = { title: entry };
      if (!entry || typeof entry !== 'object') continue;
      var rawTitle = entry.title != null ? entry.title : entry.name;
      var title = String(rawTitle == null ? '' : rawTitle).replace(/\s+/g, ' ').trim().slice(0, 30);
      if (title.length < 3 || seen[title]) continue;
      var rawMin = entry.minutes != null ? entry.minutes : entry.duration;
      var mins = Math.round(Number(rawMin));
      if (!isFinite(mins) || mins <= 0) mins = 20;
      mins = Math.max(10, Math.min(240, Math.round(mins / 5) * 5));
      if (used + mins > budget) mins = budget - used;
      if (mins < 10) continue;
      results.push({ title: title, minutes: mins });
      seen[title] = true;
      used += mins;
    }
    if (results.length < 2) throw 'bad_response';
    return results;
  }
  function aiBreakdown(goal, minutes, kind) {
    var total = Math.max(10, Math.min(480, parseInt(minutes, 10) || 60));
    var taskTitle = String(goal || '').trim() || '学习任务';
    if (deepseekEnabled()) {
      return aiChat(BREAKDOWN_SYSTEM_PROMPT, JSON.stringify({ title: taskTitle, kind: kind, total_minutes: total }), 500)
        .then(function (payload) {
          return { mode: 'ai', subtasks: parseBreakdownResponse(payload, total), fallbackMessage: '' };
        })
        .catch(function (code) {
          var info = fallbackInfo(code);
          return { mode: 'template', subtasks: templateBreakdown(total, kind), fallbackMessage: info[1] };
        });
    }
    return Promise.resolve({
      mode: 'template', subtasks: templateBreakdown(total, kind),
      fallbackMessage: '未配置 DeepSeek Key，无法调用大模型。'
    });
  }

  // ------------------------------------------------------------------ CSV 导出
  function csvField(v) {
    var s = v == null ? '' : String(v);
    return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  }
  function tasksToCsv(tasks) {
    var cols = [
      ['id', '编号'], ['title', '标题'], ['subject', '科目'], ['kind', '类型'], ['priority', '优先级'],
      ['minutes', '预计分钟'], ['deadline', '截止时间'], ['status', '状态'], ['notes', '备注'],
      ['createdAt', '创建时间'], ['completedAt', '完成时间']
    ];
    var lines = [cols.map(function (c) { return csvField(c[1]); }).join(',')];
    (tasks || []).forEach(function (t) {
      lines.push(cols.map(function (c) {
        var v = t[c[0]];
        if (c[0] === 'kind') v = KIND_LABELS[v] || v || '';
        else if (c[0] === 'priority') v = PRIORITY_LABELS[v] || v || '';
        else if (c[0] === 'status') v = STATUS_LABELS[v] || v || '';
        return csvField(v == null ? '' : v);
      }).join(','));
    });
    return '\ufeff' + lines.join('\r\n') + '\r\n';
  }
  function exportCsv() {
    var tasks = loadTasks();
    if (!tasks.length) { toast('还没有任务可以导出，先添加几条任务吧。', 'warning'); return; }
    var csv = tasksToCsv(tasks);
    var d = new Date();
    var filename = 'tickplan-tasks-' + d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + '.csv';
    if (window.AndroidBridge && window.AndroidBridge.shareText) {
      try {
        window.AndroidBridge.shareText(filename, csv);
        toast('已生成 ' + filename + '（' + tasks.length + ' 条），请选择保存到文件或发送。', 'success');
        return;
      } catch (e) {}
    }
    try {
      var blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = url; a.download = filename;
      document.body.appendChild(a); a.click(); document.body.removeChild(a);
      setTimeout(function () { try { URL.revokeObjectURL(url); } catch (e) {} }, 2000);
      toast('已导出 ' + filename + '（' + tasks.length + ' 条）。', 'success');
    } catch (e) {
      if (window.AndroidBridge && window.AndroidBridge.copyText) {
        window.AndroidBridge.copyText(csv);
        toast('当前环境不支持直接下载，已把 CSV 内容复制到剪贴板。', 'success');
      } else {
        toast('当前环境不支持导出文件。', 'warning');
      }
    }
  }

  // ------------------------------------------------------------------ 测试 AI 连接
  function testAiConnection() {
    var saved = getSettings();
    var elKey = document.getElementById('set-key'), elBase = document.getElementById('set-base');
    var elModel = document.getElementById('set-model'), elTimeout = document.getElementById('set-timeout');
    var key = String(elKey && elKey.value ? elKey.value : '').trim() || saved.deepseekKey;
    var base = String(elBase && elBase.value ? elBase.value : '').trim().replace(/\/+$/, '') || saved.base;
    var model = String(elModel && elModel.value ? elModel.value : '').trim() || saved.model;
    var timeoutSec = Number(elTimeout && elTimeout.value) || (saved.timeoutMs / 1000);
    var timeoutMs = Math.min(Math.max(8000, Math.min(60000, timeoutSec * 1000)), 20000);
    if (!key) return Promise.resolve({ ok: false, message: '未配置 API Key，当前为本地规则模式（默认支持 DeepSeek，填入 Key 即可启用）。' });
    return postJson(chatCompletionsUrl(base),
      { 'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json; charset=utf-8' },
      { model: model, messages: [{ role: 'user', content: '请只输出 JSON：{"ok":true}' }], max_tokens: 24, temperature: 0 },
      timeoutMs
    ).then(function (res) {
      if (res && res.ok) return { ok: true, message: 'AI 连接成功：' + model + ' 可用。' };
      var status = res ? res.status : 0;
      if (status === 401 || status === 403) return { ok: false, message: 'AI 连接失败：Key 无效或没有权限（401/403），请检查 Key。' };
      if (status === 404) return { ok: false, message: 'AI 连接失败：接口地址或模型名不可用（404），请检查 Base URL 与模型名。' };
      if (status === 400 || status === 422) return { ok: false, message: 'AI 连接失败：接口拒绝了请求（400/422），请检查模型名与接口地址。' };
      if (status === 429) return { ok: false, message: 'AI 连接失败：AI 接口限流或余额不足（429），请稍后再试。' };
      return { ok: false, message: 'AI 连接失败：AI 服务暂时不可用（HTTP ' + status + '）。' };
    }).catch(function (code) {
      return { ok: false, message: 'AI 连接失败：' + (code === 'timeout' ? '请求超时，请检查网络或把超时调大。' : '网络不可达或接口异常。') };
    });
  }

  function nextId(list) {
    var max = 0;
    (list || []).forEach(function (x) { var n = parseInt(x.id, 10) || 0; if (n > max) max = n; });
    return max + 1;
  }
  function taskSpan(task) {
    if (!task) return null;
    var s = minuteOf(task.start), e = minuteOf(task.end);
    var dl = parseDT(task.deadline);
    if (s == null || e == null || e <= s || !dl) return null;
    return { day: dateKey(dl), s: s, e: e };
  }
  function findSlotConflict(candidate, tasks, also) {
    var span = taskSpan(candidate);
    if (!span) return null;
    var all = (tasks || []).concat(also || []);
    for (var i = 0; i < all.length; i++) {
      var other = all[i];
      if (other === candidate) continue;
      var od = taskSpan(other);
      if (!od || od.day !== span.day) continue;
      var overlapS = Math.max(span.s, od.s), overlapE = Math.min(span.e, od.e);
      if (overlapS < overlapE) return { task: other, start: clockText(overlapS), end: clockText(overlapE) };
    }
    return null;
  }
  function slotConflictMessage(day, conflict) {
    return '该时段已被占用：' + day + ' ' + conflict.start + '–' + conflict.end + ' 与「' + (conflict.task.title || '已有任务') +
      '」的 ' + (conflict.task.start || '') + '–' + (conflict.task.end || '') + ' 冲突，请换一个时间段。';
  }
  function setTaskPriority(id, priority) {
    var list = loadTasks(), found = null;
    list.forEach(function (t) { if (String(t.id) === String(id)) { t.priority = priority; found = t; } });
    saveTasks(list);
    return found;
  }
  function addTask(cleaned) {
    var list = loadTasks();
    var task = {
      id: nextId(list), title: cleaned.title, subject: cleaned.subject, kind: cleaned.kind, priority: cleaned.priority,
      minutes: cleaned.minutes, deadline: cleaned.deadline, status: 'todo', notes: cleaned.notes || '',
      start: cleaned.start || '', end: cleaned.end || '',
      createdAt: fmtDT(new Date()), completedAt: ''
    };
    list.push(task);
    saveTasks(list);
    return task;
  }
  function setTaskStatus(id, status) {
    var list = loadTasks(), found = null;
    list.forEach(function (t) {
      if (String(t.id) === String(id)) {
        t.status = status;
        t.completedAt = status === 'done' ? fmtDT(new Date()) : '';
        found = t;
      }
    });
    saveTasks(list);
    return found;
  }
  function deleteTask(id) {
    saveTasks(loadTasks().filter(function (t) { return String(t.id) !== String(id); }));
  }
  function computeStats(tasks) {
    var now = new Date();
    var todayKey = dateKey(now);
    var s = { todo: 0, doing: 0, done: 0, dueToday: 0, overdue: 0, pendingMinutes: 0, doneMinutes: 0 };
    (tasks || []).forEach(function (t) {
      var st = t.status || 'todo';
      var mins = parseInt(t.minutes, 10) || 0;
      if (st === 'done') { s.done++; s.doneMinutes += mins; return; }
      if (st === 'doing') s.doing++; else s.todo++;
      s.pendingMinutes += mins;
      var dl = String(t.deadline || '');
      if (dl < fmtDT(now)) s.overdue++;
      else if (dl.indexOf(todayKey) === 0) s.dueToday++;
    });
    return s;
  }
  function sortByDeadline(a, b) {
    var ad = a.status === 'done' ? 1 : 0, bd = b.status === 'done' ? 1 : 0;
    if (ad !== bd) return ad - bd;
    if (String(a.deadline) < String(b.deadline)) return -1;
    if (String(a.deadline) > String(b.deadline)) return 1;
    return (a.id || 0) - (b.id || 0);
  }
  // ------------------------------------------------------------------ 提示与弹层
  function clearToasts() { if (toastHost) toastHost.innerHTML = ''; }
  function toast(message, kind) {
    if (!toastHost) return;
    var el = document.createElement('div');
    el.className = 'toast' + (kind === 'warning' ? ' warning' : '');
    el.textContent = message;
    toastHost.appendChild(el);
    setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 3600);
  }
  function topModalContainer() {
    if (!document.getElementById) return modalHost || null;
    var aiEl = document.getElementById('aiMask');
    if (aiEl) return aiEl;
    var pkEl = document.getElementById('pickerHost');
    if (pkEl && pkEl.innerHTML) return pkEl;
    if (modalHost) {
      if (modalHost.querySelector && modalHost.querySelector('.modal-backdrop')) return modalHost;
      if (typeof modalHost.innerHTML === 'string' && modalHost.innerHTML.indexOf('modal-backdrop') >= 0) return modalHost;
    }
    return null;
  }
  function insideContainer(container, node) {
    if (!container || !node) return false;
    if (typeof container.contains === 'function') return container === node || container.contains(node);
    return false;
  }
  function setNodeInert(el, on) {
    if (!el) return;
    el.inert = !!on;
    if (typeof el.setAttribute === 'function' && typeof el.removeAttribute === 'function') {
      if (on) el.setAttribute('inert', ''); else el.removeAttribute('inert');
    }
  }
  // 全局弹窗隔离：只要存在弹窗/选择器/AI 遮罩，背景 app-shell 及下层弹窗一律 inert、不可点、不可滚、不可聚焦
  function syncModalIsolation() {
    if (!document) return;
    var topC = topModalContainer();
    var pkEl = document.getElementById ? document.getElementById('pickerHost') : null;
    var pOpen = !!(pkEl && pkEl.innerHTML);
    var shell = document.querySelector ? document.querySelector('.app-shell') : null;
    setNodeInert(shell, !!topC);
    if (shell && typeof shell.setAttribute === 'function') {
      if (topC) shell.setAttribute('aria-hidden', 'true'); else shell.removeAttribute('aria-hidden');
    }
    // 二级弹窗（日期/时间选择器、AI 遮罩）打开时，底层 modalHost 也进入 inert，只有最上层可交互
    if (modalHost) setNodeInert(modalHost, !!(topC && topC !== modalHost));
    if (document.body && document.body.classList) document.body.classList.toggle('modal-open', !!topC);
    // 若当前焦点落在最上层弹窗之外（例如刚从背景输入框点开弹窗），把焦点收进弹窗底板，不触发软键盘
    if (topC) {
      var active = document.activeElement;
      if (!insideContainer(topC, active)) {
        var sheet = topC.querySelector ? (topC.querySelector('.picker-sheet') || topC.querySelector('.sheet')) : null;
        if (sheet && typeof sheet.focus === 'function') {
          if (sheet.tabIndex == null || sheet.tabIndex < 0) sheet.tabIndex = -1;
          try { sheet.focus({ preventScroll: true }); } catch (e) { try { sheet.focus(); } catch (e2) {} }
        } else if (active && typeof active.blur === 'function') { active.blur(); }
      }
    }
  }

  function openModal(html, opts) {
    opts = opts || {};
    // 弹窗已存在时的内部更新：复用原 backdrop 与 sheet 节点，只替换底板内部内容。
    // 这样不会重播 fade-in / sheet-up 入场动画，也不会闪屏或丢失弹窗滚动位置。
    var existingSheet = (!opts.fresh && modalHost.querySelector) ? modalHost.querySelector('.sheet') : null;
    if (existingSheet) {
      var prevY = existingSheet.scrollTop || 0;
      var activeEl = document.activeElement;
      var focusId = (activeEl && existingSheet.contains && existingSheet.contains(activeEl) && activeEl.id) ? activeEl.id : '';
      existingSheet.innerHTML = html;
      existingSheet.scrollTop = opts.keepScroll === false ? 0 : prevY;
      if (focusId) {
        var nextFocus = document.getElementById(focusId);
        if (nextFocus && typeof nextFocus.focus === 'function') {
          try { nextFocus.focus({ preventScroll: true }); } catch (e) { nextFocus.focus(); }
        }
      }
      syncModalIsolation();
      return;
    }
    // 外层 backdrop 不带 close-modal action：点击弹窗外区域不关闭弹窗、也不产生任何交互
    modalHost.innerHTML = '<div class="modal-backdrop"><div class="sheet" role="dialog" aria-modal="true">' + html + '</div></div>';
    var newSheet = modalHost.querySelector ? modalHost.querySelector('.sheet') : null;
    if (newSheet) newSheet.scrollTop = 0;
    syncModalIsolation();
  }
  // 阻塞式提醒弹窗：必须点「知道了」才消失，期间其他位置一律不可点击


  function closeModal() {
    modalHost.innerHTML = '';
    state.addModalOpen = false; state.courseModalOpen = false; state.conflictFlow = null; state.pendingAxisWindow = null; state.courseSettingsModalOpen = false;
    window.__suppressClick = false;
    syncModalIsolation();
  }

  // ------------------------------------------------------------------ 片段渲染
  function optionList(options, selected, labels) {
    return options.map(function (o) {
      var text = labels && labels[o] ? labels[o] : o;
      return '<option value="' + esc(o) + '"' + (String(o) === String(selected) ? ' selected' : '') + '>' + esc(text) + '</option>';
    }).join('');
  }
  function defaultDeadline() {
    var now = new Date();
    var d = addDays(now, 1);
    return new Date(d.getFullYear(), d.getMonth(), d.getDate(), 22, 0, 0, 0);
  }
  function taskCardHtml(task) {
    var st = task.status || 'todo';
    var pr = task.priority || 'medium';
    var dl = parseDT(task.deadline);
    var overdue = st !== 'done' && dl && dl.getTime() < new Date().getTime();
    var badges = '<span class="badge badge-' + esc(pr) + '">优先级 ' + esc(PRIORITY_LABELS[pr] || '中') + '</span>' +
      '<span class="badge badge-' + esc(st) + '">' + esc(STATUS_LABELS[st] || st) + '</span>' +
      '<span class="chip">' + esc(task.subject || '') + '</span>' +
      '<span class="task-id">#' + padId(task.id) + '</span>';
    var dlText = esc(fmtDeadline(dl)) + (overdue ? ' · <span class="overdue">已过期</span>' : '');
    var note = task.notes ? '<p class="task-note">' + esc(truncate(task.notes, 120)) + '</p>' : '';
    return '<article class="task-card' + (st === 'done' ? ' is-done' : '') + (overdue ? ' is-expired' : '') + '">' +
      '<div class="task-head">' + badges + '</div>' +
      '<div class="task-title">' + esc(task.title || '') + '</div>' +
      '<div class="task-meta"><span>截止 · ' + dlText + '</span><span>预计 · ' + esc(fmtMin(task.minutes)) + '</span><span>' + esc(KIND_LABELS[task.kind] || '') + '</span></div>' + note +
      '</article>';
  }
  function taskActionsHtml(task) {
    var st = task.status || 'todo', out = '';
    if (st === 'todo') out += '<button class="btn small" type="button" data-action="task-status" data-id="' + task.id + '" data-status="doing">开始</button>';
    if (st !== 'done') out += '<button class="btn small primary" type="button" data-action="task-status" data-id="' + task.id + '" data-status="done">完成</button>';
    if (st === 'done') out += '<button class="btn small" type="button" data-action="task-status" data-id="' + task.id + '" data-status="todo">恢复</button>';
    out += '<button class="btn small danger" type="button" data-action="task-delete" data-id="' + task.id + '">删除</button>';
    return '<div class="task-actions">' + out + '</div>';
  }
  function planBlocksHtml(blocks, courseOcc) {
    courseOcc = courseOcc || {};
    var groups = {}, keyMap = {};
    (blocks || []).forEach(function (b) {
      if (!groups[b.date]) { groups[b.date] = []; keyMap[b.date] = 1; }
      groups[b.date].push(b);
    });
    // 课程按课程表的日期同步：没有学习块但当天有课也要显示
    Object.keys(courseOcc).forEach(function (k) { if (courseOcc[k] && courseOcc[k].length) keyMap[k] = 1; });
    var keys = Object.keys(keyMap).sort();
    if (!keys.length) return '<p class="hint">计划里还没有时间块。</p>';
    return keys.map(function (day) {
      var merged = (groups[day] || []).concat(courseOcc[day] || []);
      return '<div class="plan-day"><div class="plan-day-head">' + esc(dayLabel(day)) + '</div>' +
        dayTimelineHtml(day, merged) + '</div>';
    }).join('');
  }
  // 排程页课程时间：按排程 createdAt + horizonDays（并覆盖学习块日期）展开课程表
  function planCourseMap(plan) {
    var blocks = (plan && plan.blocks) || [];
    var keys = blocks.map(function (b) { return b.date; }).filter(Boolean).sort();
    var pd0 = null, pd1 = null;
    var created = plan && parseDT(plan.createdAt || '');
    if (created) {
      pd0 = new Date(created.getFullYear(), created.getMonth(), created.getDate());
      pd1 = addDays(pd0, Math.max(1, parseInt(plan.horizonDays, 10) || HORIZON_DAYS) - 1);
    }
    if (keys.length) {
      var k0 = parseDateOnly(keys[0]), k1 = parseDateOnly(keys[keys.length - 1]);
      if (k0 && (!pd0 || k0.getTime() < pd0.getTime())) pd0 = k0;
      if (k1 && (!pd1 || k1.getTime() > pd1.getTime())) pd1 = k1;
    }
    if (!pd0 || !pd1) return {};
    var sem = currentSemester();
    return courseOccurrencesByDate(semesterCourses(sem.id), sem.startDate, pd0, pd1);
  }
  function planBannerHtml(plan) {
    var blocks = plan.blocks || [];
    var total = blocks.reduce(function (n, b) { return n + (parseInt(b.minutes, 10) || 0); }, 0);
    var created = String(plan.createdAt || '').slice(5, 16);
    var prefs = loadPrefs();
    var rhythm = '学习 ' + (plan.studyMinutes != null ? plan.studyMinutes : prefs.study) + ' 分钟 / 休息 ' + (plan.restMinutes != null ? plan.restMinutes : prefs.rest) + ' 分钟';
    if (plan.mode === 'ai') {
      return '<div class="mode-banner ai"><span class="mode-mark">AI</span><div><strong>AI 排程 · ' + blocks.length + ' 块 · 共 ' + esc(fmtMin(total)) + '</strong>' +
        '<span class="body">生成于 ' + esc(created) + ' · ' + esc(rhythm) + '</span></div></div>';
    }
    var note = String(plan.summary || '').trim();
    return '<div class="mode-banner rule"><span class="mode-mark">规</span><div><strong>规则排程 · ' + blocks.length + ' 块 · 共 ' + esc(fmtMin(total)) + '</strong>' +
      '<span class="body">生成于 ' + esc(created) + ' · ' + esc(rhythm) + (note ? ' · ' + esc(note) : '') + '</span></div></div>';
  }
  function taskFormHtml(drafts) {
    var list = drafts && drafts.length ? drafts : [null];
    var multiple = list.length > 1;
    var saved = state.taskForm || {};
    var html = '<form id="task-form" class="form-stack" novalidate>';
    list.forEach(function (draft, idx) {
      var sfx = multiple ? '-' + idx : '';
      var dl = (draft && parseDT(draft.deadline)) || defaultDeadline();
      var title = saved['title' + sfx] != null ? saved['title' + sfx] : (draft ? draft.title : '');
      var dateVal = saved['date' + sfx] || dateKey(dl);
      var startVal = saved['start' + sfx] != null ? saved['start' + sfx] : '00:00';
      var endVal = saved['end' + sfx] != null ? saved['end' + sfx] : '00:00';
      if (multiple) html += '<div class="draft-sep">任务 ' + (idx + 1) + '</div>';
      html += '<div class="field"><label for="tf-title' + sfx + '">任务内容 *</label>' +
        '<input id="tf-title' + sfx + '" data-draft="title' + sfx + '" type="text" maxlength="40" placeholder="例如：高数第三章习题（3.1–3.4）" value="' + esc(title) + '"></div>' +
        '<div class="field"><label for="tf-date' + sfx + '">日期 *</label>' +
        '<input id="tf-date' + sfx + '" data-draft="date' + sfx + '" type="date" value="' + esc(dateVal) + '"></div>' +
        '<div class="field-row">' +
        '<div class="field"><label for="tf-start' + sfx + '">时间段（开始）</label>' +
        '<input id="tf-start' + sfx + '" data-draft="start' + sfx + '" type="time" value="' + esc(startVal) + '"></div>' +
        '<div class="field"><label for="tf-end' + sfx + '">时间段（结束）</label>' +
        '<input id="tf-end' + sfx + '" data-draft="end' + sfx + '" type="time" value="' + esc(endVal) + '"></div>' +
        '</div>';
    });
    html += '<div id="task-form-error"></div>' +
      '<div class="btn-row"><button class="btn primary" type="submit">' + (multiple ? '保存全部（' + list.length + ' 条）' : '保存任务') + '</button>' +
      '<button class="btn" type="button" data-action="task-form-clear">清空重填</button></div></form>';
    return html;
  }

  function breakdownHtml() {
    var bd = state.breakdown;
    var f = state.bdForm || {};
    var now = new Date();
    var defDl = addDays(now, 1);
    var busy = state.busy === 'breakdown';
    var show = !!(state.bdOpen || bd || busy);
    var html = '<div class="bd-wrap modal-bd"><button class="btn small block bd-toggle" type="button" data-action="toggle-bd">' + (show ? '收起 AI 拆解大任务' : '更多：AI 拆解大任务') + '</button>';
    if (show) {
      html += '<form id="bd-form" class="form-stack bd-form-card" novalidate>' +
      '<div class="field"><label for="bd-goal">大任务</label><input id="bd-goal" type="text" maxlength="60" placeholder="例如：复习高数第三章" value="' + esc(f.goal || '') + '"></div>' +
      '<div class="field-row">' +
      '<div class="field"><label for="bd-subject">科目</label><select id="bd-subject">' + optionList(SUBJECTS, f.subject || SUBJECTS[0]) + '</select></div>' +
      '<div class="field"><label for="bd-kind">类型</label><select id="bd-kind">' + optionList(KINDS, f.kind || 'homework', KIND_LABELS) + '</select></div></div>' +
      '<div class="field-row">' +
      '<div class="field"><label for="bd-minutes">总时长（分钟）</label><input id="bd-minutes" type="number" min="30" max="480" step="10" value="' + esc(f.minutes || 90) + '"></div>' +
      '<div class="field"><label for="bd-date">截止日期</label><input id="bd-date" type="date" value="' + esc(f.date || dateKey(defDl)) + '"></div></div>' +
      '<div class="field"><label for="bd-time">截止时间</label><input id="bd-time" type="time" value="' + esc(f.time || '22:00') + '"></div>' +
      '<div id="bd-form-error"></div>' +
      '<button class="btn block" type="submit"' + (busy ? ' disabled' : '') + '>' + (busy ? '正在拆解…' : 'AI 拆解') + '</button></form>';
      if (bd) {
        var msg = bd.mode === 'ai'
          ? 'AI 已拆解完成，请勾选要加入的子任务。'
          : (bd.fallbackMessage || '未配置 Key') + '已用模板拆解，请勾选要加入的子任务。';
        html += '<div class="bd-result"><div class="note' + (bd.mode === 'ai' ? '' : ' warning') + '"><div class="note-body"><b>' + esc(bd.goal) + '</b><br>' + esc(msg) +
          '<br>截止 ' + esc(fmtDeadline(parseDT(bd.deadline))) + ' · 共 ' + esc(fmtMin(bd.totalMinutes)) + '</div></div>';
        html += '<div class="bd-list">' + bd.subtasks.map(function (s, i) {
          return '<label class="bd-pick"><input type="checkbox" data-bd-index="' + i + '" checked><span class="bd-pick-title">' + esc(s.title) + '</span><span class="bd-pick-min">' + esc(fmtMin(s.minutes)) + '</span></label>';
        }).join('') + '</div>';
        html += '<div class="btn-row grow"><button class="btn primary" type="button" data-action="bd-add">加入任务清单</button><button class="btn" type="button" data-action="bd-cancel">取消拆解</button></div></div>';
      }
    }
    html += '</div>';
    return html;
  }

  // 新建任务弹窗（替代原页面内 <details> 下拉面板）
  function renderAddTaskModal() {
    var drafts = state.drafts || [];
    var html = '<h3>新建任务</h3><div class="sheet-sub">支持一句话添加（含周期任务）、手动填写与 AI 拆解</div>';
    html += '<div class="home-add modal-nl"><input type="text" id="cal-nl" aria-label="一句话添加" placeholder="一句话添加：如「12月10日到1月10日 每周一早上10点完成作业」" value="' + esc(state.nlDraft || '') + '">' +
      '<button class="btn primary" type="button" data-action="nl-parse" data-target="cal-nl">解析并添加</button></div>';
    html += '<div class="modal-divider"></div>';
    if (state.addError) html += '<div class="form-error modal-err-box">' + esc(state.addError) + '</div>';
    if (drafts.length) {
      html += '<div class="note modal-draft-note"><div class="note-body"><b>已解析出 ' + drafts.length + ' 条任务</b><br>' +
        drafts.map(function (d, i) {
          return (i + 1) + '. ' + esc(d.title) + ' · ' + esc(fmtMin(d.minutes)) + (d.start && d.end ? ' · ' + esc(d.start) + '–' + esc(d.end) : '') + ' · 截止 ' + esc(fmtDeadline(parseDT(d.deadline)));
        }).join('<br>') + '<br>可在下方逐条修改，确认后点「保存全部」。</div></div>';
    }
    html += taskFormHtml(drafts);
    html += breakdownHtml();
    html += '<div class="btn-row modal-cancel-row"><button class="btn block" type="button" data-action="close-modal">取消</button></div>';
    openModal(html);
  }
  function openAddTaskModal() {
    state.addError = '';
    state.addModalOpen = true;
    state.courseModalOpen = false;
    renderAddTaskModal();
  }

  // 课程表抓取与导入弹窗（设置页只放入口按钮，整个抓取-预览-导入流程都在弹窗内完成）
  function renderCourseFetchModal() {
    var sem = currentSemester();
    var html = '<h3>课程表抓取</h3><div class="sheet-sub">输入网址抓取或粘贴课表文字，核对后导入学期</div>';
    html += '<div class="form-stack course-modal-inputs">' +
      '<div class="field"><label for="course-url">课程表网址</label><input id="course-url" type="url" inputmode="url" autocomplete="off" placeholder="课程表网址，例如 https://jw.example.edu.cn/kebiao" value="' + esc(state.courseUrl || '') + '"></div>' +
      '<div class="btn-row"><button class="btn primary" type="button" data-action="course-fetch">AI 抓取课程表</button>' +
      (window.AndroidBridge && window.AndroidBridge.openCourseLogin ? '<button class="btn" type="button" data-action="course-open-login">打开网页登录并抓取</button>' : '') + '</div>' +
      '<div class="field"><label for="course-text">或直接粘贴课表文字 / 网页源代码</label><textarea id="course-text" placeholder="例如：&#10;周一 第1-2节 高等数学 教A-201 张三 1-16周&#10;周三 10:00-11:40 大学英语 B203 1-8周">' + esc(state.courseText || '') + '</textarea></div>' +
      '<div class="btn-row"><button class="btn" type="button" data-action="course-parse-text">从文本提取</button></div>' +
      (state.courseBusy ? '<p class="course-hint" role="status">' + esc(state.courseBusy) + '</p>' : '') + '</div>';
    var prev = state.coursePreview;
    if (prev && prev.courses && prev.courses.length) {
      html += '<div class="course-preview modal-course-preview"><div class="sec-head"><h2>待导入的课程</h2><small>' + prev.courses.length + ' 节</small></div>' +
        prev.courses.map(function (c) {
          return '<div class="course-row"><span class="course-day">' + COURSE_DAY_LABELS[c.day - 1] + '</span><span class="course-time">' + esc(c.start) + '–' + esc(c.end) + '</span><strong class="course-name">' + esc(c.name) + '</strong><span class="course-room">' + esc(c.room || '教室未注明') + (c.teacher ? '<br><span class="course-teacher-tag">教师：' + esc(c.teacher) + '</span>' : '') + '</span></div>';
        }).join('') +
        '<div class="field course-import-sem-field"><label for="course-import-sem">导入到学期</label><select id="course-import-sem">' +
        semesterOptionsHtml(loadSemesters(), sem.id) + '</select></div>' +
        '<div class="btn-row"><button class="btn primary" type="button" data-action="course-import">导入课程（' + prev.courses.length + ' 节）</button><button class="btn" type="button" data-action="course-discard">放弃</button></div></div>';
    }
    var count = semesterCourses(sem.id).length;
    html += '<div class="course-modal-foot">' +
      (count ? '<button class="btn small danger" type="button" data-action="course-clear">清空当前学期课程（' + count + ' 节）</button>' : '') +
      '<button class="btn small" type="button" data-action="close-modal">关闭</button></div>';
    openModal(html);
  }
  function openCourseFetchModal() {
    state.courseModalOpen = true;
    state.addModalOpen = false;
    renderCourseFetchModal();
  }

  // ------------------------------------------------------------------ 页面
  // 任务条状态色定义：已完成 done（暖纸灰）、已过期 expired（珊瑚红）、正在进行 doing（暖橘橙）、未来任务 future（草绿）
  function taskTimeState(t, now) {
    now = now || new Date();
    if (!t || t.status === 'done') return 'done';
    var day = String(t.date || String(t.deadline || '').slice(0, 10)).slice(0, 10);
    var s = minuteOf(t.start), e = minuteOf(t.end);
    var dl = parseDT(t.deadline);
    if (!dl && day && e != null) dl = parseDT(day + ' ' + clockText(e));
    var nowMin = now.getHours() * 60 + now.getMinutes();
    var todayStr = dateKey(now);
    // 已过期：截止时间已过，或当天任务结束时刻已过（仍未完成）
    if (dl && dl.getTime() < now.getTime()) return 'expired';
    if (day === todayStr && e != null && e <= nowMin) return 'expired';
    // 正在进行：用户标记为「进行中」，或当前时刻正落在今天的任务时段内
    if (t.status === 'doing') return 'doing';
    if (day === todayStr && s != null && e != null && nowMin >= s && nowMin < e) return 'doing';
    return 'future';
  }

  function todayTaskBlocks(tasks, plan, now) {
    // 首页只显示当日所有任务及它们的时间段：不用生成的学习计划块，也不显示休息块
    var todayKey = dateKey(now);
    var out = [];
    (tasks || []).forEach(function (t) {
      var dl = parseDT(t.deadline);
      if (!dl || dateKey(dl) !== todayKey) return;
      var s = minuteOf(t.start), e = minuteOf(t.end);
      if (s == null || e == null || e <= s) {
        var endM = dl.getHours() * 60 + dl.getMinutes();
        var dur = Math.max(10, parseInt(t.minutes, 10) || 0);
        s = Math.max(0, endM - dur);
        e = endM > s ? endM : Math.min(1440, s + 10);
      }
      out.push({
        id: t.id, start: clockText(s), end: clockText(e), s: s, e: e,
        title: t.title || '', subject: t.subject || '', status: t.status || 'todo', priority: t.priority || 'medium',
        deadline: t.deadline || ''
      });
    });
    out.sort(function (a, b) { return a.s !== b.s ? a.s - b.s : ((a.id || 0) - (b.id || 0)); });
    return out;
  }

  // 分段自适应时间轴：空白小时固定紧凑高度（20px），只有任务需要更高显示空间的小时段才拉长该段
  var TIMELINE_EMPTY_HOUR_PX = 20, TIMELINE_BAR_H_PX = 28, TIMELINE_MIN_START_GAP_PX = TIMELINE_BAR_H_PX + 8;
  // 断点分段映射：断点 = 所有小时刻度 + 每个任务开始时刻；只在相邻开始时刻间距不足 40px 的区间补足像素，空档不拉长
  function timelineLayout(placements) {
    var tickSet = {}, knotSet = {};
    for (var m = AXIS_START; m <= AXIS_END; m += 60) tickSet[Math.min(m, AXIS_END)] = true;
    tickSet[AXIS_END] = true;
    var ticks = Object.keys(tickSet).map(Number).sort(function (a, b) { return a - b; });
    ticks.forEach(function (t) { knotSet[t] = true; });
    var starts = (placements || []).map(function (p) {
      var sv = minuteOf(p.b.start);
      var st = sv == null ? AXIS_START : Math.max(AXIS_START, Math.min(AXIS_END, Math.round(sv)));
      knotSet[st] = true;
      return st;
    });
    var knots = Object.keys(knotSet).map(Number).sort(function (a, b) { return a - b; });
    var segStarts = [], segEnds = [], segH = [];
    for (var i = 0; i + 1 < knots.length; i++) {
      if (knots[i + 1] > knots[i]) {
        segStarts.push(knots[i]); segEnds.push(knots[i + 1]);
        segH.push((knots[i + 1] - knots[i]) / 60 * TIMELINE_EMPTY_HOUR_PX);
      }
    }
    function makeMapper() {
      var cum = [0];
      for (var j = 0; j < segH.length; j++) cum.push(cum[j] + segH[j]);
      return {
        cum: cum, totalH: cum[cum.length - 1] || 0,
        yAt: function (mm) {
          if (!segH.length) return 0;
          var m0 = Math.max(AXIS_START, Math.min(AXIS_END, mm));
          var idx = 0;
          for (var k = 0; k < segStarts.length; k++) { if (segStarts[k] <= m0) idx = k; else break; }
          var spanM = Math.max(1e-6, segEnds[idx] - segStarts[idx]);
          return cum[idx] + (m0 - segStarts[idx]) / spanM * segH[idx];
        }
      };
    }
    // 收集相邻不同开始时刻作为间距约束；Gauss-Seidel 逐个按当前最新高度实时补足差额，避免超调放大
    var uniqStarts = Object.keys(knotSet).map(Number).filter(function (k) { return starts.indexOf(k) >= 0; }).sort(function (a, b) { return a - b; });
    for (var pass = 0; pass < 200; pass++) {
      var changed = false, mapper0 = makeMapper();
      for (var u = 0; u + 1 < uniqStarts.length; u++) {
        var sA = uniqStarts[u], sB = uniqStarts[u + 1];
        if (sB <= sA) continue;
        mapper0 = makeMapper(); // 每次约束前刷新映射，保证用到最新高度
        var gapNow = mapper0.yAt(sB) - mapper0.yAt(sA);
        if (gapNow < TIMELINE_MIN_START_GAP_PX - 0.01) {
          var deficit = TIMELINE_MIN_START_GAP_PX - gapNow, ids = [], wSum = 0;
          for (var si = 0; si < segStarts.length; si++) {
            if (segStarts[si] >= sA - 1e-6 && segEnds[si] <= sB + 1e-6) { ids.push(si); wSum += (segEnds[si] - segStarts[si]); }
          }
          if (ids.length && wSum > 0) {
            // 按各小段分钟跨度等比分配差额，避免局部小段鼓包
            for (var ii = 0; ii < ids.length; ii++) segH[ids[ii]] += deficit * (segEnds[ids[ii]] - segStarts[ids[ii]]) / wSum;
            changed = true;
          }
        }
      }
      if (!changed) break;
    }
    var fin = makeMapper();
    return { segH: segH, segStarts: segStarts, segEnds: segEnds, ticks: ticks, totalH: fin.totalH, yAt: fin.yAt, starts: starts };
  }

  function dayTimelineHtml(day, blocks, emptyHtml, showState) {
    var list = (blocks || []).filter(function (b) { return b.date === day || !b.date; }).slice().sort(function (a, b) {
      var sa = minuteOf(a.start), sb = minuteOf(b.start);
      if (sa !== sb) return (sa || 0) - (sb || 0);
      return (a.id || 0) - (b.id || 0);
    });
    var placements = [];
    list.forEach(function (b) {
      var s = minuteOf(b.start), e = minuteOf(b.end);
      if (s != null && e != null && e > s) placements.push({ b: b, s: s, e: e });
    });
    var lay = timelineLayout(placements);
    var hours = '', segIdx;
    for (segIdx = 0; segIdx < lay.ticks.length; segIdx++) {
      hours += '<div class="dt-hour" style="position:absolute;left:0;right:0;top:' + lay.yAt(lay.ticks[segIdx]).toFixed(2) + 'px;height:0"><span>' + clockText(lay.ticks[segIdx]) + '</span></div>';
    }
    // 统一挂载点 = 开始时刻：圆点位于条中心 top+50%，条顶 = center - BAR_H/2，使圆点精确落在开始时间对应的映射位置上
    // 所有任务条/课程条统一整宽左对齐在同一根轴上；同一分钟的极端情况才做 >=8px 竖向兜底顺移
    var BAR_H = TIMELINE_BAR_H_PX, GAP_PX = 8;
    var posArr = new Array(placements.length), ordIdx = placements.map(function (_, i) { return i; });
    ordIdx.sort(function (x, y) { return (lay.starts[x] - lay.starts[y]) || (x - y); });
    var prevCenter = -Infinity;
    ordIdx.forEach(function (idx) {
      var cIdeal = lay.yAt(lay.starts[idx]);
      var center = prevCenter === -Infinity ? cIdeal : Math.max(cIdeal, prevCenter + BAR_H + GAP_PX);
      var topVal = center - BAR_H / 2;
      posArr[idx] = { top: topVal.toFixed(2), h: String(BAR_H), center: center, bottom: center + BAR_H / 2 };
      prevCenter = center;
    });
    var trackH = Math.max(lay.totalH, prevCenter === -Infinity ? 0 : prevCenter + BAR_H / 2 + 6);
    var items = placements.map(function (p, pIdx) {
      var b = p.b, pp = posArr[pIdx] || { top: '4.00', h: String(BAR_H) };
      var style = 'top:' + pp.top + 'px;height:' + pp.h + 'px';
    var isCourse = !!(b.isCourse || b.is_course);
      var isRest = !!b.is_rest;
      var tState = (!isCourse && !isRest) ? taskTimeState(b, new Date()) : '';
      var expired = tState === 'expired';
      var subject = b.subject || (isCourse ? courseSubject(b.title || '') : '');
      var tip = b.start + '–' + b.end + ' ' + (b.title || '') + (isCourse && b.room ? ' · ' + b.room : '');
      var done = showState && b.status === 'done';
      var markers = '';
      if (showState && !isRest && !isCourse) {
        // 课程不提供「点击完成」；只有任务可以标记完成 / 选择重要程度
        var nextStatus = done ? 'todo' : 'done';
        var aria = done ? '标记为未完成' : '标记为已完成';
        var pid = esc(b.id == null ? '' : b.id);
        var plabel = PRIORITY_LABELS[b.priority] || '中';
        markers += '<button class="dt-status p-' + esc(b.priority || 'medium') + '" type="button" data-action="task-status" data-id="' + pid +
          '" data-status="' + nextStatus + '" data-priority="' + esc(b.priority || 'medium') + '"' +
          (isCourse ? ' data-course="1" data-title="' + esc(b.title || '') + '"' : '') +
          ' aria-label="' + aria + '（当前重要程度' + plabel + '）" title="' + aria + '">' + (done ? '✓' : '') + '</button>';
      }
      var toneCls = subject ? ' subj-' + subjectTone(subject) : '';
      var hint = isCourse ? '<span class="dt-course-mark" aria-hidden="true">课</span>' : '';
      return '<div class="dt-block' + (isRest ? ' is-rest' : '') + (isCourse ? ' is-course' : '') + toneCls + (done ? ' is-done' : '') + (expired ? ' is-expired' : '') + (tState === 'doing' ? ' is-doing' : '') + (tState === 'future' ? ' is-future' : '') + '" data-id="' + esc(b.id == null ? '' : b.id) + '" data-course="' + (isCourse ? '1' : '0') + '" data-title="' + esc(b.title || '') + '" style="' + style + '" title="' + esc(tip) + '">' +
        '<span class="dt-block-time">' + esc(b.start) + '–' + esc(b.end) + '</span>' + markers + hint +
        '<span class="dt-block-title">' + esc(b.title || '') + '</span></div>';
    }).join('');
    var empty = placements.length ? '' : '<div class="dt-empty">' + (emptyHtml || '这一天还没有安排') + '</div>';
    return '<div class="dt" style="--dt-hour:20px;--dt-span:' + (AXIS_SPAN / 60).toFixed(4) + '" data-hour-px="20"><div class="dt-hours" style="position:relative;height:' + trackH.toFixed(2) + 'px" aria-hidden="true">' + hours + '</div>' +
      '<div class="dt-track" style="height:' + trackH.toFixed(2) + 'px">' + items + empty + '</div></div>';
  }

  function renderHome() {
    var tasks = loadTasks(), plan = loadPlan();
    var now = new Date();
    var today = dateKey(now);
    var todayDate = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var courseMap = courseOccBySemesterDate(todayDate, todayDate);
    var blocks = todayTaskBlocks(tasks, plan, now).concat(courseMap[today] || []);
    // 学习时间轴紧凑胶囊按钮直接跟在日期后面，点击弹窗修改起止时间
    var html = '<div class="home-top"><h1>' +
      (now.getMonth() + 1) + '月' + now.getDate() + '日 ' + WEEKDAYS[(now.getDay() + 6) % 7] + '</h1>' +
      '<button class="axis-chip" type="button" data-action="axis-edit" aria-label="修改学习时间轴" title="修改学习时间轴">' +
      clockText(AXIS_START) + '–' + clockText(AXIS_END) + '<span class="axis-chip-tag">修改</span></button></div>';
    html += dayTimelineHtml(today, blocks,
      '今天没有到期任务 · <button class="link" type="button" data-action="goto-add">添加任务</button>', true);
    return html;
  }

  // ------------------------------------------------------------------ 任务月历
  function buildCalendar(year, month, tasks, today, courseMinutes) {
    today = today || new Date();
    courseMinutes = courseMinutes || {};
    var todayKey = dateKey(today);
    var first = new Date(year, month - 1, 1);
    var last = new Date(year, month, 0);
    var gridStart = new Date(year, month - 1, 1 - ((first.getDay() + 6) % 7));
    var gridEnd = new Date(year, month - 1, last.getDate() + (6 - ((last.getDay() + 6) % 7)));
    var byDay = {};
    (tasks || []).forEach(function (t) {
      var dl = parseDT(t.deadline);
      if (!dl) return;
      var k = dateKey(dl);
      (byDay[k] = byDay[k] || []).push(t);
    });
    var rank = { high: 0, medium: 1, low: 2 };
    Object.keys(byDay).forEach(function (k) {
      byDay[k].sort(function (a, b) {
        var da = String(a.deadline), db = String(b.deadline);
        if (da !== db) return da < db ? -1 : 1;
        var ra = rank[a.priority] == null ? 1 : rank[a.priority];
        var rb = rank[b.priority] == null ? 1 : rank[b.priority];
        if (ra !== rb) return ra - rb;
        return (a.id || 0) - (b.id || 0);
      });
    });
    var weeks = [], totalTasks = 0, totalMinutes = 0, done = 0, pending = 0;
    var d = new Date(gridStart.getTime());
    while (d.getTime() <= gridEnd.getTime()) {
      var week = [];
      for (var i = 0; i < 7; i++) {
        var k = dateKey(d);
        var items = byDay[k] || [];
        var inMonth = d.getMonth() === month - 1 && d.getFullYear() === year;
        var pendingItems = items.filter(function (x) { return x.status !== 'done'; });
        var pendingMinutes = pendingItems.reduce(function (n, t) { return n + (parseInt(t.minutes, 10) || 0); }, 0);
        var load = dayLoad(pendingMinutes);
        var cell = {
          date: k, day: d.getDate(), inMonth: inMonth, isToday: k === todayKey,
          pending: pendingItems.length, pendingMinutes: pendingMinutes,
          loadLevel: load.level, loadPct: load.pct, tasks: items, count: items.length,
          courseMinutes: parseInt(courseMinutes[dateKey(d)], 10) || 0,
          done: items.filter(function (t) { return t.status === 'done'; }).length,
          minutes: items.reduce(function (n, t) { return n + (parseInt(t.minutes, 10) || 0); }, 0)
        };
        if (inMonth) {
          totalTasks += items.length;
          totalMinutes += cell.minutes;
          done += items.filter(function (t) { return t.status === 'done'; }).length;
          pending += items.filter(function (t) { return t.status !== 'done'; }).length;
        }
        week.push(cell);
        d = addDays(d, 1);
      }
      weeks.push(week);
    }
    return {
      year: year, month: month, label: year + '年' + month + '月', weeks: weeks,
      totalTasks: totalTasks, totalMinutes: totalMinutes, done: done, pending: pending
    };
  }

  function monthTaskListHtml(tasks, year, month, now) {
    var groups = {};
    (tasks || []).forEach(function (t) {
      var dl = parseDT(t.deadline);
      if (!dl || dl.getFullYear() !== year || dl.getMonth() + 1 !== month) return;
      var k = dateKey(dl);
      (groups[k] = groups[k] || []).push(t);
    });
    // 日期分组顺序：先显示今天～当月最后一天，再显示当月第一天～昨天（过期日期移到后面）；
    // 查看整月都在今天之前 / 之后的月份时，该月内仍按日期升序
    var todayKey = dateKey(now || new Date());
    var keys = Object.keys(groups).sort(function (a, b) {
      var fa = a >= todayKey ? 0 : 1, fb = b >= todayKey ? 0 : 1;
      if (fa !== fb) return fa - fb;
      return a < b ? -1 : (a > b ? 1 : 0);
    });
    if (!keys.length) return '<p class="task-empty month-empty">本月还没有任务或课程记录。</p>';
    return '<div class="month-list">' + keys.map(function (k) {
      var items = groups[k].slice().sort(function (a, b) {
        var da = (a.status === 'done' || taskItemExpired(a, now)) ? 1 : 0;
        var db = (b.status === 'done' || taskItemExpired(b, now)) ? 1 : 0;
        if (da !== db) return da - db;
        var ta = String(a.deadline || ''), tb = String(b.deadline || '');
        if (ta !== tb) return ta < tb ? -1 : 1;
        return (a.id || 0) - (b.id || 0);
      });
      var rows = items.map(function (t) {
        var dl = parseDT(t.deadline) || now;
        var isCourse = !!(t.isCourse || t.is_course);
        // 课程：过了下课时间自动视为已完成（灰色），不需要手动点击完成
        var done = t.status === 'done' || (isCourse && dl.getTime() < now.getTime());
        // 红色警告只给「到期未完成」的任务
        var expired = taskItemExpired(t, now);
        var titleHtml;
        if (isCourse) {
          titleHtml = '<span class="task-row-course" aria-hidden="true">课</span>' + esc(t.title || '') + (t.room ? ' · ' + esc(t.room) : '');
        } else {
          titleHtml = esc(t.title || '');
        }
        var tState = isCourse ? '' : taskTimeState(t, now);
        return '<div class="task-row' + (done ? ' is-done' : '') + (expired ? ' is-expired' : '') + (isCourse ? ' is-course' : '') + (tState === 'doing' ? ' is-doing' : '') + (tState === 'future' ? ' is-future' : '') + '"' +
          (isCourse ? '' : ' data-id="' + esc(t.id == null ? '' : t.id) + '"') + '>' +
          '<span class="task-row-time">' + esc(taskTimeLabel(t, dl)) + '</span>' +
          '<span class="task-row-title">' + titleHtml + '</span>' +
          '<span class="task-row-state" aria-label="' + (done ? '已完成' : (expired ? '已过期' : '未完成')) + '">' + (done ? '✓' : '') + '</span></div>';
      }).join('');
      var mins = items.reduce(function (n, t) { return n + (parseInt(t.minutes, 10) || 0); }, 0);
      return '<div class="month-day" id="day-' + k + '"><div class="month-day-head"><h3>' + esc(dayLabel(k)) + '</h3>' +
        '<span class="month-day-meta">' + items.length + ' 项 · ' + esc(fmtMin(mins)) + '</span></div>' + rows + '</div>';
    }).join('') + '</div>';
  }

  // 日历月列表：未完成且已过截止时刻（课程的截止时刻即下课时间）的条目视为「已过期」
  function taskItemExpired(t, now) {
    if (String(t.status || '') === 'done') return false;
    if (t.isCourse || t.is_course) return false;   // 课程过期后自动已完成，只有任务会红色警告
    var dl = parseDT(t.deadline);
    return !!(dl && dl.getTime() < (now || new Date()).getTime());
  }

  function calendarViewHtml() {
    var tasks = loadTasks();
    var now = new Date();
    var y = state.calYear, m = state.calMonth;
    var calFirst = new Date(y, m - 1, 1), calLast = new Date(y, m, 0);
    // 课程按日期所属学期显示：只要学期还在就不消失，与当前切换选中的学期无关
    var courseOcc = courseOccBySemesterDate(calFirst, calLast);
    var courseItems = [];
    Object.keys(courseOcc).forEach(function (k) {
      (courseOcc[k] || []).forEach(function (c) {
        var item = {};
        for (var p in c) if (Object.prototype.hasOwnProperty.call(c, p)) item[p] = c[p];
        item.deadline = k + ' ' + (c.end || '23:59');
        item.minutes = Math.max(1, (minuteOf(c.end) || 0) - (minuteOf(c.start) || 0));
        item.isCourse = true;
        item.is_course = true;
        courseItems.push(item);
      });
    });
    var allTasks = tasks.concat(courseItems);
    var courseMinutes = {};
    Object.keys(courseOcc).forEach(function (k) {
      var mins = 0;
      (courseOcc[k] || []).forEach(function (c) {
        var cs = minuteOf(c.start), ce = minuteOf(c.end);
        if (cs !== null && ce !== null && ce > cs) mins += ce - cs;
      });
      courseMinutes[k] = mins;
    });
    var grid = buildCalendar(y, m, allTasks, now, courseMinutes);
    var html = '<div class="cal"><div class="cal-bar">' +
      '<button class="cal-nav" type="button" data-action="cal-prev">‹ 上月</button>' +
      '<div class="cal-title">' + esc(grid.label) + '</div>' +
      '<button class="cal-nav" type="button" data-action="cal-next">下月 ›</button>' +
      '<button class="cal-today" type="button" data-action="cal-today">今天</button></div>';
    html += '<div class="cal-grid cal-head">' + ['一', '二', '三', '四', '五', '六', '日'].map(function (c) { return '<span>' + c + '</span>'; }).join('') + '</div>';
    html += '<div class="cal-grid cal-body">';
    grid.weeks.forEach(function (week) {
      week.forEach(function (cell) {
        var cls = 'cal-cell' + (cell.inMonth ? '' : ' is-out') + (cell.isToday ? ' is-today' : '');
        html += '<div class="' + cls + '" data-date="' + cell.date + '"><span class="cal-day">' + cell.day + '</span>';
        if (cell.inMonth) {
          var cMin = cell.courseMinutes || 0;
          if (cell.count || cMin) {
            // cell.minutes 已含课程条目，需先扣除课程部分，避免总时长重复计入课程
            var taskMin = Math.max(0, (cell.minutes || 0) - cMin);
            var occ = dayOccupancy(taskMin, cMin);
            var pct = occ.totalPct;
            var cPct = occ.coursePct;
            var level = occ.busy ? 'busy' : 'free';
            var tip = '任务 ' + fmtMin(taskMin) + (cMin ? ' · 课程 ' + fmtMin(cMin) : '') + ' · 占时间轴 ' + pct + '%';
            // 底色：灰色整环；有任务才画红/绿总占比段
            // 课程段（蓝）从同一起点起画且最后绘制：始终是圆环的头一段，不会跑到中间或末尾
            var fillArc = cell.minutes
              ? '<circle class="cal-ring-fill" cx="10" cy="10" r="7.5" pathLength="100" stroke-dasharray="' + pct + ' 100" transform="rotate(-90 10 10)"></circle>'
              : '';
            var courseArc = cPct
              ? '<circle class="cal-ring-course" cx="10" cy="10" r="7.5" pathLength="100" stroke-dasharray="' + cPct + ' 100" transform="rotate(-90 10 10)"></circle>'
              : '';
            html += '<span class="cal-ring is-' + level + '" title="' + esc(tip) + '" aria-label="' + esc(tip) + '" role="img">' +
              '<svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">' +
              '<circle class="cal-ring-track" cx="10" cy="10" r="7.5"></circle>' +
              fillArc + courseArc +
              '</svg></span>';
          }
        }
        html += '</div>';
      });
    });
    html += '</div>';
    html += '<div class="cal-foot"><span>本月共 ' + grid.totalTasks + ' 项 · 待完成 ' + grid.pending + ' · 已完成 ' + grid.done + ' · 预计 ' + esc(fmtMin(grid.totalMinutes)) + '</span>' +
      '<span class="cal-legend"><span class="cal-lg-item"><i class="cal-ring-dot is-free"></i>适中</span><span class="cal-lg-item"><i class="cal-ring-dot is-busy"></i>忙</span><span class="cal-lg-item"><i class="cal-ring-dot is-course"></i>课</span></span></div></div>';
    html += '<p class="hint cal-list-hint">下方任务总览：长按任务条目可删除或修改（课程请在「课程」页调整）。</p>';
    html += monthTaskListHtml(allTasks, y, m, now);
    return html;
  }

  function refreshTaskView() {
    var wrap = document.getElementById('task-view');
    if (wrap) wrap.innerHTML = calendarViewHtml();
  }

  function renderTasks() {
    var html = '<div class="sec-head"><h2>日历</h2><button class="btn small" type="button" data-action="toggle-add">＋ 新建任务</button></div>';
    html += '<div id="task-view">' + calendarViewHtml() + '</div>';
    return html;
  }

  function renderSettings() {
    var s = getSettings(), tasks = loadTasks(), slots = loadSlots();
    var configured = deepseekEnabled();
    var html = '<div class="sec-head"><h2>AI 配置</h2></div>';
    html += '<form id="settings-form" class="form-stack">' +
      '<p class="ai-small-note ai-top-note">默认使用 DeepSeek；也支持填写其他兼容 OpenAI 接口（Chat Completions）的 AI 服务。</p>' +
      '<div class="field"><label for="set-key">API Key</label><input id="set-key" type="password" autocomplete="off" placeholder="' + (configured ? '留空保持当前' : '默认 DeepSeek，填入 API Key 后启用') + '" value="' + esc(s.deepseekKey) + '">' +
      '<p class="ai-small-note">这里是默认 DeepSeek 的 Key；用其他服务商时换成对应的 Key 即可。</p></div>' +
      '<div class="field"><label for="set-base">接口地址</label><input id="set-base" type="text" value="' + esc(s.base) + '">' +
      '<p class="ai-small-note">默认 https://api.deepseek.com（Kimi 可填 https://api.moonshot.cn/v1，通义可填 https://dashscope.aliyuncs.com/compatible-mode/v1）。</p></div>' +
      '<div class="field-row"><div class="field"><label for="set-model">模型</label><input id="set-model" type="text" value="' + esc(s.model) + '">' +
      '<p class="ai-small-note">默认 deepseek-chat，换服务时填对应模型名。</p></div>' +
      '<div class="field"><label for="set-timeout">超时（秒）</label><input id="set-timeout" type="number" min="8" max="60" step="1" value="' + Math.round(s.timeoutMs / 1000) + '"></div></div>' +
      '<button class="btn primary block" type="submit">保存 AI 设置</button>' +
      '<div class="btn-row grow"><button class="btn" type="button" data-action="ai-test">测试 AI 连接</button>' +
      '<button class="btn" type="button" data-action="clear-key"' + (configured ? '' : ' disabled') + '>清除 Key</button></div>' +
      '<div id="ai-test-result"></div></form>';
    var prefs = loadPrefs(), csemS = currentSemester();
    html += '<div class="sec-head"><h2>课程表</h2></div>' +
      '<button class="btn block course-fetch-entry" type="button" data-action="open-course-fetch">课程表抓取与导入（' + esc(csemS.name) + ' · 已存 ' + semesterCourses(csemS.id).length + ' 节）</button>';
    html += '<div class="sec-head"><h2>本机数据</h2></div>';
    html += '<div class="form-stack">' +
      '<button class="btn small block" type="button" data-action="export-csv">导出任务 CSV</button>' +
      '<button class="btn small danger block" type="button" data-action="clear-data">清空本机数据</button></div>';
    html += '<p class="hint" style="text-align:center">v' + VERSION + '</p>';
    return html;
  }

  function updateAiPill() {
    var pill = document.getElementById('aiPill');
    var dot = document.getElementById('headerAiDot');
    var label = document.getElementById('aiPillText');
    if (!pill) return;
    var on = deepseekEnabled();
    pill.className = 'ai-pill ' + (on ? 'on' : 'off');
    pill.title = on ? 'AI 主路径：DeepSeek 已配置' : '本地规则模式：未配置 DeepSeek Key';
    if (label) label.textContent = on ? 'AI' : '本地';
    if (dot) dot.className = 'status-dot ' + (on ? 'on' : 'off');
  }

  // 时间表设置里改节数 / 重排时保持当前滚动位置，不跳回页面顶部
  function showAiMask(text) {
    hideAiMask();
    var el = document.createElement('div');
    el.className = 'ai-mask';
    el.id = 'aiMask';
    el.innerHTML = '<div class="ai-mask-card"><span class="ai-spinner"></span><p>' + esc(text || 'AI 正在计算…') + '</p></div>';
    document.body.appendChild(el);
    syncModalIsolation();
  }
  function hideAiMask() {
    var el = document.getElementById('aiMask');
    if (el && el.parentNode) el.parentNode.removeChild(el);
    syncModalIsolation();
  }
  function restBlocksFor(blocks, restMin) {
    var rest = Math.max(0, parseInt(restMin, 10) || 0);
    if (!rest) return [];
    var groups = {};
    (blocks || []).forEach(function (b) { var k = b.date; (groups[k] = groups[k] || []).push(b); });
    var out = [];
    Object.keys(groups).forEach(function (day) {
      var items = groups[day].slice().sort(function (a, b) { return (minuteOf(a.start) || 0) - (minuteOf(b.start) || 0); });
      for (var i = 0; i < items.length - 1; i++) {
        var pe = minuteOf(items[i].end), ns = minuteOf(items[i + 1].start);
        if (pe === null || ns === null || ns - pe < Math.max(5, rest)) continue;
        out.push({ date: day, start: clockText(pe), end: clockText(ns), title: '休息', minutes: ns - pe, is_rest: true, task_id: 0 });
      }
    });
    return out;
  }
  function courseTaskConflicts(courses, tasks, semesterStart) {
    var occ = courseOccurrencesByDate(courses, semesterStart, new Date(), addDays(new Date(), 60));
    var busy = {};
    Object.keys(occ).forEach(function (k) {
      var ranges = [];
      (occ[k] || []).forEach(function (c) {
        var s = minuteOf(c.start), e = minuteOf(c.end);
        if (s !== null && e !== null && e > s) ranges.push({ s: s, e: e, name: c.name || '' });
      });
      if (ranges.length) busy[k] = ranges;
    });
    var out = [];
    (tasks || []).forEach(function (t) {
      var ts = minuteOf(t.start), te = minuteOf(t.end);
      if (ts === null || te === null || te <= ts) return;
      var dl = parseDT(t.deadline); if (!dl) return;
      var key = dateKey(dl);
      (busy[key] || []).forEach(function (r) {
        if (ts < r.e && te > r.s) {
          out.push({ id: t.id, date: key, start: t.start || '', end: t.end || '', title: t.title || '', course: r.name });
        }
      });
    });
    return out;
  }
  function taskCourseConflict(courses, semesterStart, dateStr, startMin, endMin) {
    if (!courses || !courses.length) return '';
    var day = parseDateOnly(dateStr);
    if (!day) return '';
    var occ = courseOccurrencesByDate(courses, semesterStart, day, day);
    var items = occ[dateKey(day)] || [];
    for (var i = 0; i < items.length; i++) {
      var cs = minuteOf(items[i].start), ce = minuteOf(items[i].end);
      if (cs === null || ce === null || ce <= cs) continue;
      if (startMin < ce && endMin > cs) {
        return '添加失败：与课程「' + (items[i].title || items[i].name || '课程') + '」（' + items[i].start + '–' + items[i].end +
          '）时段冲突，课程优先级最高，不能在这段时间安排任务。请换个时间或调整课程。';
      }
    }
    return '';
  }

  // 全局设定：不能在当前时间轴范围之外添加 / 移入任务（所有入口统一判断为添加失败）
  function studyWindowErrMsg(prefix) {
    var sTxt = clockText(AXIS_START).replace(/^0/, ''), eTxt = clockText(AXIS_END).replace(/^0/, '');
    return (prefix || '') + '这份时间轴只留了 ' + sTxt + ' 到 ' + eTxt + ' 的位置，超出的时段，它装不下，我们换个时间安放就好。';
  }
  function taskInStudyWindow(day, startMin, endMin) {
    if (startMin == null || endMin == null) return false;
    return startMin >= AXIS_START && endMin <= AXIS_END && endMin > startMin;
  }



  function requestNotifyPermission() {
    try {
      if (window.Notification && Notification.permission === 'default') Notification.requestPermission();
    } catch (e) {}
  }

  // 把提醒计划交给原生：切到后台后由原生按时间发通知并震动





  function renderKeepScroll() {
    var y = window.pageYOffset || document.documentElement.scrollTop || document.body.scrollTop || 0;
    render();
    function restore() { window.scrollTo(0, y); }
    restore();
    if (window.requestAnimationFrame) window.requestAnimationFrame(restore);
    setTimeout(restore, 0);
  }
  function render() {
    var html;
    var keepY = window.pageYOffset || document.documentElement.scrollTop || 0;
    var oldCgWrap = document.querySelector ? document.querySelector('.cg-wrap') : null;
    var keepCgX = oldCgWrap ? (oldCgWrap.scrollLeft || 0) : 0;
    if (state.page === 'tasks') html = renderTasks();
    else if (state.page === 'courses') html = state.courseTimetableOpen ? renderTimetableSettings() : renderCourses();
    else if (state.page === 'settings') html = renderSettings();
    else html = renderHome();
    view.innerHTML = html;
    $$('.tab').forEach(function (t) { t.classList.toggle('active', t.getAttribute('data-page') === state.page); });
    updateAiPill();
    if (state.page === 'courses') {
      // 只在首次进入课表或明确换到本周/切学期时自动定位「今天」；其余局部刷新保持用户横向滚动位置
      if (state.scrollCourseToToday) { scrollCourseToday(); state.scrollCourseToToday = false; }
      else {
        var newCgWrap = document.querySelector('.cg-wrap');
        if (newCgWrap) newCgWrap.scrollLeft = keepCgX;
      }
    } else if (keepY) { try { window.scrollTo(0, keepY); } catch (e) {} }
  }

  // ------------------------------------------------------------------ 校验
  function validateTaskInput(data, now) {
    var errors = [];
    var title = String(data.title == null ? '' : data.title).replace(/\s+/g, ' ').trim();
    if (!title) errors.push('请填写任务标题。');
    else if (title.length < 2 || title.length > 40) errors.push('标题长度需为 2–40 个字。');
    var subject = String(data.subject || '');
    if (SUBJECTS.indexOf(subject) < 0) errors.push('请选择有效的科目。');
    var kind = KINDS.indexOf(data.kind) >= 0 ? data.kind : 'homework';
    var priority = PRIORITIES.indexOf(data.priority) >= 0 ? data.priority : 'medium';
    var minutes = Math.round(Number(data.minutes));
    if (!isFinite(minutes) || minutes < 10 || minutes > 480) errors.push('预计用时需在 10–480 分钟之间。');
    else minutes = Math.round(minutes / 5) * 5;
    var dl = parseDT(data.deadline);
    var hasRange = false;
    {
      var rs = minuteOf(data.start), re = minuteOf(data.end);
      hasRange = rs !== null && re !== null && re > rs;
    }
    if (!dl) errors.push('请选择日期。');
    else if (!hasRange && dl.getTime() <= now.getTime()) errors.push('时间需要晚于当前时间。');
    var notes = String(data.notes == null ? '' : data.notes).trim();
    if (notes.length > 200) errors.push('备注不超过 200 字。');
    var planStart = '', planEnd = '';
    var rawS = String(data.start == null ? '' : data.start).trim(), rawE = String(data.end == null ? '' : data.end).trim();
    if (rawS || rawE) {
      var sm = minuteOf(rawS), em = minuteOf(rawE);
      if (sm == null || em == null) errors.push('计划时间段格式应为 HH:MM。');
      else if (em <= sm) errors.push('计划结束时间需要晚于开始时间。');
      else { planStart = clockText(sm); planEnd = clockText(em); minutes = Math.max(10, Math.min(480, Math.round((em - sm) / 5) * 5)); }
    }
    return {
      errors: errors,
      cleaned: { title: title, subject: subject, kind: kind, priority: priority, minutes: minutes, deadline: dl ? fmtDT(dl) : '', notes: notes.slice(0, 200), start: planStart, end: planEnd }
    };
  }

  // ------------------------------------------------------------------ 事件
  // 长按状态圆圈 → 切换重要程度（高 → 中 → 低 → 高）
  // 保存周期展开任务：逐个日期校验「全天时间轴 + 撞课 + 已有任务重叠 + 是否已过当天时段」，
  // 保存所有可安排的实例，跳过冲突 / 已过期实例并列出明细（不让某一天撞课拖垮整月计划）
  function saveRecurringDrafts(res, drafts, existing, nowP) {
    var info = res.recurInfo || {};
    var okList = [], skipped = [], pastSkipped = 0;
    for (var i = 0; i < drafts.length; i++) {
      var d = drafts[i];
      var dayKeyS = String(d.deadline || '').slice(0, 10);
      var endStamp = parseDT(dayKeyS + ' ' + (d.end || '23:59'));
      if (endStamp && endStamp.getTime() <= nowP.getTime()) { pastSkipped++; continue; }
      var v = validateTaskInput({
        title: d.title, subject: d.subject, kind: d.kind, priority: d.priority, minutes: d.minutes,
        deadline: d.deadline, notes: '', start: d.start || '', end: d.end || ''
      }, nowP);
      if (v.errors.length) { skipped.push({ date: dayKeyS, reason: v.errors[0] }); continue; }
      var sm = minuteOf(v.cleaned.start), em = minuteOf(v.cleaned.end);
      if (!taskInStudyWindow(dayKeyS, sm, em)) { skipped.push({ date: dayKeyS, reason: '超出学习时段' }); continue; }
      var ctx = semesterContextForDate(dayKeyS);
      var cnote = taskCourseConflict(ctx.courses, ctx.startDate, dayKeyS, sm, em);
      if (cnote) { skipped.push({ date: dayKeyS, reason: '与课程「' + (cnote.split('「')[1] || '').split('」')[0] + '」上课时间重叠' }); continue; }
      var cf = findSlotConflict(v.cleaned, existing.concat(okList), []);
      if (cf) { skipped.push({ date: dayKeyS, reason: '与「' + (cf.task.title || '已有任务') + '」冲突' }); continue; }
      okList.push(v.cleaned);
    }
    closeModal();
    state.drafts = []; state.nlDraft = ''; state.showAddForm = false; state.page = 'tasks';
    var title = (info && info.ruleLabel) ? (drafts[0] ? drafts[0].title : '周期任务') : '周期任务';
    var tName = drafts[0] ? drafts[0].title : '';
    var timeLabel = (drafts[0] && drafts[0].start) ? (drafts[0].start + '–' + drafts[0].end) : '';
    if (okList.length) {
      var created = okList.map(function (c) { return addTask(c); });
      var first = created.slice().sort(function (a, b) { return a.deadline < b.deadline ? -1 : 1; })[0];
      if (first && first.deadline) {
        var dlNew = parseDT(first.deadline);
        if (dlNew) { state.calYear = dlNew.getFullYear(); state.calMonth = dlNew.getMonth() + 1; state.calDay = dateKey(dlNew); }
      }
    }
    render();
    var addedLines = okList.slice(0, 14).map(function (c) {
      var d = parseDateOnly(c.deadline.slice(0, 10));
      return '<li>' + esc(c.deadline.slice(0, 10)) + ' ' + (d ? esc(WEEKDAYS[weekdayIndex(d)]) : '') + ' · ' + esc(c.start) + '–' + esc(c.end) + '</li>';
    }).join('') + (okList.length > 14 ? '<li>… 共 ' + okList.length + ' 次</li>' : '');
    var skipAll = skipped.length + pastSkipped;
    var skipHtml = '';
    if (skipAll) {
      var skLines = skipped.slice(0, 8).map(function (x) { return '<li>' + esc(x.date) + ' · ' + esc(x.reason) + '</li>'; }).join('') +
        (pastSkipped ? '<li>另有 ' + pastSkipped + ' 次当天时间已过，未安排</li>' : '');
      skipHtml = '<div class="recur-skip"><p><b>跳过 ' + skipAll + ' 个日期</b>（不挤掉课程与已有任务）：</p><ul class="conflict-list">' + skLines + '</ul></div>';
    }
    var note = (info.defaultEndNote ? '<p class="hint">' + esc(info.defaultEndNote) + '（' + esc(info.rangeText || '') + '）</p>' : '') +
      (info.truncated ? '<p class="hint">单次最多生成 ' + MAX_REPEAT_TASKS + ' 条，超出部分已省略。</p>' : '');
    var headTitle = okList.length
      ? '已添加 ' + okList.length + ' 次周期任务'
      : '没有可安排的日期';
    openModal('<h3>' + esc(headTitle) + '</h3><div class="sheet-sub">' + esc(tName) + ' · ' + esc(timeLabel) + ' · ' + esc(info.ruleLabel || '周期') + '</div>' +
      note +
      (okList.length ? '<p class="hint" style="margin:8px 0 4px">已加入日历的日期：</p><ul class="recur-ok-list">' + addedLines + '</ul>' : '<p class="hint">这些日期都与课程或已有任务冲突、或时间已过，未做任何添加。</p>') +
      skipHtml +
      '<div class="btn-row"><button class="btn primary block" type="button" data-action="close-modal">知道了</button></div>');
  }

  function applyPriority(id, priority, isCourse) {
    if (isCourse) {
      var key = String(id);
      saveCourseState(key, { priority: priority });
      var ctitle = key.split('|')[1] || '课程';
      toast('「' + ctitle + '」重要程度改为' + (PRIORITY_LABELS[priority] || priority) + '。', 'success');
    } else {
      var found = setTaskPriority(id, priority);
      if (!found) return;
      toast('「' + found.title + '」重要程度改为' + (PRIORITY_LABELS[priority] || priority) + '。', 'success');
    }
    closeModal();
    renderKeepScroll();
  }

  function openPriorityPicker(id, isCourse) {
    var cur = 'medium', label = '';
    if (isCourse) {
      var statesC = loadCourseStates();
      var cs = statesC[String(id)] && typeof statesC[String(id)] === 'object' ? statesC[String(id)] : {};
      cur = cs.priority || 'medium';
      label = String(id).split('|')[1] || '课程';
    } else {
      loadTasks().forEach(function (x) {
        if (String(x.id) === String(id)) { cur = x.priority || 'medium'; label = x.title || ''; }
      });
    }
    var opts = ['high', 'medium', 'low'].map(function (p) {
      var on = p === cur;
      return '<button class="prio-option p-' + p + (on ? ' is-active' : '') + '" type="button" data-action="set-priority" data-id="' +
        esc(id) + '" data-priority="' + p + '" data-course="' + (isCourse ? '1' : '0') + '" aria-pressed="' + (on ? 'true' : 'false') + '">' +
        '<span class="prio-dot">' + (on ? '✓' : '') + '</span><span class="prio-name">' + esc(PRIORITY_LABELS[p] || p) + '</span></button>';
    }).join('');
    openModal('<h3>选择重要程度</h3><div class="sheet-sub">' + esc(label) + '</div>' +
      '<div class="prio-picker">' + opts + '</div>' +
      '<div class="btn-row"><button class="btn block" type="button" data-action="close-modal">取消</button></div>');
  }

  // 长按任务（首页与日历页共用）→ 选择「修改任务」或「删除任务」
  function openTaskActionMenu(id) {
    var t = null;
    loadTasks().forEach(function (x) { if (String(x.id) === String(id)) t = x; });
    if (!t) return;
    state.reschedId = String(id);
    openModal('<h3>任务操作</h3><div class="sheet-sub">' + esc(t.title || '') + '</div>' +
      '<div class="task-menu-stack">' +
      '<button class="btn primary block" type="button" data-action="edit-task" data-id="' + esc(id) + '">修改任务</button>' +
      '<button class="btn danger block" type="button" data-action="task-delete" data-id="' + esc(id) + '">删除任务</button>' +
      '</div>' +
      '<div class="btn-row"><button class="btn block" type="button" data-action="close-modal">取消</button></div>');
  }


  // 冲突解决流程：先给温柔提示（点「知道了」），再列出想添加与原本安排的任务（初始收起，点击展开可改内容与时间）
  var CONFLICT_WARM_TEXT = '你看，两件事挤在一起啦，别逼着自己同时奔赴，你的心力，一次只能好好安放一件事。';
  function findTaskConflicts(candidate, excludeId) {
    var dayKeyS = candidate && candidate.date ? candidate.date : String(candidate && candidate.deadline || '').slice(0, 10);
    var sm = minuteOf(candidate && candidate.start), em = minuteOf(candidate && candidate.end);
    if (!dayKeyS || sm == null || em == null || em <= sm) return { tasks: [], courses: [] };
    var tasks = [];
    loadTasks().forEach(function (t) {
      if (excludeId != null && String(t.id) === String(excludeId)) return;
      var span = taskSpan(t);
      if (span && span.day === dayKeyS && span.s < em && span.e > sm) tasks.push(t);
    });
    var courses = [];
    var day = parseDateOnly(dayKeyS);
    if (day) {
      var ctx = semesterContextForDate(day);
      var occ = courseOccurrencesByDate(ctx.courses, ctx.startDate, day, day)[dayKeyS] || [];
      occ.forEach(function (c) {
        var cs = minuteOf(c.start), ce = minuteOf(c.end);
        if (cs != null && ce != null && cs < em && ce > sm) courses.push(c);
      });
    }
    return { tasks: tasks, courses: courses };
  }
  function cfItemDay(o) { return (o.date || String(o.deadline || '').slice(0, 10) || '').slice(0, 10); }
  function clonePlain(o) {
    var out = {};
    for (var k in o) if (Object.prototype.hasOwnProperty.call(o, k)) out[k] = o[k];
    return out;
  }
  function collectNewBatchConflicts(list) {
    var exMap = {}, crsMap = {}, exList = [], crsList = [], has = false;
    (list || []).forEach(function (item) {
      var fc = findTaskConflicts(item, null);
      if (fc.tasks.length || fc.courses.length) has = true;
      fc.tasks.forEach(function (t) { var k = String(t.id); if (!exMap[k]) { exMap[k] = 1; exList.push(clonePlain(t)); } });
      fc.courses.forEach(function (c) { var k = [c.title, c.date, c.start, c.end].join('|'); if (!crsMap[k]) { crsMap[k] = 1; crsList.push(c); } });
    });
    // 同一批新任务彼此之间重叠也算冲突
    for (var i = 0; i < (list || []).length; i++) {
      var si = minuteOf(list[i].start), ei = minuteOf(list[i].end), di = String(list[i].deadline || '').slice(0, 10);
      for (var j = i + 1; j < (list || []).length; j++) {
        var sj = minuteOf(list[j].start), ej = minuteOf(list[j].end), dj = String(list[j].deadline || '').slice(0, 10);
        if (di && di === dj && si != null && ei != null && sj != null && ej != null && Math.max(si, sj) < Math.min(ei, ej)) has = true;
      }
    }
    return { has: has, existing: exList, courses: crsList };
  }
  function startConflictFlow(pending, existing, courses, mode, editId) {
    state.conflictFlow = {
      mode: mode || 'add', editId: editId != null ? String(editId) : null,
      pending: (pending || []).map(function (o) { var c = clonePlain(o); c.date = cfItemDay(c); return c; }),
      existing: (existing || []).map(function (o) { var c = clonePlain(o); c.date = cfItemDay(c); return c; }),
      courses: (courses || []).slice(),
      expanded: null, hint: ''
    };
    openModal('<h3>两件事挤在一起啦</h3>' +
      '<div class="axis-warm-msg">' + esc(CONFLICT_WARM_TEXT) + '</div>' +
      '<div class="btn-row"><button class="btn primary block" type="button" data-action="conflict-show-detail">去修改</button></div>');
  }
  function cfEditorHtml(kind, idx, o) {
    var pre = 'data-cf-kind="' + kind + '" data-cf-idx="' + idx + '"';
    return '<div class="cf-edit-body">' +
      '<div class="field"><label>任务内容</label><input type="text" maxlength="40" ' + pre + ' data-cf-field="title" value="' + esc(o.title || '') + '"></div>' +
      '<div class="field"><label>日期</label><input type="date" ' + pre + ' data-cf-field="date" value="' + esc(cfItemDay(o)) + '"></div>' +
      '<div class="field-row">' +
      '<div class="field"><label>开始时间</label><input type="time" ' + pre + ' data-cf-field="start" value="' + esc(o.start || '') + '"></div>' +
      '<div class="field"><label>结束时间</label><input type="time" ' + pre + ' data-cf-field="end" value="' + esc(o.end || '') + '"></div>' +
      '</div></div>';
  }
  function cfListSection(title, badgeCls, badgeTxt, list, kind) {
    if (!list.length) return '';
    var cf = state.conflictFlow || { expanded: null };
    var rows = list.map(function (o, i) {
      var key = kind + i, open = cf.expanded === key, del = !!o._delete;
      var dayStr = cfItemDay(o).slice(5);
      // 删除/恢复按钮独立于展开按钮（button 内不嵌套 button），点保存调整时才真正执行删除
      return '<div class="cf-item' + (open ? ' is-open' : '') + (del ? ' is-del-marked' : '') + '">' +
        '<div class="cf-row-bar">' +
        '<button class="cf-row-head" type="button" data-action="conflict-toggle" data-key="' + key + '" aria-expanded="' + (open ? 'true' : 'false') + '">' +
        '<span class="cf-badge ' + badgeCls + '">' + esc(badgeTxt) + '</span>' +
        '<span class="cf-row-main"><span class="cf-row-title">' + esc(o.title || '') + '</span>' +
        '<span class="cf-row-time">' + (del ? '保存后将删除 · ' : '') + esc(dayStr) + ' · ' + esc(o.start || '') + '–' + esc(o.end || '') + '</span></span>' +
        '<span class="cf-toggle-hint">' + (open ? '收起' : '修改') + '</span></button>' +
        '<button class="cf-del-btn" type="button" data-action="conflict-mark-delete" data-kind="' + kind + '" data-idx="' + i + '" aria-label="' + (del ? '恢复' : '删除') + '任务">' + (del ? '恢复' : '删除') + '</button>' +
        '</div>' +
        (!del && open ? cfEditorHtml(kind, i, o) : '') + '</div>';
    }).join('');
    return '<div class="cf-sec-title">' + esc(title) + '（' + list.length + '）</div>' + rows;
  }
  function renderConflictDetailModal(resetTop) {
    var cf = state.conflictFlow;
    if (!cf) return;
    var html = '<h3>修改任务</h3>';
    if (cf.hint) html += '<div class="form-error cf-hint-error">' + esc(cf.hint) + '</div>';
    html += cfListSection(cf.mode === 'edit' ? '你正在修改的任务' : '想添加的任务', '', cf.mode === 'edit' ? '修改中' : '想添加', cf.pending, 'p');
    html += cfListSection('原本安排的任务', 'is-old', '原本安排', cf.existing, 'e');
    if (cf.courses.length) {
      var cRows = cf.courses.map(function (c, i) {
        var key = 'c' + i, open = cf.expanded === key;
        return '<div class="cf-item is-course">' +
          '<button class="cf-row-head" type="button" data-action="conflict-toggle" data-key="' + key + '" aria-expanded="' + (open ? 'true' : 'false') + '">' +
          '<span class="cf-badge is-course">课程</span>' +
          '<span class="cf-row-main"><span class="cf-row-title">' + esc(c.title || '') + '</span>' +
          '<span class="cf-row-time">' + esc(String(c.date || '').slice(5)) + ' · ' + esc(c.start || '') + '–' + esc(c.end || '') + '</span></span>' +
          '<span class="cf-toggle-hint">' + (open ? '收起' : '查看') + '</span></button>' +
          (open ? '<div class="cf-course-detail">上课时间：' + esc(c.start || '') + '–' + esc(c.end || '') + (c.room ? '<br>教室：' + esc(c.room) : '') +
            '<br>课程时间跟随课表，建议调整上方任务的时间段与课程错开。</div>' : '') + '</div>';
      }).join('');
      html += '<div class="cf-sec-title">冲突的课程（' + cf.courses.length + '）</div>' + cRows;
    }
    html += '<div class="btn-row cf-bottom-btns"><button class="btn primary" type="button" data-action="conflict-apply">保存调整</button>' +
      '<button class="btn" type="button" data-action="close-modal">取消</button></div>';
    openModal(html, resetTop ? { keepScroll: false } : undefined);
  }
  function syncConflictInput(el) {
    var kind = el.getAttribute('data-cf-kind'), field = el.getAttribute('data-cf-field');
    if (!kind || !field || !state.conflictFlow) return;
    var idx = parseInt(el.getAttribute('data-cf-idx'), 10);
    var target = kind === 'p' ? state.conflictFlow.pending[idx] : state.conflictFlow.existing[idx];
    if (target) target[field] = el.value;
  }
  function applyConflictFlow() {
    var cf = state.conflictFlow;
    if (!cf) return;
    var allItems = cf.pending.concat(cf.existing);
    // 1. 只校验保留的任务；已点「删除」标记的任务跳过校验，不参与冲突判定
    for (var i = 0; i < allItems.length; i++) {
      var o = allItems[i];
      if (o._delete) continue;
      var t = String(o.title || '').replace(/\s+/g, ' ').trim(), day = cfItemDay(o), sm = minuteOf(o.start), em = minuteOf(o.end);
      if (t.length < 2 || t.length > 40) { toast('任务内容需为 2–40 个字。', 'warning'); return; }
      if (!day || sm == null || em == null || em <= sm) { toast('请为每项任务选择有效日期和时间段（结束晚于开始）。', 'warning'); return; }
      if (!taskInStudyWindow(day, sm, em)) { toast(studyWindowErrMsg('保存失败：'), 'warning'); return; }
      o.title = t; o.start = clockText(sm); o.end = clockText(em); o.deadline = day + ' ' + clockText(em);
      o.minutes = Math.max(10, Math.min(480, Math.round((em - sm) / 5) * 5));
      o.date = day;
    }
    var livePending = cf.pending.filter(function (p) { return !p._delete; });
    var liveExisting = cf.existing.filter(function (x) { return !x._delete; });
    // 未在本次列表中、也未被本次编辑替换的原有任务（用于检测与列表外任务的冲突）
    var listedIds = {};
    cf.existing.forEach(function (x) { if (x.id != null) listedIds[String(x.id)] = 1; });
    if (cf.mode === 'edit' && cf.editId != null) listedIds[String(cf.editId)] = 1;
    var outsideTasks = loadTasks().filter(function (t) { return !listedIds[String(t.id)]; });

    // 2. 检查保留任务之间是否仍有课程冲突或时间重叠（已标删的原任务不挡路）
    for (var a = 0; a < cf.pending.length; a++) {
      var p0 = cf.pending[a];
      if (p0._delete) continue;
      var ps = minuteOf(p0.start), pe = minuteOf(p0.end), pd = cfItemDay(p0);
      var fc0 = findTaskConflicts({ start: p0.start, end: p0.end, deadline: pd + ' ' + p0.end }, cf.mode === 'edit' ? cf.editId : null);
      if (fc0.courses.length > 0) { cf.expanded = 'p' + a; cf.hint = '「' + p0.title + '」仍与上课时间重叠，再调整一下时间，或点右侧「删除」放弃这条任务。'; renderConflictDetailModal(); return; }
      for (var b = a + 1; b < cf.pending.length; b++) {
        var p1 = cf.pending[b];
        if (p1._delete) continue;
        var qs = minuteOf(p1.start), qe = minuteOf(p1.end);
        if (cfItemDay(p1) === pd && Math.max(ps, qs) < Math.min(pe, qe)) { cf.expanded = 'p' + a; cf.hint = '「' + p0.title + '」与「' + p1.title + '」时间仍重叠，请错开或删除其中一项。'; renderConflictDetailModal(); return; }
      }
      var cfT = findSlotConflict(p0, outsideTasks, []);
      if (cfT) { cf.expanded = 'p' + a; cf.hint = '「' + p0.title + '」与原有任务「' + (cfT.task.title || '') + '」时间仍重叠，请错开。'; renderConflictDetailModal(); return; }
      for (var e = 0; e < cf.existing.length; e++) {
        var ex0 = cf.existing[e];
        if (ex0._delete) continue;
        var es = minuteOf(ex0.start), ee = minuteOf(ex0.end);
        if (cf.mode === 'edit' && String(ex0.id) === String(cf.editId)) continue;
        if (cfItemDay(ex0) === pd && Math.max(ps, es) < Math.min(pe, ee)) { cf.expanded = 'p' + a; cf.hint = '「' + p0.title + '」与「' + ex0.title + '」时间仍重叠，请错开或点右侧「删除」移除其中一项。'; renderConflictDetailModal(); return; }
      }
    }
    for (var e1 = 0; e1 < cf.existing.length; e1++) {
      var ea = cf.existing[e1];
      if (ea._delete) continue;
      var eas = minuteOf(ea.start), eae = minuteOf(ea.end), eday = cfItemDay(ea);
      for (var e2 = e1 + 1; e2 < cf.existing.length; e2++) {
        var eb = cf.existing[e2];
        if (eb._delete) continue;
        if (cfItemDay(eb) === eday && Math.max(eas, minuteOf(eb.start)) < Math.min(eae, minuteOf(eb.end))) { cf.expanded = 'e' + e1; cf.hint = '两项原本的任务「' + ea.title + '」「' + eb.title + '」时间仍重叠，请错开。'; renderConflictDetailModal(); return; }
      }
      var cfE = findSlotConflict(ea, outsideTasks, []);
      if (cfE) { cf.expanded = 'e' + e1; cf.hint = '「' + ea.title + '」与任务「' + (cfE.task.title || '') + '」时间仍重叠，请错开。'; renderConflictDetailModal(); return; }
    }

    // 3. 提交写入：先执行删除集合（被删原有任务 + 修改模式下被删的正在编辑任务），再写回修改与新增
    var deleteIds = {};
    cf.existing.forEach(function (ex) { if (ex._delete && ex.id != null) deleteIds[String(ex.id)] = 1; });
    var pMainDel = false;
    if (cf.mode === 'edit' && cf.pending[0] && cf.pending[0]._delete) {
      pMainDel = true;
      if (cf.editId != null) deleteIds[String(cf.editId)] = 1;
      if (cf.pending[0].id != null) deleteIds[String(cf.pending[0].id)] = 1;
    }
    var delCount = Object.keys(deleteIds).length;
    var dbTasks = loadTasks().filter(function (t) { return !deleteIds[String(t.id)]; });
    liveExisting.forEach(function (ex) {
      dbTasks.forEach(function (t) {
        if (String(t.id) === String(ex.id) && String(t.id) !== String(cf.editId)) {
          t.title = ex.title; t.start = ex.start; t.end = ex.end; t.deadline = ex.deadline; t.minutes = ex.minutes;
        }
      });
    });
    saveTasks(dbTasks);
    if (cf.mode === 'edit' && cf.editId != null) {
      if (!pMainDel && livePending.length) {
        var pMain = livePending[0], dbNow = loadTasks();
        dbNow.forEach(function (t) {
          if (String(t.id) === String(cf.editId)) {
            t.title = pMain.title; t.priority = pMain.priority || t.priority || 'medium';
            t.start = pMain.start; t.end = pMain.end; t.deadline = pMain.deadline; t.minutes = pMain.minutes;
          }
        });
        saveTasks(dbNow);
      }
      closeModal();
      toast(delCount ? '已按你的选择删除 ' + delCount + ' 条任务。' : '已错开冲突并保存修改。', 'success');
      renderKeepScroll();
      return;
    }
    var created = livePending.map(function (p) {
      return addTask({ title: p.title, subject: p.subject || SUBJECTS[0], kind: p.kind || 'homework', priority: p.priority || 'medium',
        minutes: p.minutes, deadline: p.deadline, notes: p.notes || '', start: p.start, end: p.end });
    });
    closeModal();
    state.drafts = []; state.nlDraft = ''; state.showAddForm = false; state.page = 'tasks';
    if (created[0] && created[0].deadline) {
      var dl0 = parseDT(created[0].deadline);
      if (dl0) { state.calYear = dl0.getFullYear(); state.calMonth = dl0.getMonth() + 1; state.calDay = dateKey(dl0); }
    }
    render();
    if (created.length && delCount) toast('已处理冲突：删除 ' + delCount + ' 条，添加 ' + created.length + ' 条任务。', 'success');
    else if (created.length) toast('已错开时间，为你添加 ' + created.length + ' 条任务。', 'success');
    else if (delCount) toast('已删除 ' + delCount + ' 条任务，其余新任务不再添加。', 'success');
    else toast('已保留原安排，未添加冲突的新任务。', 'success');
  }
  var COURSE_SQUEEZE_TEXT = '你满心规划的时间表，还没给课程留位置，别只顾着填满时间，别忘了那些既定的安排也在等你。';
  // 当前学期课程每天的最早开始与最晚结束（有课时时间轴修改必须覆盖这段，不能把课挤出显示范围）
  function currentSemesterCourseSpan() {
    var list = semesterCourses(currentSemester().id), minS = null, maxE = null;
    list.forEach(function (c) {
      var s = minuteOf(c.start), e = minuteOf(c.end);
      if (s == null || e == null || e <= s) return;
      if (minS == null || s < minS) minS = s;
      if (maxE == null || e > maxE) maxE = e;
    });
    return minS != null ? { minS: minS, maxE: maxE, count: list.length } : null;
  }
  // 首页「学习时间轴」弹窗式设置：只需开始时间与结束时间
  function openAxisModal(prefill) {
    var sv = prefill && typeof prefill.s === 'number' ? clockText(prefill.s) : clockText(AXIS_START);
    var ev = prefill && typeof prefill.e === 'number' ? clockText(prefill.e) : clockText(AXIS_END);
    openModal('<h3>学习时间轴</h3><div class="sheet-sub">首页时间轴显示范围（当前 ' + clockText(AXIS_START) + '–' + clockText(AXIS_END) + '）</div>' +
      '<form id="axis-form" class="form-stack" novalidate>' +
      '<div class="field-row"><div class="field"><label for="sw-start">开始时间</label><input id="sw-start" type="time" value="' + sv + '"></div>' +
      '<div class="field"><label for="sw-end">结束时间</label><input id="sw-end" type="time" value="' + ev + '"></div></div>' +
      '<div class="btn-row"><button class="btn primary" type="submit">保存修改</button>' +
      '<button class="btn" type="button" data-action="close-modal">取消</button></div></form>');
  }


  // ------------------------------------------------------------------ 手账风日期 / 循环滚轮时间选择弹窗（替代系统原生选择框）
  var PICKER_ITEM_H = 40, PICKER_REPEATS = 5;
  var valuePickerState = null; // { kind:'time'|'date', targetEl, hour, minute, y, m, d }

  function getPickerHost() {
    var h = document.getElementById('pickerHost');
    if (!h) {
      h = document.createElement('div');
      h.id = 'pickerHost';
      document.body.appendChild(h);
    }
    return h;
  }
  function closeValuePicker() {
    valuePickerState = null;
    var h = document.getElementById('pickerHost');
    if (h) h.innerHTML = '';
    syncModalIsolation();
  }
  function shortWheelLabel(n) { return pad(n); }

  function setupLoopWheel(wheelId, count, initialVal, onChange) {
    var wheel = document.getElementById(wheelId);
    if (!wheel) return;
    var base = count * PICKER_ITEM_H;
    var html = '';
    for (var r = 0; r < PICKER_REPEATS; r++) {
      for (var v = 0; v < count; v++) {
        html += '<div class="wheel-item" data-i="' + (r * count + v) + '" data-v="' + v + '">' + shortWheelLabel(v) + '</div>';
      }
    }
    wheel.innerHTML = html;
    var rows = Array.prototype.slice.call(wheel.querySelectorAll('.wheel-item'));
    var halfH = (2 * PICKER_ITEM_H) * 1.25; // 以 100px 半高归一化（5 行视窗半高 100px）
    halfH = 100;
    function currentVal() {
      var idx = Math.round(wheel.scrollTop / PICKER_ITEM_H);
      return ((idx % count) + count) % count;
    }
    // 圆柱曲面 + 景深计算：纯数学按行号定位，无需逐行读 getBoundingClientRect（滚动不卡）
    function paintCylinder() {
      var st = wheel.scrollTop;
      var centerIdx = Math.round(st / PICKER_ITEM_H);
      for (var i = 0; i < rows.length; i++) {
        var norm = ((i * PICKER_ITEM_H - st) / halfH);
        var absN = Math.abs(norm);
        var row = rows[i];
        if (absN > 1.45) {
          if (row._off !== 1) { row.style.opacity = '0'; row._off = 1; }
          continue;
        }
        row._off = 0;
        // 圆柱截面：每单位法线距离对应 46° 倾角，上下弯折感明显
        var deg = -norm * 46;
        var scale = 1 - Math.min(0.24, absN * 0.2);
        var op = Math.max(0.25, 1 - Math.pow(Math.min(1, absN), 1.35) * 0.72);
        var blur = absN > 0.52 ? Math.min(1.3, (absN - 0.52) * 2.4) : 0;
        row.style.transform = 'rotateX(' + deg.toFixed(2) + 'deg) scale(' + scale.toFixed(3) + ')';
        row.style.opacity = op.toFixed(3);
        row.style.filter = blur > 0.05 ? 'blur(' + blur.toFixed(2) + 'px)' : 'none';
        if (i === centerIdx) {
          if (!row._on) { row.classList.add('is-on'); row._on = 1; }
        } else if (row._on) {
          row.classList.remove('is-on'); row._on = 0;
        }
      }
      onChange(currentVal());
    }
    wheel.scrollTop = (2 * count + Math.max(0, Math.min(count - 1, initialVal))) * PICKER_ITEM_H;
    var timer = null, rafOn = false, rafUntil = 0;
    function rafLoop() {
      paintCylinder();
      if (Date.now() < rafUntil) window.requestAnimationFrame(rafLoop);
      else rafOn = false;
    }
    wheel.addEventListener('scroll', function () {
      var st = wheel.scrollTop;
      // 首尾区域无缝回卷到中间循环（循环滚动不停）
      if (st < base * 0.6 || st > base * 3.4) {
        var rel = ((st % base) + base) % base;
        wheel.scrollTop = base + rel;
      }
      paintCylinder();
      rafUntil = Date.now() + 140;
      if (!rafOn && typeof window.requestAnimationFrame === 'function') { rafOn = true; window.requestAnimationFrame(rafLoop); }
      if (timer) clearTimeout(timer);
      timer = setTimeout(function () {
        var idx = Math.round(wheel.scrollTop / PICKER_ITEM_H);
        var target = idx * PICKER_ITEM_H;
        if (Math.abs(wheel.scrollTop - target) > 0.6) wheel.scrollTop = target;
        paintCylinder();
      }, 125);
    }, false);
    wheel.addEventListener('click', function (ev) {
      var row = ev.target && ev.target.closest ? ev.target.closest('.wheel-item') : null;
      if (!row) return;
      var curIdx = Math.round(wheel.scrollTop / PICKER_ITEM_H);
      var curMod = ((curIdx % count) + count) % count;
      var targetMod = parseInt(row.getAttribute('data-v'), 10);
      var diff = targetMod - curMod;
      if (diff > count / 2) diff -= count;
      if (diff < -count / 2) diff += count;
      var targetScroll = (curIdx + diff) * PICKER_ITEM_H;
      if (typeof wheel.scrollTo === 'function') wheel.scrollTo({ top: targetScroll, behavior: 'smooth' });
      else wheel.scrollTop = targetScroll;
    });
    paintCylinder();
  }

  function renderTimePickerHtml(initMin) {
    var h = Math.floor(initMin / 60), m = initMin % 60;
    valuePickerState.hour = h; valuePickerState.minute = m;
    return '<div class="picker-backdrop"><div class="picker-sheet" role="dialog" aria-modal="true" aria-label="选择时间">' +
      '<div class="sheet-head"><h3>选择时间</h3><button class="sheet-close" type="button" data-action="pk-cancel">取消</button></div>' +
      '<div class="pk-preview-box"><span class="pk-preview-time" id="pk-time-preview">' + clockText(initMin) + '</span></div>' +
      '<div class="wheel-shell">' +
      '<div class="wheel-center-band" aria-hidden="true"></div>' +
      '<div class="wheel-shade-top" aria-hidden="true"></div><div class="wheel-shade-bottom" aria-hidden="true"></div>' +
      '<div class="wheel-grid">' +
      '<div class="wheel-col-wrap"><div class="wheel-col-label">时</div><div class="wheel-col" id="pk-hour-wheel"></div></div>' +
      '<div class="wheel-col-wrap"><div class="wheel-col-label">分</div><div class="wheel-col" id="pk-min-wheel"></div></div>' +
      '</div></div>' +
      '<div class="btn-row axis-warm-btns pk-btn-row">' +
      '<button class="btn" type="button" data-action="pk-cancel">取消</button>' +
      '<button class="btn primary" type="button" data-action="pk-confirm">确定</button></div>' +
      '</div></div>';
  }
  function openTimePicker(el, initMin) {
    valuePickerState = { kind: 'time', targetEl: el, hour: Math.floor(initMin / 60), minute: initMin % 60 };
    getPickerHost().innerHTML = renderTimePickerHtml(initMin);
    syncModalIsolation();
    var st = valuePickerState;
    setupLoopWheel('pk-hour-wheel', 24, st.hour, function (v) {
      if (!valuePickerState) return;
      valuePickerState.hour = v;
      var pv = document.getElementById('pk-time-preview');
      if (pv) pv.textContent = clockText(valuePickerState.hour * 60 + valuePickerState.minute);
    });
    setupLoopWheel('pk-min-wheel', 60, st.minute, function (v) {
      if (!valuePickerState) return;
      valuePickerState.minute = v;
      var pv = document.getElementById('pk-time-preview');
      if (pv) pv.textContent = clockText(valuePickerState.hour * 60 + valuePickerState.minute);
    });
  }

  function pkCalGridHtml(y, m, selD) {
    var now = new Date(), todayKey = dateKey(now);
    var first = new Date(y, m, 1), lastDay = new Date(y, m + 1, 0).getDate();
    var startOffset = (first.getDay() + 6) % 7; // 周一开头
    var html = '<div class="pk-cal-grid pk-cal-head">' + ['一', '二', '三', '四', '五', '六', '日'].map(function (w) { return '<span>' + w + '</span>'; }).join('') + '</div><div class="pk-cal-grid">';
    for (var b = 0; b < startOffset; b++) html += '<span></span>';
    for (var d = 1; d <= lastDay; d++) {
      var k = y + '-' + pad(m + 1) + '-' + pad(d);
      var cls = 'pk-day' + (d === selD ? ' is-pick' : '') + (k === todayKey ? ' is-today' : '');
      html += '<button class="' + cls + '" type="button" data-action="pk-day" data-d="' + d + '">' + d + '</button>';
    }
    return html + '</div>';
  }
  function openDatePicker(el, initDate) {
    valuePickerState = { kind: 'date', targetEl: el, y: initDate.getFullYear(), m: initDate.getMonth(), d: initDate.getDate() };
    renderDatePickerBody();
  }
  function renderDatePickerBody() {
    var st = valuePickerState;
    if (!st) return;
    var html = '<div class="picker-backdrop"><div class="picker-sheet" role="dialog" aria-modal="true" aria-label="选择日期">' +
      '<div class="sheet-head"><h3>选择日期</h3><button class="sheet-close" type="button" data-action="pk-cancel">取消</button></div>' +
      '<div class="cal-bar pk-cal-bar">' +
      '<button class="btn small pk-nav-btn" type="button" data-action="pk-month-prev" aria-label="上月">‹</button>' +
      '<span class="pk-cal-title">' + st.y + '年' + (st.m + 1) + '月</span>' +
      '<button class="btn small pk-nav-btn" type="button" data-action="pk-month-next" aria-label="下月">›</button>' +
      '</div>' +
      '<div id="pk-cal-wrap">' + pkCalGridHtml(st.y, st.m, st.d) + '</div>' +
      '<div class="btn-row axis-warm-btns pk-btn-row">' +
      '<button class="btn" type="button" data-action="pk-today">今天</button>' +
      '<button class="btn primary" type="button" data-action="pk-confirm">确定</button>' +
      '</div></div></div>';
    getPickerHost().innerHTML = html;
    syncModalIsolation();
  }
  // 换月/回今天只替换日历格子与标题：backdrop 和 sheet 保持原节点，绝不重播弹窗入场动画
  function updateDatePickerCalendar(dir) {
    var st = valuePickerState;
    if (!st) return;
    var host = getPickerHost();
    var title = host.querySelector ? host.querySelector('.pk-cal-title') : null;
    var wrap = document.getElementById('pk-cal-wrap');
    if (!title || !wrap) { renderDatePickerBody(); return; }
    title.textContent = st.y + '年' + (st.m + 1) + '月';
    var animCls = dir === -1 ? ' pk-cal-prev-anim' : dir === 1 ? ' pk-cal-next-anim' : ' pk-cal-fade-anim';
    wrap.innerHTML = '<div class="pk-cal-pane' + animCls + '">' + pkCalGridHtml(st.y, st.m, st.d) + '</div>';
  }

  function openValuePicker(inputEl) {
    if (!inputEl) return;
    var kind = inputEl.getAttribute('type') === 'date' ? 'date' : 'time';
    if (kind === 'time') {
      var m = minuteOf(inputEl.value);
      if (m == null) m = 9 * 60;
      openTimePicker(inputEl, m);
    } else {
      var d = parseDateOnly(inputEl.value) || new Date();
      openDatePicker(inputEl, d);
    }
  }
  function commitValuePicker() {
    var st = valuePickerState;
    if (!st) return;
    var el = st.targetEl, val = '';
    if (st.kind === 'time') val = clockText(st.hour * 60 + st.minute);
    else val = st.y + '-' + pad(st.m + 1) + '-' + pad(st.d);
    closeValuePicker();
    if (el) {
      el.value = val;
      // 同步既有表单暂存逻辑
      if (el.getAttribute && el.getAttribute('data-draft')) {
        if (!state.taskForm) state.taskForm = {};
        state.taskForm[el.getAttribute('data-draft')] = val;
      }
      if (el.getAttribute && el.getAttribute('data-cf-field')) syncConflictInput(el);
    }
  }
  // 拦截系统原生时间/日期弹窗，统一走手账风选择器
  function isNativeDateTimeInput(el) {
    return !!(el && el.getAttribute && (el.getAttribute('type') === 'date' || el.getAttribute('type') === 'time'));
  }
  var dateTimeTouch = { x: 0, y: 0, moved: false, active: false };
  // 手指按下只记录位置不弹窗：保证在输入框上也能正常滑动页面
  document.addEventListener('pointerdown', function (event) {
    dateTimeTouch.moved = false; // 每次新按下都重置滑动标记，避免上次滑动残留吞掉后续点击
    var el = event.target && event.target.closest ? event.target.closest('input[type="date"],input[type="time"]') : null;
    if (!isNativeDateTimeInput(el)) { dateTimeTouch.active = false; return; }
    dateTimeTouch.x = event.clientX || 0;
    dateTimeTouch.y = event.clientY || 0;
    dateTimeTouch.moved = false;
    dateTimeTouch.active = true;
  }, true);
  document.addEventListener('pointermove', function (event) {
    if (!dateTimeTouch.active || event.clientX == null) return;
    if (Math.abs(event.clientX - dateTimeTouch.x) > 10 || Math.abs(event.clientY - dateTimeTouch.y) > 10) dateTimeTouch.moved = true;
  }, true);
  document.addEventListener('pointercancel', function () { dateTimeTouch.moved = true; dateTimeTouch.active = false; }, true);
  document.addEventListener('pointerup', function () { dateTimeTouch.active = false; }, true);
  // 只有「非滑动的点击」才弹出选择器；click 时拦截系统原生弹窗
  document.addEventListener('click', function (event) {
    var el = event.target && event.target.closest ? event.target.closest('input[type="date"],input[type="time"]') : null;
    if (!isNativeDateTimeInput(el) || (el.closest && el.closest('#pickerHost'))) return;
    if (event.preventDefault) event.preventDefault();
    if (event.stopPropagation) event.stopPropagation();
    if (el.blur) el.blur();
    if (dateTimeTouch.moved) { dateTimeTouch.moved = false; return; }
    openValuePicker(el);
  }, true);

  // 修改任务：任务内容、重要程度（有色圆点）、日期、时间
  function openRescheduleModal(id, isCourse) {
    if (isCourse) return;
    var t = null;
    loadTasks().forEach(function (x) { if (String(x.id) === String(id)) t = x; });
    if (!t) return;
    state.reschedId = String(id);
    var curP = PRIORITIES.indexOf(t.priority) >= 0 ? t.priority : 'medium';
    var dl = parseDT(t.deadline) || new Date();
    var startVal = t.start || clockText(Math.max(AXIS_START, (dl.getHours() * 60 + dl.getMinutes()) - 60));
    var endVal = t.end || clockText(dl.getHours() * 60 + dl.getMinutes());
    var pBtns = ['high', 'medium', 'low'].map(function (p) {
      var on = p === curP;
      return '<button class="edit-prio p-' + p + (on ? ' is-active' : '') + '" type="button" data-action="edit-prio-pick" data-priority="' + p + '" aria-pressed="' + (on ? 'true' : 'false') + '">' +
        '<span class="prio-dot">' + (on ? '✓' : '') + '</span><span>' + esc(PRIORITY_LABELS[p] || p) + '</span></button>';
    }).join('');
    openModal('<h3>修改任务</h3><div class="sheet-sub">可修改内容、重要程度、日期与时间</div>' +
      '<form id="reschedule-form" class="form-stack" novalidate>' +
      '<div class="field"><label for="re-title">任务内容</label><input id="re-title" type="text" maxlength="40" value="' + esc(t.title || '') + '"></div>' +
      '<div class="field"><label>重要程度</label><input type="hidden" id="re-priority" value="' + esc(curP) + '"><div class="edit-prio-row">' + pBtns + '</div></div>' +
      '<div class="field"><label for="re-date">日期</label><input id="re-date" type="date" value="' + dateKey(dl) + '"></div>' +
      '<div class="field-row"><div class="field"><label for="re-start">开始时间</label><input id="re-start" type="time" value="' + esc(startVal) + '"></div>' +
      '<div class="field"><label for="re-end">结束时间</label><input id="re-end" type="time" value="' + esc(endVal) + '"></div></div>' +
      '<div class="btn-row"><button class="btn primary" type="submit">保存修改</button>' +
      '<button class="btn" type="button" data-action="close-modal">取消</button></div></form>');
  }

  function changePriority(id, isCourse) {
    openPriorityPicker(id, isCourse);
  }
  var longPressTimer = null, longPressStart = { x: 0, y: 0 };
  window.__suppressClick = false;
  function clearTextSelection() {
    try { if (window.getSelection) { var sel = window.getSelection(); if (sel && sel.removeAllRanges) sel.removeAllRanges(); } } catch (e) {}
  }
  document.addEventListener('pointerdown', function (event) {
    // 首页与日历页共用同一长按菜单（openTaskActionMenu）；课程条与完成圆圈不触发长按编辑
    if (state.page !== 'tasks' && state.page !== 'home') return;
    if (event.target.closest && event.target.closest('.dt-status')) return;
    var rowEl = event.target.closest ? event.target.closest('.task-row:not(.is-course)') : null;
    var blockEl = event.target.closest ? event.target.closest('.dt-block') : null;
    if (!rowEl && (!blockEl || blockEl.getAttribute('data-course') === '1')) return;
    clearTimeout(longPressTimer);
    window.__suppressClick = false;
    var id = rowEl ? rowEl.getAttribute('data-id') : blockEl.getAttribute('data-id');
    longPressStart.x = event.clientX; longPressStart.y = event.clientY;
    longPressTimer = setTimeout(function () {
      longPressTimer = null;
      window.__suppressClick = true;
      clearTextSelection();
      openTaskActionMenu(id);
    }, 550);
  }, true);
  ['pointerup', 'pointercancel', 'pointerleave', 'pointerout'].forEach(function (evt) {
    document.addEventListener(evt, function () {
      if (longPressTimer) { clearTimeout(longPressTimer); longPressTimer = null; }
    }, true);
  });
  // 手指轻微移动不算取消；只有明显移动（>10px）才取消长按
  document.addEventListener('pointermove', function (event) {
    if (!longPressTimer || event.clientX == null) return;
    if (Math.abs(event.clientX - longPressStart.x) > 10 || Math.abs(event.clientY - longPressStart.y) > 10) {
      clearTimeout(longPressTimer); longPressTimer = null;
    }
  }, true);
  // 长按后阻止系统上下文菜单与文本选中
  document.addEventListener('contextmenu', function (event) {
    if (event.target.closest && (event.target.closest('.dt') || event.target.closest('.dt-status') || event.target.closest('.dt-block') || event.target.closest('.task-row'))) event.preventDefault();
  });
  document.addEventListener('selectstart', function (event) {
    if (event.target.closest && (event.target.closest('.dt') || event.target.closest('.task-row'))) event.preventDefault();
  });
  document.addEventListener('click', function (event) {
    var el = event.target.closest ? event.target.closest('[data-action]') : null;
    if (!el) return;
    var action = el.getAttribute('data-action');
    var id = el.getAttribute('data-id');

    if (action === 'close-modal') {
      if (event.target === el) closeModal();
      return;
    }
    if (action === 'nav' || action === 'goto-tasks' || action === 'goto-plan' || action === 'goto-slots') {
      var prevPage = state.page;
      state.page = action === 'goto-tasks' ? 'tasks' : (action === 'goto-plan' || action === 'goto-slots') ? 'tasks' : el.getAttribute('data-page');
      if (state.page === 'courses' && prevPage !== 'courses') state.scrollCourseToToday = true;
      state.showAddForm = false;
      state.slotsOpen = action === 'goto-slots';
      render();
      return;
    }
    if (action === 'nav-home') { state.page = 'home'; render(); return; }
    if (action === 'ai-test') {
      if (el.getAttribute('data-busy') === '1') return;
      el.setAttribute('data-busy', '1');
      el.disabled = true;
      el.textContent = '正在验证…';
      var out = document.getElementById('ai-test-result');
      if (out) out.innerHTML = '';
      testAiConnection().then(function (r) {
        el.removeAttribute('data-busy');
        el.disabled = false;
        el.textContent = '测试 AI 连接';
        if (out) out.innerHTML = '<div class="note' + (r.ok ? '' : ' warning') + '"><div class="note-body">' + esc(r.message) + '</div></div>';
        toast(r.message, r.ok ? 'success' : 'warning');
      });
      return;
    }

    if (action === 'bd-add') {
      var curBd = state.breakdown;
      if (!curBd) return;
      var picks = $$('input[data-bd-index]').filter(function (c) { return c.checked; });
      if (!picks.length) { toast('请至少勾选一个子任务。', 'warning'); return; }
      var nowBd = new Date();
      var built = [], bdErrs = [];
      picks.forEach(function (c) {
        var sub = curBd.subtasks[parseInt(c.getAttribute('data-bd-index'), 10)];
        if (!sub) return;
        var vRes = validateTaskInput({
          title: truncate(curBd.goal + '：' + sub.title, 40), subject: curBd.subject, kind: curBd.kind, priority: 'medium',
          minutes: sub.minutes, deadline: curBd.deadline, notes: '拆自「' + truncate(curBd.goal, 30) + '」', start: '', end: ''
        }, nowBd);
        if (vRes.errors.length) { vRes.errors.forEach(function (e) { bdErrs.push(e); }); }
        else built.push(vRes.cleaned);
      });
      if (bdErrs.length) { toast(bdErrs[0], 'warning'); return; }
      built.forEach(function (c) { addTask(c); });
      state.breakdown = null; state.bdForm = null;
      state.drafts = []; state.page = 'tasks';
      closeModal();
      toast('已把 ' + built.length + ' 个子任务加入任务清单。', 'success');
      render();
      return;
    }

    if (action === 'toggle-bd') {
      // 切换前把已输入的拆解表单暂存，避免重绘丢失
      var bg = document.getElementById('bd-goal');
      if (bg) {
        state.bdForm = { goal: bg.value || '', subject: (document.getElementById('bd-subject') || {}).value || SUBJECTS[0],
          kind: (document.getElementById('bd-kind') || {}).value || 'homework', minutes: (document.getElementById('bd-minutes') || {}).value || 90,
          date: (document.getElementById('bd-date') || {}).value || '', time: (document.getElementById('bd-time') || {}).value || '22:00' };
      }
      state.bdOpen = !state.bdOpen;
      renderAddTaskModal();
      return;
    }

    if (action === 'bd-cancel') {
      state.breakdown = null; state.bdForm = null;
      if (state.addModalOpen) renderAddTaskModal(); else render();
      return;
    }

    if (action === 'cal-prev' || action === 'cal-next' || action === 'cal-today') {
      var nowC = new Date();
      if (action === 'cal-today') {
        state.calYear = nowC.getFullYear(); state.calMonth = nowC.getMonth() + 1; state.calDay = dateKey(nowC);
      } else {
        var cy = state.calYear, cm = state.calMonth + (action === 'cal-next' ? 1 : -1);
        if (cm < 1) { cm = 12; cy -= 1; }
        if (cm > 12) { cm = 1; cy += 1; }
        state.calYear = cy; state.calMonth = cm;
        state.calDay = (nowC.getFullYear() === cy && nowC.getMonth() + 1 === cm) ? dateKey(nowC) : (cy + '-' + pad(cm) + '-01');
      }
      refreshTaskView();
      return;
    }

    if (action === 'cal-select') {
      var selDate = el.getAttribute('data-date');
      if (selDate) {
        state.calDay = selDate;
        var dp = selDate.split('-');
        state.calYear = parseInt(dp[0], 10);
        state.calMonth = parseInt(dp[1], 10);
        refreshTaskView();
      }
      return;
    }

    if (action === 'export-csv') { exportCsv(); return; }

    if (action === 'horizon') { state.horizon = parseInt(el.getAttribute('data-value'), 10) || 7; render(); return; }

    if (action === 'task-delete') {
      var task = null;
      loadTasks().forEach(function (x) { if (String(x.id) === String(id)) task = x; });
      openModal('<h3>删除这条任务？</h3><div class="sheet-sub">' + esc(task ? task.title : '') + ' 将从本机删除，此操作不可撤销。</div>' +
        '<div class="btn-row"><button class="btn danger" type="button" data-action="confirm-task-delete" data-id="' + esc(id) + '">确认删除</button>' +
        '<button class="btn" type="button" data-action="close-modal">取消</button></div>');
      return;
    }

    if (action === 'task-priority') {
      changePriority(id);
      return;
    }
    if (action === 'axis-edit') {
      openAxisModal();
      return;
    }
    if (action === 'pk-confirm') { commitValuePicker(); return; }
    if (action === 'pk-cancel') { closeValuePicker(); return; }
    if (action === 'pk-backdrop') { return; } // 点击弹窗外遮罩不做任何关闭或交互
    if (action === 'pk-day') {
      if (valuePickerState) {
        valuePickerState.d = parseInt(el.getAttribute('data-d'), 10) || 1;
        // 选日期只原位切换高亮类名，不重建任何 DOM
        var wrapDay = document.getElementById('pk-cal-wrap');
        if (wrapDay && wrapDay.querySelectorAll) {
          var dayBtns = wrapDay.querySelectorAll('.pk-day');
          for (var di0 = 0; di0 < dayBtns.length; di0++) {
            var db = dayBtns[di0];
            var onDay = parseInt(db.getAttribute('data-d'), 10) === valuePickerState.d;
            if (db.classList) db.classList.toggle('is-pick', onDay);
            if (db.setAttribute) db.setAttribute('aria-pressed', onDay ? 'true' : 'false');
          }
        }
      }
      return;
    }
    if (action === 'pk-month-prev' || action === 'pk-month-next') {
      if (valuePickerState) {
        var mNext = valuePickerState.m + (action === 'pk-month-next' ? 1 : -1), yNext = valuePickerState.y;
        if (mNext < 0) { mNext = 11; yNext -= 1; } if (mNext > 11) { mNext = 0; yNext += 1; }
        valuePickerState.m = mNext; valuePickerState.y = yNext;
        updateDatePickerCalendar(action === 'pk-month-next' ? 1 : -1);
      }
      return;
    }
    if (action === 'pk-today') {
      if (valuePickerState) {
        var tNow = new Date();
        valuePickerState.y = tNow.getFullYear(); valuePickerState.m = tNow.getMonth(); valuePickerState.d = tNow.getDate();
        updateDatePickerCalendar(0);
      }
      return;
    }
    if (action === 'axis-back-from-course') {
      // 课程位置修改失败后点「我知道了」→ 回到修改时间轴弹窗并保留刚才输入的值供修改，时间轴仍未变
      var pendBack = state.pendingAxisWindow;
      closeModal();
      openAxisModal(pendBack);
      return;
    }
    if (action === 'axis-reedit-pending') {
      // 重新安排：回到修改时间轴弹窗并预填刚才输入的时间，时间轴保持原样不动
      var pendRe = state.pendingAxisWindow;
      closeModal();
      openAxisModal(pendRe);
      return;
    }
    if (action === 'axis-apply-pending') {
      // 我知道了：按刚设定的时间正式更新时间轴
      var pendOk = state.pendingAxisWindow;
      if (pendOk) {
        writeStore(AXIS_STORE_KEY, { s: pendOk.s, e: pendOk.e });
        setAxisWindow(pendOk.s, pendOk.e);
      }
      closeModal();
      renderKeepScroll();
      if (pendOk) toast('时间轴范围已设为 ' + clockText(pendOk.s) + '–' + clockText(pendOk.e) + '。', 'success');
      return;
    }
    if (action === 'conflict-show-detail') {
      renderConflictDetailModal(true);
      return;
    }
    if (action === 'conflict-toggle') {
      if (state.conflictFlow) {
        var kf = el.getAttribute('data-key');
        state.conflictFlow.expanded = state.conflictFlow.expanded === kf ? null : kf;
        renderConflictDetailModal();
      }
      return;
    }
    if (action === 'conflict-mark-delete') {
      if (state.conflictFlow) {
        var mk = el.getAttribute('data-kind');
        var mi = parseInt(el.getAttribute('data-idx'), 10);
        var mList = mk === 'p' ? state.conflictFlow.pending : mk === 'e' ? state.conflictFlow.existing : null;
        if (mList && mList[mi]) {
          mList[mi]._delete = !mList[mi]._delete;
          if (state.conflictFlow.expanded === (mk + mi)) state.conflictFlow.expanded = null;
          state.conflictFlow.hint = '';
          renderConflictDetailModal();
        }
      }
      return;
    }
    if (action === 'conflict-apply') {
      applyConflictFlow();
      return;
    }
    if (action === 'edit-task') {
      openRescheduleModal(id, false);
      return;
    }
    if (action === 'edit-prio-pick') {
      var ep = el.getAttribute('data-priority');
      if (PRIORITIES.indexOf(ep) < 0) return;
      var epIn = document.getElementById('re-priority');
      if (epIn) epIn.value = ep;
      $$('.edit-prio', modalHost).forEach(function (b) {
        var on = b.getAttribute('data-priority') === ep;
        b.classList.toggle('is-active', on);
        b.setAttribute('aria-pressed', on ? 'true' : 'false');
        var dot = b.querySelector('.prio-dot');
        if (dot) dot.textContent = on ? '✓' : '';
      });
      return;
    }

    if (action === 'task-status') {
      // 长按后同一手势抬手的 click 不当作完成切换
      if (window.__suppressClick) { window.__suppressClick = false; return; }
      var st = el.getAttribute('data-status');
      var t = setTaskStatus(id, st);
      if (t) {
        if (st === 'done') toast('「' + t.title + '」已标记完成。', 'success');
        else if (st === 'doing') toast('「' + t.title + '」已开始，切换到进行中。');
        else toast('「' + t.title + '」已恢复为待开始。');
      }
      if (state.page === 'tasks') { refreshTaskView(); return; }
      var keepY = window.scrollY || 0;
      render();
      window.scrollTo(0, keepY);
      return;
    }

    if (action === 'toggle-add') { state.drafts = []; state.taskForm = null; state.nlDraft = ''; state.showAddForm = false; openAddTaskModal(); return; }

    if (action === 'goto-add') { state.page = 'tasks'; state.showAddForm = false; render(); openAddTaskModal(); return; }
    if (action === 'open-course-fetch') { openCourseFetchModal(); return; }
    if (action === 'task-form-clear') {
      state.drafts = []; state.taskForm = null; state.nlDraft = '';
      toast('已清空刚才填写的内容。');
      if (state.addModalOpen) renderAddTaskModal(); else render();
      return;
    }
    if (action === 'set-priority') {
      applyPriority(el.getAttribute('data-id'), el.getAttribute('data-priority'), el.getAttribute('data-course') === '1');
      return;
    }
    if (action === 'confirm-task-delete') {
      deleteTask(id);
      closeModal();
      toast('已删除任务。');
      renderKeepScroll();
      return;
    }
    if (action === 'clear-key') {
      var s = getSettings(); s.deepseekKey = ''; saveSettings(s);
      toast('已清除本机 AI Key。');
      render();
      return;
    }
    if (action === 'course-open-login') {
      var urlEl0 = document.getElementById('course-url');
      var targetUrl = urlEl0 ? urlEl0.value.trim() : (state.courseUrl || '');
      if (!/^https?:\/\//i.test(targetUrl)) { toast('请先填写课程表网址。', 'warning'); return; }
      state.courseUrl = targetUrl;
      if (window.AndroidBridge && window.AndroidBridge.openCourseLogin) window.AndroidBridge.openCourseLogin(targetUrl);
      else window.open(targetUrl, '_blank');
      return;
    }
    if (action === 'course-fetch' || action === 'course-parse-text') {
      clearToasts();
      var urlEl = document.getElementById('course-url'), txtEl = document.getElementById('course-text');
      state.courseUrl = urlEl ? urlEl.value.trim() : (state.courseUrl || '');
      state.courseText = txtEl ? txtEl.value : (state.courseText || '');
      var pasted = String(state.courseText || '').trim();
      if (action === 'course-parse-text' && !pasted) { toast('请先把课表文字 / 表格粘贴到文本框里。', 'warning'); return; }
      if (action === 'course-fetch' && !state.courseUrl && !pasted) { toast('请先填写课程表网址，或把课表文字粘贴到下面的文本框里。', 'warning'); return; }
      var useUrl = action === 'course-fetch' && !!state.courseUrl;
      state.coursePreview = null;
      state.courseBusy = useUrl ? '正在抓取并识别课程…' : '正在识别课程…';
      state.courseInputLabel = useUrl ? ('从网址抓取的网页文本：' + state.courseUrl) : '用户粘贴的课表文字';
      if (state.courseModalOpen) renderCourseFetchModal(); else render();
      showAiMask('AI 正在抓取并识别课程信息…');
      var job = useUrl
        ? getTextUrl(state.courseUrl, getSettings().timeoutMs || 15000).then(function (html) {
            var plain = stripHtmlToText(html);
            if (plain.length < 8) throw 'empty';
            return extractCoursesFromText(plain);
          })
        : extractCoursesFromText(pasted);
      job.then(function (res) {
        state.courseBusy = '';
        hideAiMask();
        if (res.courses && res.courses.length) {
          state.coursePreview = res; if (res.message) toast(res.message, 'info');
          if (state.courseModalOpen) renderCourseFetchModal(); else render();
          setTimeout(function () {
            var box = document.querySelector('.course-preview');
            if (box && box.scrollIntoView) { try { box.scrollIntoView({ block: 'center' }); } catch (e) {} }
          }, 80);
        }
        else if (useUrl && res.message === LOGIN_PAGE_MESSAGE && window.AndroidBridge && window.AndroidBridge.openCourseLogin) {
          toast('需要登录：已打开应用内教务页，登录进入课表后点「抓取当前页」。', 'info');
          if (state.courseModalOpen) renderCourseFetchModal(); else render();
          window.AndroidBridge.openCourseLogin(state.courseUrl);
        }
        else { toast(res.message || '没有识别到课程。', 'warning'); if (state.courseModalOpen) renderCourseFetchModal(); else render(); }
      }).catch(function (err) {
        state.courseBusy = '';
        hideAiMask();
        var msg = '抓取网页失败，请检查网址后重试，或把课表文字粘贴到下面提取。';
        if (err === 'bad_url') msg = '网址需要以 http:// 或 https:// 开头，例如 https://jw.example.edu.cn/kebiao';
        else if (err === 'timeout') msg = '抓取网页超时，请检查网络或稍后再试。';
        else if (err === 'network') msg = '无法访问该网址（网络不可达、域名错误，或该网站不允许跨域抓取）。请把课表文字复制到下面再提取。';
        else if (err === 'empty') msg = '网页内容为空（可能需要登录或由脚本动态渲染）。请把课表文字复制到下面再提取。';
        else if (typeof err === 'string' && err.indexOf('http:') === 0) msg = '网页返回错误（HTTP ' + err.slice(5) + '），无法抓取。请确认网址能正常打开。';
        toast(msg, 'warning');
        if (state.courseModalOpen) renderCourseFetchModal(); else render();
      });
      return;
    }
    if (action === 'course-import') {
      var prevCourses = (state.coursePreview && state.coursePreview.courses) || [];
      if (!prevCourses.length) return;
      var semStore = loadSemesters();
      var pickedSem = (document.getElementById('course-import-sem') || {}).value || semStore.currentId;
      var sem = null;
      for (var si = 0; si < semStore.list.length; si++) {
        if (String(semStore.list[si].id) === String(pickedSem)) sem = semStore.list[si];
      }
      if (!sem) sem = currentSemester();
      var sid = String(sem.id);
      var others = loadCourses().filter(function (c) { return String(c.semesterId || '') !== sid; });
      var mine = loadCourses().filter(function (c) { return String(c.semesterId || '') === sid; });
      var periodTimes = timetablePeriods(loadTimetable());
      var tagged = normalizeCourses(prevCourses, periodTimes).map(function (c) { return copyCourse(c, sid); });
      var merged = normalizeCourses(mine.concat(tagged), periodTimes);
      saveCourses(others.concat(merged));
      // 不再静默删除原有任务或弹出「复制文字」框：保留任务，由用户在日历长按通过「修改任务」自行调整
      var conflicts = courseTaskConflicts(merged, loadTasks(), sem.startDate);
      state.coursePreview = null;
      closeModal();
      toast('已导入 ' + prevCourses.length + ' 节课程到学期「' + sem.name + '」，该学期共 ' + merged.length + ' 节。' +
        (conflicts.length ? ' 有 ' + conflicts.length + ' 个原有任务与课程时间重叠，可长按任务自行调整。' : ''), 'success');
      render();
      return;
    }
    if (action === 'course-discard') { state.coursePreview = null; if (state.courseModalOpen) renderCourseFetchModal(); else render(); return; }
    if (action === 'course-clear') {
      var csem = currentSemester();
      openModal('<h3>清空当前学期课程？</h3><div class="sheet-sub">将移除学期「' + esc(csem.name) + '」名下的全部课程，不影响其他学期与任务。</div><div class="btn-row"><button class="btn danger" type="button" data-action="confirm-course-clear">确认清空</button><button class="btn" type="button" data-action="close-modal">取消</button></div>');
      return;
    }
    if (action === 'confirm-course-clear') {
      var csem2 = currentSemester(), csid = String(csem2.id);
      saveCourses(loadCourses().filter(function (c) { return String(c.semesterId || '') !== csid; }));
      state.coursePreview = null; closeModal(); toast('已清空学期「' + csem2.name + '」的课程表。', 'success'); render(); return;
    }
    if (action === 'timetable-open') {
      state.timetableDraft = loadTimetable(); state.timetableErrors = []; state.courseTimetableOpen = true;
      render(); return;
    }
    if (action === 'timetable-back') {
      state.courseTimetableOpen = false; state.timetableDraft = null; state.timetableErrors = [];
      render(); window.scrollTo(0, 0); return;
    }
    if (action === 'timetable-regenerate') {
      syncTimetableDraftFromDom();
      state.timetableDraft = regenerateTimetable(state.timetableDraft);
      state.timetableErrors = []; refreshCourseSettingsView(); toast('已按当前上课 / 课间时长重排各节时间。'); return;
    }
    if (action === 'tt-count-dec' || action === 'tt-count-inc') {
      syncTimetableDraftFromDom();
      var td = state.timetableDraft, tsi = parseInt(el.getAttribute('data-si'), 10);
      if (td && td.sections && td.sections[tsi]) {
        var curCount = (td.sections[tsi].periods || []).length;
        var want = Math.max(0, Math.min(TIMETABLE_MAX_PER_SECTION, curCount + (action === 'tt-count-inc' ? 1 : -1)));
        td.sections[tsi] = resizeTimetableSection(td.sections[tsi], want,
          ttInt(td.class_minutes, 45, TIMETABLE_CLASS_RANGE[0], TIMETABLE_CLASS_RANGE[1]),
          ttInt(td.break_minutes, 10, TIMETABLE_BREAK_RANGE[0], TIMETABLE_BREAK_RANGE[1]));
        state.timetableErrors = [];
      }
      refreshCourseSettingsView(); return;
    }
    if (action === 'timetable-save') {
      syncTimetableDraftFromDom();
      var terr = validateTimetable(state.timetableDraft);
      if (terr.length) { state.timetableErrors = terr; refreshCourseSettingsView(); toast(terr[0], 'warning'); return; }
      var oldTt = loadTimetable(), oldPeriods = timetablePeriods(oldTt), newPeriods = timetablePeriods(state.timetableDraft);
      var beforeCourses = loadCourses();
      var savedTt = saveTimetable(state.timetableDraft);
      var changedCourses = 0;
      if (JSON.stringify(oldPeriods) !== JSON.stringify(newPeriods)) {
        var afterCourses = remapCoursesToTimetable(beforeCourses, oldTt, savedTt);
        afterCourses.forEach(function (c, i) {
          if (beforeCourses[i] && (c.start !== beforeCourses[i].start || c.end !== beforeCourses[i].end)) changedCourses += 1;
        });
        writeStore(KEYS.courses, normalizeCourses(afterCourses, newPeriods));
      }
      state.courseTimetableOpen = false; state.timetableErrors = [];
      state.timetableDraft = state.courseSettingsModalOpen ? loadTimetable() : null;
      toast('已保存时间表「' + savedTt.name + '」，共 ' + timetablePeriods(savedTt).length + ' 节课。' +
        (changedCourses ? '已同步更新 ' + changedCourses + ' 节课程时间。' : ''), 'success');
      if (state.courseSettingsModalOpen) { render(); renderCourseSettingsModal(); } else { render(); window.scrollTo(0, 0); }
      return;
    }
    if (action === 'course-week-prev' || action === 'course-week-next') {
      var semW = currentSemester(), infoW = weekInfo(semW.startDate, new Date());
      var curW = Math.max(1, parseInt(infoW.week, 10) || 1), wmax = COURSE_WEEK_MAX;
      semesterCourses(semW.id).forEach(function (c) { var we = parseInt(c.week_end, 10) || 16; if (we > wmax) wmax = we; });
      if (curW > wmax) wmax = curW;
      var selW = state.courseWeek == null ? curW : (parseInt(state.courseWeek, 10) || curW);
      selW = Math.max(1, Math.min(wmax, selW + (action === 'course-week-next' ? 1 : -1)));
      state.courseWeek = selW === curW ? null : selW;
      if (state.courseWeek == null) state.scrollCourseToToday = true;
      renderKeepScroll(); return;
    }
    if (action === 'course-week-today') { state.courseWeek = null; state.scrollCourseToToday = true; renderKeepScroll(); return; }
    if (action === 'course-week-num') {
      // 双击 / 双击触摸周数 → 回到本周（360ms 内两次点击）
      var nowTap = Date.now(), lastTap = parseInt(state.weekNumTapAt, 10) || 0;
      if (nowTap - lastTap <= 360) {
        state.weekNumTapAt = 0;
        state.courseWeek = null;
        renderKeepScroll();
      } else {
        state.weekNumTapAt = nowTap;
      }
      return;
    }
    if (action === 'semester-open') { openSemesterModal(false); return; }
    if (action === 'course-settings' || action === 'settings-timetable' || action === 'settings-semester') {
      openCourseSettingsModal();
      return;
    }
    if (action === 'semester-delete-cancel') {
      if (state.courseSettingsModalOpen) refreshCourseSettingsView();
      else openSemesterModal(false);
      return;
    }
    if (action === 'semester-delete') {
      // 直接原地切换到确认内容，不先关闭再重开弹窗
      openSemesterModal(true);
      return;
    }
    if (action === 'confirm-semester-delete') {
      var dstore = loadSemesters(), cur = currentSemester();
      var remain = dstore.list.filter(function (s) { return s.id !== cur.id; });
      saveCourses(loadCourses().filter(function (c) { return String(c.semesterId || '') !== String(cur.id); }));
      if (!remain.length) remain = [{ id: 's' + Date.now(), name: '当前学期', startDate: defaultSemesterStart() }];
      saveSemesters({ currentId: remain[0].id, list: remain });
      state.courseWeek = null;
      state.scrollCourseToToday = true;
      toast('已删除学期「' + cur.name + '」。', 'success');
      if (state.courseSettingsModalOpen) { state.timetableDraft = state.timetableDraft || loadTimetable(); refreshCourseSettingsView(); }
      else { closeModal(); render(); }
      return;
    }
    if (action === 'clear-data') {
      // 执行前必须先弹窗确认：点「确定」才执行删除，点「取消」仅关闭弹窗不动数据
      openModal('<h3>删除确认</h3>' +
        '<div class="axis-warm-msg">确定要删除本机数据吗？将清空全部任务、可支配时段、课程表与学期，删除后无法恢复（AI 设置与上课时间表会保留）。</div>' +
        '<div class="btn-row axis-warm-btns"><button class="btn" type="button" data-action="close-modal">取消</button>' +
        '<button class="btn primary" type="button" data-action="confirm-clear">确定</button></div>');
      return;
    }
    if (action === 'confirm-clear') {
      writeStore(KEYS.tasks, []);
      writeStore(KEYS.slots, []);
      writeStore(KEYS.courses, []);
      writeStore(KEYS.courseStates, {});
      writeStore(KEYS.semesters, null);
      savePlanObj(null);
      state.drafts = [];
      state.coursePreview = null;
      closeModal();
      toast('已清空全部任务、可支配时段、课程表与学期。', 'success');
      render();
      return;
    }
    if (action === 'plan-clear') {
      savePlanObj(null);
      toast('已清除当前计划。');
      render();
      return;
    }
    if (action === 'nl-parse') {
      clearToasts();
      var input = document.getElementById(el.getAttribute('data-target'));
      var text = input ? input.value : '';
      if (String(text).trim().length < 2) { toast('先写一句话，例如：明天下午三点前交英语作文，大概 40 分钟', 'warning'); return; }
      if (state.busy === 'parse') return;
      state.busy = 'parse';
      state.nlDraft = text;
      el.disabled = true;
      el.textContent = '解析中…';
      showAiMask('AI 正在解析并计算时间…');
      aiParseTaskText(text).then(function (res) {
        state.busy = '';
        hideAiMask();
        if (!res.ok) { toast(res.message || '没看懂，请换个说法。', 'warning'); if (state.addModalOpen) renderAddTaskModal(); else render(); return; }
        var drafts = res.drafts && res.drafts.length ? res.drafts : (res.draft ? [res.draft] : []);
        var nowP = nowDT();
        var existing = loadTasks();
        if (res.recurring) {
          var r0s = drafts[0] && minuteOf(drafts[0].start), r0e = drafts[0] && minuteOf(drafts[0].end);
          if (r0s != null && r0e != null && !taskInStudyWindow(String(drafts[0].deadline || '').slice(0, 10), r0s, r0e)) {
            state.addError = studyWindowErrMsg();
            toast(state.addError, 'warning');
            render();
            if (state.addModalOpen) renderAddTaskModal();
            return;
          }
          state.addError = '';
          saveRecurringDrafts(res, drafts, existing, nowP);
          return;
        }
        var cleanedList = [], errs = [];
        for (var di = 0; di < drafts.length; di++) {
          var d = drafts[di];
          var result = validateTaskInput({
            title: d.title, subject: d.subject, kind: d.kind, priority: d.priority, minutes: d.minutes, deadline: d.deadline,
            notes: '', start: d.start || '', end: d.end || ''
          }, nowP);
          if (result.errors.length) { result.errors.forEach(function (e) { errs.push((drafts.length > 1 ? '任务 ' + (di + 1) + '：' : '') + e); }); }
          else cleanedList.push(result.cleaned);
        }
        if (!errs.length) {
          for (var wi = 0; wi < cleanedList.length; wi++) {
            var wt = cleanedList[wi];
            var ws = minuteOf(wt.start), we = minuteOf(wt.end);
            if (ws !== null && we !== null && we > ws && !taskInStudyWindow(wt.deadline.slice(0, 10), ws, we)) {
              errs.push((cleanedList.length > 1 ? '任务 ' + (wi + 1) + '：' : '') +
                studyWindowErrMsg());
            }
          }
        }
        if (errs.length) {
          state.drafts = drafts; state.page = 'tasks'; state.showAddForm = false;
          state.addError = errs[0];
          toast(errs[0], 'warning');
          render();
          if (state.addModalOpen) renderAddTaskModal();
          return;
        }
        state.addError = '';
        var cfNl = collectNewBatchConflicts(cleanedList);
        if (cfNl.has) { startConflictFlow(cleanedList, cfNl.existing, cfNl.courses, 'add', null); return; }
        var created = cleanedList.map(function (c) { return addTask(c); });
        closeModal();
        state.drafts = []; state.nlDraft = ''; state.showAddForm = false; state.page = 'tasks';
        var first = created.slice().sort(function (a, b) { return a.deadline < b.deadline ? -1 : 1; })[0];
        if (first && first.deadline) {
          var dlNew = parseDT(first.deadline);
          if (dlNew) { state.calYear = dlNew.getFullYear(); state.calMonth = dlNew.getMonth() + 1; state.calDay = dateKey(dlNew); }
        }
        toast((res.mode === 'ai' ? 'AI 已解析并保存 ' : '已解析并保存 ') + created.length + ' 条任务' +
          (created.length > 1 ? '，已定位到最早截止日。' : '「' + created[0].title + '」。'), res.mode === 'ai' ? 'success' : 'info');
        render();
      });
      return;
    }
  });

  document.addEventListener('input', function (event) {
    var el = event.target;
    if (!el || !el.getAttribute) return;
    if (el.getAttribute('data-cf-field')) { syncConflictInput(el); return; }
    var key = el.getAttribute('data-draft');
    if (!key) return;
    if (!state.taskForm) state.taskForm = {};
    state.taskForm[key] = el.value;
  });

  document.addEventListener('change', function (event) {
    var el = event.target;
    if (el && el.getAttribute && el.getAttribute('data-cf-field')) { syncConflictInput(el); return; }
    if (el && el.getAttribute && el.getAttribute('data-action') === 'timer-pick') {
      var id = el.getAttribute('data-id');
      var picked = (state.timerPick || []).map(String);
      var idx = picked.indexOf(String(id));
      if (el.checked && idx < 0) picked.push(String(id));
      if (!el.checked && idx >= 0) picked.splice(idx, 1);
      state.timerPick = picked;
      return;
    }
  });

  document.addEventListener('submit', function (event) {
    var form = event.target;
    if (!form || !form.id) return;
    event.preventDefault();

    if (form.id === 'bd-form') {
      if (state.busy === 'breakdown') return;
      var goal = String((document.getElementById('bd-goal') || {}).value || '').trim();
      var subject = (document.getElementById('bd-subject') || {}).value || SUBJECTS[0];
      var kind = (document.getElementById('bd-kind') || {}).value || 'homework';
      var minutes = parseInt((document.getElementById('bd-minutes') || {}).value, 10);
      var bdate = (document.getElementById('bd-date') || {}).value || '';
      var btime = (document.getElementById('bd-time') || {}).value || '22:00';
      var bdErrBox = document.getElementById('bd-form-error');
      var bdFormErrs = [];
      if (goal.length < 2) bdFormErrs.push('请先写下要拆解的大任务（至少 2 个字）。');
      if (!(minutes >= 30 && minutes <= 480)) bdFormErrs.push('总时长需要在 30–480 分钟之间。');
      var dlDt = parseDT(bdate + ' ' + btime);
      if (!dlDt) bdFormErrs.push('请选择截止日期与时间。');
      else if (dlDt.getTime() <= new Date().getTime()) bdFormErrs.push('截止时间需要晚于当前时间。');
      if (bdFormErrs.length) {
        if (bdErrBox) bdErrBox.innerHTML = '<div class="form-error"><strong>请修正以下问题：</strong><ul>' +
          bdFormErrs.map(function (e) { return '<li>' + esc(e) + '</li>'; }).join('') + '</ul></div>';
        return;
      }
      state.bdForm = { goal: goal, subject: subject, kind: kind, minutes: minutes, date: bdate, time: btime };
      state.busy = 'breakdown';
      state.bdOpen = true;
      renderAddTaskModal();
      aiBreakdown(goal, minutes, kind).then(function (res) {
        state.busy = '';
        state.breakdown = {
          goal: goal, subject: subject, kind: kind, totalMinutes: Math.max(30, Math.min(480, minutes)),
          deadline: fmtDT(dlDt), mode: res.mode, fallbackMessage: res.fallbackMessage || '', subtasks: res.subtasks || []
        };
        state.bdOpen = true;
        if (state.addModalOpen) renderAddTaskModal();
        var bdEl = document.querySelector('.bd-wrap');
        if (bdEl && bdEl.scrollIntoView) {
          try { bdEl.scrollIntoView({ block: 'start' }); window.scrollBy(0, -96); } catch (e) {}
        }
      });
      return;
    }

    if (form.id === 'task-form') {
      var drafts = state.drafts || [];
      var multi = drafts.length > 1;
      var count = drafts.length ? drafts.length : 1;
      var now = new Date();
      var errs = [], cleanedList = [];
      for (var di = 0; di < count; di++) {
        var sfx = multi ? '-' + di : '';
        var readVal = function (id) { var el = document.getElementById(id + sfx); return el ? el.value : ''; };
        var startRaw = readVal('tf-start') || '00:00', endRaw = readVal('tf-end') || '00:00';
        var sm2 = minuteOf(startRaw), em2 = minuteOf(endRaw);
        if (sm2 === null || em2 === null || em2 <= sm2) {
          errs.push((multi ? '任务 ' + (di + 1) + '：' : '') + '请选择有效的时间段（开始早于结束）。');
          continue;
        }
        var dayKey2 = readVal('tf-date') || dateKey(new Date());
        if (!taskInStudyWindow(dayKey2, sm2, em2)) {
          errs.push((multi ? '任务 ' + (di + 1) + '：' : '') + studyWindowErrMsg());
          continue;
        }
        var result = validateTaskInput({
          title: readVal('tf-title'), subject: SUBJECTS[0], kind: 'homework', priority: 'medium',
          minutes: Math.max(10, Math.min(480, em2 - sm2)), deadline: dayKey2 + ' ' + endRaw, notes: '',
          start: startRaw, end: endRaw
        }, now);
        if (result.errors.length) {
          var prefix = multi ? '任务 ' + (di + 1) + '：' : '';
          result.errors.forEach(function (e) { errs.push(prefix + e); });
        } else {
          cleanedList.push(result.cleaned);
        }
      }
      var errBox = document.getElementById('task-form-error');
      if (errs.length) {
        if (errBox) errBox.innerHTML = '<div class="form-error modal-outwin-box"><strong>添加失败</strong><div class="outwin-msg">' +
          errs.map(function (e) { return esc(e); }).join('<br>') + '</div></div>';
        return;
      }
      state.addError = '';
      var cfBatch = collectNewBatchConflicts(cleanedList);
      if (cfBatch.has) { startConflictFlow(cleanedList, cfBatch.existing, cfBatch.courses, 'add', null); return; }
      var createdList = cleanedList.map(function (c) { return addTask(c); });
      closeModal();
      state.drafts = [];
      state.taskForm = null;
      state.nlDraft = '';
      state.showAddForm = false;
      var first = createdList.slice().sort(function (a, b) { return a.deadline < b.deadline ? -1 : 1; })[0];
      if (first && first.deadline) {
        var dlNew = parseDT(first.deadline);
        if (dlNew) { state.calYear = dlNew.getFullYear(); state.calMonth = dlNew.getMonth() + 1; state.calDay = dateKey(dlNew); }
      }
      state.page = 'tasks';
      toast(createdList.length > 1 ? '已添加 ' + createdList.length + ' 条任务，已在日历中定位到最早截止日。'
        : '已添加任务「' + cleanedList[0].title + '」，已在日历中定位到它的截止日。', 'success');
      render();
      return;
    }

    if (form.id === 'axis-form') {
      var asS = String((document.getElementById('sw-start') || {}).value || '');
      var asE = String((document.getElementById('sw-end') || {}).value || '');
      var asm = minuteOf(asS), aem = minuteOf(asE);
      if (asm === null || aem === null || aem <= asm || aem - asm < 30) {
        toast('修改失败：结束时间需要晚于开始时间（时段至少间隔 30 分钟）。', 'warning');
        return;
      }
      // 课程位置保护：若本学期有课，时间轴必须覆盖课程最早开始与最晚结束，否则判定修改失败且不更新时间轴
      var courseSpan = currentSemesterCourseSpan();
      if (courseSpan && (asm > courseSpan.minS || aem < courseSpan.maxE)) {
        state.pendingAxisWindow = { s: asm, e: aem };
        openModal('<h3>修改失败</h3>' +
          '<div class="axis-warm-msg">' + esc(COURSE_SQUEEZE_TEXT) + '</div>' +
          '<p class="hint course-span-hint">本学期课程时间为 ' + clockText(courseSpan.minS) + '–' + clockText(courseSpan.maxE) + '，时间轴起止需覆盖这段课程时间。</p>' +
          '<div class="btn-row"><button class="btn primary block" type="button" data-action="axis-back-from-course">我知道了</button></div>');
        return;
      }
      // 开始早于 06:00 或结束晚于 23:00 时先只暂存并提醒，点按钮后才决定是否更新或返回修改
      if (asm < 6 * 60 || aem > 23 * 60) {
        state.pendingAxisWindow = { s: asm, e: aem };
        openModal('<h3>给自己留一点温柔</h3>' +
          '<div class="axis-warm-msg">别把自己熬成一盏燃尽的灯，你要的是慢慢发光，不是拼命烧完自己。</div>' +
          '<div class="btn-row axis-warm-btns"><button class="btn" type="button" data-action="axis-reedit-pending">重新安排</button>' +
          '<button class="btn primary" type="button" data-action="axis-apply-pending">我知道了</button></div>');
      } else {
        state.pendingAxisWindow = null;
        writeStore(AXIS_STORE_KEY, { s: asm, e: aem });
        setAxisWindow(asm, aem);
        closeModal();
        toast('时间轴范围已设为 ' + clockText(asm) + '–' + clockText(aem) + '。', 'success');
        renderKeepScroll();
      }
      return;
    }

    if (form.id === 'reschedule-form') {
      var rsDate = String((document.getElementById('re-date') || {}).value || '').slice(0, 10);
      var rsS = String((document.getElementById('re-start') || {}).value || '');
      var rsE = String((document.getElementById('re-end') || {}).value || '');
      var rsNewTitle = String((document.getElementById('re-title') || {}).value || '').replace(/\s+/g, ' ').trim();
      var rsPrio = String((document.getElementById('re-priority') || {}).value || 'medium');
      if (PRIORITIES.indexOf(rsPrio) < 0) rsPrio = 'medium';
      var editId = String(state.reschedId || '');
      var rsSm = minuteOf(rsS), rsEm = minuteOf(rsE);
      if (!rsDate || rsSm === null || rsEm === null || rsEm <= rsSm) { toast('请选择有效的日期与时间段。', 'warning'); return; }
      if (rsNewTitle.length < 2 || rsNewTitle.length > 40) { toast('任务内容需为 2–40 个字。', 'warning'); return; }
      if (!taskInStudyWindow(rsDate, rsSm, rsEm)) { toast(studyWindowErrMsg('保存失败：'), 'warning'); return; }
      var rsList = loadTasks(), targetTask = null;
      rsList.forEach(function (x) { if (String(x.id) === editId) targetTask = x; });
      if (!targetTask) { closeModal(); return; }
      var rsFc = findTaskConflicts({ start: rsS, end: rsE, deadline: rsDate + ' ' + rsE }, editId);
      if (rsFc.tasks.length || rsFc.courses.length) {
        var pendItem = clonePlain(targetTask);
        pendItem.title = rsNewTitle; pendItem.priority = rsPrio;
        pendItem.start = rsS; pendItem.end = rsE; pendItem.deadline = rsDate + ' ' + rsE;
        pendItem.minutes = Math.max(10, Math.min(480, rsEm - rsSm));
        startConflictFlow([pendItem], rsFc.tasks, rsFc.courses, 'edit', editId);
        return;
      }
      targetTask.title = rsNewTitle;
      targetTask.priority = rsPrio;
      targetTask.start = clockText(rsSm); targetTask.end = clockText(rsEm);
      targetTask.deadline = rsDate + ' ' + clockText(rsEm);
      targetTask.minutes = Math.max(10, Math.min(480, rsEm - rsSm));
      saveTasks(rsList);
      closeModal();
      toast('已更新「' + rsNewTitle + '」为 ' + rsDate + ' ' + clockText(rsSm) + '–' + clockText(rsEm) + '。', 'success');
      renderKeepScroll();
      return;
    }

    if (form.id === 'semester-switch-form') {
      var pick = (document.getElementById('semester-select') || {}).value || '';
      var st2 = loadSemesters();
      var switched = false;
      if (pick && st2.list.some(function (s) { return s.id === pick; })) {
        saveSemesters({ currentId: pick, list: st2.list });
        var chosen = currentSemester();
        state.courseWeek = null;
        state.scrollCourseToToday = true;
        switched = true;
        toast('已切换到学期「' + chosen.name + '」。', 'success');
      }
      if (state.courseSettingsModalOpen) refreshCourseSettingsView();
      else { closeModal(); render(); }
      return;
    }
    if (form.id === 'semester-new-form') {
      var nm = String((document.getElementById('sem-name') || {}).value || '').trim().slice(0, 20) || '新学期';
      var stDate = String((document.getElementById('sem-start') || {}).value || '').slice(0, 10) || defaultSemesterStart();
      var st3 = loadSemesters();
      var fresh = { id: 's' + Date.now(), name: nm, startDate: stDate };
      st3.list.push(fresh);
      saveSemesters({ currentId: fresh.id, list: st3.list });
      state.courseWeek = null;
      state.scrollCourseToToday = true;
      toast('已创建学期「' + fresh.name + '」（第 1 周从 ' + fresh.startDate + ' 开始）并切换到该学期。', 'success');
      if (state.courseSettingsModalOpen) { refreshCourseSettingsView(); return; }
      closeModal(); render();
      return;
    }
    if (form.id === 'semester-edit-form') {
      var estore = loadSemesters(), ecur = currentSemester();
      var enm = String((document.getElementById('sem-edit-name') || {}).value || '').trim().slice(0, 20) || ecur.name;
      var esd = String((document.getElementById('sem-edit-start') || {}).value || '').slice(0, 10) || ecur.startDate;
      estore.list = estore.list.map(function (s) { return s.id === ecur.id ? { id: s.id, name: enm, startDate: esd } : s; });
      saveSemesters(estore);
      state.courseWeek = null;
      toast('已更新学期「' + enm + '」。', 'success');
      if (state.courseSettingsModalOpen) { refreshCourseSettingsView(); return; }
      closeModal(); render();
      return;
    }
    if (form.id === 'settings-form') {
      var key = ((document.getElementById('set-key') || {}).value || '').trim();
      var base = ((document.getElementById('set-base') || {}).value || '').trim() || 'https://api.deepseek.com';
      var model = ((document.getElementById('set-model') || {}).value || '').trim() || 'deepseek-chat';
      var timeoutSec = Number((document.getElementById('set-timeout') || {}).value) || 25;
      saveSettings({ deepseekKey: key, base: base.replace(/\/+$/, ''), model: model, timeoutMs: Math.max(8000, Math.min(60000, timeoutSec * 1000)) });
      toast(key ? 'AI 设置已保存：当前模型 ' + model + '。' : 'AI 设置已保存：当前为本地规则模式。', 'success');
      render();
      return;
    }
  });

  document.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape') return;
    var pkHost = document.getElementById('pickerHost');
    if (pkHost && pkHost.innerHTML) { closeValuePicker(); return; }
    closeModal();
  });

  // Android 返回键：先关闭最上层弹层（只作用于弹窗本身，不与背景页面交互）
  window.__onAndroidBack = function () {
    var aiMask = document.getElementById('aiMask');
    if (aiMask) { return true; }
    var pkHost = document.getElementById('pickerHost');
    if (pkHost && pkHost.innerHTML) { closeValuePicker(); return true; }
    if (document.getElementById('blockAlertHost') && document.getElementById('blockAlertHost').innerHTML) { return true; }
    if (modalHost && modalHost.innerHTML) { closeModal(); return true; }
    if (state.page !== 'home') { state.page = 'home'; render(); return true; }
    return false;
  };

  // ------------------------------------------------------------------ 弹窗模态隔离（window 捕获阶段拦截一切弹窗外事件）
  // 只要存在最上层弹窗/选择器/AI 遮罩：点击、触摸、鼠标、表单提交、键盘若目标在弹窗外一律拦截；Tab 焦点限制在弹窗内
  ['click', 'dblclick', 'auxclick', 'contextmenu', 'pointerdown', 'mousedown', 'touchstart'].forEach(function (evtType) {
    window.addEventListener(evtType, function (event) {
      var topC = topModalContainer();
      if (!topC || insideContainer(topC, event.target)) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      if (document.activeElement && typeof document.activeElement.blur === 'function' && !insideContainer(topC, document.activeElement)) {
        document.activeElement.blur();
      }
    }, { capture: true, passive: false });
  });
  // 滑动穿透拦截：在遮罩上或弹窗外滑动不滚背景；弹窗内部滚动到顶/底也不外传（配合 overscroll-behavior:contain）
  window.addEventListener('touchmove', function (event) {
    var topC = topModalContainer();
    if (!topC) return;
    if (!insideContainer(topC, event.target)) { event.preventDefault(); event.stopImmediatePropagation(); return; }
    var t = event.target;
    var isSheet = t && t.closest && t.closest('.sheet, .picker-sheet, .wheel-col');
    if (!isSheet) { event.preventDefault(); }
  }, { capture: true, passive: false });
  window.addEventListener('submit', function (event) {
    var topC = topModalContainer();
    if (topC && !insideContainer(topC, event.target)) { event.preventDefault(); event.stopImmediatePropagation(); }
  }, true);
  window.addEventListener('keydown', function (event) {
    var topC = topModalContainer();
    if (!topC) return;
    if (event.key === 'Escape') return; // 交给下方 Escape 处理最上层弹窗
    if (event.key === 'Tab') {
      var nodes = topC.querySelectorAll ? topC.querySelectorAll('button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])') : [];
      var items = [];
      for (var fi = 0; fi < nodes.length; fi++) {
        var n = nodes[fi];
        if (n && (typeof n.getClientRects !== 'function' || n.getClientRects().length > 0)) items.push(n);
      }
      if (!items.length) { event.preventDefault(); return; }
      var firstF = items[0], lastF = items[items.length - 1], curF = document.activeElement;
      if (!insideContainer(topC, curF)) { event.preventDefault(); (event.shiftKey ? lastF : firstF).focus(); return; }
      if (!event.shiftKey && curF === lastF) { event.preventDefault(); firstF.focus(); }
      else if (event.shiftKey && curF === firstF) { event.preventDefault(); lastF.focus(); }
      return;
    }
    if (!insideContainer(topC, event.target)) { event.preventDefault(); event.stopImmediatePropagation(); }
  }, true);

  // ------------------------------------------------------------------ 启动
  view = document.getElementById('view');
  toastHost = document.getElementById('toastHost');
  modalHost = document.getElementById('modalHost');
  migrateLegacyDemo();
  (function () {
    var t0 = new Date();
    state.calYear = t0.getFullYear();
    state.calMonth = t0.getMonth() + 1;
    state.calDay = dateKey(t0);
  })();
  render();
})();
