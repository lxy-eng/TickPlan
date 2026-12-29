# TickPlan v1.0 技术架构说明

本文档说明 v1.0 当前系统的模块划分、数据模型、核心算法与构建测试方式。

## 1. 总体架构

项目包含两个相互独立运行、业务规则一致的形态：

- **Android 手机端（主推）**：原生 Java `WebView` 壳加载打包在 APK `assets/` 中的离线单页应用（`mobile/index.html`、`app.css`、`app.js`）。界面不依赖任何外部前端框架，状态持久化在 WebView `localStorage` 中。
- **桌面管理端（可选）**：Python + Streamlit 服务端渲染页面，数据存储于本地 SQLite（`data/app.db`），业务规则集中在 `core.py`，AI 调用封装在 `ai_service.py`。

```text
mobile/  (HTML + CSS + 原生 JS 单文件逻辑)
   │
   ├── 本地 localStorage 读写（任务、课程、学期、时间表、设置）
   ├── 本地规则引擎（口语解析、周期展开、冲突校验、课表文本解析）
   └── 网络桥 AndroidBridge.postJson ──> 原生 Java HttpURLConnection ──> OpenAI 兼容 /chat/completions
```

通过原生桥发出网络请求，避免 WebView 直接请求第三方 API 时的 CORS 限制，同时支持用户自行配置接口地址（含本地局域网 HTTP 地址，`network_security_config.xml` 允许明文 HTTP）。

## 2. Android 原生层与资源打包

- **入口类**：`android/app/src/main/java/com/shixi/app/MainActivity.java`，负责初始化 WebView、配置状态栏与页面底色（`#fffef5`）、消费系统安全区 inset 并通过 `AndroidBridge.getInsets` 暴露给前端。
- **前端资源路径**：`app/build.gradle` 中 `assets.srcDirs` 直接指向仓库根目录的 `mobile/`，保证 APK 内置 `index.html`、`app.css`、`app.js` 与源码一致。
- **返回键处理**：原生返回键优先回调前端 `window.__onAndroidBack()`——按层级依次关闭时间选择器、普通弹窗，最后才回退到首页，关闭弹窗只作用于弹窗本身。
- **图标资源**：`mipmap-*` 五档方形与圆形 `ic_launcher.png` 及 `ic_launcher_round.png` 均为当前手账便签图标；`index.html` 的 favicon 与顶栏品牌 SVG 采用同一图形语言。
- **包标识**：包名 `com.shixi.app`，应用名 `TickPlan`，`minSdk 24`，`targetSdk 35`。

## 3. 前端本地存储模型

所有键定义在 `mobile/app.js` 的 `KEYS` 常量及独立存储常量中：

| localStorage 键 | 内容结构 |
| --- | --- |
| `shixi_tasks_v1` | 任务数组：`{id, title, subject, kind, priority, minutes, deadline, status, start, end, notes, createdAt, completedAt}` |
| `shixi_courses_v1` | 课程数组：`{semesterId, name, day, start, end, room, teacher, weeks, week_start, week_end, week_parity}` |
| `shixi_semesters_v1` | 学期对象：`{currentId, list: [{id, name, startDate}]}` |
| `shixi_timetable_v1` | 上课时间表：节数、单节时长、课间时长、每节上下课时刻 `sections` |
| `shixi_study_axis_v1` | 学习时间轴显示范围：`{s: 开始分钟, e: 结束分钟}`（默认 360–1380） |
| `shixi_settings_v1` | AI 配置：`{deepseekKey, base, model, timeoutMs}` |
| `shixi_course_states_v1` | 课程本地完成状态映射 |

`normalizeCourse` / `normalizeCourses` 在读取和写入时统一字段别名（中英文教室/教师键名、数组值拼接），并对重复课程执行去重及缺失 `room`、`teacher` 字段回填。

## 4. 核心机制设计

### 4.1 任务状态色判定（`taskTimeState`）
优先级从高到低为 `done` → `expired` → `doing` → `future`：
- `done`：`status === 'done'`；
- `expired`：未完成且截止时间 `deadline` 早于当前时间，或今日任务的结束分钟 `e` 已到；
- `doing`：`status === 'doing'`，或当前时刻落在今日 `[start, end)` 区间内；
- `future`：其余未开始的未来任务。
首页 `.dt-block` 与日历列表 `.task-row` 共用该函数计算状态类名。

### 4.2 断点分段线性时间轴映射（`timelineLayout`）
为解决「局部拥挤需要拉高，但空白小时不能被整体拉长」的几何问题，时间轴采用断点（knot）映射而非整轴统一小时高度：

1. **断点集合**：取所有整点小时刻度 `AXIS_START, AXIS_START+60, ...`、结束边界 `AXIS_END` 以及所有条块的开始分钟，排序去重形成递增序列 `knots`。相邻断点构成一个像素分段 `[segStarts[i], segEnds[i]]`。
2. **基础高度**：每个分段的初始像素高度按其分钟跨度等比分配（每小时 20px）。所有时钟小时的刻度间距基础值即 20px，标签不会相互重叠。
3. **间距约束**：相邻不同的任务开始时刻（挂载点）要求映射后的像素距离 `yAt(sB) - yAt(sA)` 不小于 `36px`（条高 28px + 8px 净间隔）。
4. **差额松弛求解**：采用 Gauss-Seidel 逐约束迭代（每处理一对约束前刷新映射计算当前间距），把不足差值按各小段分钟跨度等比分配到 `[sA, sB]` 区间内的分段上，直到全部约束满足或达到最大迭代次数。算法单调收敛且不超调。
5. **坐标渲染**：小时刻度标签按 `yAt(tick)` 绝对定位并垂直居中于刻度点；条块为固定 28px 高，垂直中心 `center` 对齐挂载点位置（同一分钟开始的并列条目在渲染层做最小顺移兜底），条块 `top = center - 14`。轨道总高度取映射总长与最后一个条块底边加留白两者的最大值，保证末尾轴线终点恰好落在末刻度标签中心。

### 4.3 任务冲突检测与双模式提交
- **冲突检测**：`findTaskConflicts` / `collectNewBatchConflicts` 根据同日期时间段重叠判定（课程区间或任务区间有交集即冲突）。
- **工作副本流程**：`startConflictFlow` 深拷贝想添加/修改项（`pending`）、相关原有任务（`existing`）及课程（`courses`）到 `state.conflictFlow`。所有编辑和删除标记只作用于工作副本，点「保存调整」前不写入数据库。
- **删除标记语义**：`conflict-mark-delete` 切换条目的 `_delete` 布尔标记；`_delete` 项跳过字段与冲突校验，在提交阶段通过 `deleteIds` 集合从 `localStorage` 任务数组中过滤移除。
- **提交策略**：`mode === 'edit'` 时将保留的 `pending[0]` 写回原任务 `editId`（若被标删则删除该任务）；`mode === 'add'` 时对保留的 `pending` 逐条调用 `addTask` 入库。

### 4.4 弹窗与选择器的严格模态隔离
- **单实例弹窗原地更新**：`openModal(html, opts)` 检测到 `modalHost` 已有 `.sheet` 时只替换其内部 HTML 并保留 `scrollTop`（或 `keepScroll:false` 回顶部），复用 backdrop 与 sheet 节点以避免入场动画重播；日期选择器的月份/日期切换只更新标题与 `#pk-cal-wrap` 内部格子。
- **三层隔离**：`syncModalIsolation()` 统一计算最上层容器 `topModalContainer()`（优先级：AI 遮罩 `#aiMask` > 日期时间选择器 `#pickerHost` > 主弹窗 `#modalHost`）。打开任意层时给 `.app-shell` 设置 `inert` 和 `aria-hidden="true"` 并给 `body` 加 `modal-open` 滚动锁；二级选择器打开时给底层 `#modalHost` 也设 `inert`。
- **捕获阶段拦截**：在 `window` 捕获阶段监听指针/点击/触摸/键盘/提交事件，目标不在 `topModalContainer` 内时一律 `preventDefault` 并 `stopImmediatePropagation`；`Tab` 键循环限制在最上层容器内。遮罩本身不绑定关闭 action。
- **内部滚动保留**：弹窗底板与滚轮列保持 `touch-action: pan-y` 与 `overscroll-behavior: contain`，配合非被动 `touchmove` 监听阻止遮罩区域滚动穿透，既锁住背景又保留弹窗内滑动和滚轮拨动体验。

### 4.5 课表一屏七列布局
课表网格宽度为容器全宽（`width:100%; min-width:0`），外层 `.cg-wrap` 设置 `overflow-x:hidden`。左右固定轨道压缩至 40px（左侧节次与周次交叉格）与 20px（右侧换周箭头），7 个日期列平分剩余宽度。课程区块绝对定位在行网格上，`left:1.5–2px` 留出横向间隙，上下内边距对应 `--cg-row` 行高留出 10px 几何间隔。`--cg-row` 依据课名、教室、教师字符等效宽度及窄列每行容量保守估算，保证长文本完整换行且相邻行区块不重叠。

### 4.6 自定义日期与时间选择器
日期/时间输入框的原生弹窗由捕获阶段 `click` 监听器 `preventDefault()` 拦截。通过记录 `pointerdown` 坐标并在 `pointermove` 位移超过 10px 时标记 `moved`，确保页面滚动手势不触发选择器。时间滚轮使用 `PICKER_REPEATS` 轮重复列表配合首尾回卷实现无限循环，滚动位置按 `PICKER_ITEM_H` 吸附，每行按到中心距离应用 `rotateX`、缩放与 `blur` 景深样式。选定值写入目标输入框并同步表单暂存状态，不重建底层弹窗。

## 5. AI 接口与提示词

- **请求路径**：前端 `chatCompletionsUrl(base)` 兼容填写域名根路径或完整 `/chat/completions` 结尾地址。原生桥向目标地址发送带 `Authorization: Bearer <API Key>` 的 POST 请求。
- **桌面端**：`ai_service.py` 使用 OpenAI Python SDK 以兼容模式调用，环境变量见 `.env.example`。
- **提示词**：任务解析、大任务拆解与课程抓取提示词定义在移动端常量与 `ai_service.py` 中，要求模型返回可提取的 JSON 结构，解析失败时降级为本地规则处理。

## 6. 构建与测试

- **APK 构建**：JDK 21 + Android SDK，`cd android && ./gradlew assembleDebug assembleRelease`。正式签名通过不入库的 `android/keystore.properties` 指定。
- **测试框架**：`pytest`，结合 Python 业务单元测试、源码静态约束、Node `vm` 沙箱内前端逻辑测试，以及 ZIP 内嵌资源字节一致性检查（`tests/test_regression_actions.py` 中的 `test_apk_assets_match_source`）。
