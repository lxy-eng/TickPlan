# TickPlan 品牌标志

![TickPlan 品牌标志展示](tickplan-logo-preview.png)

> 一眼认出的学习计划表：钴蓝底上，一张翘起折角的纸页计划表；琥珀表头压住两枚墨色装订环，一枚钴蓝对勾干脆落下。

## 设计理念

| 元素 | 含义 |
| --- | --- |
| 纸页计划表 | 日历 / 日程本的整体轮廓，第一眼就说明「这是排计划的东西」 |
| 两枚墨色装订环 + 琥珀表头 | 把纸页读成一本日程本，而不是普通文档；琥珀色同时是产品里的「正在做 / 重点」标记 |
| 钴蓝对勾 | TickPlan 的「Tick」——计划不是摆设，是要被一项项勾掉的；对勾与底色同色，让图标在小尺寸下仍保持整体感 |
| 右下翻页折角 | 一点编辑杂志式的纸感，说明这是一页会被翻动、被使用的计划，而不是一张静态卡片 |

图标不使用文字、渐变、阴影、圆角或细线：纸页、表头、装订环、对勾都是整块实色，缩到 16px 依然能读成「计划表 + 已勾选」。

## 文件清单

| 文件 | 规格 | 用途 |
| --- | --- | --- |
| [`tickplan-icon.svg`](tickplan-icon.svg) | 192 × 192 矢量母版 | 所有图标的唯一几何来源（与 `static/logo.svg` 相同） |
| [`tickplan-icon-1024.png`](tickplan-icon-1024.png) | 1024 × 1024 PNG | 高清位图 / 演示文稿 / 文档 |
| [`tickplan-icon-round.svg`](tickplan-icon-round.svg) | 192 × 192 矢量 | 圆形场景（头像、圆形图标） |
| [`tickplan-icon-round-1024.png`](tickplan-icon-round-1024.png) | 1024 × 1024 PNG，透明圆角 | 圆形启动图标、头像 |
| [`tickplan-logo-horizontal.svg`](tickplan-logo-horizontal.svg) / [`tickplan-logo-horizontal.png`](tickplan-logo-horizontal.png) | 592 × 192；PNG 为 3×（1776 × 576，透明底） | 浅色底上的主组合标：图标 + 衬线字标 + 副标题 |
| [`tickplan-logo-horizontal-reversed.svg`](tickplan-logo-horizontal-reversed.svg) / [`tickplan-logo-horizontal-reversed.png`](tickplan-logo-horizontal-reversed.png) | 尺寸同上，透明底 | 钴蓝 / 深色底上的反白组合标 |
| [`tickplan-logo-stacked.svg`](tickplan-logo-stacked.svg) / [`tickplan-logo-stacked.png`](tickplan-logo-stacked.png) | 433 × 338；PNG 为 3×（1299 × 1014，透明底） | 竖版组合标：封面、启动页、海报 |
| [`tickplan-logo-preview.png`](tickplan-logo-preview.png) | 1800 × 1280 | 品牌展示板（设计说明、组合、应用与缩放） |

组合标中的 `TickPlan` 字标用 Georgia 轮廓、副标题用微软雅黑轮廓转为路径，不依赖查看设备安装字体。

## 色彩

| 名称 | 色值 | 用在哪里 |
| --- | --- | --- |
| Cobalt 钴蓝 | `#2f5bea` | 图标底色、对勾、反白组合标底色 |
| Paper 燕麦纸 | `#f5f1e8` | 纸页、字标（浅色底） |
| Amber 琥珀 | `#e9a23b` | 表头；产品中的重点 / 进行中标记 |
| Ink 墨黑 | `#15171c` | 装订环、字标（浅色底） |
| Fold 折角纸色 | `#d9cfbc` | 右下折角 |
| Graphite 暖灰 | `#6f6a61` | 组合标副标题 |

## 几何规范（192 × 192 网格）

- 钴蓝底：全幅 192 × 192 方形；圆形版本以 192 为直径，图形整体内收 8% 居中，纸页四角不触圆边。
- 纸页：`x=28 y=42 w=136 h=124`，直角；折角为右下 28 × 28 直角三角形。
- 琥珀表头：`x=28 y=42 w=136 h=38`。
- 装订环：两枚 13 × 32 墨色直角矩形，`x=56 / 123, y=26`，跨过表头上沿。
- 对勾：`M54 117 L85 146 L139 90`，钴蓝描边 20，圆头圆角；最高点与表头下沿齐平。

## 使用规范

- **最小尺寸**：数字界面不小于 16px；更小的印刷场景请用单色或去掉折角的简化版。
- **留白**：图标四周至少留出母版 24/192（12.5%）的空白，不与文字、边框贴边。
- **不要**：改色、旋转、拉伸、加渐变或投影、给图标加圆角底、在计划表内再加文字或第二个对勾。
- **底色**：钴蓝底是图标的一部分；放在图片或彩色背景上时，优先用完整的钴蓝方块，不要抠掉底色。
- **组合标**：浅色底用正形横版，钴蓝 / 墨黑底用反白横版；不要在钴蓝底上直接放正形黑色字标。

## 项目内落位

- 桌面端：`app.py` 顶栏内联 SVG（`viewBox="0 0 192 192"`），`static/logo.png` 512px 作为 Streamlit `page_icon`。
- 移动端：`mobile/index.html` 顶栏内联 SVG 与 data-URI favicon。
- Android：`android/app/src/main/res/mipmap-{mdpi,hdpi,xhdpi,xxhdpi,xxxhdpi}/ic_launcher.png`（48 / 72 / 96 / 144 / 192）与 `ic_launcher_round.png`（同尺寸，圆形版本）。
- 桌面端 44px、移动端 34px 顶栏标识与启动图标共用同一几何，只做等比缩放。
