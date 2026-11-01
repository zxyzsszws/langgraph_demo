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

## 三个踩过的坑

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

### 3. `opacity: 0` 的按钮仍然可点

工作区的「+ 新建」和「✕ 删除」平时 `opacity: 0`，hover 才显示。但透明不等于不可点——**在标题栏空白处点一下，以为没反应，实际上删除了工作区**。浏览器实测撞到：想新建会话，弹出的是删除确认框。

```css
.ws-new, .ws-del { opacity: 0; pointer-events: none; }
.el-collapse-item__header:hover .ws-new { opacity: 1; pointer-events: auto; }
```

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

## 命令

```bash
cd anvil/desktop/web
npm install
npm run serve      # 8081，代理到 8010
npm run build      # → ../static/，产物要提交
npm test           # vitest
```
