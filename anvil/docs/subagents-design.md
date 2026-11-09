# anvil subagent 设计草案

> 状态：**设计提案**，尚未实现。
> 调研依据：见 [`research/subagent-market-survey.md`](research/subagent-market-survey.md)。
> 本文档回答「怎么做」和「为什么这么做」，实现前需用户确认第 15 节的决策点。

---

## 1. 要解决的问题

anvil 现在是**单 agent + 旁路问答**结构：

| 形态 | 工具 | 特点 |
|---|---|---|
| `build` | read/edit/write/bash/web_search/fetch_url | 主会话 |
| `plan` | read/edit/write/web_search/fetch_url（写限计划目录） | 主会话的另一档 |
| `btw` | 无 | 旁路问答，只继承主历史快照 |

缺的是**真正的子代理**：父 agent 派一个专注的子任务出去，子代理有自己的
上下文、自己的权限、自己的结果格式，跑完把产物交回父 agent。

三个具体动机：

1. **上下文**。让子代理去读 20 个文件再回答，父会话不必承受这 20 个文件的
   内容。父只拿到子代理的结论。
2. **并行**。三个独立的调研任务可以同时跑，墙钟时间从 3T 变成 T。
3. **权限**。子代理可以有比父更窄的工具集（比如只读），也可以有更宽的
   （子代理写文件，父只拿路径）。

---

## 2. 调研结论摘要（哪些是硬事实）

完整表格在调研文档里，这里只留**对设计有约束力的部分**。

### 2.1 已一手复核的事实

**Claude Code**（`@anthropic-ai/claude-code` 的 `sdk-tools.d.ts` 与 `bin/claude.exe` 内嵌 schema）：

- `AgentInput` 字段：`description`、`prompt`、`subagent_type`、`model`、
  `effort`、`run_in_background`、`name`、`isolation: "worktree" | "remote"`。
- agent 定义文件的 frontmatter 字段：`description`、`model`（支持 `'inherit'`）、
  `tools`、`disallowedTools`、`skills`、`name`、内部还有 `depth`、
  `transcriptDir`、`init`。
- **`tools` 省略 = 继承父的全部工具**（官方描述原文：*"If omitted, inherits
  all tools from parent"*）。
- 子代理**不是完全隔离**：共享父会话 permission mode（frontmatter 可覆盖）、
  工作目录、父项目上下文。`isolation:"worktree"` 给文件系统级隔离，
  `"remote"` 给环境级隔离。
- `subagent_type: "fork"` 是**显式的共享上下文档位**，继承父模型和父 effort。
- `init` 字段（作为主会话时的首条消息）**在作为子代理时被忽略**。

**LangGraph**（`langgraph/types.py` 源码）：

- `Send(node, arg, timeout)` 的 `arg` **可以与主图 state 结构不同** ——
  worker 只拿到 `arg`。这就是上下文隔离机制。
- `Command(goto=[Send(...), ...])` 支持节点内动态 fan-out 且可同时带 `update`。
- 结果聚合靠 **state channel 的 reducer**，框架不自动去重、不加锁。
- `TimeoutPolicy`（`run_timeout` / `idle_timeout`）、`RetryPolicy`
  （`max_attempts=3`）、`CachePolicy`、`TracePolicy`（`omit_payload()`）。

### 2.2 横向结论

**双通道是主流**：小结果走文本，大产物走「落盘 + 回传路径」。

- Claude Code：`content[].text` 是主字段，但 Bash 超限输出走
  `persistedOutputPath`、异步 agent 走 `outputFile`、workflow 走 `transcriptDir`。
- pi-subagents：`output`（文本）+ `structuredOutput`（JSON）+
  `artifactPaths` + `outputMode:"file-only"`。
- LangGraph：worker 返回 dict 进 channel，reducer 归约。

纯文本回传会在大产物场景撑爆父上下文；纯路径回传则无法做小粒度聚合。
**两个都要。**

---

## 3. 设计原则

从 anvil 已有约定出发，不引入新的矛盾。

| 原则 | 依据 |
|---|---|
| **P1 system prompt 逐字节恒定** | `AGENTS.md` 硬约束；tools 在 messages 之前，改 tools 缓存全灭 |
| **P2 API 层永远绑全量工具** | 实测 6 工具 63 子集 prompt 一致；切换代价 1124 → 160 tokens |
| **P3 权限只在 guard 收窄** | `allowed_tools` 是唯一执行点，空集合 = fail-closed |
| **P4 模式提示走 messages 末尾** | 模式切换不改 prompt 前缀 |
| **P5 模型名不进 system prompt** | 切换模型不破缓存 |
| **P6 一切发给模型的内容是英文** | `AGENTS.md` |
| **P7 子代理默认不能编排子代理** | pi-subagents 的做法，防递归爆炸 |

### 3.1 与 Claude Code 的一处**有意分歧**

| 维度 | Claude Code | anvil | 决定 |
|---|---|---|---|
| `tools` 省略 | 继承父全部工具 | `allowed_tools=()` = 全拒 | **保持 fail-closed** |

理由：Claude Code 的 agent 定义是**用户手写的静态文件**，作者清楚自己要什么。
anvil 的子代理类型会越来越多，漏写 `tools` 的后果是「静默获得全部权限」——
这是 anvil 明确拒绝的失败模式（`base.py` 模块文档里写了「这是真发生过的风险」）。

沿用 anvil 现有做法：**权限用 allowlist（`tools`）+ 可选 denylist
（`disallowedTools`）**，两者都缺省时 = 全部拒绝。

---

## 4. 架构

### 4.1 分层

```
用户
  │
  ▼
父 agent (build / plan)
  │  调用 tool: subagent(agent="researcher", task="...")
  ▼
┌─────────────────────────────────────────────┐
│ anvil/subagents/                            │
│  ├── definition.py   agent 定义的加载与校验  │
│  ├── registry.py     发现 + 优先级 + 校验     │
│  ├── runner.py       派发、并发、预算、回收   │
│  ├── result.py       结果结构化 + 落盘        │
│  └── budget.py       令牌 / 工具 / 深度预算    │
└─────────────────────────────────────────────┘
  │  子 agent 实例（独立 thread_id）
  ▼
子 agent (BaseAgent 子类，allowed_tools 收窄)
  │  跑完写回
  ▼
结果：文本摘要 + 结构化 verdict + 产物路径
  │
  ▼
父 agent 的 tool 结果（ToolMessage）
```

### 4.2 子代理不是新概念，是 BaseAgent 的第三个实例

`anvil/agents/base.py` 已经把「三层工具」拆干净了：

```
prompt      build_prompt()      永远列全量工具（缓存恒定）
API 绑定     api_tools           永远绑定全量工具（缓存共享）
执行许可     allowed_tools       真正的差别在这里（护栏拦截）
```

子代理**完全复用**这个结构：

- `api_tools` = 全量（与 build/plan/btw 相同）→ **子代理的缓存前缀与主会话共享**
- `allowed_tools` = 子代理自己声明的白名单
- `build_prompt()` = **主会话的同一份 prompt**

这意味着：**子代理的 system prompt 与主会话逐字节相同**。缓存命中率不会因为
引入子代理而下降 —— 这是 anvil 现有架构最大的红利，必须保住。

> ⚠️ 代价要说清楚：子代理的 prompt 里会列全量工具，但它只能调白名单里的那几个。
> 与 build/plan 同理 —— 护栏拒绝只花 18 tokens，而裁工具每次切换花 1124。

### 4.3 子代理的专属 prompt：走 messages，不走 system prompt

子代理需要知道「你是谁、干什么、什么算完成」。这些**不能**进 system prompt
（P1）。

做法与 btw 完全一致（`anvil/agents/btw.py` 是现成范本）：

- 子代理定义文件（Markdown + frontmatter）→ 提供 **agent 身份说明**
- 这段说明作为**第一条 user 消息**注入子代理的 payload
- 后续任务是第二条 user 消息

于是子代理的请求形状：

```
system:  <与主会话逐字节相同>
messages:
  1. user: <agent 身份说明，来自定义文件正文>
  2. user: <具体任务，来自 tool 参数>
```

与 btw 的差别只有一个：btw 的第一条消息是 reminder，子代理的第一条消息是
**身份**。但两者都不碰 system prompt。

> 为什么用 user 消息而不是 system？provider 的缓存前缀是
> `tools → system → messages`，多一条 message 只影响 messages 段；改 system
> 会让整条链另起。这也是 anvil 处理模式提示（`middleware/reminder.py`）的
> 既有策略。

### 4.4 隔离边界

| 共享 | 隔离 |
|---|---|
| system prompt（逐字节相同） | 对话历史（子代理只看自己的） |
| API 工具声明（全量） | 工具执行权限（`allowed_tools`） |
| 工作目录（默认继承） | 会话存储（独立 `thread_id`） |
| 配置 / 模型（可覆盖） | checkpointer（独立） |

**不共享主会话历史**。与 btw 不同 —— btw 继承主历史快照是因为它是
「同一件事的旁路问一句」；子代理是「独立的一件事」，继承历史会把它撑爆，
也违背 P1（形状必须逐字节一致才能共享缓存）。

> 例外：可以支持 `fork` 档位（抄一份主历史进子代理）作为**显式**选项，
> 就像 Claude Code 的 `subagent_type:"fork"`。默认不开。

---

## 5. Agent 定义文件

### 5.1 位置与优先级

沿用 skills 的两级目录模型（`anvil/context/skills.py` 的 `skills_dirs`）：

```
<cwd>/.anvil/subagents/<name>.md      项目级，优先级高
~/.anvil/subagents/<name>.md          用户级
```

优先级：**项目级覆盖用户级**（与 skills 一致）。

### 5.2 frontmatter

```markdown
---
name: researcher
description: Read-only research over the web and the repo
model: inherit              # inherit | 具体模型名
tools: [web_search, fetch_url, read]
disallowedTools: [bash]
skills: [web-research]      # 预载技能
depth: 1                    # 本 agent 可被派发的最大深度
---

You are a research subagent.

Work rules:
- ...
```

字段语义：

| 字段 | 必填 | 含义 |
|---|---|---|
| `name` | ✅ | 标识名，`[a-z0-9-]+` |
| `description` | ✅ | 父 agent 判断该不该派它的一行摘要 |
| `model` | | `inherit`（默认）= 用父的模型；否则用指定的 |
| `tools` | | **白名单**。省略 = 全部拒绝（fail-closed，与 Claude Code 相反） |
| `disallowedTools` | | **黑名单**，在白名单基础上再挖掉 |
| `skills` | | 预载进子代理上下文的技能名 |
| `depth` | | 可被派发的最大深度，默认 1（即不能再派子代理） |

`depth` 采用 Claude Code 的**声明式**做法：定义文件自己声明能嵌套多深，
运行时校验 `父深度 + 1 <= depth`。

### 5.3 校验

沿用 skills 的 `SkillDiagnostic` 模式：**坏定义只告警，不阻止启动**。
但**权限字段**是例外 —— `tools` 解析失败当空集（fail-closed），不能当
「全部允许」。

---

## 6. 工具接口

### 6.1 `subagent` 工具签名

```python
subagent(
    agent: str,           # 定义名
    task: str,            # 任务正文
    description: str = "", # 3-5 词简述（给 UI 看）
    context: str = "",     # 额外上下文（父的观察）
    model: str = "",       # 覆盖定义里的 model
    run_in_background: bool = False,
) -> str
```

### 6.2 工具结果格式

**双通道**，按产物大小自动切换：

```
<结果摘要，≤ N 字符>

STATUS: ok | partial | error
SUMMARY: <一行结论>

ARTIFACTS:
- /path/to/report.md (12.4 KB)
```

- 小结果：只返回摘要
- 大结果：摘要 + 落盘路径，父 agent 用 `read` 按需取全文

### 6.3 结构化 verdict

**关键**：`ok=true` 只代表「子代理正常结束」，**不代表「任务意图被完成」**。

子代理必须返回带 verdict 的结果，父 agent 只认 verdict：

```json
{
  "status": "ok",              // ok | partial | blocked | error
  "summary": "...",
  "artifacts": ["path"],
  "findings": ["..."],
  "notes": "..."
}
```

父 agent 看到 `status: "blocked"` 就知道要自己接手，而不是误判为成功。

> 强制手段：子代理的收尾要求写进它的身份消息里（不是 system prompt），
> 并且**父 agent 只把 `status` 字段当作成功判据**。

---

## 7. 编排

### 7.1 三档（够用即可）

| 档 | 能力 | 场景 |
|---|---|---|
| L1 单发 | 派一个，等结果 | 绝大多数情况 |
| L2 并行 | 派 N 个，并发跑 | 多个独立调研 |
| L3 依赖图 | 阶段 fan-out → 汇合判定 → 条件回边 | 质量循环（review → revise） |

L3 依赖图用 LangGraph 的 `Send` + `Command(goto=...)` + reducer 表达。

> **注**：本项目早期有一个独立的 research→report 工作流用这套机制实现了
> L3（章节 fan-out → 评审 → 修订），但那个子项目已移除。L3 本身仍然是
> 可选的方案，只是 anvil 现在只做到 L2。

### 7.2 并发的实现选择

**选项 A：用 LangGraph `Send`**
- ✅ 图表达力强，可做依赖和回边
- ❌ 子代理的 thread/checkpoint 管理会变复杂
- ❌ anvil 的 `AgentRunner` 是**会话级**的（一个 thread 一个 agent 实例 + 一个锁），
  并行派发要改造 runner

**选项 B：`asyncio.gather` + 多个独立 `BaseAgent` 实例**
- ✅ 复用 `AgentRunner` 现有的「每线程一个 agent + 一把锁」模式
- ✅ 子代理之间无依赖，不需要图
- ❌ 表达不了 L3

**决定：先做 B，把 L3 留给显式的 workflow 脚本**（像 pi-subagents 的
`workflow` 那样，用脚本描述编排）。理由：anvil 的 `AgentRunner` 已经是
「thread_id → agent + lock」的字典结构，扩展成 N 个子代理线程是**加法**；
而接进 LangGraph 要重写 runner 的生命周期管理。**先简单，后扩展。**

### 7.3 并发上限

- 单次工具调用最多派 **N** 个（默认 4，可配）
- 全局同时运行的子代理上限（默认 8）
- 超限时**排队**，不报错 —— 排队对用户无感，报错会打断模型

### 7.4 深度护栏

```
父 (depth 0) → 子 (depth 1) → 孙 (depth 2)
```

- 子代理的 `allowed_tools` **不含** `subagent` 工具（默认）→ 物理上无法嵌套
- 显式授权时仍受 `depth` 校验：父深度 + 1 > 定义里的 `depth` → 拒绝

两道防线：**默认不给工具**（主）+ **运行时校验**（次）。

---

## 8. 预算控制

### 8.1 三档预算

```python
Budget(
    timeout_ms=900_000,                      # 整体墙钟
    tool_budget=ToolBudget(soft=40, hard=60), # 工具调用次数
    token_budget=TokenBudget(soft=100_000, hard=150_000),
    max_depth=2,
)
```

### 8.2 soft / hard 语义

- **soft 到达** → 给子代理发一条提醒（走 messages，不动 prompt）：
  *"You have used most of your tool budget. Wrap up and report."*
- **hard 到达** → **拒绝后续工具调用**（护栏层），让子代理自己收尾。
  **不强杀**在跑的调用 —— 杀掉会留下半个产物。

这与 pi-subagents 的 `usageBudget.tokens:{soft,hard}` 语义一致：
硬预算耗尽 → 拒绝后续**启动**，不强杀在跑的。

### 8.3 超时

- 用 asyncio 协作式取消（LangGraph 文档明确：同步阻塞代码不会及时触发）
- 子代理的工具里**禁止长阻塞同步调用** —— `anvil/tools/bash.py` 已经是
  subprocess，检查它是否同步阻塞事件循环
- 超时后子代理返回 `status: "partial"`，父 agent 拿到已有产物

### 8.4 重试

- 只对可重试错误重试
- **429 / 配额用尽不重试** —— 早点失败走降级，不要卡在配额上重试到超时

---

## 9. 上下文与缓存

### 9.1 关键不变量

子代理的请求形状必须是：

```
tools:   全量 6 个工具（与主会话相同）      → 缓存前缀段 1 命中
system:  与主会话逐字节相同                 → 缓存前缀段 2 命中
messages: [身份消息, 任务消息]              → 段 3，每次不同（无所谓）
```

**子代理之间也应该共享缓存**：如果 3 个子代理用同一个 agent 类型，
它们的 `tools` + `system` 完全相同 → 共享同一条缓存前缀。只有 `messages`
段不同（那是必须的）。

> 这与 anvil 现有的「6 工具 63 子集 prompt 逐字节一致」实测是同一个道理。

### 9.2 验证方法

复用 `anvil/commands/_probes/_tools_cache_order.py` 的测量方法：
同一个 agent 类型派发 3 个任务，实测 cached token 比例。

**验收标准**：第 2、3 个子代理的 cached 比例应接近主会话水平
（不是 0）。如果掉到 0，说明 identity 消息里有变量内容（比如带了
model name 或时间戳）—— 那是要修的 bug。

### 9.3 身份消息的字节稳定性

子代理身份消息由**定义文件正文**生成 → 对同一个 agent 类型是恒定的。
任务消息每次不同，但它是**最后**一条，前面的段仍命中。

> ⚠️ 陷阱：身份消息里**不能**带「你被 build agent 派发」这类含运行时
> 信息的措辞，否则 messages 段会漂移。要带，就带在**任务消息**里。

---

## 10. 产物落盘

### 10.1 目录

```
~/.anvil/subagents/<run_id>/
  ├── result.json        # 结构化 verdict
  ├── output.md          # 子代理的最终文本
  └── transcript.jsonl   # 完整消息历史
```

`run_id` 格式：`YYYYMMDD-xxxx`（与 anvil 会话 ID 同款）。

### 10.2 何时落盘

- **总是**落盘 —— 即使结果很小。这样父 agent 随时可以 `read` 全文。
- 返回给父的是**摘要 + 路径**；父 agent 需要细节时自己 `read`。

这与 Claude Code 的 `outputFile` / `persistedOutputPath` 同构。

### 10.3 transcript

`transcript.jsonl` 记完整消息历史（不记 reasoning 内容 —— 那是模型的
内部思考，pi-subagents 也不记）。用途：出问题时复盘。

---

## 11. 与 anvil 现有组件的复用

| 组件 | 复用方式 |
|---|---|
| `BaseAgent` | 直接继承，只覆盖 `allowed_tools` |
| `allowed_tools` / `api_tools` 三层 | 完全复用 |
| `AgentProfile` | 加一个 `subagent` profile |
| `AgentRunner` | 加「子代理线程」这一类；`thread_id` 命名空间隔离 |
| `default_middleware` | 加 `subagent` 预算护栏；`guard.py` 已是唯一执行点 |
| `discover_skills` / `parse_frontmatter` | **直接复用** —— agent 定义和 skill 定义是同一个格式家族 |
| `ContextVar` 的 `TOOL_ROOT` | 子代理的工作目录注入 |
| `anvil/docs/prompt-cache.md` | 记录子代理的缓存测量 |
| `CommandRegistry` | 加 `/subagents` 命令列出可用 agent |

> `anvil/context/skills.py` 的 `parse_frontmatter` 和 `discover_skills`
> **可以直接复用**：agent 定义文件是「frontmatter + 正文」的同构格式。
> 需要改的只是「发现目录」和「字段白名单」。

---

## 12. 前端

### 12.1 子代理卡片

在 `ToolCard.vue` 里加 `subagent` 专用展示：

```
┌─────────────────────────────────────┐
│ ▸ researcher                        │
│   调研 LangGraph 的 Send 语义         │
│   ✓ 完成 · 3 个产物 · 4.2s          │
└─────────────────────────────────────┘
```

展开显示：verdict 状态、摘要、产物路径列表。

### 12.2 状态

`subagent` 工具卡需要一个「运行中」状态（长任务）。复用现有
`tool_start` / `tool_end` SSE 事件即可 —— 但 SSE 里需要带子代理名。

> `EventType` 需要新增一个字段还是复用现有的？倾向**复用** `tool_start`，
> 在 payload 里多带一个 `agent` 字段。`Event` 是 dataclass，改字段要同步
> 前端 `useChat.js`。

---

## 13. 安全

| 风险 | 对策 |
|---|---|
| 递归爆炸 | 子代理默认**没有** `subagent` 工具 + `depth` 运行时校验 |
| 权限放大 | `allowed_tools` 白名单，缺省全拒 |
| 路径逃逸 | 复用 `guard.py` 的 `_PATH_TOOLS` + `writable_dirs` 校验 |
| 无限循环 | 工具预算 hard 档 + 超时 |
| 产物覆盖 | 每次 run 独立目录 |

---

## 14. 实现顺序（建议）

1. **`anvil/subagents/definition.py` + `registry.py`**
   复用 skills 的 frontmatter 解析；定义加载、优先级、校验。
   → 可以先独立测试，不碰运行时。

2. **`anvil/subagents/result.py`**
   结构化 verdict + 落盘目录。

3. **`anvil/subagents/runner.py`**
   派发单个子代理（先不支持并发），复用 `BaseAgent` + `AgentRunner`。

4. **`anvil/tools/subagent.py`**
   工具入口 + 护栏接入。**注册进 `ALL_TOOL_NAMES`**。

   > ⚠️ 关键：`ALL_TOOL_NAMES` 变化会改 `STABLE_TOOL_ORDER`，进而改
   > system prompt 里的 `<tools>` 段 → **缓存前缀失效一次**。这是可接受的
   > （一次性），但要**在同一个 commit 里改完 prompt 模板和工具列表**，
   > 不要分两次改。

5. **并发 + 预算**

6. **前端卡片**

7. **文档**：`anvil/docs/subagents.md`

---

## 15. 需要用户确认的决策点

| # | 问题 | 我的建议 |
|---|---|---|
| 1 | `tools` 省略时是「全拒」还是「继承父」？ | **全拒**（fail-closed） |
| 2 | 子代理默认能否编排子代理？ | **不能**（`depth` 默认 1） |
| 3 | 子代理默认能否写文件？ | 取决于定义文件；提供 `disallowedTools` 黑名单 |
| 4 | 子代理是否继承主会话历史？ | **不继承**（`fork` 作为显式可选档位） |
| 5 | 子代理的模型 | 默认 `inherit`；允许按定义覆盖 |
| 6 | 并发上限 | 单次 4 个，全局 8 个 |
| 7 | 子代理产物目录 | `~/.anvil/subagents/<run_id>/` |
| 8 | 是否需要 `/subagents` 命令列出可用 agent | 需要 |

---

## 16. 待验证的技术风险

| 风险 | 怎么验 |
|---|---|
| 子代理的缓存命中率会不会掉到 0 | 用 `_probes/_tools_cache_order.py` 的方法实测 3 连发 |
| 子代理的 system prompt 真的与主会话逐字节相同 | 写测试断言两者相等 |
| ~~并发子代理会不会撞 `ContextVar` 的 `TOOL_ROOT`~~ | **已实测通过**，见 16.1 |
| ~~`AgentRunner` 的 per-thread lock 能否直接复用~~ | **已核实：可以**，见 16.3 |
| ~~bash 工具是否阻塞事件循环~~ | **已核实：不会**，见 16.2 |

### 16.1 已实测：`TOOL_ROOT` 不会被并发子代理串台

`anvil/tools/_common.py` 的 `_TOOL_ROOT` 用 `ContextVar` + `tool_scope()`
（`set`/`reset` 配对）实现。担心的是：并发子代理各自设不同的 tool root，
同步工具经线程池执行时会读到别人的目录。

**实测通过**。探针（两个并发 task 各自 `use_tool_root()`，调用同步 `@tool`
读自己的 root）：

```text
A->D:\...\_probe_root_a
B->D:\...\_probe_root_b
after-scope root: D:\edge\projects\project\langgraph-demo
RESULT: PASS
```

A 看到 A 的目录，B 看到 B 的目录，退出 scope 后恢复默认。

**为什么成立**：LangChain 对同步工具的处理是

```python
# .venv/Lib/site-packages/langchain_core/tools/base.py:932
return await run_in_executor(None, self._run, *args, **kwargs)
```

而 `run_in_executor` 在用默认 executor 时会拷贝 context：

```python
# .venv/Lib/site-packages/langchain_core/runnables/config.py:707
return await asyncio.get_running_loop().run_in_executor(
    None,
    cast("Callable[..., T]", partial(copy_context().run, wrapper)),
)
```

`copy_context().run(wrapper)` 在**线程里**执行时会带上拷贝来的 context，
所以 `_TOOL_ROOT` 传得下去。

**副作用也要记住**：`run_in_executor` 拷贝的是**调用时刻**的 context。
所以 `tool_scope()` 必须在**调用工具之前**进入作用域，不能在之后才设 ——
否则工具看到的是默认值 `Path.cwd()`，而不是会话的工作区。

### 16.2 同步工具不阻塞事件循环

`anvil/tools/bash.py` 等是同步 `@tool`（`def bash(...)`）。因为走线程池
（见 16.1），并发子代理**不会**因为同步 bash 而互相阻塞。

线程池默认大小是 `min(32, cpu_count + 4)`（本机 32）。并发子代理数超过它
时工具调用会排队 —— 这本身就是天然的背压。

### 16.3 已核实：`AgentRunner` 的锁是 per-thread 的

```python
def lock(self, thread_id: str) -> asyncio.Lock:
    if thread_id not in self._locks:
        self._locks[thread_id] = asyncio.Lock()
    return self._locks[thread_id]
```

锁**按 thread_id 存字典**。子代理用独立 thread_id（如
`<parent>#sub-<run_id>`），因此：

- 并发的多个子代理各拿各的锁 → **不会互相阻塞** ✅
- 父会话的锁与子代理的锁互不相干 ✅

所以「并发 = 多个独立 thread」与现有 runner 结构**天然兼容**，不需要改
锁语义。只需要：

- `thread_id` 命名空间隔离（`#sub-` 前缀，和 btw 的 `#btw` 同款思路）
- 子代理的 checkpointer 用独立 thread_id（否则污染主会话历史）

### 16.4 已核实：新增工具会改 system prompt

`stable_tool_names()` 的实现（`anvil/context/prompt.py:229`）：

```python
ordered = [n for n in STABLE_TOOL_ORDER if n in TOOL_PROMPTS]
extra = sorted(n for n in TOOL_PROMPTS if n not in ordered)
return ordered + extra
```

所以新增 `subagent` 工具必须**同时**改两处：

- `TOOL_PROMPTS` —— 否则模型在 `<tools>` 段里看不到它
- `STABLE_TOOL_ORDER` —— 否则它会被追加到**末尾**，顺序与设计不符

**后果**：`<tools>` 段内容改变 → system prompt 改变 → **所有会话的缓存前缀
失效一次**。

这不是 bug，是必然代价（工具集变了，声明就该变）。但要：

1. 工具、prompt 模板、`STABLE_TOOL_ORDER` **在同一个 commit 里改完**。
2. 在 `anvil/docs/prompt-cache.md` 里记一笔这次失效。
3. 上线后跑一次缓存测量，确认新前缀稳定。

> 顺带说明：现有 6 个工具的实测是「63 个子集 prompt 逐字节一致」——
> 那是在**工具集固定**的前提下测的。**新增工具本身就会改 prompt**，
> 这与「裁剪工具集」是两回事，不要混淆。

---

## 17. 与调研文档的关系

- 调研文档：[`research/subagent-market-survey.md`](research/subagent-market-survey.md)
  —— 市场对比、证据等级、Claude Code 的逐字 schema 摘录
- 本文档 —— anvil 的具体设计
