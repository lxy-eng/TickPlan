# TickPlan：AI 学习日程规划助手技术报告

> 项目性质：课程作业原型。技术栈：Python 3.13（依赖兼容 Python 3.10+）、Streamlit 1.65.0、SQLite、DeepSeek（OpenAI 兼容接口）、pytest；界面按 `design.md` 实现编辑杂志风 · 钴蓝配色（Cobalt Editorial）。除桌面 Web 应用外，另交付可离线使用的 Android APK（内置移动版）。本文测试数据与截图来自本机真实运行；AI 在线调用情况见第四节说明。

## 一、项目背景与问题分析

### 1.1 要解决的问题

大学生日常面对的不是「没有任务」，而是**任务散落且不会自己排进时间**：

- 作业、复习、课设、考试截止写在群公告、备忘录、纸质清单里，彼此之间没有优先级关系；
- 知道「这周要复习高数」，但不知道「今晚 19:00–21:30 这两个半小时到底该做哪一段」；
- 可用时间被课程切成碎片（晚自习、没课的下午、周末），任务时长却长短不一，人工排一次很费劲，计划一变就失效；
- 现有待办工具只记录「要做什么」，不回答「什么时候做、先做哪个、为什么」。

### 1.2 目标

做一个**本地运行、离线可用**的学习日程规划工具，把「任务清单」转成「可执行的时间表」：

1. 输入尽可能省力：一句话就能建任务；
2. 排程有依据：按截止时间、优先级与空闲时段切块排入日程，并给出每一块的理由；
3. AI 为主路径、可降级：接 DeepSeek 做排程、拆解与口语解析；没有 Key 或调用失败时用本地规则完成同一件事并明确标注；
4. 结果可核对：来不及排完、已过截止的任务要显式告警，不能静默丢弃；
5. 同一套产品在电脑（Streamlit）与手机（Android APK）上都能用。

### 1.3 为什么是「本地优先」而不是云端服务

课程作业场景没有服务器与账号体系，而学习计划属于个人私密数据。因此全部数据落在本机：桌面端 SQLite（`data/app.db`），移动端应用私有 `localStorage`；只有在你主动填写 DeepSeek Key 后才会发起网络请求。这同时带来两个好处：无 Key 时产品依然完整可用；演示时不依赖网络。

## 二、需求分析与功能设计

### 2.1 用户故事

- 作为学生，我想**用一句话记下任务**（「明天下午三点前交英语作文，大概 40 分钟」），不想逐项填表。
- 作为学生，我想让系统**告诉我今晚先做哪个、做多久**，并说清理由。
- 作为学生，我想**维护自己每周有空的时段**，让计划只落在我真正有空的时候。
- 作为学生，我想在**截止快到了**的时候被提醒「这项来不及排完」，而不是计划里悄悄少了它。
- 作为学生，我想在**手机上离线**看今天的安排、勾掉完成的任务。

### 2.2 功能范围

| 层级 | 功能 | 状态 |
| --- | --- | --- |
| P0 | 任务增删改查、状态流转、筛选与搜索、表单校验 | 完成 |
| P0 | 一句话建任务（AI / 本地规则解析） | 完成 |
| P0 | AI 排程 + 严格服务端校验 | 完成 |
| P0 | 规则排程（离线降级，含告警） | 完成 |
| P0 | 可支配时段管理（防重叠） | 完成 |
| P0 | 计划按天展示、今日计划、首页统计与科目分布 | 完成 |
| P0 | 空状态 / 错误状态 / 降级标注 | 完成 |
| P1 | AI 拆解大任务（桌面端，无 Key 用模板） | 完成 |
| P1 | CSV 导出（UTF-8 BOM） | 完成 |
| P1 | Android 离线 APK（含原生桥与系统栏适配） | 完成（未真机验证） |
| 不做 | 登录注册、多人协作、云同步、日历/教务对接、消息推送 | — |

### 2.3 数据表设计（SQLite）

```text
tasks(id PK, title, subject, kind, priority, minutes, deadline, status, notes, created_at, completed_at)
slots(id PK, weekday 0-6, start "HH:MM", end "HH:MM")
plans(id PK, created_at, mode 'ai'|'rule', horizon_days, summary, blocks JSON, warnings JSON)
```

- `tasks.status ∈ {todo, doing, done}`，`priority ∈ {high, medium, low}`；标记完成时写入 `completed_at`，恢复时清空。
- `slots` 是「每周可支配时段」，同星期内不允许重叠（由应用层校验）。
- `plans` 只保留最近一次计划（`save_plan` 先清空再写入），`blocks` 与 `warnings` 以 JSON 文本存储。
- 移动端用四个 `localStorage` 键（`shixi_tasks_v1` / `shixi_slots_v1` / `shixi_plan_v1` / `shixi_settings_v1`）保存同构数据。

## 三、实现原理

### 3.1 总体架构与数据流

```text
桌面端（Streamlit）        移动端（WebView，离线）
 app.py 页面                  mobile/index.html + app.js
    │ 读写                       │ 读写
 db.py (SQLite)              localStorage
    │ 调用                       │ 调用
 core.py 纯逻辑  ◄── 同一套算法 ──►  app.js 内联规则排程 / 口语解析
 ai_service.py (DeepSeek)        AndroidBridge.postJson → DeepSeek
```

- **`core.py`**：与界面、数据库无关的纯函数——任务/时段校验、紧急度、规则排程、模板拆解、口语规则解析、CSV。
- **`db.py`**：三张表与 CRUD、统计（待完成、今日到期、已过期、待完成/已完成分钟数）、科目分布、计划读写。
- **`ai_service.py`**：Prompt 构造、`_call_json`（JSON 提取、失败重试 1 次、不支持 `response_format` 时自动兼容重试）、模型输出校验、以及三个入口（排程 / 拆解 / 口语建任务）的降级逻辑。
- **`app.py`**：四个页面（首页、任务、排程、设置），页面切换用查询参数 `?page=`，所有写操作后 `st.rerun()` 并用 session 级 flash 提示结果。
- **`mobile/`**：单页应用，四个底部标签页；规则排程与规则解析用 ES5 重写为 `app.js` 内联实现，AI 请求走原生桥（失败则 `fetch`，浏览器预览时无桥也能运行规则模式）。

### 3.2 规则排程算法（离线降级）

**排序**：`紧急度 = 优先级权重 × 24 − 距截止小时数`（高 2.0 / 中 1.5 / 低 1.0）。含义：高优先级约等于提前 12 小时，中比低再提前 12 小时；距截止越近越紧急。按紧急度降序、截止时间升序、id 升序依次取任务。

**填充**：把每周时段按窗口展开到未来 `horizon_days` 天（今天只保留当前时刻之后、按 5 分钟取整）。遍历每天每个窗口，维护游标 `cursor`：

1. 在剩余任务中找第一个能放下的（`room = min(窗口剩余, 50, 任务剩余, 到截止分钟数)`，`room ≥ 10` 才可放）；
2. 若 `room ≥ 15` 则向下取整到 5 分钟；生成一个学习块（记录 task_id、起止、分钟、理由）；
3. 扣除任务剩余时长，`cursor += room`，若后面还够放一个块则再留 10 分钟休息。

**不变量**：单块 10–50 分钟；不越过任务截止；同一任务总时长不超过预计用时；块不重叠；块都在可支配时段内。

**告警**：遍历后仍有剩余的任务按三类写入 `warnings`：已过截止时间、截止前还差 N 分钟排不进去、超出排程周期未排入；若没有任何块且没有告警，则提示「没有可用时段」或「没有需要排程的任务」。

**已知边界**：贪心不保证最优（例如不能最小化逾期任务数），但规则透明、结果可解释、不会越界；用演示数据（通过 `seed.py` 导入的 16 任务 / 11 时段 / 7 天）能排出 20–30 个块并把不可行量压到 1 条以内告警。

### 3.3 AI 排程的 Prompt 与严格校验

**Prompt 设计**（`PLAN_SYSTEM_PROMPT`）：把任务（task_id、标题、科目、类型、优先级、预计分钟、截止时间）与「展开后的可支配窗口」一起作为 JSON 交给模型，硬性约束 6 条——只能用给定 task_id、块落在窗口内、单块 10–50 分钟且相邻块间休息 ≥10 分钟、不重叠、不超预计用时、尽量在截止前完成并均衡分布；输出 `{summary, notes, blocks[{task_id, date, start, end, reason}]}`，`temperature=0.2`。

**服务端校验**（`parse_plan_response`）：这是关键设计——**不信任模型输出**。逐条检查：任务存在；日期在 `[今天, 今天+horizon-1]`；起止格式为 `HH:MM` 且落在某个窗口内；时长 10–90 分钟；开始不早于当前时间 5 分钟；同一任务累计不超预计用时 +5 分钟；与已接受块不重叠；最多 80 块。不合法直接丢弃；**一条都不合法则抛 `AIResponseError` 并降级为规则排程**。合法块若未覆盖某些任务，`_plan_warnings` 会逐条列出「已排 X 分钟还差 Y 分钟」或「未被 AI 排入」。

**调用与重试**：`_call_json` 最多调用 2 次。第一次若返回无法解析为 JSON，则把截断后的原文与「只输出 JSON」的提醒追加到对话再试一次；若接口返回 400/404/422（不支持 `response_format`），则去掉该参数兼容重试；401/403 直接失败降级。日志只记录异常类型与 HTTP 状态码，不记录 Key、请求体或响应原文。

**降级链路**：无 Key → `fallback_reason=missing_key`；超时/网络/接口异常 → `api_error`；返回格式或校验失败 → `bad_response`；三种情况都回落到 `build_rule_plan`，页面以虚线边框的「当前为规则排程」横幅标注公式与原因。至多 1 次降级，不会在失败后静默重试规则之外的任何路径。

### 3.4 口语解析与任务拆解

**口语建任务（以时间段为单位，不限句式）**：AI 路径（v1.6.0 起）直接让模型按语义提取「日期、时间段、内容（标题）」——提示词明确不限定用户必须用什么句式、不要求出现「到 / 开始 / 点前」等关键词（「意思到了就算数」），只给一个时刻时由模型判断是时间段开始（按上下文或明说时长补结束时刻，没说按 60 分钟）还是截止时间点（填 deadline），拿不准优先当时间段。`TASK_TEXT_SYSTEM_PROMPT` 要求模型输出 `{"tasks":[{title, subject, kind, priority, minutes, deadline, start, end}]}`：每出现一个明确时间段（「下午2点到4点」「14:00-16:00」「晚上7-8点」「下午三点开始」「3-5点」）就输出一条，同一时间段内说了几件事合并为一条（标题用「、」连接且 ≤40 字）；同一件事跨几个时间段拆成几条；整句话没有任何时间段（只有「三点前」「周五前」这类截止时间不算）时只输出一条，多个截止取最早；只有单个钟点且明说时长（「12月25号上午10点 数据结构大作业 需要3小时」）时按截止时刻 + 明说时长处理、`start/end` 为 null（没说明时长如「周五下午2点开组会」才按该时刻起 60 分钟的时间段）。`parse_tasks_text_response` 兼容数组/单对象/`task` 包装，逐条校验（科目/类型/优先级取合法值；**有时间段时 `minutes` 强制等于 `end − start`、`deadline` 强制等于该时间段结束时刻**；无时间段时时长按 5 取整并限幅 10–480、截止非法或已过则默认明晚 22:00），随后把 `(start,end)` 相同的多条合并为一条（标题「A、B」≤40 字），跳过无效条目，最多 8 条。无 Key 时 `rule_parse_tasks_text` 先经 `split_task_segments` 按时间段切分：按 `；;。` 与逗号切从句，从句内发现多个时间段（「2-4点写高数 4-6点写英语」）再在后续时间段前切开；含时间段的从句各起一组，不含时间段的并入相邻组；整句没有任何时间段时返回整句一条。每条再调用 `rule_parse_task_text`：有时间段时 `minutes` 恒等于段长（不再受明说时长影响）、未写「X 点前」时 `deadline` 取段尾时刻；后续段省略午别（「下午2-4点…，4-6点…」）沿用上一段的下午语境（+12 小时），未写日期时沿用上一段日期；最多 8 条。
- **时间段解析**：`extract_time_range` 识别「3点到5点」「3-5点」「15:00-17:00」「下午三点开始」「周五下午2点」等写法（「三点前」识别为截止而非时间段）；只有起点（「下午3点开始复习2小时」）时未说明时长按 60 分钟估、明说时长以时长为段长；单个钟点 + 明说时长（「上午10点…需要3小时」）视为截止时刻而不是时间段；「上午10点到12点」的 12 点按正午 12:00 处理（`_range_fix` 正午修正，移动端 `rangeFix` 同）。规则草稿与 AI 响应都带 `start`/`end`（计划时间段），写入 `tasks.start/end`，草稿表单有「计划时间段（选填·开始 / 结束）」；规则排程（`build_rule_plan`）优先把指定了时间段的任务排进它自己的时段（`prefixed`），其它任务仍走普通空闲时间。AI Prompt 明确「按语义理解、不要求固定句式」，兼容 `start/end`、`time_range`、`19:00-20:00` 等写法。

- 时长：「半小时」30 分钟；「1.5小时」90 分钟；「40分钟」40 分钟；未提及 60 分钟；
- 截止：支持今天/明天/后天/大后天、今晚/今早、「周X / 星期X / 下周三」、「12月25号」、「N 天后」；钟点支持阿拉伯数字与中文数字（「三点」「十点半」「15:30」），并按上午/下午/晚上换算 24 小时；只给时段没给钟点时按 9:00 / 12:00 / 15:00 / 18:00 / 20:00 近似；
- 科目与类型：关键词表（高数/数学 → 高等数学；英语/四级/单词 → 大学英语；编程/数据结构 → 程序设计；考试/期末 → 考试冲刺 等）；
- 标题：从原句中去掉时间词、时长词与「大概/之前/要交/完成」等填充词后截断到 40 字。

**任务拆解**：`BREAKDOWN_SYSTEM_PROMPT` 要求拆成 3–5 个按顺序执行的子任务（标题 4–30 字、以动词开头、时长 10–240 且合计不超总时长）；`parse_breakdown_response` 去重、限幅、截断；无 Key 时 `template_breakdown` 按任务类型比例分配（作业 15/60/25、复习 30/45/25、预习 50/30/20、阅读 45/35/20、项目 25/50/25、考试 35/45/20），并把取整差额并入主体项，保证每项 ≥10 分钟且总和等于总时长。

### 3.5 任务日历（月历视图）

任务页只保留「月历 + 当天任务」两件事；新建表单与 AI 拆解收进日历页的「＋ 新建任务」折叠面板（`?new=1`），CSV 导出在设置页，筛选行、列表视图与独立添加页均已去掉：

- `core.build_calendar(year, month, tasks, today)` 是唯一的数据源：把任务按**截止日**分组，铺进周一起始的 7 列网格，前后补齐到整周（4–6 行）；每个单元格带 `date / day / in_month / is_today / tasks / count / minutes`，格内任务按（截止时刻、优先级、id）排序；统计只计入本月，返回 `prev / next` 供翻月链接使用。
- 桌面端用链接驱动：日期格是 `<a href="?page=tasks&ym=YYYY-MM&d=YYYY-MM-DD">`，翻月 / 今天同样是带 `ym` 参数的链接；选中日的任务在下方以卡片呈现，并复用同一套「开始 / 标记完成 / 删除」按钮。页面除日历与当天任务外不再放任何控件。
- 移动端用同一算法（`app.js` 的 `buildCalendar`，同构移植）：翻月、回到今天只重绘 `#task-view` 区域，不整页重排；格内有任务时只显示一个综合圆环（`.cal-ring`，无百分数）：弧长 = 当天任务总时长（含已完成与课程）÷ 06:00–23:00 时间轴的占比（`dayFillPct`），颜色 = 闲忙三档（与桌面同一规则），悬停 `title` 给出「档位 · 预计时长」，当天无任务不显示；下方是同样的当月任务按天列表示 `+N`。
- 新增任务入口收敛到首页一句话与日历页「＋ 新建任务」：一句话解析 → 手动填写 / 核对 → AI 拆解；手动表单仅保留标题、科目、预计分钟、截止日期、截止时间 5 个核心字段，类型 / 优先级 / 备注收进「更多选项」；保存后 `_open_page("tasks", ym=…, d=…)` 跳回日历并定位到该任务截止日（一句话含多件事时生成多条草稿、逐条核对后一起保存，定位到最早截止日）。
- **今天标识**：月历格中今天的日期数字直接用钴蓝 `#2f5bea` 加粗（`.cal-cell.is-today .cal-day{color:var(--accent);font-weight:700}`），**不再在数字下方画横线**；桌面端原 `::after` 2px 横线与移动端原 `border-bottom` 均已删除，其余日期保持墨色常规字重。
- 桌面四项导航：首页 / 日历 / 排程 / 设置；移动端底栏三项：首页 / 日历 / 排程，设置由顶栏齿轮进入。首页只显示今天：日期 + 一条固定 06:00–23:00 的时间轴（17 小时，无论有没有安排都同长；有安排按起止分钟绝对定位，无安排提示去排程；不在轴内的块贴顶端 / 底端显示）。添加任务与空闲时间不再放首页，分别在日历页「＋ 新建任务」折叠面板与排程页折叠区。

  - **首页块跟随任务**：`_today_task_blocks` / `todayTaskBlocks` 取今天到期的任务；排程里当天有块就沿用其时段，否则按截止时间倒推时长；块上两个标记——完成状态（空心圆 ○ / 实心 ✓，首页可点击切换）与重要程度（红→黄→绿圆点，CSS 50% 圆）。首页不再显示「今天」字样，只留日期。
  - **日历页只读**：月历格不显示任务数量、也不用单独的闲忙圆点与百分数，改成一个综合圆环——弧长 = 当天任务总时长（含已完成任务与课程）÷ 06:00–23:00 时间轴（1020 分钟）的占比，封顶 100%；弧线颜色映射闲忙三档（绿=闲、黄=适中 0%–50%、红=忙 >50%，闲忙占比 = 当天未完成任务预计分钟之和 ÷ 1020 分钟，已完成任务不计入）；悬停显示「档位 · 预计时长」；当天没有任务不显示圆环；下方按天分组列出当前月份全部任务（时间 · 任务内容 · 是否完成）：日期组先显示今天～当月最后一天，再显示当月第一天～昨天（过期日期组后置；整月都在今天之前 / 之后的月份按日期升序）；每个日期组内未完成且未过期的排在前，已完成或已过期的任务 / 课程（超过截止时刻；课程按已下课）只用标题划线变灰、时间变浅并移到该日期最后，不再显示「已过期 / 已完成」文字标签（已完成保留 ✓，参考首页完成态）；日历页不提供状态修改，修改只在首页；翻月只影响显示，不清除数据。
  - **排程页改名「安排学习时间」**：一句话说明「把未完成任务自动排进每周空闲时间」；按钮「生成计划 / 重新生成」。

### 3.6 移动端与 Android 壳

- **离线优先**：`mobile/app.js` 内置与桌面端同构的规则排程、口语解析、模板拆解与 CSV 生成；数据存 `localStorage`；无 Key 时全部功能不触网。
- **v1.24.0 日历日期组按今天轮转 + 去掉过期 / 完成文字标签**：桌面 `_month_task_list_html` 的日期遍历改为 `sorted(groups, key=lambda d: (0 if d >= today else 1, d))`（先今天～月末升序，再月初～昨天升序；整月在过去 / 未来时该月内自然按升序）；移除 `.task-row-flag`「已过期」可见标签及输出，`is-expired` / `is-done` 的划线变灰样式与组内排序不变，`aria-label` 仍区分已完成 / 已过期 / 未完成，已完成保留 ✓。移动端 `monthTaskListHtml` 增加 `todayKey = dateKey(now || new Date())`，按同样的二段式顺序给日期 key 排序，并移除 `task-row-flag` span；双端 CSS 删除 `.task-row-flag`。
- **v1.23.0 日历圆环改为任务时长占比、去掉百分数**：`core.completion_pct` 删除，新增 `core.day_fill_pct(minutes)`（0 → 0；非零至少 1%，向上取整，封顶 100%，按 1020 分钟时间轴），`day_load` 复用该函数返回 `(level, pct)`；桌面 `_cal_cell_html` 的弧长改用 `day_fill_pct(cell["minutes"])`（当天全部条目总时长，含已完成与课程），颜色类仍用 `cell["load_level"]`（由未完成任务时长 `pending_minutes` 判定）；去掉 `.cal-ring-pct` 折行，`title` / `aria-label` 改为「档位 · 预计 x 小时」；图例改为「圆环=当日任务时长占比 · 颜色：闲 / 适中 / 忙」。移动端同构：`completionPct` → `dayFillPct(minutes)`，`dayLoad` 复用，`calendarViewHtml` 的 `pct` 改用 `cell.minutes`、移除百分比 span 与文案；两端 CSS 删除 `.cal-ring-pct`，注释更新为「弧长=当天任务总时长占时间轴比例，颜色=闲忙」。
- **v1.22.0 日历月列表：已完成 / 已过期条目划线并后置**：桌面 `_month_task_list_html` 的日期内排序键改为「先按是否收尾（done 或未完成且 deadline < now），再按截止时刻 / id」；行类新增 `is-expired`（未完成且 `deadline < now`），与 `is-done` 共用标题划线变灰、时间变浅样式，并在标题后输出 `<span class="task-row-flag">已过期</span>`、`aria-label="已过期"`；完成行仍为 `is-done` + ✓，课程行保留 `is-course` / 课程圆标。移动端新增 `taskItemExpired(t, now)`，`monthTaskListHtml` 排序与行类同构（`task-row is-expired` / `task-row-flag`），`app.css` 与 `static/style.css` 同步 `.task-row.is-expired` / `.task-row-flag`。日期分组与月历格子逻辑不变。
- **v1.21.0 日历格子改为综合圆环**：`core.completion_pct(done, total)`（0% 未完成、100% 全部完成、进行中四舍五入且至少 1% / 至多 99%、空为 0）与移动 `completionPct` 同构；`core.build_calendar` 单元格新增 `done`；桌面 `_cal_cell_html` 用内联 SVG 圆环（`r=7.5`、`pathLength=100`、`stroke-dasharray="{pct} 100"`、`rotate(-90 10 10)` 从顶部开始）+ `.cal-ring-pct`，颜色类 `is-free / is-medium / is-busy` 继续由 `day_load` 判定；`_calendar_html` 与移动 `calendarViewHtml` 去掉 `cal-meta` 与 `.cal-load` 圆点，图例改为 `.cal-ring-dot` + 「圆环=完成占比 · 颜色：闲 / 适中 / 忙」；移动端课程「课」标记改为内联在日期旁（`.cal-day` 内），桌面仍在格子右上；悬停 `title` 为「档位 · 已完成 done/total 项 · pct%」。
- **v1.20.0 排程页课程按课程表完整显示**：桌面新增 `_plan_course_map(plan, now)`：以 `parse_datetime(plan['created_at'])` 的日期为起点、`horizon_days` 为天数（至少 1，默认 7），并扩展覆盖所有计划块实际日期，调用 `_course_axis_map(start_day, end_day)` 得到课程表在当前学期 / 周次 / 单双周下的课程块；`render_plan` 改用它。`_plan_blocks_html` 日期集合由 `set(groups) | {d for d, items in course_blocks.items() if items}` 组成，逐日合并学习块与课程块，因此无学习块但当天有课的日期也会显示课程。移动端新增 `planCourseMap(plan)`：用 `parseDT(plan.createdAt)` + `plan.horizonDays` 并扩展覆盖 `plan.blocks` 日期范围，调用 `courseOccurrencesByDate(semesterCourses(sem.id), sem.startDate, pd0, pd1)`；`planBlocksHtml(blocks, courseOcc)` 改为合并 `keys(blocks)` 与有课程的 `courseOcc` 日期，`renderPlan` 使用 `planBlocksHtml(plan.blocks || [], planCourseMap(plan))`。
- **v1.19.0 课程按任务计划同构逻辑显示**：`core.course_subject(name)` 按关键字把课程名归入任务 7 科目（英语→大学英语；程序/计算机/数据结构/网络/软件/数据库等→程序设计；高数/数学/线代/概率/离散/物理/化学→高等数学；语文/历史/思政/体育/艺术等→通识课；默认专业课）；`core.course_state_key(course)` = `date|title|start|end`。`db.get_course_states() / set_course_state(key, status, priority)` 用 `prefs['course_states']` JSON 保存课程完成状态 / 优先级（todo/doing/done、high/medium/low，非法值抛 ValueError）。`app._course_axis_blocks(items, states=None)` 输出与任务同构字段（title/subject/status/priority/course_key/is_course）；`_course_axis_map` 读取当前状态；`_day_axis_html` 对课程与任务共用状态 / 优先级圆圈、`is-done` 置灰与 `subj-N` 配色，课程只多渲染 `<span class="dt-course-mark">课</span>`，桌面的优先级链接为 `?page=home&cprio=<quote(course_key)>`；`render_home` 新增 `cprio` / `ctoggle` 查询参数处理并写回 `prefs`；删除 `.dt-block.is-course` 专用蓝底造型。`_course_calendar_items` 把课程时间轴块转成任务同构条目（`deadline=日期 下课时间`、`minutes=时长`）；`_render_calendar_view` 将 `tasks + course_items` 一并交给 `build_calendar` 与 `_month_task_list_html`，课程因此计入月历项数 / 待完成 / 已完成 / 预计时长 / 忙碌程度，列表行与任务同一排序 / 完成状态 / 统计口径；`_month_task_list_html` 去掉单独课程分组，课程行保留 `.task-row-course` 小圆标「课」与教室。移动端 `mobile/app.js`：`KEYS.courseStates='shixi_course_states_v1'`，新增 `courseSubject / courseStateKey / loadCourseStates / saveCourseState`；`courseOccurrencesByDate` 读取状态并输出 `id=courseKey`、`subject`、`status`、`priority`；`dayTimelineHtml` 对课程和任务都输出 `dt-status task-status` 按钮（课程加 `data-course="1"` / `data-title`）与 `dt-course-mark`「课」，不再区分课程色；`changePriority(id, isCourse)` 与 `task-status` 处理器写 `course_states` 并保持滚动；`calendarViewHtml` 将课程条目并入 `allTasks` 后传给 `buildCalendar` / `monthTaskListHtml`，月份统计与列表口径与任务一致（行内 `task-row-course` 小圆标 + 教室）；`planBlocksHtml` 合并的课程块同样带 subject / status / priority 与「课」提示。两端 CSS 删除 `.dt-block.is-course` / `.dt-block.is-course.tone-*` / `.task-row.is-course .task-row-*` 特殊样式，新增 `.dt-course-mark` 与 `.task-row-course` 小圆标，保留 2px 间隔和 `subj-N`。
- **v1.18.0 科目 / 课程间隔与配色区分**：桌面与移动课程表块 style 改为 `top:calc(var(--cg-row) * N + 2px);height:calc(var(--cg-row) * span - 4px)`，`.cg-block` left/right 0→2px，仍按节次行对齐但相邻节次 / 同列课程之间留出空隙；桌面 / 移动 CSS `.dt-block` 增加 `border-top:2px solid var(--paper);border-bottom:2px solid var(--paper);box-sizing:border-box`，紧邻的任务 / 课程时间轴块之间出现 2px 纸色间隔。配色：`.dt-block.is-course.tone-0…11` 复刻课程表 12 个不透明马卡龙色（tone-0 #e8efff … tone-11 #dff1f1），`.dt-block.subj-0…6` 给 7 个任务科目不同底色与左色条（高数 #eef3ff/#2f5bea、英语 #fff6e3/#c07a14、程序设计 #eaf7f0/#1f8a55、专业课 #f2edfc/#7352c7、通识课 #e7f6f8/#168a9c、考试冲刺 #fdeeec/#c9483c、其他 #f4f2ee/#6f6a61）。`app.py` 新增 `_subject_tone(subject)`（SUBJECTS 索引 0..6，未知回落最后），`_day_axis_html` 给课程块加 `tone-{_course_tone(title)}`、给带 subject 的任务块加 `subj-{_subject_tone(subject)}`；`mobile/app.js` 新增 `subjectTone(subject)`，`todayTaskBlocks` 补 `subject: t.subject`，`dayTimelineHtml` 同样输出 `tone-N` / `subj-N` 类。
- **v1.17.0 首页今日 / 日历 / 排程同步课程时间**：`core.course_occurrences_by_date(courses, semester_start, start_day, end_day)` 按 `semester_week_no` + `course_in_week` 展开 `{date: [课程副本（date/start/end/room/week_no）]}`（semester_start=None 忽略周次，仅保留实际要上的课）。桌面 `app.py` 新增 `_course_axis_blocks(items)`（is_course=True / status=course / id=0 / room）与 `_course_axis_map(start_day, end_day)`（读取当前学期课程与 start_date）；`_day_axis_html` 识别 is_course：输出 `dt-block is-course` + `dt-course-mark`（「课」圆标），不渲染任务勾选 / 优先级链接，tooltip 追加「上课 · 教室」；`render_home` 今日块 = `_today_task_blocks(...) + _course_axis_map(today,today).get(today)`；`_render_calendar_view` 计算 `month_first..month_last` 的 course_map，调用 `_calendar_html(..., course_days=set(course_map))`（有课格子加 `cal-course-tag`「课」）与 `_month_task_list_html(tasks, year, month, now, course_map)`（月份日期并集、课程按 start / 任务按 start 或 deadline 合并排序，课程行 `task-row is-course` 显示「上课 · 课程名 · 教室」、时段、右侧「课」，meta 增加「N 节课」）；`_plan_blocks_html(blocks, now, course_blocks=None)` 合并当天课程块与学习块，`render_plan` 按 plan 日期范围取 `_course_axis_map` 传入。移动端 `mobile/app.js` 新增 `courseOccurrencesByDate(courses, semesterStart, startDay, endDay)`（返回 dateKey → [{date,start,end,s,e,title,room,isCourse:true,status:'course'}]）；`dayTimelineHtml` 对 `isCourse` 输出 `dt-block is-course` + `dt-course-mark`「课」并跳过 `task-status` 按钮；`renderHome` 合并今日课程；`calendarViewHtml` 计算当月 `courseOcc`，单元格添加 `cal-course-tag`，`monthTaskListHtml(tasks, year, month, now, courseOcc)` 合并任务与课程行（`task-row is-course`、「上课 · …」、仅课程日期也显示）；`planBlocksHtml(blocks, courseOcc)` 合并当天课程，`renderPlan` 按 plan 日期范围生成 `planCourseOcc`。桌面 / 移动 `style.css` / `app.css` 新增 `.dt-block.is-course`（浅蓝不透明底）、`.dt-status.dt-course-mark`、`.task-row.is-course`、`.cal-course-tag`。
- **v1.16.0 课程表按设置节次绘制 + 课程继续添加 + 区块不透明 + 编辑不跳顶**：`app._course_grid_html(courses, week_days, now, empty_text, period_times=None)` 重写为节次行网格：`period_times` 由 `render_courses` 传入 `timetable_periods(db.get_timetable())`（默认用 `core.timetable_periods()`），解析为分钟对 `periods`；时间列每节一个 `.cg-period-time`（节号 + 上下课时间），每天列放 N 个 `.cg-slot` 行格（`height:var(--cg-row)`），课程取与其时间重叠的节次索引 `[first,last]`，用 `style="top:calc(var(--cg-row) * first);height:calc(var(--cg-row) * span)" data-period-start/end` 整格覆盖，不重叠设置的课程直接省略；不再输出 06:00–23:00 的 `cg-time` 刻度与百分比定位。`static/style.css` `.cg{--cg-row:64px;min-width:0;width:100%}`，7 列流式均分 `grid-template-columns:64px repeat(7,minmax(0,1fr))`，12 色改为不透明马卡龙底色（tone-0 #e8efff、tone-1 #fdf0d6、…、tone-11 #dff1f1），`.cg-block.is-past{background:#e9e7e2}` 不透明灰。移动端 `mobile/app.js` 新增 `gridPeriodMinutes(periodTimes)`，`courseGridHtml(courses, weekDays, emptyNote, now, periodTimes)` 同样生成节次行与整格块，`renderCourses` 传入 `timetablePeriods(loadTimetable())`；`mobile/app.css` `.cg{--cg-row:72px;min-width:0;width:100%}`、头行 / 时间列 40px、不透明 12 色与灰色 `is-past`、`.cg-slot`；`courseIsPast` 继续以 `now = now || new Date()` 的当前手机时间为准（早于今天或今天 `end <= 当前时分秒` 即已上）。**继续添加课程**：桌面 `render_settings` 导入按钮从「导入当前学期」改为「添加到当前学期」，`existing=db.list_courses(target_sem["id"])` + `normalize_courses(list(existing)+list(prev_courses), timetable_periods(...))` 合并去重后写回，flash 报新增节数 / 总节数，提示可多次导入继续添加；移动端 `course-import` 原本即为合并，按钮与提示统一为「添加到当前学期」。**编辑不跳顶**：移动端新增 `renderKeepScroll()`（读取 `window.scrollY`，`render()` 后立即 + `requestAnimationFrame` + `setTimeout(0)` 恢复），在 `tt-count-dec/inc`、`timetable-regenerate`、`timetable-save` 校验失败重绘处使用；`timetable-back` / 保存成功才回课程页顶部；桌面 Streamlit 实测 `section[data-testid="stMain"]` 滚动位置在 number_input 触发 rerun 后保持不变（420→420）。
- **v1.15.0 课程与任务计划 / 排程同步**：课程页保持只展示课程；排程把当前学期课程作为固定占用。`core.py` 新增 `semester_week_no(start_date, day)`、`_busy_ranges`、`subtract_busy_intervals(start, end, busy)`、`course_busy_by_date(courses, semester_start, start_day, end_day)`（按 `course_in_week` 展开每天 `[(start_min, end_min, name)]`，semester_start=None 时忽略周次）；`task_study_target(task, study, rest, busy)` 对时间段任务先 `subtract_busy_intervals(ps, pe, busy)` 再对每个空闲区间累加 `period_study_capacity`；`build_rule_plan(..., courses=None, semester_start=None)` 用懒加载 `_busy_on(day)`：任务目标按截止日扣除课程后的容量、固定时间段任务按 `subtract_busy_intervals` 分段排、普通可支配时段也先减课程再排学习块。`ai_service.py`：`_normalize_busy_map`、`_busy_payload`、`_task_payload(task, study, rest, busy)`；`build_plan_messages(..., busy_by_date=None)` 把课程以 `courses: [{date,start,end,name}]` 写入 payload，并把 `available` 窗口按天减去课程；`PLAN_SYSTEM_PROMPT` 规则 1 / 7 与节奏说明明确 block 不得与 courses 重叠；`parse_plan_response(..., busy_by_date=None)` 拒绝与课程重叠的块、预算按截止日扣课容量；`_plan_warnings(..., busy_by_date=None)` 的 need 同口径；`ai_plan_schedule(..., courses=None, semester_start=None)` 计算 horizon 内 busy_map，传给 build / parse / warnings 以及规则降级 `build_rule_plan(..., courses=courses, semester_start=semester_start)`。桌面 `render_plan` 传入 `db.list_courses(current_sem["id"])` 与 `current_sem["start_date"]`，页面说明提示自动避开课程。移动端 `mobile/app.js` 同构新增 `busyRanges / subtractBusyIntervals / semesterWeekNo / courseBusyByDate / busyForDate`，`taskStudyTarget(t, study, rest, busy)`；`buildRulePlan(..., courses, semesterStart)` 按天扣课程排时间段与普通时段；`planPrompt` 加入课程禁排规则；`parsePlanPayload(..., busyByDate)` 遮挡课程块并扣课算预算；`planWarnings(..., busyByDate)`；`aiPlanSchedule(..., courses, semesterStart)` 生成 `busyMap`、裁剪 `available`、写 `courses`、对截止日扣课后的 target 与解析 / 告警；排程按钮传入 `semesterCourses(semPlan.id)`、`semPlan.startDate`；`renderPlan` 增加自动避开课程提示。
- **v1.14.0 课程页周次切换 + 时间表同步课程 + 七天一页流式布局**：`core.py` 新增 `COURSE_WEEK_MAX = 30`、`week_days_for(start_date, week_no)`（第一周对齐 start_date 所在周周一，week_no<1 返回空列表）、`remap_course_to_timetable(course, old_times, new_times)` 与 `remap_courses_to_timetable`（start 命中旧节次开始且 end 命中旧节次结束才更新为对应新节次的 start/end，否则保持原时间）。`db.set_timetable` 在同一连接内读取旧时间表、写入新配置，并在节次时间变化时遍历 `courses` 调用 `remap_course_to_timetable` 更新 `start/end`，所以改完「上课时间」课程时间轴立即同步；`normalize_course` 等不落库字段。桌面 `app.py`：`render_courses` 用 `st.session_state[f"course_week_pick_{semester_id}"]` 保存所选周（默认当前周），周次条由「‹ 上一周」按钮（on_click `_week_step_callback`）、`st.selectbox("选择周次", 1..week_max)`、"下一周 ›"、"回到本周"（`_week_reset_callback`）与右侧「本周是第 N 周」提示组成；`week_max = max(core.COURSE_WEEK_MAX, current_week, max(course.week_end))`；选中周用 `week_days_for` 生成 7 天日期，`filter_courses_for_week(all, selected_week)` 只显示该周课程，`_course_top_html(current, selected_week, week_days)` 在标题行追加「第 N 周 · 起止日期」；只有所选周包含今天时 `_course_grid_html` 才加 `is-today`。移动端 `mobile/app.js`：新增 `weekDaysFor`、`remapCoursesToTimetable`；`state.courseWeek`（null=当前周）与 `course-week-select` 下拉、`course-week-prev/next/today` 按钮，change 监听器处理周次选择；`renderCourses` 计算 `currentWeek`、`weekMax`、`selectedWeek`、`weekDays` 与所选周课程，标题显示周次 + 日期范围 + 本周徽标（`course-now-tag`），周条显示本周 / 所选周节数；`timetable-save` 保存前取旧/新时间表与课程，保存后若节次时间变化则用 `remapCoursesToTimetable` 重映射并 `writeStore`，toast 报告同步了几节课；学期切换 / 新建 / 编辑 / 删除时重置 `state.courseWeek=null`。**七天一页**：`static/style.css` 中 `.cg` 由 `--cg-hour:34px;min-width:640px` 改为 `--cg-hour:40px;--cg-span:17;min-width:0;width:100%`，头行 / 时间列 56→46px，区块 left/right 3→2px、padding 3/6→4/6px；`mobile/app.css` 中 `.cg` 由 `--cg-hour:28px;min-width:620px` 改为 `--cg-hour:40px;--cg-span:17;min-width:0;width:100%`，`.cg-wrap` 不再横向滚动，头行 / 时间列 42→34px，时间刻度 8px，区块标题 10px 允许换行（4 行截断）、区块 padding 3px，7 列均分宽度（390px 屏下每列约 44px），并新增 `.course-weekbar / .course-week-select / .wk-step / .wk-today / .course-weekmeta / .course-now-tag / .course-weekrange` 样式。
- **v1.13.0 时间段含休息的排程 + 可自定义上课时间表**：**排程口径**——`core.period_study_capacity(start, end, study, rest)` 在 [start,end] 内按「学习 study → 休息 rest」贪心交替（最后一段可不足 study，但至少 10 分钟；剩余时间不够「休息 + 最短一段」就停止），`core.task_study_target(task, study, rest)` 对带有效 start/end 的任务返回该容量（无时间段任务仍返回 minutes）；`build_rule_plan` 的 `total` 改用它；`ai_service._task_payload(task, study, rest)` 对时间段任务把 `minutes` 设为整段长度（含休息）并新增 `target_study_minutes` 与 `period_includes_rest`；`PLAN_SYSTEM_PROMPT` 与 `build_plan_messages` 的节奏说明明确时间段含休息、学习块之和不超过 `target_study_minutes`、同任务相邻块至少间隔 rest；`parse_plan_response` 对时间段任务改为只允许落在自己截止日期的 start–end 内（不再借用普通可支配时段）、单块 ≤ 学习时长、总学习时长预算为 `task_study_target(...)+5`、同一任务相邻块间隔至少 rest 分钟；`_plan_warnings(..., study_minutes, rest_minutes)` 的 `need` 也改用容量（不再拿 minutes 当学习总量）。移动端 `periodStudyCapacity / taskStudyTarget / planPrompt / buildRulePlan / parsePlanPayload / planWarnings / aiPlanSchedule` 同构修改。**时间表**——`core.py` 新增 `TIMETABLE_SECTIONS`（上午 / 下午 / 晚上）、`default_timetable()`（默认 45 分钟上课 / 10 分钟休息，4/4/4 节并保留原 12 节时间）、`timetable_generate(start,count,class_min,break_min)`、`resize_timetable_section()`、`regenerate_timetable()`、`normalize_timetable()`、`validate_timetable()`（名称 1–24 字、上课 10–180 / 休息 0–60 分钟、每节 end > start、节次依次不重叠、每段 0–12 节且总数 ≤ 24）、`timetable_periods()`；`db.get_timetable() / set_timetable()` 以 `prefs['timetable']` JSON 持久化（清空任务数据保留）。**课程解析**——`_period_range / normalize_course / normalize_courses / rule_parse_courses` 新增可选 `period_times`；`ai_service.build_course_prompt(period_times)` 把用户时间表追加进课程解析 system prompt（含「必须使用 / 不要使用默认时间 / 页面自带作息优先」），`parse_courses_response / ai_extract_courses` 传递 `period_times`，规则兜底和无 Key 路径同样使用。**界面**——桌面端 `app.py` 在课程页标题右侧新增「上课时间」按钮，点击设置 `st.session_state['timetable_edit']` 后在 `render_courses()` 内渲染 `_render_timetable_settings()`（不新增路由）：时间表名称、上课 / 休息时长 number_input、`按时长重排节次`、上午 / 下午 / 晚上三张卡片（节数 number_input 自带 −/＋，改动即调用 `resize_timetable_section` 并升 nonce 重绘）、每节 `st.time_input` 起止时间、`保存时间表 / 取消 / 返回课程表`，用 `validate_timetable` 报错，成功后 `db.set_timetable` 并回课程表；`static/style.css` 增加 `.tt-*` 布局并沿用直角无阴影卡片。移动端 `mobile/app.js` 新增 `TIMETABLE_SECTIONS / defaultTimetable / timetableGenerate / resizeTimetableSection / normalizeTimetable / validateTimetable / regenerateTimetable / timetablePeriods / loadTimetable / saveTimetable / coursePrompt`，`KEYS.timetable='shixi_timetable_v1'`；`renderCourses` 顶部新增「上课时间」按钮，`state.courseTimetableOpen` 为真时 `render()` 渲染 `renderTimetableSettings()` 课程内子视图（`tt-card`、三段节数 stepper −/＋、每节 `input[type=time]`、按当前时长重排、保存 / 取消 / 返回，`syncTimetableDraftFromDom` 在节数 / 重排 / 保存前同步输入值），`mobile/app.css` 增加 `.tt-*` 与 `.course-head-actions`；`periodRange(data, periodTimes) / normalizeCourse / normalizeCourses / ruleParseCourses / parseCourseList / extractCoursesFromText / `loadCourses / saveCourses` 均接入用户时间表，AI 课程提取改走 `coursePrompt(periodTimes)`。
- **v1.12.0 课程页改版（学期管理悬浮层 + 当前星期 + 已上置灰 + 12 色）**：`core.py` 新增 `COURSE_TONE_COUNT = 12`、`course_tone(name)`（`h = (h * 31 + ord(ch)) & 0xFFFFFFFF` 后 `% 12`，同名同色、纯渲染分配、不落库）与 `course_is_past(course, week_days=None, now=None)`（课程日期早于今天，或今天上课且 `end <= 当前时刻` 即已上；无 `week_days` 时按本周一推算）。桌面端 `app.py`：`_course_grid_html(courses, week_days, now)` 给当前星期列 / 列头加 `is-today` 与「今天」徽标、已上区块加 `is-past`；`_course_top_html` 只输出标题与「学期名称 · 第 X 周」一行；`render_courses` 删除页顶的学期下拉、切换 / 删除按钮与新建 / 编辑折叠表单，只在标题行右侧保留 `st.button("学期管理", key="course_semester_manage")`，点击时调用 `st.dialog("学期管理", width="small")(_semester_dialog)(today)`——`_semester_dialog` 内完成切换、新建（`semester_new_form`，清空重置）、编辑当前学期（`semester_edit_form_<id>`，`clear_on_submit=True`）与删除当前学期（`semester_delete_confirm` + `st.rerun(scope="fragment")` 二次确认）；不新增 `PAGES` 路由，成功后 `st.rerun()` 关闭弹层并留在 `?page=courses`，`static/style.css` 将 `section[role="dialog"]` 设为直角、1px 墨线、无阴影、衬线标题。移动端 `mobile/app.js`：新增 `courseTone(name)`（`(h * 31 + charCodeAt(i)) >>> 0` 后 `% 12`）、`courseIsPast(c, weekDays, now)`、`scrollCourseToday()`（按列与滚动容器 `getBoundingClientRect` 居中当前星期列）；`courseGridHtml(courses, weekDays, emptyNote, now)` 输出 `is-today` / `cg-today-tag` / `is-past`；`renderCourses` 顶部只留标题、学期周次行与「学期管理」按钮，点击 `semester-open` 调 `openSemesterModal(false)` 用现有 `openModal`（fixed 底部浮层 `role="dialog"`）渲染切换 / 新建 / 编辑当前学期 / 删除四个区块，删除经 `openSemesterModal(true)` 二次确认（取消回到管理浮层），提交成功后 `closeModal()` 并 `render()` 回课程页原位；移除 `showSemesterForm`、`semester-new-toggle` 与旧内联表单；`mobile/app.css` 新增当前星期列（浅钴蓝底 + 两侧钴蓝竖条 + 列头加粗/下划线与「今天」徽标）、`.cg-block.is-past` 统一灰色样式与 12 个 `.cg-block.tone-0`…`.tone-11` 色槽（桌面与移动端同一套 12 色）。
- **v1.1.0 功能对齐**：移动端补齐与桌面端一致的三项能力——AI 拆解大任务（`aiBreakdown` 调用 `/chat/completions`，`parseBreakdownResponse` 校验标题去重、时长 10–240 分钟、按 5 取整、总和不超过预算，少于 2 条即降级模板拆解，模板比例与 `core.py` 相同并模拟 Python 的银行家舍入）；测试 AI 连接（最小请求，20 秒超时上限，按 401/403、404、400/422、429 分类提示）；导出任务 CSV（与桌面端相同的 11 列、UTF-8 BOM；APK 内经 `shareText` 走系统分享面板，浏览器内用 Blob 下载）。设置页补上「超时（秒）」字段（8–60 秒），修复此前保存时超时被重置为 25 秒的问题。
- **v1.4.1 日历「今天」改用颜色标识**：`mobile/app.css` 的 `.cal-cell.is-today .cal-day` 去掉 `border-bottom:2px solid var(--accent)` 与 `padding-bottom:1px`，改为 `color:var(--accent);font-weight:700`；`static/style.css` 同步删除 `.cal-cell.is-today .cal-day::after` 横线并改为同一规则。
- **v1.11.3 课程抓取：登录页识别 + 支持粘贴 HTML**：`ai_service.py` 新增 `LOGIN_HINTS`、`looks_like_login_page(text)`（短文本且命中 ≥2 个登录提示或命中 1 个且 <220 字）、`LOGIN_PAGE_MESSAGE`；`ai_extract_courses` 抓网址得到登录页时直接返回失败提示不再调用 AI；粘贴文本含 HTML 标签时先 `html_to_text`（保留表格行、`<br>` 转空格、空单元格占位），规则与 AI 都走转换后文本；AI/规则无结果文案改为引导登录后复制页面文字或网页源代码。`core.py` `rule_parse_courses` 列式表头放宽到 1 列星期（首列为星期时不当作表头）。移动端 `app.js`：`LOGIN_HINTS / LOGIN_PAGE_MESSAGE / looksLikeLoginPage`，`extractCoursesFromText` 判断 `fromUrl` 且登录页 → 直接返回提示，粘贴 HTML 先 `stripHtmlToText`；新增 `htmlNodeText` 遍历 DOM 为 `<br>` 与块级元素补空格（修复 `<td>高等数学<br>教A-201</td>` 文本粘连导致漏课）。设置页输入提示改为引导登录后粘贴文字 / 网页源代码。版本号 1.11.3 / versionCode 19。
- **v1.11.0 课程多学期 + 本周课程 + 抓取移到设置页**：`core.py` 新增 `week_info(start_date, today)`（按学期第一周周一算当前周、周起止日期与 7 天日期列表；未开学 week≤0）、`course_in_week(course, week_no)`（起止周 + 单双周）、`filter_courses_for_week(courses, week_no)`；`db.py` 新增 `semesters` 表与 `courses.semester_id`（旧库 `ALTER TABLE` 补列，`_ensure_default_semester` 自动建「当前学期」并收编旧课程）、`list_semesters / get_current_semester / add_semester / update_semester / set_current_semester / delete_semester / _resolve_semester_id`，`list_courses / count_courses / replace_courses / clear_courses` 均按学期作用域（不传则当前学期），`clear_database` 同时清空学期；`app.py`：`_course_grid_html(courses, week_days, empty_text)` 表头加 `cg-date` 日期，`render_courses` 重写为学期切换 / 新建 / 编辑 / 删除 + 只显示 `filter_courses_for_week` 后的本周课程与周次信息；抓取表单（网址 / 粘贴 / AI / 规则 / 预览 / 导入当前学期 / 清空当前学期课程）整体移入 `render_settings`「课程表抓取」。移动端 `app.js`：`KEYS.semesters='shixi_semesters_v1'`、`normalizeCourse` 保留 `semesterId`、`loadSemesters / saveSemesters / currentSemester / semesterCourses / parseDateOnly / daysBetween / weekInfo / courseInWeek / coursesForWeek`、`courseGridHtml(courses, weekDays, emptyNote)`、`renderCourses` 改为学期栏 + 本周课程、`courseFetchHtml()` 移入 `renderSettings`；动作新增 `semester-new-toggle / semester-delete / confirm-semester-delete` 与表单 `semester-switch-form / semester-new-form`，`course-import / course-clear` 仅作用于当前学期；`mobile/app.css` / `static/style.css` 新增 `.cg-date`。版本号 1.11.0 / versionCode 18。
- **v1.10.0 排程节奏（学习时长 + 休息时长）可设置**：`core.py` 新增 `DEFAULT_STUDY_MINUTES=50` / `DEFAULT_REST_MINUTES=10` / `STUDY_MINUTES_RANGE=(10,120)` / `REST_MINUTES_RANGE=(0,60)` 与 `normalize_rhythm(study, rest)`；`build_rule_plan(max_block, break_min)` 在每个任务的时间段与可支配时段内按「学习 max_block → 休息 break_min」交替切分，学习结束后休息，剩余时间不足「休息 + 最短 10 分钟」时停止并告警（不再硬塞一段），返回 `study_minutes / rest_minutes`；`ai_service.build_plan_messages(..., study_minutes, rest_minutes)` 动态注入用户节奏、payload 带 `study_minutes / rest_minutes` 与任务 `start/end`；`parse_plan_response(..., study_minutes, rest_minutes)` 上限 `max(90, study)` 且允许任务计划时间段内的 block；`ai_plan_schedule(..., study_minutes, rest_minutes)` 透传到规则排程与 AI 路径，返回节奏快照；有任务带计划时间段时即使无「每周空闲时间」也可排程；`db.py` 新增 `prefs` 表与 `get_pref / set_pref / get_plan_rhythm / set_plan_rhythm`；`app.py` 设置页新增「排程节奏」数字输入（学习 / 休息）与保存按钮，排程页读取节奏并显示 `排程节奏：每学习 X 分钟 · 休息 Y 分钟`，计划横幅下注明。移动端 `app.js` 同构：`normalizeRhythm / loadPrefs / savePrefs`（`shixi_prefs_v1`）、`buildRulePlan(..., studyMin, restMin)`、`planPrompt(study, rest)`、`parsePlanPayload` 计划时间段校验、`aiPlanSchedule` 节奏透传、`renderSettings` 的「排程节奏」表单（`rhythm-form`）、`renderPlan` / `planBannerHtml` 节奏展示，计划对象快照 `studyMinutes / restMinutes`。版本号 1.10.0 / versionCode 17。
- **v1.9.1 日历页任务时间按时间段显示**：`core.py` 新增 `task_time_label(task, fallback)`（有合法开始–结束 → `HH:MM–HH:MM`，否则回落截止时刻 `HH:MM`）；桌面 `_month_task_list_html` 与移动端 `monthTaskListHtml` 改用该标签（移动端 `taskTimeLabel`）；`.task-row-time` 加宽（桌面 102px / 移动 88px）并启用 `tabular-nums`。版本号 1.9.1 / versionCode 16。
- **v1.9.0 课程表抓取与课程总览**：`core.py` 新增 `COURSE_DAY_LABELS`、`COURSE_PERIOD_TIMES`（12 节常见作息）、`course_day_number`、`normalize_course` / `normalize_courses`（校验、节次换算、单双周、去重排序）、`rule_parse_courses`（行式 + 「节次 | 周一 | 周三」列式课表离线兜底）；`ai_service.py` 新增 `COURSE_SYSTEM_PROMPT`、`_TableTextParser` / `html_to_text`（表格单元格用「 | 」保留列结构、空单元格占位）、`fetch_url_text`（http/https 校验、UA、2MB 上限、charset/GB18030 解码、中文错误）、`parse_courses_response`、`ai_extract_courses`（网址抓取或粘贴文本 → AI → 失败/无 Key 回落规则）；`db.py` 新增 `courses` 表与 `list_courses / count_courses / replace_courses / clear_courses`，`clear_database` 一并清空；`app.py` 新增 `课程` 页（`render_courses`、`_course_grid_html`、`_course_preview_html`）；移动端 `index.html` 底栏 4 tab（首页 / 日历 / 课程 / 排程），`app.js` 新增 `COURSE_PROMPT`、`normalizeCourse(s)`、`ruleParseCourses`、`parseCourseList`、`stripHtmlToText`、`getTextUrl`、`extractCoursesFromText`、`courseGridHtml`、`renderCourses` 与 `shixi_courses_v1` 存储；`MainActivity.java` 新增 `AndroidBridge.getText`（GET 网页文本，处理 charset/GB18030，回调同 `__nativeHttpResult`）；两端 `static/style.css` / `mobile/app.css` 新增 `.course-*` 与 `.cg-*`（7 星期列 × 06:00–23:00 竖轴、18 个整点刻度、课程按起止分钟绝对定位、4 种色调、窄屏横向滚动）。版本号 1.9.0 / versionCode 15。
- **v1.8.0 时间轴按密度自动拉长**：`core.py` 新增 `AXIS_BASE_HOUR_PX=30` / `AXIS_MIN_BLOCK_GAP_PX=26` / `AXIS_MAX_HOUR_PX=150` 与 `axis_hour_px(geos, base, min_gap, max)`——默认 17×base px，若相邻块起点间隔（%）折算后不足 min_gap，则按比例放大每小时高度（0.5px 取整、封顶 150px/小时）；`app._day_axis_html` 先算出所有块的 `axis_geometry`，再把 `style="--dt-hour:{hour_px}px"` 与 `data-hour-px` 写到 `.dt` 容器（`.dt-hours` / `.dt-track` 高度为 `calc(var(--dt-span) * var(--dt-hour))`，刻度与块自动等比拉伸）；移动端 `mobile/app.js` 新增同构 `axisHourPx`（默认 26、最小间距 22），`dayTimelineHtml` 先收集 placements 再计算 `--dt-hour`。块稀疏时高度与之前一致。版本号 1.8.0 / versionCode 14。
- **v1.7.0 多天日程与相对日期**：`TASK_TEXT_SYSTEM_PROMPT` / 移动端 `TASK_TEXT_PROMPT` 增加「整句话可能是一整周或多天的安排：每个时间段继承前面最近的日期与午别语境；今天 = now 当天、明天 = now + 1 天……deadline 必须输出换算后的 YYYY-MM-DD；时间段支持到 / 至 / - / – / — / ~；一天几个时间段就输出几条」；`MAX_TEXT_TASKS` 8 → 40；同时间段合并键改为 `(截止日期, start, end)`；`core.py`：`_RANGE_TOKEN_RE` 连接符补 `– — ～`，新增 `_DATE_HEADER_RE`（纯日期小标题归属后一天），省略午别的 +720 仅对同一天内「点」式写法生效（带冒号时刻不搬），`_clean_title` 保护「考前 / 要点」并清理首尾残留连接符；`mobile/app.js` 同构，且 `rangeFix` 对带冒号的 24 小时时刻不再套用「1–6 点猜下午」启发式（修复 6:30–7:10 解析失败）。pytest 59 passed；移动端实测 16 段全部识别。版本号 1.7.0 / versionCode 13。
- **v1.6.2 去掉闲忙度计算方法提示**：日历底部图例只留「闲 / 适中 / 忙」，删除 `.cal-legend-note`（移动端与桌面端 CSS 同删）；圆点 `title` / `aria-label` 由「档位 + 分钟 + 百分比」改为只显示档位；删除 `app.py` 的 `_load_tip`、移动端 `calendarViewHtml` 的 tip 拼接；`day_load` / `dayLoad` 判定逻辑不变。版本号 1.6.2 / versionCode 12。
- **v1.6.1 纯白背景**：`--paper` 由 `#f5f1e8` 改为 `#ffffff`（`mobile/app.css`、`static/style.css`），`mobile/index.html` 的 `theme-color`、`.streamlit/config.toml` 的 `backgroundColor` / `secondaryBackgroundColor`、Android `MainActivity` 状态栏 / 导航栏 / WebView 底色及 `colors.xml` 的 `base` 同步改为 `#ffffff`；Logo 图形内部纸页保留 `#f5f1e8`。版本号 1.6.1 / versionCode 11。
- **v1.6.0 AI 一句话识别不限句式**：`TASK_TEXT_SYSTEM_PROMPT` 重写为提取「日期、时间段、内容（标题）」，删除「只有单个钟点…没写『到/至/-/开始/起』时不算明确时间段」的格式条款，改为语义判断（拿不准优先当时间段）；`mobile/app.js` 的 `TASK_TEXT_PROMPT` 同文重写；校验与输出 Schema 不变（有时间段时 `minutes = end − start`、`deadline` 取段尾；无时间段按明说时长与截止词）。版本号 1.6.0 / versionCode 10。
- **v1.5.0 时间轴 06:00–23:00 与月历闲忙圆点**：`core.py` 新增 `DAY_AXIS_START=360` / `DAY_AXIS_END=1380` / `DAY_AXIS_MINUTES=1020`、`day_load(minutes) -> (level, pct)`（0 分钟 free；≤50% medium；>50% busy；百分数向上取整封顶 100%）、`axis_geometry(start, end)`（换算 06:00–23:00 轴上的 top% / height%，06:00 前 / 23:00 后的块贴顶端 / 底端并保留至少 20 分钟可见高度，跨端裁切）；`build_calendar` 的单元格新增 `pending_minutes / load_level / load_pct`，移除 `is_free`。渲染层：桌面端 `_day_axis_html` 输出 18 个刻度（06:00…23:00，`23:00` 标在轴末端下方），轨道 `17 × 30px = 510px`，块用 `top/height%` 定位，完全在 23:00 之后的块用 `bottom:0` 贴底；`_cal_cell_html` 移除「空闲」文字与 `is-free` 类，右下角加 `<span class="cal-load is-free|is-medium|is-busy">`（7×7px 圆点，`title` 说明档位 / 分钟 / 占比），`_calendar_html` 的 `.cal-foot` 附三档图例与口径。移动端 `app.js` 同构：`dayLoad` / `axisGeometry` / `dayTimelineHtml`（`--dt-span:17`、`26px` 每小时、442px 轨道）/ `buildCalendar`（`pendingMinutes / loadLevel / loadPct`）/ `calendarViewHtml`（6×6px `.cal-load`、删「空闲」文案、底部图例、只有已完成任务时显示「N 项」）；`static/style.css` 与 `mobile/app.css` 删除 `.cal-cell.is-free` / `.cal-meta.is-free`，新增 `.cal-load` 三色与 `.cal-legend`，`.dt-hours` 改为 18 行自然高度、`.dt-track` 固定 `calc(var(--dt-span) * var(--dt-hour))` 并 `align-self:flex-start`。版本号 1.5.0 / versionCode 9。
- **v1.4.0 计划表 Logo 焕新**：品牌标志从「取景框 + 光点」改为「计划表 + 对勾」，让用户一眼认出这是计划表程序。`static/logo.svg`（192 网格）由以下整块实色构成——钴蓝 `#2f5bea` 全幅底；纸色 `#f5f1e8` 纸页 `x=28 y=42 w=136 h=124`；右下 28×28 折角 `#d9cfbc`（`M136 166 164 138v28z`）；琥珀 `#e9a23b` 表头 `h=38`；两枚 13×32 墨色 `#15171c` 装订环（`x=56 / 123, y=26`）跨过表头上沿；钴蓝对勾 `M54 117 85 146 139 90`，线宽 20、圆头圆角，最高点与表头下沿齐平。无文字、无渐变、无阴影、无圆角、无细线，缩到 16px 仍能读成「日历 / 计划表 + 已勾选」。桌面端 `app.py` 与移动端 `mobile/index.html` 的顶栏改为 `viewBox="0 0 192 192"` 的内联 SVG（同一几何，44px / 34px 显示）；移动端 favicon 换成同一几何的 data-URI SVG；`static/logo.png` 改为 512px 位图供 Streamlit `page_icon` 使用；Android 五档方形图标由 1024px 主位图 LANCZOS 缩放生成，圆形图标先以 4× 超采样圆形蒙版做抗锯齿透明边、图形整体内收 8% 再缩放。另新增 [`brand/`](../brand/README.md)：`tickplan-icon.svg` / `tickplan-icon-1024.png`、圆形图标 SVG / PNG、横版 / 反白 / 竖版组合标（字体轮廓转路径，不依赖系统字体；PNG 为 3× 透明底）、1800×1280 品牌展示板与设计 / 使用规范。
- **v1.4.0 按时间段解析（移动端同构实现）**：`splitTaskSegments` / `splitInlinePeriods` / `ruleParseTasksText` 与桌面端同规则——以时间段切句、同段多件事合并、省略午别的后续时间段 +12 小时、无日期沿用上一条日期、上限 8 条；`extractTimeRange` 增加「单个钟点 + 明说时长是截止不是时间段」（`explicitDuration`）与「X点开始 + 明说时长」段长，`rangeFix` 修正上午 12 点；`parseTaskTextPayload` 有时间段时 `minutes = end − start`、`deadline` 归一到段尾；`parseTaskTextList` 对 `start|end` 相同的多条合并为一条（标题「A、B」≤40 字）；`TASK_TEXT_PROMPT` 同步改写为以时间段为单位。
- **v1.2.0 纯图形 Logo（v1.2.0–v1.3.2 使用）**：弃用钴蓝底「时」字文字图标，改为纯图形标志——钴蓝 `#2f5bea` 底（圆形图标为圆底）+ 纸色 `#f5f1e8` 取景方框（`M106 48H44v100h104V88`，线宽 16/192，方头端点）+ 琥珀 `#e9a23b` 光点（圆心 `(134,62)`、半径 25/192），右上角缺口恰好嵌住光点。母版 `static/logo.svg` 与 192px `static/logo.png`；Android 五档方形 / 圆形图标由 4 倍超采样绘制后 LANCZOS 缩放生成，顶栏品牌标用 48 网格内联 SVG（同一几何 ÷4），favicon 为内联 SVG。v1.4.0 起已被「计划表 + 对勾」标志替换。
- **v1.3.2 一句话添加不限字数**：移动端 `#cal-nl` 输入框移除 `maxlength="120"`；`aiParseTaskText` 删除 `if (src.length > 300) src = src.slice(0, 300)`，输出预算 `aiChat(TASK_TEXT_PROMPT, user, 1200)`；桌面端 `ai_parse_task_text` 删除 `source = source[:300]`，`max_tokens` 提到 1200。原文完整送入 AI 与本地规则解析（规则解析只做空白归一化 `_inline`）；保留 ≥2 字、单任务标题 2–40 字、`MAX_TEXT_TASKS = 8`、单任务 10–480 分钟等任务级约束。
- **v1.3.1 移除示例数据入口**：正式版界面不再提供「载入示例数据 / 重新载入示例数据」。移动端删除设置页 `reload-demo` 按钮、`reload-demo` 动作分支、`DEMO_TITLES` 与 `reloadDemoData()`（约 40 行），设置页「本机数据」只剩「导出任务 CSV」「清空本机数据」；桌面端删除设置页 `load_demo` 按钮与三列布局中的该分支，并删除 `db.load_demo_data()`。`migrateLegacyDemo()`（一次性清理旧版自动写入的演示数据）与 `seed.py` / `db.reset_database()` 保留：前者保障老用户升级，后者仅为开发 / 截图命令行工具，不进入软件界面。
- **v1.3.0 品牌更名为「TickPlan」**：全仓用户可见名称由旧品牌统一为 `TickPlan`——`mobile/index.html` 标题 / meta / 顶栏、桌面端 `app.py` 页眉与页脚及 `page_title`、`static/logo.svg` 的 `title` / `aria-label`、三处 AI Prompt 的助手身份、`MainActivity.java` 的日志 TAG / UA 后缀（`TickPlanAndroid/1.3`）/ `ClipData` 标签 / 分享主题 / `getAppInfo()`、`strings.xml` 的 `app_name`、Gradle `rootProject.name`；CSV 导出文件名统一为 `tickplan-tasks-日期.csv`（`mobile/app.js` 与 `app.py`）。图形 Logo 与 v1.2.0 完全一致；包名 `com.shixi.app`、发布签名、`localStorage` 键 `shixi_*` 与桌面 SQLite 保持不变以支持无痛覆盖升级。
- **原生桥**：`AndroidBridge.postJson(requestId, url, headersJson, body, timeoutMs)` 在线程池中发起 HTTP POST，结果通过 `window.__nativeHttpResult(requestId, payload)` 回调给 JS；另有 `copyText / shareText / toast / getInsets / getAppInfo`。
- **AI 兼容**：`aiChat` 优先 `response_format: json_object`；若返回 400/404/422 则去掉该字段重试一次；`extractJson` 从代码块或夹带文字的响应中提取首个 JSON；校验失败或超时（Promise 定时器 + 原生超时双保险）回落规则。
- **界面（参考调研）**：对照滴答清单日程视图、Structured/TimeBloc 的日时间轴、Sunsama 的容量提醒，取「时间轴 + 草稿确认」；首页与计划页每天使用固定 06:00–23:00 时间轴（v1.5.0 起；左侧 06:00…23:00 共 18 个刻度、一条贯穿 17 小时的竖线、块按起止分钟百分比定位，去掉逐条横线），无安排也保持 17 小时等比长度。其余保留钴蓝编辑杂志风：三个底部标签（首页 / 日历 / 排程）+ 顶栏设置，日历页内含一句话添加，设置页为 AI 配置 + 本机数据。
- **发布版与初始状态**：正式 APK 使用项目自有的发布密钥 `android/keystore/shixi-release.jks`（`CN=ShiXi, O=ShiXi`，v2 签名；密钥口令存放在 `android/keystore.properties`，仅用于本项目侧载分发）；`seed.js` 已从移动端移除，`localStorage` 为空即空数据启动，设置页「清空本机数据」会清空任务、时段与计划（保留 AI 配置）；v1.3.1 起设置页不再提供示例数据载入按钮，清空后保持为空（截图所需数据由验证脚本在页面加载前直接写入 `localStorage`）。移动端还带一次性迁移 `migrateLegacyDemo()`：同包名升级时移除旧版自动写入的 16 条演示任务与 11 个时段，并过滤计划中对这些任务的引用，保留用户自建数据；以 `shixi_demo_cleanup_v1` 标记保证只执行一次。桌面端同样默认 `AUTO_SEED=false`（空库启动），演示数据仅在运行 `python seed.py --reset` 时导入。
- **系统栏适配**：Activity 把状态栏、导航栏、WebView 底色都设为纸色 `#f5f1e8` 并启用深色图标；`setDecorFitsSystemWindows(false)` 后用 `setOnApplyWindowInsetsListener` 将系统栏 inset 转成 WebView 的 padding；刘海模式 `NEVER`；CSS `env(safe-area-inset-*)` 二级保险。

### 3.7 技术选型理由

- **Streamlit**：纯 Python 快速搭表单、状态与图表，适合课程周期；代价是交互受服务端 rerun 限制，因此页面用查询参数驱动、写操作后 `st.rerun()`、AI 结果落库而不是放内存。
- **SQLite**：零配置、单文件、可随项目携带；三张表足够覆盖 CRUD、统计与计划快照。
- **DeepSeek（OpenAI 兼容接口）**：价格低、中文理解好、支持 `response_format: json_object`；用官方 `openai` SDK 只需换 `base_url`/`model`，便于换服务商。
- **规则兜底而不是报错**：课程演示与离线场景都不可控，规则排程 + 显式标注比「AI 失败就空白」体验好得多，也让 AI 与规则的差异可被直接观察。
- **原生 WebView 壳**：无法在 Android 上直接跑 Streamlit 的 CPython 服务端与 WebSocket 栈，因此把移动版做成同一产品的离线 SPA，用原生桥补上 HTTP 与系统能力。
- **零依赖的移动端**：不使用框架与构建工具，一个 `app.js` 即可在 Chrome 51+ 的 WebView 上运行（全部 ES5 写法 + Promise）。

## 四、系统演示与测试

### 4.1 环境与自动化测试

| 项目 | 结果 |
| --- | --- |
| 环境 | Windows + Python 3.13 + Streamlit 1.65.0 + pandas 2.3.3 |
| `python -m pytest -q` | **95 passed**（含以时间段为单位的规则解析与 AI 同时间段合并、单个钟点 + 明说时长为截止、时间段解析与排程优先时间段、月历任务时长占比（`day_fill_pct` 边界与 `done` 统计）、日历月列表已完成 / 已过期排序与划线、闲忙档位（`day_load` 边界 0 / 1 / 510 / 511 / 1020 / 2000 分钟）、06:00–23:00 时间轴几何（`axis_geometry` 定位 / 越界贴边 / 跨端裁切）、计划时间段冲突、AI 配置 `.env` 持久化、错误分类与连接测试） |
| `node --check mobile/app.js` | 通过 |
| `Streamlit AppTest` | 四个页面（home/tasks/plan/settings）均无异常 |

测试覆盖：时间与文本工具；任务/时段校验与四舍五入；紧急度排序关系（同截止高>中>低、更近截止更紧急、远期高优先级不压过临近低优先级）；规则排程不变量（截止、不重叠、块时长、落在时段内、休息间隔、不排已完成、不可行任务告警、无时段/无任务告警、种子数据排程边界）；模板拆解总和；四种口语描述的参数化解析；CSV BOM 与中文标签；数据库种子/CRUD/筛选/统计/时段/计划/重置；`extract_json` 多种形态；`parse_plan_response` 七类非法输入与超预算/空结果/过去时间；`ai_plan_schedule` 无 Key 降级、模拟 AI 成功、模型漏排告警、模型异常降级、无任务与无时段；拆解解析与降级；口语解析默认值与降级；`_call_json` 一次重试、两次失败、400 兼容重试。

### 4.2 真实浏览器验证

| 对象 | 检查内容 | 结果 |
| --- | --- | --- |
| 桌面端 1440px（Chromium） | 四页无 console 错误；遍历全部可见元素：圆角 0 处、阴影 0 处、渐变 0 处；`scrollWidth - clientWidth = 0` | 通过 |
| 桌面端交互 | 排程页点「生成学习计划」→ 出现规则排程横幅、学习块与告警；任务页填表保存 → 出现「已添加任务」；首页显示今日 06:00–23:00 时间轴（510px） | 通过 |
| 移动端 390px（`file://`） | 三标签无 JS 报错；圆角/阴影/渐变均 0；四页横向溢出均 0 | 通过 |
| 任务日历（桌面 1440 + 移动 390） | 页面只含日历与当天任务（无筛选、无列表、无表单）；网格 35 格、本月 31 天；选日展开当天任务、翻月、回到今天全部通过 |
| 新建任务与导出（桌面 + 移动） | 一句话解析预填正确、保存后回日历并定位到截止日 12-21；桌面设置页出现「导出全部任务（CSV）」；五页审计圆角/阴影/渐变均 0、无溢出、无 console 报错 |
| 正式版空数据首启 | 桌面：清空数据库后启动，统计全为 0、显示空状态、库中仍 0 条（不自动导入演示数据）；移动：全新会话首次打开 `shixi_tasks_v1` 不存在、日历 0 圆点、设置显示「共 0 条任务 · 0 个可支配时段」；从零添加一条任务后日历出现 1 圆点，执行「清空本机数据」后归零 |
| 移动端交互 | 生成规则排程（27 块，无重叠、1 条告警）；一句话解析「明天下午三点前交英语作文，大概 40 分钟」→ 预填「交英语作文 / 大学英语 / 40 分钟 / 明天 15:00」并保存（17 条）；标记完成（3 条已完成）；筛选「已完成」3 张、搜索「高数」2 张；添加重叠时段被拒绝、添加非重叠时段成功、删除时段成功 | 通过 |
| v1.4.0 计划表 Logo 焕新 | 移动端 `file://` 390px（CDP 移动仿真）实测：视口 `innerWidth=390`、`scrollWidth=390` 无横向溢出；品牌标 `viewBox="0 0 192 192"`、渲染 34×34；favicon 为含新几何的 data-URI SVG；顶栏完整可见（品牌 / 本地状态 / 设置按钮）；桌面端顶栏 44px 以真实 `static/style.css` 渲染核对。Android 五档 10 张 `mipmap-*/ic_launcher*.png` 与新母版逐像素一致；发布版与调试版 APK 内 `res/*.png` 10/10 与源码图标一致、`assets/index.html` 含新 Logo 且旧取景框路径已移除；`brand/` 下 11 份 SVG / PNG 资产与 README 使用说明齐全，SVG 可解析、PNG 尺寸与透明通道核对通过 | 通过 |
| v1.2.0 图形 Logo（历史） | 移动端 390px 无头 Chrome 16 项断言通过：标题 / 顶栏 / meta 为新品牌、DOM 内零处旧名、顶栏 Logo 为无文字 SVG（钴蓝底 / 纸色方框 / 琥珀光点）、favicon 为内联 SVG、CSV 文件名与版本号；APK 内 10 张 `res/*.png` 全部为新图标（旧版文字图标为钴蓝底「时」字），抽检 192px 方形与圆形为取景框 + 光点图形；v1.4.0 起被新 Logo 替换 | 通过 |
| v1.3.0 品牌更名 | 移动端 390px 无头 Chrome 17 项断言通过：标题 `TickPlan · AI 学习日程助手`、顶栏品牌名与 meta 描述为 `TickPlan`、DOM 内零处「捕光」「时习」、顶栏与 favicon 为无文字图形 Logo（三色正确）；示例数据 9 条任务 / 8 个时段、规则排程 16 块、模板拆解 90 分钟 → 15/55/20 合计 90、CSV 文件名 `tickplan-tasks-2026-12-25.csv` 且为 UTF-8 BOM / 11 列 / 10 行、设置页显示 v1.3.0、存储键仍为 `shixi_*`、零横向溢出、零 JS 异常 | 通过 |
| v1.3.1 移除示例数据入口 | 移动端 390px 无头 Chrome 18 项断言通过：设置页无 `[data-action="reload-demo"]`、文本不含「示例数据」、保留「导出任务 CSV」与「清空本机数据」、显示 v1.3.1；首页 / 日历 / 排程 / 设置四页均无「示例数据」入口；注入 9 条任务 / 8 个时段后重载数据保留、规则排程 16 块、模板拆解 15/55/20 合计 90、CSV `tickplan-tasks-2026-12-25.csv`（UTF-8 BOM / 11 列 / 10 行）；品牌 / Logo / 四页零横向溢出 / 零 JS 异常；APK 内 `assets/app.js` 不含 `reload-demo` / `reloadDemoData`，SHA256 与 `mobile/app.js` 一致 | 通过 |
| v1.3.2 一句话不限字数 | 移动端 390px 无头 Chrome 7 项断言通过：`#cal-nl` 无 `maxlength`；417 字长句输入值长度 417；本地规则完整解析并保存 2 条任务（第 300 字之后的第二件事被正确拆出）；1 个字仍提示先写一句话；设置页显示 v1.3.2 且无示例数据入口；零 JS 异常。桌面端 `ai_parse_task_text` 桩测试：417 字原文完整进入模型请求（`max_tokens=1200`，尾部「高数第三章」保留），`core.rule_parse_tasks_text` 拆出 2 条 | 通过 |
| v1.4.0 按时间段解析（非任务内容） | 桌面端 `pytest` 56 passed；桩脚本与移动端 390px 无头 Chrome 12 项断言通过：`明天下午2点到4点先写高数再背单词` → 1 条 120 分钟 14:00–16:00 截止 16:00；`明天下午2-4点写高数，4-6点写英语` → 2 条 14:00–16:00 / 16:00–18:00（省略午别继承下午）；`明天下午3点半到5点写高数和背单词，晚上7点到8点写高数，8点到9点背英语` → 3 条 90/60/60；`明天下午三点前交英语作文，大概40分钟，还有周五前复习高数第三章1.5小时` → 1 条无 start 截止 15:00；`明天交英语作文，后天交高数作业` → 1 条；时间段内明说「大概30分钟」仍 120 分钟；`明天下午3点开始复习高数2小时` → 120 分钟 15:00–17:00；`12月28号上午10点 数据结构大作业 需要3小时` → 180 分钟、无时间段、截止 10:00；`周五下午2点开组会` → 60 分钟 14:00–15:00；8 个时间段上限 8 条；AI 路径模拟返回同一时间段两条 → 合并为「写高数、背单词」120 分钟截止 16:00，Prompt 含「以『时间段』为单位」「不按任务内容拆分」「只输出一条任务」「单个钟点」，请求含原文且 `max_tokens=1200`；设置页显示 v1.4.0；零 JS 异常 | 通过 |
| v1.4.1 日历「今天」颜色标识 | 移动端 390px 无头 Chrome（CDP 移动仿真，注入当月 4 条任务后切到日历页）：`.cal-cell.is-today .cal-day` 计算样式 `color: rgb(47, 91, 234)`、`font-weight: 700`、`border-bottom: 0px none`、`::after` 为 `none`，非今天日期仍为 `rgb(21, 23, 28)` / `400`；`scrollWidth=390` 无横向溢出、零 JS 异常，截图核对 25 日为钴蓝加粗且下方无横线。桌面端以真实 `static/style.css` + `_cal_cell_html` 同构标记在 1440px 渲染：今天 25 日为钴蓝加粗、`border-bottom: 0px`、`::after: none`，日期数字高度与其余日期一致（19.19px，无额外行高） | 通过 |
| v1.5.0 时间轴 06:00–23:00 + 月历闲忙圆点 | 移动端 390px 无头 Chrome（CDP 移动仿真，注入当月任务）：`.dt-hour` 18 个刻度 `06:00…23:00`、`.dt-track` 高 442px、刻度列 468px；首页块 14:00–16:00 顶 47.06% / 高 52px、19:00–20:00 顶 76.47%；排程页块 07:30 → 39px、22:00 → 416px、23:10 越界块 `bottom:0` 贴底（底边 442、高 20px）；月历 12-25（待完成 120 分钟 = 12%）黄 `rgb(224,160,32)`、12-26（300 分钟 = 30%）黄、12-27（600 分钟 = 59%）红 `rgb(217,72,59)`、12-20（700 分钟 = 69%）红、12-28（仅已完成 60 分钟）绿 `rgb(34,163,90)` 且文字「1 项」、12-29（无任务）绿且无项数文字；圆点 6×6、`border-radius:50%`、距右 5px / 距下 6px、`.cal-cell` 为 relative；31 个本月格各一枚、非本月格 0 枚；`.cal` 文本不含「空闲」、格子背景 `rgba(0,0,0,0)`；图例仅含 闲 / 适中 / 忙；`scrollWidth=390`、零 JS 异常。桌面端以真实 `static/style.css` + `_day_axis_html` / `_calendar_html` 输出在 1440px 渲染：轨道 510px、刻度列 540px、18 个刻度；块 05:00 越界贴顶（0–26px）、07:30 → 45px、14:00 → 240px、22:00 → 480px、23:10 越界块 482–510px；圆点 7×7、`border-radius:50%`、距右 9px；`.cal` 不含「空闲」、格子透明、无横向溢出 | 通过 |
| v1.6.0 AI 一句话识别不限句式 | `TASK_TEXT_SYSTEM_PROMPT` 与移动端 `TASK_TEXT_PROMPT` 同文：含「日期、时间段、内容」「不要限定用户必须用什么句式」「不要要求句子里出现某些关键词」「意思到了就算数」，已无「单个钟点」格式条款；`pytest` 58 passed；`node --check mobile/app.js` 通过；APK 内 `assets/app.js` 含同文提示词与 `var VERSION = '1.6.0'`（SHA256 与 `mobile/app.js` 一致） | 通过 |
| v1.6.0 AI 一句话识别不限句式 | `TASK_TEXT_SYSTEM_PROMPT` 与移动端 `TASK_TEXT_PROMPT` 同文：含「日期、时间段、内容」「不要限定用户必须用什么句式」「不要要求句子里出现某些关键词」「意思到了就算数」，已无「单个钟点」格式条款；`pytest` 58 passed；`node --check mobile/app.js` 通过；APK 内 `assets/app.js` 含同文提示词与 `var VERSION = '1.6.0'`（SHA256 与 `mobile/app.js` 一致） | 通过 |
| v1.7.0 多天日程一次识别 | `pytest` 76 passed（16 段样例逐条日期 / 起止 / 时长 / 标题；今天 / 明天换算；跨天同时间段不合并；24 条不截断）；移动端 390px 实测：粘贴 12-25～12-29 的 16 段计划 → 保存 16 条，首条 12-25 19:30–23:00 210 分钟「Linux第1–2章」、末条 12-29 06:30–07:10 40 分钟「软件工程框架关键词回顾」、12-28 10 条依次正确（含「Linux考前速览」「Java客观题错题和大题要点回顾」标题完整）；「今天 / 明天」→ 12-25 21:00 / 12-26 10:00 / 12-26 16:00；390px 无溢出、零 JS 异常 | 通过 |
| v1.8.0 时间轴自动拉长 | `pytest` 76 passed（`axis_hour_px` 边界）；移动端 390px 无头 Chrome：首页稀疏 2 块 `data-hour-px=26`、轨道 442px；排程页 8 块（每 25 分钟一块、20 分钟时长）`data-hour-px=53`、轨道 901px，相邻起点最小间距 22px、重叠 0 处、零 JS 异常 | 通过 |
| v1.9.0 AI 抓取课程表 + 课程总览 | `pytest` 76 passed（`tests/test_courses.py`）；移动端 390px 无头 Chrome：4 tab、mock GET 课表页 + POST AI → 4 门课预览与导入、总览 7 列 × 18 刻度 × 4 块、390 无横向溢出、离线规则 3 条、零 JS 异常；桌面端真实样式 1440px 渲染 8 门课：7 列 × 18 刻度、8 块落位 | 通过 |
| v1.9.1 日历页任务时间按时间段 | `pytest` 76 passed（`task_time_label` 与 `_month_task_list_html`）；移动端 390px：15:00–17:00 任务行显示时段、无时间段任务显示截止时刻，88px 列宽、无溢出、零 JS 异常 | 通过 |
| v1.10.0 排程节奏（学习/休息时长） | `pytest` 76 passed（`test_normalize_rhythm_and_rule_plan_splits_by_setting`、`test_db_plan_rhythm_prefs`、`test_plan_prompt_and_fallback_use_rhythm`）；移动端 390px 无头 Chrome：设置页默认 50/10 → 保存 25/5；计划页规则计划 19:30–23:00 任务（100 分钟）切 4 段 25 分钟；mock AI 请求体含 `study_minutes:25` / 任务 `start:19:30,end:23:00`、系统提示含「学习时长 25 分钟 / 休息时长 5 分钟」，AI 计划 2 段 25 分钟，横幅显示「学习 25 分钟 / 休息 5 分钟」，零 JS 异常 | 通过 |
| v1.11.0 课程多学期 + 本周课程 | `pytest` 76 passed（`test_semester_week_info_and_course_filter`、`test_db_semesters_scope_courses`、`test_course_grid_week_dates_and_empty_text`）；移动端 390px 无头 Chrome：旧课程自动迁移、新建 2026-09-07 学期切到第 16 周 → 4 门中只显示「每周课 / 双周课」、表头 `周一 12/21` 等 7 个日期、课程页无抓取输入框、设置页「课程表抓取」导入当前学期且不影响其他学期、零 JS 异常 | 通过 |
| v1.11.3 课程抓取登录页识别 + HTML 粘贴 | `pytest` 76 passed（登录页判定、mock 登录页不调 AI、粘贴 HTML 多列/单列星期规则识别）；移动端 390px：登录页 toast 提示、预览 0；粘贴 HTML → 预览 2 条；零 JS 异常 | 通过 |
| v1.24.0 日历日期组按今天轮转、无过期文字标签 | `pytest` **95 passed**：更新 `test_month_task_list_strikes_and_moves_done_and_expired_last`——12/25 19:00 查看 12 月时日期组顺序 12/25 → 12/26 → 12/31 → 12/24；11 月（整月已过）与 2027 年 1 月（整月未来）仍按日期升序；12/25 组内顺序 / 划线不变，`task-row-flag`、可见「已过期</span>」「已完成</span>」均不存在（aria-label 仍区分），✓ 保留；双端 CSS 无 `.task-row-flag`，移动源码含 `todayKey` 日期组排序。移动端 390×844 实测：日期组依次为 12/25（今天）、12/26，随后 12/4、12/5、12/11、12/12、12/18、12/19（过去组升序），过期 / 完成行仅划线变灰、无「已过期」文字；无横向溢出、截图正常。桌面同构输出日期组 12-25 / 12-26 / 12-31 / 12-24，且无 `task-row-flag` / 可见「已过期」 |
| v1.23.0 日历圆环改为任务时长占比、无百分数 | `pytest` **95 passed**：`test_day_fill_pct_and_calendar_done_count`（`day_fill_pct` 0/1/60/120/510/511/1020/2000 边界；总时长含已完成计入弧长，颜色仍按未完成判定；全部完成弧长不变而变闲）；课程同步测试更新为 120 分钟 → `stroke-dasharray="12 100"`、`title="适中 · 预计 2 小时"`、图例「圆环=当日任务时长占比」，月历 HTML 无 `cal-ring-pct` / `%` / `cal-meta` / `cal-load`；双端 CSS 无 `.cal-ring-pct`；移动源码含 `dayFillPct(minutes)` 无 `completionPct`。移动端 390×844：12/25 7 小时 20 分钟 → 44 黄 `rgb(224,160,32)`、无文字；12/26 → 16 黄；12/27 13 小时 20 分钟 → 79 红 `rgb(217,72,59)`；12/28 → 20 黄；title 无百分数；无横向溢出、截图正常。桌面 1440px 真实样式：12% 黄、6% 绿、79% 红，无百分数 |
| v1.22.0 日历月列表：已完成 / 已过期划线并后置 | `pytest` **95 passed**：新增 `test_month_task_list_strikes_and_moves_done_and_expired_last`（12/25 19:00 的日期组内进行中 / 未完成在前，已完成任务、已过期课程、已过期任务、已完成课程按时间在后并划线；行类 `task-row is-done` / `task-row is-course is-expired` / `task-row is-expired` / `task-row is-course is-done`；过期行带 `task-row-flag`「已过期」与 aria-label「已过期」；次日未过期未完成不受影响；双端 CSS `.task-row.is-expired` / `.task-row-flag` 与移动 `taskItemExpired` 排序源码断言）。移动端 390×844 实测：12/25 未完成高数 23:45 第一，随后已完成线代 ✓、高数（已过期）、过期英语（已过期）、大学语文（已过期），划线行 `text-decoration-line: line-through`、标题 `rgba(21,23,28,.4)`、时间 `rgba(21,23,28,.25)`；12/26 未完成任务与未来课程在前、已完成任务在后划线；无横向溢出、截图正常。桌面 1200px 真实 CSS + `_month_task_list_html`：顺序 / 划线 / 已过期标签 / ✓ 正确 |
| v1.21.0 日历格子改为综合圆环 | `pytest` **94 passed**：新增 `test_completion_pct_and_calendar_done_count`（`completion_pct` 0/1/3/100%、1%/99% 边界、空为 0；`build_calendar` 单元格 `done=1` 且 `load_level=medium`）；课程同步测试新增 `_calendar_html` 断言（`cal-ring is-medium`、`stroke-dasharray="33 100"`、`cal-ring-pct">33%`、`title="适中 · 已完成 1/3 项 · 33%"`，无 `cal-meta` / `cal-load` / 「项</span>」，图例「圆环=完成占比」）；桌面 / 移动 CSS 含 `.cal-ring{` / `.cal-ring-dot{` 且无 `.cal-load`；移动端源码含 `completionPct` / `cal-ring` / 课程标记内联。移动端 390×844 实测：12/25（2 完成 / 5 项）→ 40% 黄 `rgb(224,160,32)`、`stroke-dasharray="40 100"`、无 `cal-meta` / `cal-load`；12/26 → 67% 黄；12/27（0/2，未完成 800 分钟 → 忙）→ 0% 红 `rgb(217,72,59)`；12/28 → 0% 黄；「课」与日期并排不重叠、页面无横向溢出。桌面 1440px 真实 `static/style.css` + `_calendar_html`：33% 黄、100% 绿 `rgb(34,163,90)`、0% 红，格子无数量文字与闲忙点，截图核对正常 |
| v1.20.0 排程页课程按课程表完整显示 | `pytest` **93 passed**：`test_course_occurrences_and_course_sync_home_calendar_plan_views` 新增断言——`_plan_course_map({created_at:'2026-12-25 10:00:00', horizon_days:7, blocks:[...]})` 返回 `2026-12-25` 的高数；`_plan_blocks_html` 同时含 `12月25日`（仅课程）与 `12月26日`（学习块），输出 08:00–09:40 与 10:00–10:50；源码断言 `render_plan` 使用 `_plan_course_map(plan, now)`。移动端 390×844 实测：排程页 12/25 今天显示高数 08:00–09:40、大学语文 19:00–20:40（无学习块也显示），12/26 显示离散数学 09:00–10:40 与复习线代 08:00–08:50 / 10:40–11:30 / 11:40–12:00；课程块 `subj-N` +「课」提示；源码含 `planCourseMap` 与课程日期并集逻辑 | 通过 |
| v1.19.0 课程按任务计划逻辑显示 | `pytest` **93 passed**：新增 `test_course_state_storage_matches_task_logic`（`set_course_state / get_course_states` 读写、非法 status / 空 key 抛错、`course_subject` 映射）；更新 `test_course_occurrences_and_course_sync_home_calendar_plan_views`：`_course_axis_blocks` 带 subject=高等数学 / status=todo / priority=medium / course_key；`_day_axis_html` 课程块为 `dt-block is-course subj-0`，有 `dt-course-mark`「课」与 `dt-status p-medium` 的 `cprio=` 链接，done/high 状态输出 `is-done` / `p-high` / ✓；`_month_task_list_html` 统一输出 `task-row is-course` + `task-row-course`「课」+「高数 · A-201」+ `1 项 · 1 小时 40 分钟`；`_course_calendar_items` 的 deadline 为 `2026-12-25 09:40`、minutes=100，计入 `build_calendar` 的 total_tasks=1 / pending=1 / total_minutes=100；`_plan_blocks_html` 课程块 `dt-block is-course subj-0` +「课」提示；两端 CSS 无课程专用蓝底（无 `.dt-block.is-course{` / `.dt-block.is-course.tone-`），保留 `.dt-course-mark{` / `.task-row-course{` / 2px 间隔。移动端 390×844 实测：首页高数课程块 `dt-block is-course subj-0` 底色 rgb(238,243,255)（与高数任务相同）、带状态按钮与「课」；点击圆形状态按钮后 `shixi_course_states_v1` 写入 `2026-12-25|高等数学|08:00|09:40 → {status: done, priority: medium}`，块变 `is-done` 并显示 ✓；日历列表 12/25 高数行显示「课 高等数学 · A-201 ✓」，已完成项按任务规则排在未完成之后；排程页课程离散数学 `dt-block is-course subj-0` +「课」提示，学习块与课程同源样式 | 通过 |
| v1.18.0 科目 / 课程间隔与配色区分 | `pytest` **92 passed**：网格 gap 断言改为 `top:calc(var(--cg-row) * 0 + 2px);height:calc(var(--cg-row) * 2 - 4px)`；新增断言课程时间轴含 `is-course tone-N`、英语任务块含 `subj-1`，桌面 / 移动 CSS 均含 `.dt-block.is-course.tone-0`、`.dt-block.subj-0`、`.dt-block{border-top:2px solid var(--paper);border-bottom:2px solid var(--paper)}`、`.cg-block{position:absolute;left:2px;right:2px`。移动端 390×844 实测：首页高数块 `dt-block is-course tone-3` 底色 rgb(251,231,229)，大学语文 `tone-9` 底色 rgb(252,235,223)，复习线代 `dt-block subj-0` 底色 rgb(238,243,255)，背单词 `subj-1` 底色 rgb(255,246,227)；21:30–22:30 与 22:30–22:45 两任务之间保留 2px 间隔，截图可见清晰分块；课程表课程块上下左右各收 2px，仍对齐节次行 | 通过 |
| v1.17.0 首页今日 / 日历 / 排程同步课程时间 | `pytest` **92 passed**（新增 `test_course_occurrences_and_course_sync_home_calendar_plan_views`）：`course_occurrences_by_date` 按第 16 周双周只返回高数不含单周课；`_course_axis_blocks` / `_day_axis_html` 含 `dt-block is-course`、`dt-course-mark`「课」且无 `prio=` 任务控件；`_month_task_list_html` 仅课程日期也列出 `task-row is-course`、「上课 · 高数 · A-201」、08:00–09:40、「1 节课」；`_calendar_html` 含 `cal-course-tag`；`_plan_blocks_html` 同时含课程块与学习块；桌面 render_home / _render_calendar_view / render_plan 均含 `_course_axis_map`；移动源码含 `courseOccurrencesByDate` / 三处调用 / `dt-course-mark` / 样式。移动端 390×844：首页时间轴显示高数 08:00–09:40、大学语文 19:00–20:40（is-course、无勾选）与复习线代 21:30–22:30（保留勾选）；日历 12 月 8 个 `cal-course-tag`，月列表「上课 · 高等数学 · A-201」「上课 · 离散数学 · C-203」等按天与任务穿插，12/25 显示任务 + 2 节课、12/26 只显示 1 节课；排程页 12/26 同时显示离散数学 09:00–10:40 与学习块 08:00–08:50 / 10:40–11:30 / 11:40–12:00，无重叠。桌面 1440×1100：首页高数课程块（无 `a.dt-status` 切换控件）+ 复习线代任务块；日历 8 个「课」标记 + 课程行；排程日显示离散数学 09:00–10:40 与复习线代 10:50–11:40，截图核对正常 | 通过 |
| v1.16.0 设置节次课表 + 课程继续添加 + 区块不透明 + 编辑不跳顶 | `pytest` **91 passed**（新增 `test_period_grid_scroll_keep_and_additive_course_import_sources` 并更新网格测试）：默认 12 节只画 12 行 / 84 格、无 `cg-time` 刻度与 06:00/23:00；08:00–09:40 为 `top:calc(var(--cg-row) * 0);height:calc(var(--cg-row) * 2)` 且带 data-period-start=1/end=2；06:00–07:00 课程不显示；自定义两节时间表仅 2 行且节次时间为 08:10–08:55 / 09:05–09:50；桌面 `--cg-row:64px` / 移动 `--cg-row:72px`，两端 12 色不透明背景与置灰背景断言通过。移动端 390×844：12 节 / 84 格、7 列宽 346；100 分钟课程块高 144px 且顶部 / 底部与第 1 行顶部、第 2 行底部对齐，宽 43px，alpha=1，已上课程灰 `rgb(233,231,226)`、未来课程马卡龙色；当前 22 点下周一 / 周五已上置灰、周六 / 周日保留色；时间表滚动 620 后改下午节数 +、重排仍为 620，保存后节次 08:00–08:40 / 08:50–09:30 等生效，高数仍覆盖第 1–2 节。桌面 1440×1100：12 节等行、无 06:00–23:00，整格覆盖且已上置灰，06:00 晨跑不显示；`stMain` 滚动 420 后节数 +1 仍为 420；AppTest 在已有 6 门课的学期添加线性代数后原 6 门保留、共 7 门 | 通过 |
| v1.15.0 课程与任务计划 / 排程同步 | `pytest` **90 passed**（新增 `test_course_busy_by_date_and_rule_plan_avoid_courses`、`test_ai_plan_avoids_courses_and_validates_conflicts`、`test_course_aware_scheduling_ui_sources`）：周五 20:00–21:30 有课，19:00–23:00 内 120 分钟任务规则排程为 19:00–19:50 / 21:30–22:20 / 22:30–22:50、无告警；19:00–21:00 时间段任务撞 19:30–20:00 课时只排 19:00–19:30 + 20:00–20:50 = 80 分钟（扣除课程后容量 80、原 100）；AI prompt 的 `courses` 与裁剪后 `available`、`target_study_minutes=80` 正确，重叠 block 被 parse 丢弃 / 单块抛错，无 Key 降级避课，告警「还差 50 分钟」正确。移动端 390×844：周六 09:30–10:30 有课、08:00–12:00 可排、150 分钟任务生成 08:00–08:50 / 09:00–09:30 / 10:30–11:20 / 11:30–11:50（150 分钟、无重叠、无告警），排程页提示自动避开课程；桌面真实 Streamlit 1440×1100 同场景生成同样 4 块并显示提示 | 通过 |
| v1.14.0 周次切换 + 时间表同步课程 + 七天一页 | `pytest` **87 passed**（新增 `test_week_days_for_and_course_timetable_remap`、`test_db_timetable_change_updates_existing_course_times`、`test_week_switching_and_seven_day_layout_ui_sources`）。移动端 390×844：7 列全部落在 390 内（首列 57–101、末列 324–368），`cg-wrap.scrollWidth=clientWidth=346`、`scrollWidth=390` 无横向滚动；`--cg-hour=40px`，100 分钟课程块约 66.7px；第 16 周（周五今天、3 节）→ 第 17 周（12/28–1/3、2 节、无今天、出现回到本周）→ 下拉第 18 周（3 节）→ 回到本周（高数已上、周末两节保留色）全部正确；改课时 40 分钟保存后 `shixi_courses_v1` 中高数 08:00–09:30、大学物理 09:40–11:10、计算机网络 08:00–09:30、软件工程 14:00–15:30，非节次边界的大学语文保持 09:00–10:40。桌面真实 Streamlit + Chrome 1440×1100：7 列各约 151px、总宽 1104px 无横向溢出、块高约 67px；第 16 周（12/21–12/27，周五今天）→「下一周 ›」第 17 周（12/28–1/3，仅大学物理 / 软件工程、无今天）→「回到本周」恢复第 16 周与周五高亮；AppTest：时间表设置改上课时长 40 并保存后，数据库 7 门课中高数 / 计网 08:00–09:30、大学物理 / 离散数学 09:40–11:10、软件工程 14:00–15:30，大学语文与自定义时间课不变 | 通过 |
| v1.13.0 时间段含休息排程 + 自定义上课时间表 | `pytest` **84 passed**（新增 `test_timetable_default_generate_resize_regenerate_and_validate`、`test_db_timetable_persist_and_kept_on_clear`、`test_custom_timetable_used_by_course_parsing_and_ai`、`test_ai_plan_period_includes_rest_validation_and_warnings`、`test_timetable_settings_ui_sources`；更新规则排程测试为 19:30–23:00 在 50/10 → 180 分钟、25/5 → 7×25=175 分钟、40/0 → 210 分钟且 pending=0、无告警）。桌面真实 Streamlit + Chrome 1440×1100：课程页 `?page=courses` 点击「上课时间」进入时间表设置（4 张卡片、名称 / 时长 / 三段节数 / 逐节时间，截图核对布局）；AppTest：上午 +1 → 第 5 节 11:50–12:35，改上课时长 40 并重排 → 08:00–08:40 / 08:50–09:30 / 09:40–10:20 / 10:30–11:10 / 11:20–12:00，改名「我的课表」保存成功，数据库读到 5/4/4 节、40 分钟。移动端 390×844：课程页「上课时间 / 学期管理」两按钮、`scrollWidth=390` 无溢出；时间表设置 12 行（4+4+4）可编辑无横向溢出，上午 +1 → 13 行且第 5 节 11:50–12:35，改 40 分钟重排 → 前 5 节 08:00–08:40 / 08:50–09:30 / 09:40–10:20 / 10:30–11:10 / 11:20–12:00，保存到 `shixi_timetable_v1`（名称「我的课表」）；设置页粘贴「周一 第1-2节 高等数学 教A-201 1-16周」规则解析预览为 08:00–09:30（自定义时间表生效，旧 08:00–09:40 不再出现）；排程页 25/5 节奏 + 时间段任务（12-26 19:30–23:00）生成 7 块 ×25 分钟 = 175 分钟、无告警 | 通过 |
| v1.12.0 课程页：悬浮学期管理 + 当前星期 + 已上置灰 + 12 色 | `pytest` **79 passed**（新增 `test_course_tone_palette_12_and_stable`、`test_course_grid_today_and_past_blocks`、`test_semester_management_is_overlay_not_new_page`，并更新网格断言兼容 `is-today` 类）；桌面端真实 Streamlit + Chrome 1440px：`?page=courses` 标题行右侧「学期管理」打开 `section[role="dialog"]` 悬浮层（fixed 遮罩、直角无阴影），新建并切换 / 编辑当前学期 / 删除二次确认均可用，保存后弹层自动关闭并留在课程页；16 个课程块中 12 个已上置灰、4 个周末未来课保留课程色，当前星期为周五（`data-day=5`，列头「周五 + 今天」），页面在 1000px 视口内看完；移动端 `file://` 390×844：`scrollWidth=390` 无横向溢出，当前星期列自动滚到中间（`scrollLeft=241`）、16 块 / 12 已上 / 4 未来 / 8 种色槽同时出现；「学期管理」`openModal` 底部浮层（fixed、`role=dialog`）内切换学期、编辑当前学期、新建并切换、删除取消 / 确认全部通过，关闭后仍在课程页原位 | 通过 |
| Android APK（v1.24.0） | `assembleDebug`、`assembleRelease` 成功；`apksigner verify` 通过（v2 签名；发布版证书 `CN=ShiXi, O=ShiXi`，调试版 `Android Debug`）；`aapt dump badging`：包名 `com.shixi.app`、`application-label` 为 `TickPlan`、`versionCode 34`、`versionName 1.24.0`、`sdkVersion 24`、`targetSdkVersion 35`、仅 `INTERNET` 权限；assets 仅含 `index.html / app.css / app.js` 且 SHA256 与 `mobile/` 源码一致（`app.js` 含 `openSemesterModal` / `courseTone` / `courseIsPast` / `scrollCourseToday` 与 `var VERSION = '1.20.0'`、`planCourseMap` / `planBlocksHtml` 课程日期并集 / `courseSubject` / `courseStateKey` / `loadCourseStates` / `saveCourseState` / `data-course` 课程任务逻辑 / `subjectTone` / `courseOccurrencesByDate` / `courseGridHtml` 节次行 / `gridPeriodMinutes` / `renderKeepScroll` / `weekDaysFor` / `remapCoursesToTimetable` / `course-week-select` / `renderTimetableSettings` / `courseBusyByDate` / `semesterWeekNo` / `taskStudyTarget` / `periodStudyCapacity` / `shixi_timetable_v1`）；res 下 10 张图标仍为「计划表 + 对勾」源图标；`apk/checksums.txt` 两个 SHA256 与实际文件一致（发布版 `14e85b3e…7890`，调试版 `c1e1e776…0c97`） | 通过 |

### 4.3 未验证事项与已知问题

- **AI 在线路径未用真实 Key 联调**：排程、拆解、口语解析的 AI 分支仅通过「模拟返回 + 假 JSON」在测试与脚本中验证；真实模型是否严格遵守窗口与时长约束、reason 质量如何，需要配置 Key 后复测。
- **APK 未在真机或模拟器安装**：仅验证了构建产物、签名、包信息与 `file://` 下的移动端页面；系统栏/刘海/手势条的适配在代码层完成，不同 ROM 的实际表现未知。
- **排程不做进度跟踪**：不记录实际学习时长，任务进行中也不能自动重排；用户完成一部分后只能靠「重新生成计划」。
- **规则排程是贪心**：极紧的截止窗口下只保证「不越过截止、如实告警」，不保证逾期数最少。
- **无并发与权限设计**：SQLite 单文件、无登录；多人同时写入不在设计范围内。

## 五、用户反馈分析

> **当前状态：待回收。** 尚未回收 3 位同学问卷，以下为模板与流程，**不填具体评分、人数或原话**。配套文件在 `docs/user_feedback/`，回收后替换本节并同步结论。

**流程**：3 位同学（A/B/C）阅读 2 分钟试用说明 → 完成任务卡（用一句话添加一条学习任务 → 生成一次学习计划 → 看今日计划并标记一项完成 → 在排程页添加或删除一个可支配时段）→ 填写 10 题问卷（Q1 界面易用性、Q2 排程是否有帮助、Q3 排程理由是否可信、Q4 计划是否可执行、Q5 整体满意度、Q6 愿意继续使用，均为 1–5 分；Q7–Q10 开放题）。

**量表统计模板（待填）：**

| 维度 | A | B | C | 均值 | 中位数 | 极差 |
| --- | --- | --- | --- | --- | --- | --- |
| Q1 易用性 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 |
| Q2 排程有帮助 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 |
| Q3 理由可信 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 |
| Q4 计划可执行 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 |
| Q5 整体满意 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 |
| Q6 愿意继续用 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 |

**排程不合理案例表（待填）：**

| 编号 | 同学 | 模式 | 涉及任务 | 排程结果 | 问题描述 | 原因归类 | 后续动作 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C1 | 待填 | AI / 规则 | 待填 | 待填 | 待填 | 规则未覆盖 / 窗口过紧 / 时长估错 / 约束过死 / 模型误判 | 待填 |
| C2 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 |
| C3 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 |

**分析步骤**：① 核对记录表，确保没有「待填」被当成 0 分；② 计算各题均值/中位数/极差，极差 ≥2 的题回看开放题；③ 把 Q7–Q10 原话按「功能价值 / 界面文案 / 排程质量 / 计划可执行性 / 信任与隐私 / 速度与稳定」编码，2 人及以上提及标为共同反馈；④ 把排程不合理案例归因，回到第三、六节形成改进项。

## 六、不足与改进方向

1. **AI 质量没有真实样本评测**：目前只有 5 组模拟与种子数据。后续应构造 30–50 个任务集（不同截止密度、碎片窗口、超载场景），用「逾期任务数、窗口违反率、块时长合规率、人工可接受率」对比规则与 DeepSeek 不同版本/Prompt。
2. **排程目标过于单一**：规则只按紧急度贪心；AI 也只是 Prompt 约束。可引入更完整的目标，如最小化逾期数、均衡每日负载、避免同科连续超过 2 块、把碎片窗口留给短任务（贪心排序之外再加一轮局部交换优化）。
3. **没有进度与实际耗时**：建议增加「开始专注 / 结束」计时与完成百分比，用实际用时修正 `minutes` 估计，并支持「今天剩余时间不够了 → 一键滚动重排」。
4. **没有提醒**：可增加本地通知（Android Notification）与可选的到期提醒，但需处理权限与打扰频率。
5. **拆解只到「生成子任务」**：子任务不会自动继承父子关系，无法一键重排整体；应增加 `parent_id` 并支持折叠/展开与整体进度。
6. **两端数据相互独立**：v1.1.0 已在移动端补齐 AI 拆解、测试 AI 连接与 CSV 导出，功能与桌面端对齐，但两版数据仍分别存 `localStorage` 与 SQLite；下一步可提供 JSON 导入导出做手动同步。
7. **学期/周次视图缺失**：目前固定排未来 7 天；后续可加「本周网格」视图与跨周复制时段。
8. **隐私与数据安全**：Key 以明文保存在 `.env` 或 WebView `localStorage`，演示机风险可控，正式产品应使用系统密钥库或后端代理；导出 CSV 含全部备注，应提示脱敏。
9. **工程规模**：逻辑分布在桌面（Python）与移动（JS）两套实现，规则排程与口语解析存在双份维护成本；后续可用提示性测试（同一输入对比两端输出）降低漂移风险。

## 七、个人总结

这次改造最大的收获是**把「AI 功能」当作一个有契约的组件来设计**：模型输出永远只被当作候选，必须经过与规则同一套的严格校验才能进入数据库；校验失败不报错给用户，而是回落到规则并在界面上说清楚「现在是规则排程」。这样做的直接好处是——没有 Key 也能完整演示，有 Key 时又能明显看出 AI 与规则在理由、均衡度上的差异，两者都可被检验。

第二个收获是**离线优先的架构选择**：数据放本机、移动端用纯 ES5 + 原生桥、规则算法与桌面端同构，使得「不联网也能用」不是口号，而是可从测试里验证的事实（36 项测试中有 20 余项不触网）。

不足也很清楚：真实 AI 的排程质量没有被真实 Key 验证过，APK 没有真机验证，排程不考虑实际学习进度。这些是下一步最优先要补的。


### 补充：计划时间段冲突与一句话自动保存
- `find_slot_conflict(candidate, tasks, also)`：同一天、区间有交集即冲突（相邻不算）；桌面 `_save_drafts` 与草稿表单、移动 `nl-parse` 与手动保存都复用；冲突时返回「该时段已被占用：日期 起–止 与「标题」的 起–止 冲突，请换一个时间段」。
- 一句话解析改为解析后直接保存（桌面 `render_tasks` 的 `parsed` 分支、移动 `nl-parse` 回调），成功即写入并定位到最早截止日；失败不写入、提示原因并保留草稿。
- 首页状态圆圈：单一圆圈兼表完成与重要程度——颜色随 priority 变化（红=高、黄=中、绿=低，`.dt-status.p-high/.p-medium/.p-low`），未完成是空心圈、已完成是填充色 + ✓；短按切换完成（桌面 `?page=home&toggle=<id>`，移动 `data-action="task-status"`），长按 550ms 切换重要程度（移动 `pointerdown` 计时，桌面直接点 `?page=home&prio=<id>`），按 高→中→低 循环（`db.set_task_priority`）。
