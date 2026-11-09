# anvil/desktop 文档

`anvil` 的 Web 界面 —— 前端本体 + 前后端接口契约。

```text
anvil/
├── server/         后端（FastAPI）
│   ├── __init__.py 惰性导入（不装 FastAPI 也能 import）
│   ├── __main__.py python -m anvil server
│   ├── app.py      路由（薄协议层，约 290 行）
│   ├── sse.py      SSE 编码 + 保活
│   └── main.py     CLI 入口
└── desktop/        前端（本目录）
    ├── docs/
    │   ├── README.md   本文件
    │   └── api.md      接口文档（前后端契约）
    └── static/
        ├── index.html  单页前端（无构建步骤）
        └── vendor/     第三方库，本地引用
            ├── marked.min.js    Markdown 解析
            └── purify.min.js    HTML 净化（防 XSS）
```

## 为什么前后端分开目录

前端放 `anvil/desktop/`，后端放 `anvil/server/`，而不是后端目录里塞
一个 `static/`：

- **前端能独立演进**。以后换 Vue 工程、加构建步骤，只动
  `anvil/desktop/`，后端一行不用改。
- **职责边界清楚**。`anvil/server/` 是纯 Python 包，`anvil/desktop/`
  是纯静态资源，谁都不含对方的东西。
- 后端通过 `STATIC_DIR` 常量挂载，路径只有一个地方要维护：

  ```python
  STATIC_DIR = Path(__file__).resolve().parent.parent / "desktop" / "static"
  ```

代价是目录嵌套了一层（`anvil/server/app.py` 要往上跳两级）。这个代价
只在 `app.py` 里出现一次，可以接受。

## 运行

```bash
.venv/Scripts/python.exe -X utf8 -m anvil server
.venv/Scripts/python.exe -X utf8 -m anvil server --port 8080 --cwd /path/to/project
```

> **曾经的做法**（已废弃）：`anvil-desktop/` 目录名带连字符，不是合法
> Python 包名，启动必须 `sys.path.insert(0, 'anvil-desktop')` + `import server`。
> 迁进 `anvil/server/` 后这个 hack 消失了。

## [api.md](api.md) — 接口文档

后端 HTTP/SSE 接口定义。**实现前必读，改接口必同步。**

包含 10 节：

| 节 | 内容 |
|---|---|
| 1 | 设计约束（目录边界、端口、构建） |
| 2 | 通用约定（编码、时间、命名） |
| 3 | 会话接口（CRUD、归档、统计、消息历史） |
| 4 | 消息接口（发送、模式切换、中止） |
| 5 | 事件流（SSE 事件类型与顺序保证） |
| 6 | 工具与模式清单 |
| 7 | 斜杠命令 |
| 8 | 健康检查 |
| 9 | 错误码 |
| 10 | Python 侧映射（接口 → anvil API） |

## 关键决定

### 端口 8010

LLM 代理在 3065，前端开发服务器在 8081，8010 留给本服务。

### 构建产物提交到仓库

前端是 Vue 3 + vue-cli 工程（`anvil/desktop/web/`），`npm run build`
输出到 `anvil/desktop/static/`，**构建产物提交到仓库**。

这样 clone 下来不装 node 就能直接 `python -m anvil server` 跑。
代价是每次改前端都要重新 build 并一并提交 —— 这是有意的选择：
「能直接跑」比「产物干净」重要。

### 依赖方向单向

```
anvil.server  ──import──▶  anvil.api  ──▶  anvil.agents
```

`anvil/` 不知道 Web 的存在。权限、持久化、工具执行全在 `anvil` 里，
Web 层只做协议翻译。

### 模式提示由 anvil 追加

`BaseAgent.with_reminder()` 已经处理了消息末尾的 `<system-reminder>`。
Web 层**不要**重复加 —— 否则前端看到重复提示，且多花 token。

### 被护栏拦截 ≠ 错误

工具被拒绝是模型执行的一部分，走 `tool_end` 事件（`rejected: true`），
不走 `error`。前端标红展示原因即可。

这条区分很重要：把它当错误处理，前端会中断渲染，
用户就看不到「agent 被拦住了，正在换方法」这个过程。

### SSE 是管道写法

对话式界面和一次性任务型界面的共同点只有 SSE 的管道机制
（keep-alive、事件格式、断线处理）。业务逻辑完全不同：对话式需要
checkpointer、按 thread 加锁、工具调用事件合并，这些在任务型里都不存在。

## 状态

**已实现并验证。**

- 后端：21 个路由全部可用，`tests/test_anvil_desktop.py`（33 个）覆盖
- 前端：会话管理、流式对话、工具卡片、模式切换、命令补全
- Markdown 渲染：表格 / 标题 / 列表 / 引用 / 代码块
- 测试：`tests/` 217 passed（含 desktop 28）

### Markdown 渲染

模型输出大量结构化内容（工具表、方案对比、分节说明），纯文本读起来很吃力。

**为什么用库而不是自己写正则**：表格单元格里转义的 `|`、代码块内部再出现
``` `，这些边界情况用正则会没完。marked 支持 GFM 表格，是成熟实现。

**为什么 vendor 到本地**：这个界面在本机跑，断网也要能用。测试
`test_index_loads_vendor` 会拦住任何改回 CDN 的提交。

**为什么需要 DOMPurify**：marked 默认**保留原始 HTML**。模型复述一段
带 `<script>` 的文本就是存储型 XSS。净化层不是可选项。

实测：`<img src=x onerror=alert(1)>` 的 `onerror` 被剥离，
`<script>alert(1)</script>` 整段移除。

**流式的坑**：模型刚打了 ``` 还没打完时，marked 会把**之后所有内容**
当成代码 —— 标题、表格全丢。`closeFences()` 数一下 ``` 的个数，
奇数就补一个闭合标记。收尾的完整消息到达时再用真实内容重渲染。

**用户消息不渲染 Markdown**：粘贴的 `|` 或 `#` 不该变成表格/标题。
只有模型输出走 `.md`，用户消息走 `.plain` + `textContent`。

### 代码分层

```text
anvil/server/app.py       ← HTTP 协议翻译（约 290 行）
        ↓
anvil/api/                ← 真正的接口实现（可离线测试）
        ↓
anvil/agents + sessions   ← agent 与存储
```

`server.py` 里没有业务逻辑 —— 它只做三件事：解析请求、调
`ApiService`、把事件转成 SSE 文本。所有逻辑在 `anvil/api/`，
好处是**不用起 HTTP 服务就能测接口**。

### 实现中踩到的两个坑

**1. `astream_events` 不报告被拦截的工具**

用 `astream_events(version="v2")` 时，guard 拦截的调用（如 plan 模式的
`bash`）**完全不发** `on_tool_start` / `on_tool_end` —— 因为 guard 在
ToolNode 之前就返回了 ToolMessage，LangGraph 不认为「工具被调用了」。

后果是前端卡片永远停在「执行中」。改用：

```python
graph.astream(payload, config=cfg, stream_mode=["updates", "messages"])
```

`messages` 给 token 增量，`updates` 给工具调用与结果，两路合并才完整。

**2. `SqliteSaver` 不支持异步**

`astream` 是异步接口，同步 saver 会抛
`NotImplementedError: The SqliteSaver does not support async methods`。

给 `SessionStore` 加了 `async_checkpointer()`，返回 `AsyncSqliteSaver`
绑同一个 db 文件。WAL 模式允许跨连接并发，API 层再用 per-thread 锁
保证同一会话不并发写。

## 相关文档

- `anvil/docs/prompt-cache.md` —— 为什么 prompt 必须恒定
- `anvil/docs/sessions.md` —— 会话库设计
- `anvil/commands/base.py` —— 斜杠命令的执行语义

**代码块复制按钮**：hover 出现，clipboard API 写入。只在非流式时挂
（`applyText` 里跳过 `.caret`）—— 流式期间内容每秒重渲染多次，
挂按钮会让 DOM 抖动。

### 对话布局

用户消息靠右、助手靠左，用**镜像**实现：

```css
.msg { display: flex; }
.msg.user { flex-direction: row-reverse; }
```

**为什么用 `row-reverse` 而不是给子元素逐个加 `margin-left: auto`**：
镜像之后头像、名字、气泡的排列顺序全部自动反转，以后往气泡里加
元素也不会漏掉右对齐规则。

气泡内部文字仍左对齐 —— 右对齐的段落很难读，只有名字跟着贴右。

用户气泡有淡蓝底色 + 边框，和自己的回复一眼分得开。

### 流式渲染

token 事件到达时不立即写 DOM，而是攒着，用 rAF 每帧刷一次：

```js
const flush = () => { raf = 0; if (!caret || !dirty) return; dirty = false; applyText(...); };
const schedule = () => { dirty = true; if (!raf) raf = requestAnimationFrame(flush); };
```

**为什么必须合并**：`marked.parse` + `DOMPurify.sanitize` + `innerHTML`
重建是**全量**操作。长回复时模型一秒吐几十个 token，每个都跑一遍
会让主线程忙不过来，表现就是打字卡顿。每帧最多渲染一次，视觉上
完全看不出差别。

**两个必须 flush 的地方**：

1. `done` 事件 —— 不 flush 的话最后几个 token 停在缓冲里，用户看到的
   回复比模型实际输出的短一截
2. 流读完（`consumeStream` 结尾）—— 异常断开时 `done` 可能根本没到

**覆盖时必须先 `cancelAnimationFrame`**：`message` 事件用完整内容覆盖
累积文本时，如果有挂起的帧没取消，它会在覆盖之后把旧文本刷回去。

实测（25 秒采样，每 40ms 一次）：46 帧捕获到 caret，长度 11 → 449
递增，30 次增量增长 —— 确认是逐字流式而非一次性出现。
