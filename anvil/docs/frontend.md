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

## 六个踩过的坑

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

总数 224 → 217（换库，删掉测别人库的用例）→ **226**（补 9 条结构守卫）。

## 命令

```bash
cd anvil/desktop/web
npm install
npm run serve      # 8081，代理到 8010
npm run build      # → ../static/，产物要提交
npm test           # vitest
```
