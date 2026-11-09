# anvil 服务层接口文档

`anvil.server` 是 `anvil` 的 HTTP/SSE 层，同时托管 Web 前端。本文档定义**接口**，
是前后端之间唯一的契约。

> 实现前先读这份文档。接口变更必须同步更新本文档 ——
> 它是前后端并行开发的前提。

## 目录

1. [设计约束](#1-设计约束)
2. [通用约定](#2-通用约定)
3. [会话接口](#3-会话接口)
4. [消息接口](#4-消息接口)（含 [4.4 上下文快照](#44-上下文快照上下文按钮)）
   4b. [工作区接口](#4b-工作区接口)
5. [事件流](#5-事件流)
6. [工具与模式](#6-工具与模式)
7. [斜杠命令](#7-斜杠命令)
8. [健康检查](#8-健康检查)
9. [错误码](#9-错误码)
10. [Python 侧映射](#10-python-侧映射)

---

## 1. 设计约束

### 1.1 目录边界

```
langgraph-demo/
├── anvil/           独立的 Python 包，不感知 Web
│   ├── api/         业务服务层（无 web 框架依赖）
│   ├── server/      后端：app.py 路由 + sse.py 编码 + main.py CLI
│   └── desktop/     前端：web/ 源码 + static/ 构建产物 + docs/（本文档）
└── tests/           anvil 的测试
```

前端与后端是**兄弟目录**，不是父子：前端能独立演进（以后换 Vue
工程不影响后端），后端通过 `anvil/server/app.py` 的 `STATIC_DIR`
常量挂载静态资源。

**内层不得 import `anvil.server`。** 依赖方向单向：

```
anvil.server  ──import──▶  anvil.api  ──▶  anvil.agents
```

Web 层只做三件事：把 HTTP 请求翻译成 `anvil` 调用、把执行过程转成 SSE、托管静态文件。
**不在 Web 层写业务逻辑** —— 权限、持久化、工具执行全都由 `anvil` 负责。

### 1.2 端口

| 服务 | 端口 | 说明 |
|---|---|---|
| `anvil.server` | 8010 | 本服务的默认端口 |
| `npm run serve` | 8081 | 前端开发服务器，代理到 8010 |
| LLM 代理 | 3065 | 上游 OpenAI 兼容接口 |

### 1.4 静态资源

前端引用的第三方库**全部放本地**：

```text
/static/vendor/marked.min.js    Markdown 解析 (GFM 表格)
/static/vendor/purify.min.js    HTML 净化
```

不引 CDN —— 这个界面在本机跑，断网也要能用。
`tests/test_anvil_desktop.py::test_index_loads_vendor` 会拦住改回 CDN 的提交。

### 1.3 构建步骤

前端是 **Vue 3 + vue-cli** 工程，源码在 `anvil/desktop/web/`，`npm run build`
输出到 `anvil/desktop/static/`。

构建产物**提交到仓库**——这样 clone 下来不需要装 node 就能直接
`python -m anvil server` 跑起来。改前端才需要 node。

---

## 2. 通用约定

### 2.1 基础路径

所有接口以 `/api` 为前缀，静态文件挂在 `/`。

### 2.2 编码

- 请求与响应均为 `application/json; charset=utf-8`
- SSE 为 `text/event-stream; charset=utf-8`
- **所有文本字段不做 ASCII 转义** —— 中文直接输出，便于调试

### 2.3 时间

统一用 **Unix 秒**（float）表示时间点，字段名以 `_at` 结尾。
不使用 ISO 字符串 —— 前端 `new Date(x * 1000)` 直接用。

### 2.4 命名

- 请求/响应字段用 `snake_case`（与 Python 一致，省掉转换层）
- 只有前端内部状态用 `camelCase`

---

## 3. 会话接口

会话（session）对应 `anvil.sessions.SessionStore` 里的一行记录。

### 3.1 会话对象

```jsonc
{
  "thread_id": "20261028-a3f9",     // 唯一 ID，格式 YYYYMMDD-xxxx
  "title": "重构 build/plan 模式",   // 可为空
  "cwd": "D:/edge/projects/demo",   // 工作目录
  "model": "workbuddycn-deepseek-v4.1-flash",
  "agent_profile": "build",         // "build" | "plan"
  "created_at": 1793181261.81,
  "updated_at": 1793181700.42,
  "message_count": 12,
  "prompt_hash": "6f3a…",           // system prompt 的指纹
  "archived": false,
  "metadata": {}                     // 任意扩展字段
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `thread_id` | string | 全局唯一，`--resume` 用它 |
| `title` | string | 空字符串表示未命名，列表里显示 thread_id |
| `cwd` | string | 该会话的工具根目录 |
| `agent_profile` | string | 创建时的模式，仅作记录 |
| `prompt_hash` | string | 变了说明 prompt 改过，旧缓存失效 |
| `archived` | bool | 归档后默认不出现在列表 |

### 3.2 列出会话

```http
GET /api/sessions?limit=20&include_archived=false
```

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `limit` | int | 20 | 最多返回条数 |
| `include_archived` | bool | false | 是否含归档 |

响应 `200`：

```jsonc
{
  "sessions": [ /* 会话对象 */ ],
  "total": 3
}
```

按 `updated_at` **降序**。

### 3.3 创建会话

```http
POST /api/sessions
Content-Type: application/json

{
  "title": "可选",
  "cwd": "可选，默认服务进程 cwd",
  "agent_profile": "build"
}
```

全部字段可选。响应 `201`：会话对象。

`thread_id` 由服务端生成（`anvil.sessions.new_thread_id()`）。

### 3.4 获取单个会话

```http
GET /api/sessions/{thread_id}
```

响应 `200`：会话对象。不存在返回 `404`。

### 3.5 更新会话（重命名 / 换模型）

```http
PATCH /api/sessions/{thread_id}
Content-Type: application/json

{ "title": "新标题" }                    // 只改名
{ "model": "other-model" }               // 只换模型
{ "title": "新标题", "model": "other" }  // 一起改
```

**部分更新语义**：只处理 body 里出现的字段，没出现的保持不变。
所以 `{"title": "x"}` **不会**把 `model` 抹成空 —— 这是前端最常用的
单独改名场景，写错会静默丢掉模型绑定。

| 字段 | 类型 | 说明 |
|---|---|---|
| `title` | string | 会话名。传空串等于清空（UI 显示「未命名」）|
| `model` | string | 必须是 `GET /api/models` 返回的某个 `id` |

响应 `200`：更新后的会话对象。

| 情况 | 状态码 |
|---|---|
| 会话不存在 | `404` |
| `model` 为空串 | `400` |
| `model` 不在可选列表 | `400` |
| 两个字段都没有 | `200`，原样返回 |

**为什么模型是会话级而不是全局设置**

换模型的真实动机通常是“这一条对话答得不好，换一个重试”。如果是全局
设置，A 会话换模型会顺手改掉 B 会话的配置，且没有撤销入口。存在会话上
就没有这个问题，而且能随会话一起持久化。

服务端在换模型后会 `evict` 该会话的 agent 实例 —— 实例按
`(thread_id, mode, model)` 缓存，不驱逐就会继续用旧模型跑。

### 3.5b 会话的两个新属性

会话对象现在多了三组字段：

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `workspace_id` | string | `""` | 绑定的工作区。空 = 未绑定，用进程 cwd |
| `context_start` | int | `0` | 进上下文的消息区间起点（含）|
| `context_end` | int | `-1` | 区间终点（不含）；`-1` = 到结尾 |

两个都可以通过 `PATCH /api/sessions/{id}` 修改：

```jsonc
{ "workspace_id": "ws-1a2b3c4d" }              // 绑定 / 换绑
{ "workspace_id": "" }                          // 解绑
{ "context_start": 12, "context_end": -1 }      // 设区间
```

**`context_start` / `context_end` 存的是 checkpointer 的原始数组下标**，
不是 `GET …/messages` 返回的序号。后者会跳过 `<system-reminder>` 行，
编号会平移 —— 用它当边界，压缩时会删错范围。详见
`anvil/docs/workspace.md`。

> 区间目前**只存不用**：`GET …/messages` 和发给模型的消息都不受它影响，
> 它是给将来的 `/compact` 预留的元数据。

### 3.6 删除

```http
DELETE /api/sessions/{thread_id}
```

响应 `204`。不存在也返回 `204`（幂等）。

**级联删除**：该会话的 **btw 线程**（`<id>#btw`）+ **所有子代理线程**
（`<id>#sub-<run_id>`）+ 运行索引行一起清掉。

> 不级联 = 假删除。删掉索引但留着 checkpoint，前端刷新后对话又回来了；
> 而且那些线程会话列表里看不到、`/btw` 接口也访问不到，永远是孤儿。
>
> 目录本身不删。

> 删除会同时清掉该 thread 的 checkpoint 状态。
> 这是不可恢复操作，前端必须二次确认。

### 3.7 归档

```http
POST /api/sessions/{thread_id}/archive
Content-Type: application/json

{ "archived": true }
```

响应 `200`：会话对象。

### 3.8 会话统计

```http
GET /api/stats
```

响应 `200`：

```jsonc
{
  "sessions": 12,          // 会话总数
  "messages": 348,         // 消息总数
  "archived": 2,
  "db_bytes": 524288,      // 数据库文件大小
  "db_path": "C:/Users/x/.anvil/sessions.db"
}
```

### 3.9 消息历史

```http
GET /api/sessions/{thread_id}/messages
```

响应 `200`：

```jsonc
{
  "thread_id": "20261028-a3f9",
  "messages": [ /* 消息对象，见 5.1 */ ]
}
```

消息从 LangGraph checkpointer 读，按时间正序。

---

## 4. 消息接口

### 4.1 发送消息（核心）

```http
POST /api/sessions/{thread_id}/messages
Content-Type: application/json

{
  "content": "把这个文件重构一下",
  "mode": "build",              // 可选，覆盖会话默认模式
  "stream": true                // 可选，默认 true
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `content` | string | ✅ | 用户消息正文 |
| `mode` | string | ❌ | `"build"` / `"plan"`，不传则用会话当前模式 |
| `stream` | bool | ❌ | `false` 时同步等结果，直接返回完整响应 |

**响应 A（`stream=true`）**：`200`，返回 SSE 流（见第 5 节）。

**响应 B（`stream=false`）**：`200`，

```jsonc
{
  "thread_id": "20261028-a3f9",
  "reply": "已重构……",
  "mode": "build",
  "message_count": 14,
  "usage": { "input_tokens": 1200, "output_tokens": 340, "cached_tokens": 1024 }
}
```

### 4.2 模式切换

模式**不新建会话**，只改该 thread 的状态。实现上：
- 后端在下次 `POST /messages` 时按 `mode` 选 `BuildAgent` / `PlanAgent`
- 同时把模式提示（`<system-reminder>`）追加到消息末尾

```http
POST /api/sessions/{thread_id}/mode
Content-Type: application/json

{ "mode": "plan" }
```

响应 `200`：

```jsonc
{
  "thread_id": "20261028-a3f9",
  "mode": "plan",
  "plan_dir": "C:/Users/x/.anvil/plan",   // plan 模式下可写目录
  "allowed_tools": ["read", "edit", "write"]
}
```

`mode` 只接受 `"build"` 和 `"plan"`，其它值返回 `400`。

> **为什么要暴露 `plan_dir`**：前端要提示用户「计划会写到这里」，
> 否则用户不知道文件去了哪。

### 4.3 中止执行

```http
POST /api/sessions/{thread_id}/abort
```

响应 `202`。若当前没有执行中的任务，返回 `204`。

**这一版是真的取消，不再是置标志位。** 服务端把正在跑的
`asyncio.Task` 登记在 `AgentRunner` 里，中止时 `cancel()` 它并 **等它退出**。
被取消的流会先发一个 `aborted` 事件再关闭连接。

> **为什么必须真的取消**：只断开前端连接的话，图还在跑，继续往
> checkpoint 里写消息。用户以为这一轮取消了，下一条消息却看到一段
> 自己没见过的历史 —— 而且没法分辨是模型乱编还是后台写的。
>
> **为什么 `cancel()` 后要 `await`**：取消是异步生效的。不等待就返回，
> 紧接着重发消息会撞上还没释放的会话锁，得到 `busy`。

---

### 4.4 上下文快照（"上下文"按钮）

前端顶栏的**上下文**按钮调这个接口，回答两个不同层次的问题：

1. **有多大** —— 始终返回，只是数字，很轻
2. **具体是什么** —— 仅 `?debug=1` 时返回（system prompt 本身就有几 KB）

```http
GET /api/sessions/{thread_id}/context
GET /api/sessions/{thread_id}/context?debug=1&messages=8
```

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `debug` | bool | `false` | 接受 `1`/`true`/`yes`/`on`（大小写不敏感）|
| `messages` | int | `8` | debug 时附带最近几条消息，夹在 `0..50` |

**响应**：

```jsonc
{
  "thread_id": "20261028-a3f9",
  "mode": "build",
  "model": "workbuddycn-deepseek-v4.1-flash",

  // 始终有：token 估算
  "system_tokens": 1288,
  "tools_tokens": 697,
  "messages_tokens": 94,
  "total_tokens": 2079,
  "system_chars": 5256,
  "message_count": 6,

  // 仅 debug=1
  "system_prompt": "<preamble>
You are an expert coding assistant...",
  "system_sections": { "preamble": 172, "tools": 316, "rules": 775, "cwd": 39 },
  "tools": ["read", "edit", "write", "bash"],
  "messages": [
    { "index": 0, "role": "user", "chars": 22, "tokens": 6, "content": "..." },
    { "index": 1, "role": "reminder", "chars": 199, "tokens": 44,
      "content": "<system-reminder>...", "system_reminder": true }
  ]
}
```

**为什么 token 是估算而不是精确值**

真实 `input_tokens` 只在一次请求**返回之后**才知道。而「看看现在多大」
必须在下一条消息发出**之前**就能回答，所以只能本地估算：用 tiktoken 的
`cl100k_base` 编码。

这个编码是 OpenAI 的，不是各模型真正的分词器。英文散文误差几个百分点；
CJK 会**偏高**，因为这类分词器对多字节字符切得更碎。所以前端显示 `~`，
只用于判断「是不是快满了」。

**为什么 debug 是可选**

system prompt 一次几 KB。默认就返回的话，会把用户真正想看的 token 数字
淹掉。分开也省流量 —— 大多数点击只是想看大小。

**`role` 里的 `reminder`**

模式提示（`<system-reminder>`）是以 **user 消息**的形式追加到消息末尾的
（见 `prompt-cache.md` 第 12 节）。调试视图里它长得跟用户输入一模一样，
看起来像用户把同一句话说了两遍。所以这里单独标成 `role: "reminder"`
并附 `system_reminder: true`。

| `role` | 来源 |
|---|---|
| `user` | 用户输入 |
| `assistant` | 模型回复 |
| `tool` | 工具结果 |
| `system` | 真正的 system message |
| `reminder` | `<system-reminder>` 模式提示（那条消息本身是 user 角色）|

**`messages[].content` 会截断**

超过 4000 字符的会截断并追加 `
...[truncated]`。调试视图不是用来读全文的，
要看全文请用 `/api/sessions/{tid}/messages`。

---

## 4b. 工作区接口

工作区是一个**有名字的目录**。会话绑了它之后，`read` / `write` / `bash`
的相对路径都基于它，而不是进程 cwd。

> **为什么需要这个**：在这之前所有会话共用一个进程级目录。绑定 workspace
> 之后，两个会话可以各自看不同的项目。

### 4b.1 列表

```http
GET /api/workspaces
```

```jsonc
{
  "workspaces": [
    {
      "workspace_id": "ws-1a2b3c4d",
      "name": "我的项目",
      "path": "D:/projects/my-app",     // 绝对规范路径
      "created_at": 1730000000.0,
      "updated_at": 1730000000.0,
      "session_count": 3                 // 绑在这里的会话数
    }
  ]
}
```

### 4b.2 新建

```http
POST /api/workspaces
Content-Type: application/json

{ "path": "D:\projects\my-app", "name": "我的项目" }
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `path` | ✅ | 目录路径。必须**已存在且是目录** |
| `name` | ❌ | 显示名。留空回退成目录名 |

响应 `201`：工作区对象。

| 情况 | 状态码 |
|---|---|
| `path` 为空 | `400` |
| 路径不存在 | `400` |
| 路径是文件 | `400` |

**为什么建的时候就校验路径**：允许记录一个不存在的路径只会把失败推后到
第一次工具调用 —— 那时报错是"文件找不到"，离真正的原因（路径打错）很远。

**为什么必须是绝对路径**：相对路径取决于进程 cwd，换个启动方式就指到别的
地方了。服务端会 `resolve()` 一次，之后只用绝对值。

### 4b.3 详情 / 改名

```http
GET   /api/workspaces/{workspace_id}
PATCH /api/workspaces/{workspace_id}

{ "name": "新名字" }
```

改名**不动路径**。不存在返回 `404`。

### 4b.4 删除

```http
DELETE /api/workspaces/{workspace_id}
```

响应 `204`，幂等。

**级联删除**：该工作区下的**所有会话**一起删，每个会话再连带删掉自己的
btw 线程和子代理线程。

目录本身不删。

> 旧行为是「只解绑会话」，**已推翻**。理由：确认框已经写明「下面 N 个会话
> 会一并删除」，用户点确认就是授权；不级联会留下悬空会话（工作区没了但
> 会话还在列表里，工具根目录已经退回进程 cwd）。
>
> 真正的防手滑手段是**归档** —— 它可恢复。见 `anvil/docs/workspace.md`。

### 4b.5 绑定

绑定走会话的 PATCH，不单独开端点：

```http
PATCH /api/sessions/{thread_id}
{ "workspace_id": "ws-1a2b3c4d" }    // 绑
{ "workspace_id": "" }                // 解绑
```

绑到不存在的 workspace 返回 `404`。绑定变化会清掉该会话的 agent 缓存
（缓存键含 `workspace_id`），下次请求按新目录重建。

### 4b.6 Python 侧

| 路由 | 服务层 | 存储层 |
|---|---|---|
| `GET /api/workspaces` | `ApiService.list_workspaces()` | `SessionStore.list_workspaces()` |
| `POST /api/workspaces` | `ApiService.create_workspace()` | `create_workspace(path, name)` |
| `PATCH /api/workspaces/{id}` | `rename_workspace()` | `rename_workspace(id, name)` |
| `DELETE /api/workspaces/{id}` | `delete_workspace()` | `delete_workspace(id)`（连带解绑）|

### 4b.7 子代理接口

子代理的对话在**独立线程**里（`<父id>#sub-<run_id>`），主会话只拿到最终报告。
这两个端点让前端能单独展示它。

```http
GET /api/sessions/{thread_id}/subagents
```

响应 `200`：

```jsonc
{
  "subagents": [
    {
      "run_id": "20261104-c529",
      "agent": "counter",
      "parent_id": "20261104-dae1",
      "thread_id": "20261104-dae1#sub-20261104-c529",
      "status": "ok",              // ok | partial | blocked | error
      "created_at": 1793789872.42,
      "updated_at": 1793789872.42,
      "summary": "**50**\n\nStatus: ok"   // 子代理的最后一条模型输出
    }
  ]
}
```

```http
GET /api/sessions/{thread_id}/subagents/{run_id}/messages
```

响应 `200`，消息数组（与 `GET /api/sessions/{id}/messages` 同构）：

```jsonc
{
  "run_id": "20261104-c529",
  "messages": [
    { "id": "msg-0", "role": "user", "type": "text", "content": "Add up 17, 25 and 8." },
    { "id": "msg-1", "role": "assistant", "type": "text", "content": "The total is 50." }
  ]
}
```

找不到的 `run_id` 返回**空列表**而不是 `404` —— 「这个子代理没留下对话」
是正常情况（CLI 同步路径不落盘）。

会话不存在返回 `404`。

> 删会话时，这些线程会跟着一起删（级联）。见 `anvil/docs/subagents.md`。
| `PATCH /api/sessions/{id}` | `bind_workspace()` | `set_session_workspace()` |

工具根目录由 `AgentRunner.cwd_for(workspace_id)` 解析，执行期通过
`agent.tool_scope()` 生效 —— 不用全局变量，避免多会话互相覆盖。

---

## 5. 事件流

### 5.1 消息对象

```jsonc
{
  "id": "msg-7",                    // 本次会话内递增
  "role": "assistant",              // "system" | "user" | "assistant" | "tool"
  "type": "text",                   // "text" | "tool_call" | "tool_result"
  "content": "我来看看这个文件……",
  "created_at": 1793181700.42,

  // 仅 type="tool_call"
  "tool": {
    "name": "read",
    "args": { "path": "anvil/cli/agent.py" },
    "call_id": "call_abc123"
  },

  // 仅 type="tool_result"
  "result": {
    "call_id": "call_abc123",
    "name": "read",
    "content": "...",
    "ok": true,
    "duration_ms": 3,
    "rejected": false               // true = 被护栏拦下
  }
}
```

### 5.2 SSE 连接

```http
GET /api/sessions/{thread_id}/stream
Accept: text/event-stream
```

这是**只读**订阅端点 —— 用于刷新页面后重新接上正在跑的任务。
发消息走 `POST /messages`（它自己返回流）。

两者推送的事件格式完全一致。

### 5.3 事件类型

每个 SSE `event:` 的取值：

| 事件名 | 何时发出 | data 内容 |
|---|---|---|
| `start` | 开始处理一条用户消息 | `{ thread_id, mode, message_count }` |
| `message` | 完整的一条消息（模型回复或工具调用） | 消息对象（5.1） |
| `token` | 流式增量文本 | `{ id, delta }` |
| `tool_start` | 工具开始执行 | `{ call_id, name, args }` |
| `tool_end` | 工具执行结束 | `{ call_id, name, ok, duration_ms, rejected, content }` |
| `mode` | 模式发生变化 | `{ mode, plan_dir, allowed_tools }` |
| `error` | 执行出错 | `{ kind, message }` |
| `done` | 本轮结束 | `{ thread_id, message_count, usage }` |
| `aborted` | 本轮被中止（紧接在 `abort` 之后） | `{ thread_id }` |
| `ping` | 保活（15s 一次） | `{}` |

### 5.4 完整示例

```text
event: start
data: {"thread_id":"20261028-a3f9","mode":"build","message_count":12}

event: tool_start
data: {"call_id":"call_abc","name":"read","args":{"path":"anvil/cli/agent.py"}}

event: tool_end
data: {"call_id":"call_abc","name":"read","ok":true,"duration_ms":3,"rejected":false,"content":"..."}

event: token
data: {"id":"msg-13","delta":"已"}

event: token
data: {"id":"msg-13","delta":"读取"}

event: message
data: {"id":"msg-13","role":"assistant","type":"text","content":"已读取该文件……","created_at":1793181700.42}

event: done
data: {"thread_id":"20261028-a3f9","message_count":14,"usage":{"input_tokens":1200,"output_tokens":340,"cached_tokens":1024}}
```

### 5.5 事件顺序保证

> **实现更正（重要）**：最初用 LangGraph 的 `astream_events`，发现工具被
> 中间件拦截时**完全不发** `on_tool_*` 事件 —— 前端卡片会永远停在
> 「执行中」。实测确认后改用 `astream(stream_mode=["updates","messages"])`：
> `messages` 给 token 增量，`updates` 给工具调用与结果。
> 这件事没法从文档看出来，只有跑起来才会暴露。



- `start` 一定是第一个，`done` 或 `error` 一定是最后一个
- 每个 `tool_start` 后面必有对应的 `tool_end`（同 `call_id`）
- `token` 累计拼起来应等于随后 `message` 的 `content`
  —— 前端可以先流式渲染，收到 `message` 时以它为准覆盖
- `done` 之后连接由服务端关闭

### 5.6 被护栏拦截的工具

护栏拒绝**不是** `error` 事件 —— 它是模型执行的一部分：

```text
event: tool_start
data: {"call_id":"call_x","name":"bash","args":{"command":"ls"}}

event: tool_end
data: {"call_id":"call_x","name":"bash","ok":false,"rejected":true,"content":"工具 'bash' 在当前 agent 不可用。可用工具: read, edit, write。"}
```

前端应当把 `rejected=true` 的卡片**标红**并展示原因 ——
这是用户理解「为什么 agent 不干活」的关键信息。

---

## 6. 工具 / 模式 / 模型

### 6.0 模型清单

```http
GET /api/models
```

```json
{
  "models": [
    { "id": "workbuddycn-deepseek-v4.1-flash", "label": "DeepSeek Flash" },
    { "id": "workbuddycn-glm-5.3-flash", "label": "GLM Flash" }
  ]
}
```

来源是用户的 `~/.anvil/settings.json` 的 `models` 段。没配时返回
**当前这一个**模型而不是空数组 —— 前端下拉框不该是空的。

`label` 供展示，`id` 才是真实模型名。没有 `label` 时 `id` 兼作 `label`。

> 这个端点**只报候选列表**，不负责切换。切换模型要改
> `settings.json` 的 `model.default` 后重启服务 ——
> agent 实例和 checkpointer 都绑在当前模型上。

### 6.1 工具清单

```http
GET /api/tools
```

响应 `200`：

```jsonc
{
  "tools": [
    {
      "name": "read",
      "description": "Read a file, or list a directory's entries",
      "args": {
        "path":   { "type": "string",  "required": true },
        "offset": { "type": "integer", "required": false },
        "limit":  { "type": "integer", "required": false }
      }
    }
  ]
}
```

### 6.2 模式清单

```http
GET /api/modes
```

响应 `200`：

```jsonc
{
  "modes": [
    {
      "name": "build",
      "description": "全工具 agent, 可读写文件、执行命令",
      "allowed_tools": ["read", "edit", "write", "bash"],
      "writable_dirs": []
    },
    {
      "name": "plan",
      "description": "计划模式, 只读项目, 只能把计划写到指定目录",
      "allowed_tools": ["read", "edit", "write"],
      "writable_dirs": ["C:/Users/x/.anvil/plan"]
    }
  ]
}
```

> 前端用它渲染模式切换按钮。**不要在前端硬编码工具列表** ——
> 加工具时只改后端。

---

## 7. 斜杠命令

### 7.1 列出命令

```http
GET /api/commands
```

响应 `200`：

```jsonc
{
  "commands": [
    { "name": "/init",  "description": "扫描项目并生成 AGENTS.md" },
    { "name": "/plan",  "description": "切到计划模式" },
    { "name": "/build", "description": "切回全工具模式" }
  ]
}
```

### 7.2 执行命令

```http
POST /api/commands
Content-Type: application/json

{ "line": "/init --dry-run", "thread_id": "20261028-a3f9" }
```

响应 `200`：

```jsonc
{
  "handled": true,          // false = 不是命令，前端应当作普通消息发
  "name": "/init",
  "output": "将生成 AGENTS.md……",
  "error": null,            // 非空表示命令失败
  "exit_code": 0
}
```

`handled=false` 时其余字段都为空 —— 前端此时改走 `POST /messages`。

> **这是镜像 `anvil` 的行为**：命令优先于模型消息，
> 且命令失败被隔离（不抛出）—— 详见 `anvil/commands/base.py`。

---

## 8. 健康检查

```http
GET /api/health
```

响应 `200`：

```jsonc
{
  "ok": true,
  "version": "0.2.0",
  "anvil_home": "C:/Users/x/.anvil",
  "db_path": "C:/Users/x/.anvil/sessions.db",
  "model": "workbuddycn-deepseek-v4.1-flash",
  "base_url": "http://127.0.0.1:3065/v1"
}
```

用于前端启动时探测后端是否就绪。

---

## 9. 错误码

### 9.1 统一错误响应

非 2xx 一律返回：

```jsonc
{
  "error": {
    "kind": "not_found",        // 机器可读
    "message": "会话不存在: 20261028-xxxx"
  }
}
```

### 9.2 kind 取值

| kind | HTTP | 含义 |
|---|---|---|
| `not_found` | 404 | 会话/资源不存在 |
| `bad_request` | 400 | 参数不合法（如未知 mode） |
| `busy` | 409 | 该会话已有任务在跑 |
| `llm_error` | 502 | 上游模型调用失败 |
| `internal` | 500 | 其它未预期错误 |

### 9.3 SSE 里的错误

流已建立后的错误走 `event: error`，**不再改 HTTP 状态码**
（此时响应头已经发出去了）。

```text
event: error
data: {"kind":"llm_error","message":"连接上游超时"}
```

随后服务端关闭连接。

---

## 10. Python 侧映射

接口到 `anvil` API 的对应关系。实现时按这张表翻译即可。

| 接口 | 调用的 anvil API |
|---|---|
| `GET /api/sessions` | `SessionStore.list(limit, include_archived)` |
| `POST /api/sessions` | `SessionStore.create(title=…, cwd=…, agent_profile=…)` |
| `GET /api/sessions/{id}` | `SessionStore.get(id)` |
| `PATCH /api/sessions/{id}` | `SessionStore.rename(id, title)` / `set_model(id, model)` |
| `DELETE /api/sessions/{id}` | `SessionStore.delete(id)` |
| `POST /api/sessions/{id}/archive` | `SessionStore.set_archived(id, bool)` |
| `GET /api/stats` | `SessionStore.stats()` |
| `GET …/messages` | `checkpointer.get(config)` → `state["messages"]` |
| `POST …/messages` | `graph.astream(stream_mode=["updates","messages"])` |
| `POST …/mode` | 切换到 `BuildAgent` / `PlanAgent` |
| `GET …/context` | `agent.build_prompt()` + checkpointer 原始消息 → tiktoken 估算 |
| `GET /api/tools` | `anvil.tools.ALL_TOOLS` |
| `GET /api/models` | `anvil.userconfig.model_list()` |
| `GET /api/modes` | `BuildAgent` / `PlanAgent` 的 `profile` |
| `POST /api/commands` | `anvil.commands.registry` |

### 10.1 关键实现提示

**发送消息必须复用同一个 agent 实例。** 每次请求新建 agent 会重新构造
prompt 和中间件 —— 而且 `create(checkpointer=...)` 是重活。按 thread_id 缓存：

```python
_agents: dict[str, BaseAgent] = {}

def get_agent(thread_id: str, mode: str) -> BaseAgent:
    key = f"{thread_id}:{mode}"
    if key not in _agents:
        cls = PlanAgent if mode == "plan" else BuildAgent
        _agents[key] = cls()
    return _agents[key]
```

**模式提示由 `anvil` 追加，Web 层不要重复加。**
`BaseAgent.with_reminder()` 已经处理了。Web 层只管传 `{"messages": [...]}`。

**并发控制。** 同一个 `thread_id` 同时只能有一个任务在跑，
否则 LangGraph 的 checkpoint 会互相覆盖。用 `asyncio.Lock` 按 thread 加锁，
冲突时返回 `409 busy`。

**SSE 要能断线重连。** 把已发出的事件按 thread 缓存（内存里，环形缓冲），
`GET /stream` 时先补发历史再跟进实时。

> **现状**：重连还没实现 —— `GET /api/sessions/{id}/stream` 目前只重放历史，
> 不跟进实时。见 `anvil/docs/frontend.md`。

---

## 附录：为什么 SSE 是管道写法而不是框架封装

这个界面是**双向对话**（多轮），不是单向任务（提交主题 → 等结果）：

| | 单向任务型 | `anvil.server` |
|---|---|---|
| 交互形态 | 提交主题 → 等报告 | 双向对话（多轮） |
| 状态 | 一次执行即结束 | 跨请求持续（checkpointer） |
| 事件 | 阶段进度 | 消息 + token + 工具调用 |
| 并发 | 多个 job 并行 | 单 thread 串行 |

两者的共同点只有 SSE 的**管道机制**（keep-alive、事件格式、断线处理），
业务逻辑完全不同 —— 对话式需要 checkpointer、按 thread 加锁、
工具调用事件合并，这些在任务型里都不存在。
