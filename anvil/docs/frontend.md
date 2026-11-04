# 前端：Vue 3 + Element Plus

界面在 `anvil/desktop/web/`（源码）与 `anvil/desktop/static/`（构建产物，提交进仓库）。

## 为什么分两层用 Element Plus

不是"能换就全换"。**壳换库，内容不换**：

| 层 | 用什么 | 理由 |
|---|---|---|
| 壳（按钮/输入/下拉/弹窗/抽屉/树/提示条） | Element Plus | 这些是无状态的通用控件，自己写只是重复劳动。焦点陷阱、Esc、遮罩、层级管理 Element 都做完了 |
| 内容（消息正文、工具结果、思考块、Markdown） | 自定义 | 见下 |

### 内容为什么不换

**工具结果**必须保持 `white-space: pre-wrap` 的等宽纯文本。内容是 JSON / SQL / 源码 / 命令输出，一旦被组件库的排版规则接管（表格化、自动换行宽度、行高），就会错位。现在只做两处**布局**增强：`read` 的行号列、单行 JSON 的换行美化——都不改变字符。

**思考块**用原生 `<details>`。用 `el-collapse` 的话默认要维护 `activeNames` 状态，而这里只需要"默认折叠、点开看"。

**Markdown** 走 `marked` + `DOMPurify`。这是安全边界，不该被 UI 库接管。

## 提示条：两种形态，按内容量分

提示条**不在聊天流里**，而是浮在屏幕正上方（`ToastHost.vue` + `composables/useToasts.js`）。

| 内容量 | 形态 | 消失方式 |
|---|---|---|
| 短（≤ 160 字符） | 顶部 `el-alert` 横幅 | 自动（普通 4s，错误 8s） |
| 长（> 160 字符） | 居中 `el-dialog` | 手动关闭 |

**为什么短内容用横幅、长内容用弹窗**：

`el-alert` 的 `title` 是**单行**的。命令输出（`/skill` 列技能、`/subagents` 列子代理）动辄几十行，塞进 alert 会把顶栏撑到几百像素高，把下面的对话整个盖住——而且正文没法滚动，用户只能看着一个被截断的开头。

反过来，一句「未知命令」也弹窗就太重了。所以按**字符数**切分，阈值 160（单行 alert 在 560px 宽下大约放 60~70 个中文字符，160 已明显超出一行）。

**为什么长内容不自动消失**：用户还没读完就没了，比不显示更糟。

**为什么长内容只用等宽字体**：命令输出本质是**文本**（列表、诊断信息），不是散文。`pre-wrap` 保证换行保留且长行折行——截断的输出等于没有输出。正文超过 320px 就内部滚动，避免弹窗吃掉整个屏幕。

**为什么大块内容只留一条**：新的大块内容顶掉旧的。在 store 里做，而不是组件里"只显示一条"——后者会让 store 同时躺着好几条，组件得记住哪条显示过、哪条被关过，关掉一条之后下一条会自己弹出来（用户明明刚关掉又被弹一次）。

**为什么 btw 面板的提示不飘到顶部**：那是**面板自己的**上下文（「清空失败」「还没有会话」），飘到屏幕顶部会让人以为主对话出问题了。`useChat` 用 `hooks.onNote` 区分两者：主对话走 toast，btw 留在面板里。

## 消息气泡：没有头像

每条消息左边**没有**头像方块，用户消息的署名里也**没有**「你」。

以前是这么做的：左边一个 26px 的方块，里面写「你」（用户）或「A」（助手），另外用户消息的署名还写着「你」。

去掉的理由：

| 原来 | 问题 |
|---|---|
| 头像写「你」 | 用户自己的消息谁都知道是自己的 —— 再标一遍是替用户做阅读 |
| 头像写「A」 | 单个字母看不出是什么。而且助手本来就有「anvil」这个署名，同一件事说两遍 |
| 头像占位 | 每条消息左边空出 26px + 11px 间距，长对话里很显眼，而它们承载的信息量是零 |

靠**位置**区分就够了：用户的整行靠右（`row-reverse` + 右对齐气泡），助手的靠左。用户扫一眼位置就知道谁在说话。

助手保留「anvil」署名 —— 长对话里需要一眼认出哪段是模型说的，而它没有位置暗示（模型消息都是靠左的）。

## 主题：单向映射，不是两套真值

`src/styles/element-theme.css` 把 Element 的 `--el-*` 变量**指向项目自己的变量**：

```css
html.dark {
  --el-color-primary: var(--accent);      /* #5b9cf8 */
  --el-bg-color: var(--panel);            /* #171a21 */
  --el-text-color-primary: var(--text);    /* #e6e9ef */
  /* ... */
}
```

`main.css` 的 `:root` 仍是唯一真值。改颜色只改一处。

**没有用** `element-plus/theme-chalk/dark/css-vars.css` 的取值（那套是 #141414 一族），只用它建立 `html.dark` 的骨架，然后全部覆盖。否则会引进第二套灰色，还得再覆盖一遍。

深色靠 `document.documentElement.classList.add('dark')`（`main.js`）。项目只有深色主题，所以不做跟随系统判断——做了会出现"`el-*` 组件变亮、项目面板还是深色"的割裂。

## 按需引入，不全量

`vue.config.js` 用 `unplugin-vue-components` + `unplugin-auto-import`：

| | 体积（未压缩） |
|---|---|
| 全量 `index.full.min.mjs` + `index.css` | ~1.2 MB |
| 按需（实际结果） | vendor 396 KB + CSS 84 KB |

差别重要是因为**构建产物要提交进仓库**（clone 下来不装 node 也能跑），体积是实打实的仓库负担。

`AutoImport` 是必需的：`ElMessageBox` 这类函数式 API 不是组件，模板自动引入管不到。

## 七个踩过的坑

### 0. 大块内容用下标定位会串位

提示条的实现里踩过一个真实 bug：`toasts` 数组里**混着**短提示和大块内容，而「当前显示的大块内容」是用**下标**记录的。

```js
// 错的: 下标指向整个数组
const largeToast = computed(() => toasts.value[largeIndex.value])
```

大块内容只占数组的一部分，下标 0 很可能指向一条**短提示**——于是弹窗里显示的是短提示的正文。修法是按标志找：

```js
const largeToast = computed(() => toasts.value.find((t) => t.large) || null)
```

**通用教训**：记录「当前选中项」时用**稳定的标识**（id / key），不要用下标。下标会因为数组里别的元素增删而失效。

### 1. vitest 要单独配一遍插件

`vue.config.js` 的插件只作用于 **webpack 构建**，测试跑在 Vite 上，两条链路独立。不配的话模板里的 `<el-button>` 不会注册，报一屏 `Failed to resolve component`，组件不渲染，断言全部落空。

**这个坑很隐蔽：构建通过，只有测试坏。**

还有个连带问题：按需引入会注入 `import 'element-plus/theme-chalk/base.css'`，Node 直接 require `.css` 会抛 `Unknown file extension`。解法：

```js
test: { server: { deps: { inline: ['element-plus'] } } }
```

### 2. `@update:model-value="visible && $emit('close')"` 是 bug

`el-drawer` / `el-dialog` 关闭时会 emit `update:modelValue(false)`。上面那种写法在面板**本来就开着**时，对 `true` 也成立——父组件任何一次重渲染都可能收到莫名其妙的 close，面板凭空消失。

正确写法必须判断值：

```js
function onDrawerToggle(v) {
  if (v === false) emit('close')
}
```

`BtwPanel` / `ContextPanel` / `DirectoryPicker` 三处都有这个问题，测试里有反向守卫（发 `true` 不能触发 close）。

### 3. `id` 挂在 `el-scrollbar` 上会穿透到 `__view`

工作区列表一度出现**两条嵌套滚动条**，展开会话时侧栏还会抖。根因：

```html
<el-scrollbar id="ws-list">   <!-- id 落到了 .el-scrollbar__view 上 -->
```

Vue 把没声明的 attr 穿透到组件**根元素**，而 `el-scrollbar` 渲染出的根是
`.el-scrollbar__view` —— 装的是**内容**，高度等于内容自然高度。于是
`#ws-list { overflow-y: auto; flex: 1 }` 全部作用在 view 上：view 自己滚
一遍、wrap 再滚一遍，flex 又把 view 拉成 2278px 撑破侧栏。

```html
<el-scrollbar class="ws-scroll">
  <div id="ws-list">   <!-- 内容容器，不滚 -->
```

```css
.ws-scroll { flex: 1; min-height: 0; overflow: hidden; }
#ws-list { min-width: 0; }   /* 纯内容，没有 overflow / flex */
```

**通用教训**：给 Element 的容器类组件（`el-scrollbar` / `el-table` /
`el-collapse`）加 id 或 class 前，先确认它穿透到哪个元素。

### 4. 函数式 API 的样式不会被按需引入

确认弹窗曾经"渲染坏了"：能弹出、文字也在，但**没有背景色**（文字直接
压在遮罩上）、**占满 1400px 整个视口宽**、没有圆角。

按需引入插件只处理**模板里出现的标签**。`ElMessageBox` 是
`ElMessageBox.confirm(...)` 这样调的，从不出现在模板里 —— 插件把组件 JS
带进来了，CSS 没有：

```js
// main.js，必须在 element-theme.css 之前
import 'element-plus/es/components/message-box/style/css'
```

验证办法：`grep el-message-box static/css/*.css`。修复前是 **0 条**，修复后 43 条。

同类问题会出现在 `ElMessage` / `ElNotification` / `ElLoading` 上，用到时同样要显式引入。

### 5. `opacity: 0` 的按钮仍然可点

工作区的「+ 新建」和「✕ 删除」平时 `opacity: 0`，hover 才显示。但透明不等于不可点——**在标题栏空白处点一下，以为没反应，实际上删除了工作区**。浏览器实测撞到：想新建会话，弹出的是删除确认框。

```css
.ws-new, .ws-del { opacity: 0; pointer-events: none; }
.el-collapse-item__header:hover .ws-new { opacity: 1; pointer-events: auto; }
```

### 6. 一个 box 套了七个边框

界面上到处是「同一个框里出现好几条边」。最夸张的是一个会话条目：

```text
ASIDE                          侧栏右边框
└ DIV (#ws-section)            下边框
  └ el-collapse                上 + 下边框        ← Element 自带
    └ el-collapse-item__wrap   下边框            ← Element 自带
      └ .ws-sessions           左侧树线
        └ .sess.active         自己的高亮框
          └ el-tag             自己的边框        ← Element 自带
```

两个独立的原因叠在一起：

**原因一：Element 按「独立控件」设计。** 它不知道这些组件是嵌套的，每个都自带 `border`。照搬下来就变成层层套框。

**原因二：同一批规则在多个地方重复定义。** 这比第一个更隐蔽：

| 选择器 | 重复的位置 | 后果 |
|---|---|---|
| `.sess` | `main.css` + `SessionList.vue` 的 scoped | scoped 赢，改 `main.css` 不生效 |
| `.ws-sessions` | `main.css` + `WorkspaceList.vue` 的 scoped | 同上 |
| `.ctx-body` / `.ctx-note` | `main.css` 里缩进版 + 非缩进版各一份 | 改哪份都可能被另一份盖掉 |
| `.ctx-panel` | **`#ctx-panel`（id 版）和 `.ctx-panel`（class 版）** | 只删 id 版等于没删 |

最后一条踩得最惨：组件换成 `el-drawer` 后，`main.css` 里还留着居中弹窗时代的

```css
.ctx-panel { position: fixed; left: 50%; width: min(940px, 92vw); }
```

它把面板硬生生挪到了抽屉外面——抽屉 `left=980 width=520`，面板 `left=280 width=940`，一半在屏幕中间飘着，自己还画一圈 `border` + `shadow`。

**改组件结构时，同一批选择器的所有版本都要清掉。** id 版和 class 版可能同时存在。

#### 规则

> **每个视觉区块只留一层分隔线。分隔线由结构决定，不由组件决定。**

具体到本项目：

| 层 | 谁负责 | 用什么 |
|---|---|---|
| 侧栏与主区 | `#sidebar` | `border-right` |
| 侧栏内区块 | `#ws-section` | `border-bottom` |
| 工作区 → 会话的从属 | `.ws-sessions` | `border-left`（唯一一条树线） |
| 当前会话 | `.sess.active` | 背景色 + `::before` 竖线 |
| 卡片（.stat / .tool / .ctx-msg） | 自己 | `border` |
| Element 组件 | **谁都不负责** | 全部 `border: 0` |

判断标准很具体：**如果一个 border 的外侧还有另一层 border，且两者间距小于 8px，它就是多余的。**

#### 测试

jsdom 没有布局引擎，量不出「视觉上有几层边」。所以 `tests/border-structure.test.js` 守的是**结构性不变量**：

- Element 的 `.el-collapse` / `.el-input__inner` / `.el-tag` / `.el-select` 声明了 `border: 0`
- `.ws` / `.sess` 的声明块里**不出现** `border`
- `.sess.active` 用 `::before` + `background: var(--accent)` 表示选中
- `.ctx-panel` 的声明块数量为 **0**（旧的 fixed 版必须彻底消失）
- `.sess` / `.ws-sessions` 在 `main.css` 里各只有 1 处，组件 scoped 里 0 处

这里有个写测试的坑：**解析 CSS 的辅助函数必须同时支持单行块和跨行块**。`main.css` 里两种写法都有，只认跨行的解析器会漏掉 `.sess.active { ... }` 这种单行规则，于是「不该有 border」的断言看不到真实的 border 声明，测试变成假绿。

## 测试怎么改的

224 → 217。数字减少是因为 `ConfirmDialog` 的 20 个用例换成 `ElMessageBox` 的 12 个：焦点陷阱、遮罩节点、Esc 处理都是 Element 的责任，测它们等于测别人的库。

**没有降低断言强度的那部分**：

| 原来 | 现在 | 强度 |
|---|---|---|
| `.mode-switch button` 带 `on` 类 | `.el-radio-button` 带 `is-active` | 相同 |
| `.model-sel option` 有 2 个 | 展开下拉后数 `.el-select-dropdown__item` | **更强**（真验了列表内容） |
| 折叠后 `.ws-sessions` 不存在 | 折叠后 `is-active` 类消失 | 相同（`el-collapse` 保留 DOM 只改可见性） |
| 搜索框有 `.clear` 按钮 | 搜索后 `Esc` 能恢复全部会话 | **更强**（验行为不验图标） |

**退化的两处，都已说明原因**：遮罩点击和 Esc 关闭改成直接驱动 `update:modelValue`。因为 `el-drawer` 的"点遮罩关闭"依赖 `event.target === event.currentTarget`，jsdom 里 overlay 的挂载方式让这个判断不成立——写一个永远绿的假测试不如测我们真正写的那行代码。

### 结构性缺陷怎么守

上面第 3、4、5 个坑有一个共同点：**jsdom 量不出症状**。它没有布局引擎，测不了"滚动条有几条"；也不加载样式表，测不了"弹窗有没有背景色"。

所以 `tests/sidebar-scroll.test.js` 和 `tests/message-box-style.test.js` 守的是**导致问题的不变量**：id 落在哪个元素上、谁拥有 `overflow-y`、`main.js` 有没有显式引入 CSS、构建产物里有多少条 `el-message-box` 规则。这些一旦被改回去，问题必然复发。

四条都做过反向验证（把代码改回错误状态，确认测试会红）：

| 改回去 | 失败用例 |
|---|---|
| `id` 挪回 `<el-scrollbar>` | 2 |
| `#ws-list` 加回 `overflow-y: auto` | 1 |
| 删掉 message-box 的 css 引入 | 2 |
| 去掉 `pointer-events: none` | 1 |

总数 224 → 217（换库，删掉测别人库的用例）→ **226**（补 9 条结构守卫）→ **307**（补 81 条提示条 / 子代理 / 气泡标记等用例）→ **311**（补 4 条 thinking 事件用例）→ **329**（补 18 条子代理面板 / 卡片入口用例）→ **337**（btw 输入区改成原生 textarea：重写 2 条旧断言 + 补 6 条）→ **402**（补 65 条面板宽度用例：侧栏拖动条 27 + 右侧抽屉接线 22 + 边界与持久化 20）。

## 子代理面板

子代理的对话在**独立线程**里，所以它有**自己的面板** (`SubagentPanel.vue`)，跟
`BtwPanel` 一样是右侧抽屉。

**为什么单独一个面板，而不是塞进主对话**

子代理是独立上下文，父会话只拿到它的最终报告。中间过程可能很长（几十条工具
调用），塞进主对话会撑爆阅读体验，而且「谁在说话」会变得无法辨认。

**两个展示决定**

| 东西 | 怎么渲染 | 为什么 |
|---|---|---|
| 最终回答 | plain text | 它是**报告**，可能带 `STATUS: ok` 这类结构化前缀，渲染成标题反而怪 |
| 对话正文 | Markdown（`.md`） | 跟主对话一致 |

**Markdown 气泡不能加 `white-space: pre-wrap`**

渲染出来的是块级元素（`<p>`），pre-wrap 会把 HTML 源码里的换行当成真换行显示 ——
一句 "Let me add them up." 会显示成三行，气泡高度凭空多 22px。

主对话的 `.text.plain` / `.text.md` 就是这么分的，面板跟着同一套规则：

```css
.sub-bubble.plain { white-space: pre-wrap; }   /* 只有纯文本 */
.sub-bubble.md { /* 不加 */ }
```

浏览器实测（修复前 vs 修复后）：

```text
修复前  "Let me add them up.\n\n\n"   气泡高 62px
修复后  "Let me add them up."          气泡高 40px
```

**两个命令，两个概念**

| 命令 | 回答什么 |
|---|---|
| `/subagents` | 有哪些子代理**能派**（定义清单） |
| `/subagent-runs` | 这个会话**派过**什么（运行历史） |

混在一个命令里的话，用户每次都要猜现在是哪个意思。

## 面板宽度：可以拖

侧栏和三个右侧抽屉（上下文 / 旁路问答 / 子代理）都能用鼠标拖边界改宽度。

**左边和右边是两套实现**

| | 左侧栏 | 右侧抽屉 |
|---|---|---|
| DOM | 自己的 `#sidebar` | Element 的 `el-drawer` |
| 拖动条 | 自己写的 `SidebarResizer.vue` | Element 自带的 `.el-drawer__dragger` |
| 宽度真值 | `--sidebar-width` | `--btw-panel-width` / `--ctx-panel-width` / `--sub-panel-width` |
| 边界 | 180 ~ 520px | 320 ~ 720px |

为什么右边不自己写拖动条：Element Plus 的 `el-drawer` **自带** `resizable`
—— 拖动条是它自己渲染的，RTL 方向的定位也是对的
（`.el-drawer.rtl > .el-drawer__dragger` 是 `left: 0`），拖左变宽、
拖右变窄。自己写要处理拖动条的位置（`el-drawer` 没有这个插槽）、
拖动时选中文字、边界、以及松手后的持久化。前三样 Element 都做好了。

**Element 缺的两样，我们补**

1. **边界**：Element 只夹到 `[4px, 视口宽]`。4px 是荒谬的下限（面板只剩
   一条缝），视口宽是荒谬的上限（主区被挤没）。
2. **持久化**：Element 只管「这一次的拖动」。用户拖到 600px 用了一下午，
   下次打开又变回 440px，等于没拖。

**右侧抽屉的宽度用 `!important` 压住行内样式**

这是整套实现里最不常规的一处，理由如下：

Element 拖动时会把算出来的**像素值**写在抽屉的**行内样式**上
（`style="width: 440px"`）。行内样式比样式表优先 —— 所以 CSS 里写

```css
.btw-drawer.el-drawer { width: var(--btw-panel-width, 440px) !important; }
```

`!important` 在这里是**必须的**，不是偷懒：

- 不加 → Element 的值赢，我们的边界夹取完全失效（拖过头会缩到 4px）
- 加了 → 变量是唯一真值。Element 算到 200px，我们夹到 320px，
  变量就写 320px，界面停在 320

**为什么不直接改 DOM 的行内样式**：Vue 下一次渲染会用 Element 算出的值
把我们的改动盖回去。变量是我们自己的值，天然被自己的边界夹住。

**越界的数字不是坏值**

```js
// 错：拖过头时中间值是负数，会被当成坏值 → 弹回默认宽度
if (!Number.isFinite(n) || n <= 0) return DEFAULT_WIDTH

// 对：负数 = 拖过头了，夹到下限
if (!Number.isFinite(n)) return DEFAULT_WIDTH
```

实测踩到过：从 380px 往左拖 400px，中间值是 -20。当成坏值处理的话，
侧栏会**弹回默认宽度 260px** —— 拖到底反而变宽了，方向完全是反的。

真正的坏值只有 `null` / `undefined` / 空串 / `NaN` / `Infinity`。
（`Number(null)` 是 0，`Number('')` 也是 0，两者都「有限」—— 所以
`null` 必须显式排掉，否则会变成下限而不是默认值。）

**拖动条在左边**

`SidebarResizer.vue` 绝对定位在 `#sidebar` 的右边框上（`right: -2px`，
跨过 1px 的 `border-right` 居中），**自己不占布局宽度**。

不这样会怎样：把手是正常流里的一个盒子，放在侧栏和主区之间就多出一段
空隙，而那条分隔线是 `#sidebar` 的 `border-right` —— 再加一条就是
「一个 box 套了两个边框」（本文档第 6 个坑）。

**键盘也能调**

`role="separator"` + `aria-valuenow/min/max`，左右方向键每次 16px
（Shift 加速到 64px），Home/End 到最小/最大，双击回默认值。

纯鼠标拖动对**键盘用户和运动障碍用户**等于没有这个功能。

**拖动条在会话列表之后**

DOM 顺序决定 tab 顺序。拖动条属于「布局」不属于「内容」，放最后意味着
Tab 到它之前先过完整个会话列表 —— 一个只想调宽度的人不用先跳过几十个
会话。

## 命令

```bash
cd anvil/desktop/web
npm install
npm run serve      # 8081，代理到 8010
npm run build      # → ../static/，产物要提交
npm test           # vitest
```
