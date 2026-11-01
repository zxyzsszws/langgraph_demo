# anvil Web 前端

Vue 3 单页应用，由 **vue-cli** 构建，产物输出到 `../static/`。

## 为什么用 vue-cli 而不是 Vite

Vite 是 Vue 官方现在推荐的工具，vue-cli 已进入维护模式。这里仍然用
vue-cli，是因为需求方明确指定了这个工具链。代价是需要多装约 770 个包、
构建约 5 秒；功能上对本项目没有影响。

## 目录

```text
web/
├── package.json          # 依赖与脚本
├── vue.config.js         # 构建配置（outputDir → ../static）
├── vitest.config.mjs     # 测试配置（Vite 驱动，与 webpack 无关）
├── public/index.html     # 构建模板，带 #app 挂载点
├── src/
│   ├── main.js           # createApp + 引入全局样式
│   ├── App.vue           # 装配：侧栏 / 顶栏 / 消息区 / 输入框 / 上下文面板
│   ├── lib/
│   │   ├── api.js        # fetch 封装 + parseSSE
│   │   ├── markdown.js   # 渲染与净化（纯函数，便于测试）
│   │   └── commands.js   # 斜杠命令解析规则
│   ├── composables/
│   │   └── useChat.js    # 会话状态、SSE 消费、中止
│   ├── public/img/       # 品牌图标 (由 tools/make_logo.py 生成)
│   └── tools/            # make_logo.py — 从 .ico 生成 logo/favicon
│   ├── components/       # 7 个组件
│   └── styles/main.css   # 全局样式
└── tests/                # Vitest 单测与组件测试
```

## 常用命令

```bash
npm install          # 首次
npm run serve        # 开发服务器（热更新，独立于 Python 服务）
npm run build        # 构建到 ../static/ —— 提交前要跑
npm test             # 单元 + 组件测试
```

## 三个必须知道的坑

### 1. `publicPath` 必须是绝对前缀

页面由 FastAPI 在 `/` 返回，静态资源挂在 `/static`。两个路径不同层级，
所以 `publicPath` 只能是 `'/static/'`。

用相对路径 `'./'` 时，`./js/app.js` 会解析成 `/js/app.js`，直接 404 ——
**页面会白屏但没有任何报错信息**，只在 Network 里看到 404。这是实测踩过的。

### 2. SSE 的事件类型在 `event:` 行，不在 `data:` 里

服务端格式：

```text
event: tool_start
data: {"call_id": "...", "name": "read"}
```

只读 `data:` 会得到没有 `type` 的对象，所有事件被静默丢弃 —— 表现是
工具卡片完全不出现，但网络请求 200、控制台无报错。`parseSSE` 必须读
`event:` 行。

### 3. 历史消息里工具调用和结果是两条

实时路径下 `tool_start` / `tool_end` 是两个事件，按 `call_id` 合并；
而历史接口把工具的调用和结果返回成两条独立消息（`tool_call` /
`tool_result`）。`replaceMessages` 要做同样的合并，否则重开历史会话时
每张卡片都停在"执行中"。

## 样式与类名的关系

`src/styles/main.css` 是从原来单文件 HTML 的 `<style>` 迁移过来的，
沿用同一套类名与 CSS 变量。**组件的 DOM 结构必须和 CSS 对齐**，例如消息行是

```html
<div class="msg user">  <div class="avatar">  <div class="body">
      <div class="who">  <div class="text">
```

改成 `.row` / `.bubble` 之类的名字不会报错，只会让样式静默失效 ——
这正是重构过程中出现"界面还是不太行"的原因。少数样式原本绑在 id 上
（`#input`、`#chat` 等），所以相应元素保留了 id。

## 测试分工

- **Vitest**（`npm test`）：组件行为、SSE 解析、Markdown 渲染、命令规则。
- **pytest**（`tests/test_anvil_desktop.py`）：构建产物存在、资源路径正确、
  服务能发出文件、无 CDN 引用。

改组件只看 Vitest；改构建配置两边都要看。


---

## 品牌图标

源图是 `anvil/anvil@logotyp.us.ico`（6 个尺寸，最大 256×256）。
由 `tools/make_logo.py` 生成全部产物，**不要手工切图**：

```bash
.venv/Scripts/python.exe -X utf8 anvil/desktop/web/tools/make_logo.py
```

### 源图的真实形态

| 属性 | 值 |
|---|---|
| 画布 | 256×256 |
| 内容实际尺寸 | **198×42** |
| 宽高比 | **4.71 : 1** |
| 不透明像素 | 5.8%（上下全是透明留白） |
| 主色 | **#202020**（近黑） |

它不是方形图标，是一个**横向文字标识**（"anvil" 五个字母）。

### 三个由此推导出的决定

**1. 必须裁掉透明留白**

直接放进布局会带一圈看不见的空白，垂直对齐全乱。裁剪后 198×42。

**2. 必须有反色版本**

主色 `#202020` 在深色主题（`--panel: #171a21`）上完全看不见。所以：

- `logo-light.png` — 反色成 `#e6e9ef`（与 `--text` 同色），深色 UI 用
- `logo-dark.png` — 保留原色，将来做浅色主题用

反色不是逐像素取反：那样会把抗锯齿的灰边变成另一种灰，边缘发脏。
做法是统一换成目标色、只保留 alpha 通道。

**3. 方形 favicon 不能用整排文字**

这是最容易做错的一步。横向 4.71:1 的图塞进 16×16 方框：

- 整排文字 → 只占 **5.9%** 不透明像素，高度 2~3 行，标签栏里是一条认不出的墨线
- 首字母 "A" → 占 **27~34%**，笔画完整，能辨认

所以 `favicon-*.png` 用的是切出来的首字母。裁切靠找**全透明列**当分隔符，
不是按 `宽/5` 估算——`anvil` 五个字母宽度差很大（`i` 很窄），按比例切会把
第一个字母和第二个的左半拼在一起，看起来像两个残缺的字。

### 产物清单

| 文件 | 尺寸 | 用途 |
|---|---|---|
| `logo-light.png` | 396×84 | 侧栏品牌区（深色主题） |
| `logo-dark.png` | 396×84 | 浅色主题备用 |
| `favicon-16/32/48.png` | 方形 | 浏览器标签栏 |
| `favicon-64/192.png` | 方形 | 书签、桌面快捷方式 |
| `favicon-180.png` | 方形 | `apple-touch-icon` |
| `favicon-mark.png` | 256×256 | 大尺寸单字母 |

横向 logo 输出 2 倍尺寸，CSS 里按 `height: 18px` 显示，高分屏才不糊。

### CSS 必须用 height 约束

```css
.brand-logo { height: 18px; width: auto; }
```

写死 `width` 会在侧栏宽度变化时把 4.71:1 的横图压扁。压扁的表现只是
"字母看着有点怪"，很难联想到是 CSS 的问题——所以 `tests/test_anvil_desktop.py`
里有一条断言守着它。

### vitest 要映射 `/static/`

组件里写的是绝对 URL `/static/img/logo-light.png`（与 `publicPath` 一致，
见上文第 1 节）。Vite 看到 `.vue` 里的 `<img src="/static/...">` 会当成
**模块**去解析，直接报 `Failed to resolve import`。

`vitest.config.mjs` 里加了一个插件把 `/static/*` 映射到 `public/*`，
并返回 URL 字符串（不是空模块）——因为测试断言的就是"用的是哪张图"。
像素内容由 Python 侧的 `tests/test_anvil_desktop.py` 检查。


---

## 侧栏高度

侧栏是 `#sidebar { display: flex; flex-direction: column }`，三段：头部、搜索框、
工作区树。**工作区树必须吃掉剩余的全部高度**，否则底部是一块死白。

### 曾经的 bug: 底部 540px 空白

`#ws-section` 上写着 `max-height: 34vh`。900px 屏幕下就是 306px，而侧栏
有 900px —— 下面 540px 全空。

那个上限的本意是「别让工作区挤占太多」。但**侧栏里没有别的东西跟它争
高度**（头部和搜索框是固定高度），所以这个上限唯一的效果就是留白。这类
"防御性约束"在没有竞争对手时会退化成纯粹的缺陷。

### 正确写法

```css
#ws-section { display: flex; flex-direction: column; flex: 1; min-height: 0; overflow: hidden; }
#ws-list    { overflow-y: auto; flex: 1; min-height: 0; }
```

关键在于**三层都写了 `min-height: 0`**。

flex 子项的 `min-height` 默认是 `auto`，意思是"不小于内容高度"。工作区很多
时，列表内容 1920px，子项就拒绝缩到 547px，`overflow-y: auto` 永远不触发，
结果整条侧栏被顶出去、头部跟着滚走。`min-height: 0` 把这层限制去掉，
滚动才落到列表自己身上。

### 实测数据

| 场景 | 修复前 | 修复后 |
|---|---|---|
| 1 个工作区 / 900px 窗口 | 空白 **540px** | **0** |
| 1 个工作区 / 600px 窗口 | 空白 240px | 0 |
| 12 个工作区 / 700px 窗口 | 整条侧栏滚动 | 列表内部滚动（1920 → 547） |

修复后 `#sidebar` 自身 `scrollHeight === clientHeight`，顶部的搜索框和
品牌区始终可见。

### 为什么测试断言 CSS 而不是几何

`tests/test_anvil_desktop.py` 里的三条断言直接读 `main.css` 的规则文本。
jsdom 不做布局计算，拿不到 `getBoundingClientRect`；真实几何是靠浏览器
实测的（就是上面那张表）。这两层各管一段：CSS 断言防止「规则被改回去」，
浏览器实测证明「规则确实有效」。
