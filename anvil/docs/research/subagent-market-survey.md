# 主流 coding agent / 多代理框架的 subagent 实现调研

> 说明：本文以**官方一手来源**为主（Claude Code npm 包 `sdk-tools.d.ts` 的工具 schema、LangGraph 1.x `langgraph/types.py` 源码、本项目 `report_agent` 实现）。凡未能由一手材料确认的字段/机制，一律标注「**未确认**」。
> 调研环境限制：本次运行中的 `web_search` 因当前会话模型（`trae-minimax-m3.1-flash-solo`，`openai-completions`）不支持 provider-native search 而不可用（pi-web-search 要求 `deepseek` / `google-generative-ai` / `xai` / `openai-responses` / `anthropic-messages` / `ollama` 等），且模型注册表在会话启动时固化、无法热加载新的 provider。因此**Codex CLI、Cursor、Windsurf、Cline、Roo Code、Continue、AutoGen、CrewAI、Aider、OpenHands、SWE-agent 及云端 agent 的部分机制依赖公开文档记忆，标注为「未确认」**。

---

## 1. 总览对比表

| 系统 | 隔离方式 | system prompt 来源 | 工具控制 | 结果回传 | 上下文隔离 | 并行 | 预算控制 |
|---|---|---|---|---|---|---|---|
| **Claude Code** | 独立子会话；可选 `isolation:"worktree"` 临时 git worktree，或 `isolation:"remote"` 云端 | 子代理定义文件 frontmatter + 正文；父会话 CLAUDE.md 按层继承（未逐条确认继承矩阵） | agent 定义 frontmatter 可限定工具；`AgentInput.mode` 已 deprecated，子代理继承父会话 permission mode，但「agent-definition frontmatter may override it」 | `AgentOutput.content[].text`（文本）+ `toolStats` + `usage` + `totalTokens`/`totalDurationMs`；`async_launched`/`remote_launched` 分支只回 `agentId`/`outputFile`/`sessionUrl` | 是（子会话独立 message 列表）；`subagent_type:"fork"` 可继承父会话上下文 | 是。`run_in_background` 默认 true，完成后通知父会话 | 有 usage 统计（`totalTokens`、`usage.input_tokens/output_tokens`）；无硬性 token 上限字段（未确认） |
| **OpenAI Codex CLI** | 未确认（本地未安装 `@openai/codex`） | 未确认（一般指向 `AGENTS.md`） | 未确认（`config.toml` 角色/权限配置） | 未确认 | 未确认 | 未确认 | 未确认 |
| **Cursor / Windsurf** | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 |
| **Cline / Roo Code** | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 |
| **Continue** | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 |
| **AutoGen** | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 |
| **CrewAI** | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 |
| **LangGraph** | **进程内**；节点是同一个 Pregel 图里的 task，非独立进程 | 节点内自行构造 prompt（`prompter.py` 模板） | 节点自行绑定工具；无框架级 allowlist | 节点返回值写入 state channel，由 reducer 归约 | **状态隔离**：worker 节点只收到 `Send(node, arg)` 传入的 `arg`，不是全量 state | **是**：`Send` 动态 fan-out，同一 super-step 内并发 | 有：`RetryPolicy`、`TimeoutPolicy`（`run_timeout`/`idle_timeout`）、`CachePolicy`；轮次上限由业务代码控制 |
| **LangChain** | 未确认（框架层无独立子会话原语） | Prompt template / `with_structured_output` | 未确认 | Runnable 返回值 | 未确认 | 未确认（需靠 LangGraph） | 未确认 |
| **Aider** | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 |
| **OpenHands** | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 |
| **SWE-agent** | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 |
| **GitHub Copilot Workspace** | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 |
| **Devin** | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 |
| **Jules** | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 |
| **Cursor Background Agent** | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 |
| **（参照）pi-subagents**（本地已装，非本次范围） | 前台=父进程内独立 child session；后台=detached runner 进程；`worktree: true` 分配独立 git worktree | YAML frontmatter + 正文；`systemPromptMode: replace` 可整体替换 | frontmatter `tools` allowlist；默认子代理**不注册** `subagent` 工具 | `output`（文本）+ `structuredOutput`（JSON）+ `artifactPaths` + `outputReference` | 是：`fresh`（全新上下文）/ `forked`（继承父历史）；子上下文过滤掉父级编排消息与 `subagent` 工具历史 | 是：`runs.all([...])` 返回**有序数组**；`runs.lanes([...])` 多条独立泳道 | **强**：`timeoutMs`、`toolBudget:{soft,hard}`、`usageBudget.tokens:{soft,hard}`、`maxSubagentDepth`（默认 2 层）、`maxThinking` |

---

## 2. 逐系统详解

### 2.1 Claude Code（证据最充分）

**Agent 工具（= Task / subagent 启动器）输入 schema**，来自 npm 包 `@anthropic-ai/claude-code@2.1.310` 的 `sdk-tools.d.ts`：

```ts
export interface AgentInput {
  description: string;            // 3-5 词任务简述
  prompt: string;                 // 交给 agent 的任务正文
  subagent_type?: string;         // 选哪个专用 agent
  model?: "sonnet" | "opus" | "haiku" | "fable";
  effort?: "low" | "medium" | "high" | "xhigh" | "max";
  run_in_background?: boolean;    // 默认 true
  name?: string;                  // 可被 SendMessage({to: name}) 寻址
  team_name?: string;             // 已废弃并忽略
  mode?: "acceptEdits" | "auto" | "bypassPermissions" | "default" | "dontAsk" | "plan";  // 已废弃并忽略
  isolation?: "worktree" | "remote";
}
```

关键注释（原文，直接证据）：
- `model`：「Optional model override for this agent. Takes precedence over the agent definition's model frontmatter and the configured default subagent model. If omitted, uses the agent definition's model, else the default (inherits from the parent unless a default subagent model is configured). **Ignored for `subagent_type: "fork"` — forks always inherit the parent model.**」
- `effort`：「Ignored for `subagent_type: "fork"`: a fork runs at your own effort.」
- `run_in_background`：「Agents run in the background by default; you will be notified when one completes. Set to false only when your very next action depends on this agent's result and nothing else could usefully happen while it runs.」
- `mode`：「Deprecated; ignored. **Subagents inherit the parent session's permission mode; agent-definition frontmatter may override it.**」
- `team_name`：「Deprecated; ignored. The session has a single implicit team.」
- `isolation`：「"worktree" creates a temporary git worktree so the agent works on an isolated copy of the repo. "remote" launches the agent in a remote cloud environment (always runs in background; availability is gated).」

**结果回传（`AgentOutput` 三态）**：
1. `status: "completed"` — 含 `agentId`、`agentType`、`content: [{type:"text", text, citations?}]`、`resolvedModel`、`modelsUsed`（长度 >1 表示中途换过模型）、`totalToolUseCount`、`totalDurationMs`、`totalTokens`、`usage`（含 `input_tokens`/`output_tokens`/`cache_creation_input_tokens`/`cache_read_input_tokens`/`server_tool_use`）、`toolStats`（`readCount`/`searchCount`/`bashCount`/`editFileCount`/`linesAdded`/`linesRemoved`/`otherToolCount`/`frameCount`）、`prompt`、`worktreePath`、`worktreeBranch`。
2. `status: "async_launched"` — 只有 `agentId`、`description`、`resolvedModel`、`modelsUsed`、`prompt`、`outputFile`、`canReadOutputFile`。
3. `status: "remote_launched"` — `taskId`、`sessionUrl`、`description`、`prompt`、`outputFile`。

**回答「Claude Code subagent 是否完全隔离会话、共享什么」**：
- **不是完全隔离**。它是一个**独立子会话**（独立 message 列表、独立工具调用记录），但共享：① 父会话的 **permission mode**（除非 agent 定义 frontmatter 覆盖）；② 工作目录/仓库（除非 `isolation:"worktree"`）；③ 父会话的 CLAUDE.md 上下文（继承矩阵未逐条确认）；④ 可通过 `name` 被 `SendMessage` 寻址，与父会话构成「单一隐式 team」。
- 提供 `subagent_type: "fork"` 这一变体，**刻意打破隔离**——fork 继承父模型、继承父 effort、可访问父会话历史。这说明官方把「隔离」做成可选档位，而非一刀切。

**并行与编排**：
- 多个 Agent 调用天然并发（`run_in_background` 默认 true，完成后**通知**父会话，而非阻塞轮询）。
- `Workflow` 工具提供脚本化编排：`WorkflowInput` 支持 `script`（自包含脚本，必须以 `export const meta = { name, description, phases }` 开头，脚本体用 `agent()` / `parallel()` / `pipeline()` / `phase()`）、`name`（内置或 `.claude/workflows/`）、`args`（注入为全局 `args`）、`scriptPath`（脚本落盘路径，便于迭代复用）、`resumeFromRunId`（续跑，`agent()` 调用在 prompt/opts 未变时**返回缓存结果**，只有改过或新增的才重跑）。
- `WorkflowOutput` 返回 `status: "async_launched" | "remote_launched"`、`taskId`、`taskType`（`local_workflow` = 进程内，`remote_agent` = 派发到 CCR 云端）、`runId`、`workflowName`、`transcriptDir`（**子代理 transcript 落盘目录**）、`scriptPath`、`sessionUrl`、`warning`、`error`（语法检查失败）。
- `EnterWorktreeInput` / `ExitWorktreeInput` 提供 worktree 生命周期：`name` 或 `path` 互斥进入；退出时 `action: "keep" | "remove"`，`remove` 且有未提交改动时需 `discard_changes: true`，否则拒绝并列出。

**超大结果的处理（对 Codex 问题的同构答案）**：Claude Code 的通用手法是**把大输出落盘、只回路径**：`BashOutput.persistedOutputPath` + `persistedOutputSize`（「Path to the persisted full output in tool-results dir (set when output is too large for inline)」）、`rawOutputPath`（「Path to raw output file for large MCP tool outputs」）、`GlobOutput.truncated`/`totalMatches`/`countIsComplete`（默认截断到 100 个文件）、`GrepOutput.head_limit`（默认 250 行）、`FileReadOutput.file.truncatedByTokenCap`（超 token 上限自动分页，返回部分首页）。子代理异步时也用 `outputFile` 让父代理用 Read/Bash 去查，而不是把全文塞进上下文。

### 2.2 LangGraph（源码级确认）

**`Send`（`langgraph/types.py`）** — 动态 fan-out 的核心原语：

> "A message or packet to send to a specific node in the graph. The `Send` class is used within a `StateGraph`'s conditional edges to dynamically invoke a node with a custom state at the next step. Importantly, **the sent state can differ from the core graph's state**... One such example is a 'map-reduce' workflow where your graph invokes the same node multiple times in parallel with different states, before aggregating the results back into the main graph's state."

字段：`node: str`（目标节点）、`arg: Any`（传给该节点的状态/消息）、`timeout: TimeoutPolicy | None`（本次 pushed task 的超时策略，不填则用节点自身策略）。

官方 docstring 示例（直接证据）：
```python
class OverallState(TypedDict):
    subjects: list[str]
    jokes: Annotated[list[str], operator.add]

def continue_to_jokes(state: OverallState):
    return [Send("generate_joke", {"subject": s}) for s in state["subjects"]]

builder.add_conditional_edges(START, continue_to_jokes)
builder.add_node("generate_joke", lambda state: {"jokes": [f"Joke about {state['subject']}"]})
```
关键点：**`Send` 的 `arg` 可以与主图 state 结构不同**，因此 worker 节点拿到的是**裁剪过的输入**，而不是全量 state——这就是 LangGraph 的上下文隔离机制。

**`Command`（`langgraph/types.py`）** — 节点内动态跳转 + 状态更新：

```python
@dataclass(**_DC_KWARGS)
class Command(Generic[N], ToolOutputMixin):
    graph: str | None = None          # None=当前图, Command.PARENT=最近的父图
    update: Any | None = None         # 状态更新
    resume: dict[str, Any] | Any | None = None  # 配合 interrupt() 恢复
    goto: Send | Sequence[Send | N] | N = ()     # 节点名 / 节点名序列 / Send / Send 序列
    PARENT: ClassVar[Literal["__parent__"]] = "__parent__"
```
docstring 明确 `goto` 可为：「Name of the node to navigate to next / Sequence of node names / `Send` object / Sequence of `Send` objects」。因此 `Command(goto=[Send(...), Send(...)])` 是**节点内部**触发的动态 fan-out——比 `add_conditional_edges` 的 `Send` 更灵活，因为它同时携带 `update`。

**结果聚合**：靠 **state channel 的 reducer**。LangGraph 1.x 的 channel 写入语义由 `Annotated[T, reducer]` 决定；多 worker 同 super-step 写入同一 channel 时由 reducer 归约。本项目 `report_agent/state.py` 是该模式的完整实例：

```python
notes:   Annotated[dict[str, str], operator.or_]          # 章节标题 -> 调研笔记
sources: Annotated[dict[str, list[str]], operator.or_]
drafts:  Annotated[dict[str, str], operator.or_]          # 章节标题 -> 章节正文
reviews: Annotated[dict[str, list[str]], operator.or_]
progress: Annotated[list[dict], operator.add]              # 进度事件
```
worker 节点只返回 `{章节标题: 产物}` 的一小片 dict，由 `operator.or_` 合并回主 state——**因此同一阶段跑多少个 worker 都不会互相覆盖**（这是 map-reduce 聚合的教科书写法）。

**上下文隔离**：`research_single` / `write_single` / `review_single` / `revise_single` 收到的是 `ResearchTask` / `WriteTask` / `ReviewTask` / `ReviseTask`（`state.py` 中的独立 TypedDict），字段分别是 `topic/title/description/keywords`、`title/description/notes/topic/report_title`、`title/draft/description/topic`、`title/draft/issues/notes/topic/description`——**不含**其它章节的草稿、评审意见。

**并行**：`Send` 返回列表 ⇒ 同一 super-step 内并发执行；`graph.arun_stream()` 同时订阅 `updates`（节点增量）与 `values`（状态全量快照）两种流。

**预算控制**（`types.py` 一手确认）：
- `RetryPolicy`：`initial_interval=0.5`、`backoff_factor=2.0`、`max_interval=128.0`、`max_attempts=3`、`jitter=True`、`retry_on=default_retry_on`。
- `TimeoutPolicy`：`run_timeout`（单次节点尝试的硬墙钟）、`idle_timeout`（无进展上限）、`refresh_on: "auto" | "heartbeat"`；`Send` 可为单次 pushed task 单独指定 timeout。文档注明超时依赖 asyncio 取消，**同步阻塞代码不会及时触发**。
- `CachePolicy`：`key_func`（默认 pickle 哈希）、`ttl`。
- `TracePolicy`：`process_inputs`/`process_outputs` 可**裁剪 trace 中记录的 payload**（不影响实际传值），配 `omit_payload()` 可完全丢弃——这是控制大 payload 落 trace 的官方手段。
- `Durability`：`"sync" | "async" | "exit"`，控制 checkpoint 持久化时机。
- 业务级轮次上限：`max_revisions`（本项目 `REPORT_MAX_REVISIONS`，默认 2），`assess` 节点判断「有待修订 且 未达上限」才回到 revise。

**`Command.PARENT` + 子图**：LangGraph 支持子图作为节点，`Checkpointer` 可为 `True`/`False`/`None`（`None` 继承父图）——这是**子代理状态隔离**的框架级原语。

### 2.3 OpenAI Codex CLI

本次调研**未能确认**任何一手字段。本机不存在 `C:\Users\37639\.codex`，`@openai/codex` 未安装成功（npm 目录下只有空壳 `package.json`）。因此以下均为**未确认**：
- `config.toml` 中 agent profile 的确切字段名；
- `AGENTS.md` 的层级继承规则；
- 子代理是否走独立进程/会话；
- 大结果是否落盘、截断阈值是多少；
- 是否有并行 fan-out 原语。

**参考性旁证**（来自本机 pi-subagents 文档中「两个 Claude Code 适配器」与 `openai-codex-responses` API 的描述）：Codex 类模型在 pi-web-search 中通过 `openai-codex-responses` API 暴露原生 web search，且 `fast: true` 会把请求发到 OpenAI priority service tier（更高配额/更贵）——说明 Codex 侧的**配额/服务档位**是可被外部编排器显式控制的。但这是 pi 的封装，不能等同于 Codex CLI 自身的 subagent 预算机制。

### 2.4 Cursor / Windsurf / Cline / Roo Code / Continue

**全部未确认**。本次无法取得这些产品的一手文档或源码。定性判断（标注为**研究者推断**，非来源直述）：这一类「IDE 内置 agent」普遍提供 **agent mode / 自定义 agent 配置文件**（自定义 system prompt + 工具白名单 + 模型选择），但**是否提供真正的「父代理 spawn 独立子会话并回收其产物」的子代理原语**，在缺乏一手材料时不应断言。

### 2.5 AutoGen / CrewAI

**全部未确认**（无本地安装、无一手文档）。可确认的框架定位（研究者推断）：二者均属「显式编排的多代理框架」——AutoGen 以 conversable agent + group chat 为主，CrewAI 以 role/task/crew/process 为抽象；两者都把「隔离」做在**消息历史与角色边界**上（每个 agent 维护自己的 message list，按需共享），而非进程/会话级隔离。

### 2.6 LangChain

LangChain 层未提供独立的子代理原语；`with_structured_output(PydanticModel)` 是保证子代理结果**可解析**的官方手段（本项目在 plan/write/review/revise/assemble 各阶段统一使用），`PromptTemplate`/`Runnable` 负责 prompt 构造。子代理的会话隔离与并行需上移到 LangGraph。

### 2.7 Aider / OpenHands / SWE-agent

**全部未确认**。定性判断（研究者推断）：三者均以**单进程单 agent + 仓库级编辑**为核心，历史较长的一类框架通常**没有**一等公民的父子代理 fan-out 原语；多代理能力多为后期叠加。OpenHands 另有 runtime/sandbox 概念（agent 在隔离环境内执行），但这与「子代理隔离」是不同维度。

### 2.8 云端 / 异步 agent（Copilot Workspace、Devin、Jules、Cursor Background Agent）

**全部未确认**。定性判断（研究者推断）：这类系统的本质是「父会话提交任务 → 云端独立环境执行 → 通过 PR / 报告回传」，因此**隔离在环境级、结果以产物（PR/文件路径）而非长文本回传**是主流做法——与本地 CLI 框架形成对照。Claude Code 的 `isolation:"remote"` + `status:"remote_launched"`（返回 `sessionUrl`、`taskId`、`outputFile`）是同一模式的可确认实例。

---

## 3. 横向结论

### 3.1 主流是「子代理写文件并返回路径」还是「返回文本」？

**分场景，但总体趋势是「文本为主 + 大产物走路径」**：

- **纯文本回传仍是主流的默认路径**。Claude Code `AgentOutput` 的主字段是 `content: [{type:"text", text}]`；LangGraph 节点返回值直接进 state channel；pi-subagents 的 `output` 是文本，`structuredOutput` 是可选的 JSON 补充。
- **「写文件 + 返回路径」是编码类场景的并行分支**：当子代理被要求修改代码、彼此并行且需要隔离时，**产物路径/分支标识才是真正的交付物**，文本只是摘要。Claude Code 的 `AgentOutput` 同时带 `worktreePath`/`worktreeBranch`，`async_launched` 分支只给 `outputFile`（让父代理去读），`WorkflowOutput` 带 `transcriptDir`；pi-subagents 用 `output`（文件）+ `outputMode: "file-only"` + `artifactPaths` + `outputReference`；LangGraph 侧则是 worker 写回 state dict（键=章节标题）。
- **更准确的表述**：主流系统采用**双通道**——「**结构化/摘要文本** 进上下文」+「**大体积产物** 落盘并回传引用（路径/URL/分支） 进上下文」。纯文本回传会在大产物场景撑爆父上下文，纯路径回传则无法做小粒度聚合。

### 3.2 Claude Code subagent 的隔离边界

见 2.1。结论：**独立子会话（独立 message/tool 记录）+ 共享 permission mode、工作目录、父项目上下文、隐式 team 寻址**；`subagent_type:"fork"` 是显式的「共享上下文」档位（继承父模型与父 effort）；`isolation:"worktree"` 提供文件系统级隔离，`isolation:"remote"` 提供进程+环境级隔离。**官方没有「完全隔离且不共享任何东西」的档位**——这是刻意的设计取舍：既保证子代理可控可审，又保留协作所需的最小共享面。

### 3.3 LangGraph `Send` / `Command(goto=...)` 的动态 fan-out 与结果聚合

- **两种动态 fan-out 入口**：`add_conditional_edges(START, fn)` 返回 `[Send(...)]`（图级静态边上的动态分派）；`Command(goto=[Send(...), ...])`（节点内动态分派，可同时带 `update`）。`Command.goto` 也可传节点名序列，或 `Command(graph=Command.PARENT, ...)` 跳到父图。
- **隔离**：`Send(node, arg)` 的 `arg` **可与主图 state 结构不同**——worker 只拿到 `arg`，天然做到上下文隔离与最小化传递。
- **聚合**：写回同一 state channel，由该 channel 的 reducer 归约。`Annotated[dict[str, T], operator.or_]` 按 key 合并（互不覆盖）；`Annotated[list[T], operator.add]` 追加。**并发写同 key 的覆盖问题由 reducer 语义决定，不是框架自动加锁。**
- **执行时机**：同一 super-step 内并发；`Send` 可带独立 `timeout`。
- **陷阱**（本项目已踩过并规避）：`operator.add` 用于 dict 会报类型错误；`operator.or_` 是**浅层合并**，嵌套结构不深合并；`Send` 的 `arg` 若传了全量 state，等于绕过隔离。

### 3.4 Codex 遇到超大结果如何避免塞爆上下文

**未确认**（无一手材料）。但同类系统的可确认做法（Claude Code 一手确认）给出了通用解法，可作为设计参考：
1. **落盘 + 回传引用**：超限输出写入 tool-results 目录，返回 `persistedOutputPath` + `persistedOutputSize`（Bash）、`rawOutputPath`（MCP）、`outputFile`（异步 agent）、`transcriptDir`（workflow）。
2. **按需分页**：`FileReadOutput.file.truncatedByTokenCap`（超 token 上限自动分页，返回首页 + `numLines`/`startLine`/`totalLines`）、`FileReadInput.offset`/`limit`、`WebFetchInput.offset`（按字符位置续读长页面）。
3. **源端限流**：Glob 截断 100 文件（`truncated`/`totalMatches`/`countIsComplete`）、Grep `head_limit` 默认 250 行、`GrepOutput.appliedLimit`/`appliedOffset` 回显实际生效的截断。
4. **trace 侧脱敏**（LangGraph）：`TracePolicy.process_inputs/outputs` + `omit_payload()` 让大 payload 不进 trace。
5. **预算硬约束**（pi-subagents）：`usageBudget.tokens:{soft,hard}` + `toolBudget:{soft,hard}`，耗尽后**拒绝后续子代理启动**（但不强杀在跑的），并返回 `terminalOutcome.state="partial"`、reason `budget_exhausted`。

### 3.5 跨系统对照的四个维度

| 维度 | 谱系 |
|---|---|
| **隔离强度** | 消息级（LangGraph reducer / AutoGen 类） < 会话级（Claude Code 子代理 / pi-subagents fresh） < 文件系统级（Claude Code `isolation:"worktree"`、pi-subagents `worktree: true`） < 进程/环境级（pi-subagents detached runner、Claude Code `isolation:"remote"`） |
| **回传语义** | 文本摘要（Claude Code `content` / pi `output`）+ 结构化 JSON（pi `structuredOutput`、LangGraph `with_structured_output`）+ 产物引用（路径/worktree/URL/transcript） 三选一或组合 |
| **并发原语** | 显式 `parallel()`/`runs.all()`/`Send` 列表 = 结构化 fan-out；`run_in_background` 默认 true = 事件驱动异步（Claude Code 通知父会话、pi 原生唤醒父会话）；隐式「模型自己决定再调一次」 = 最弱 |
| **预算控制** | 弱（仅事后 usage 统计：Claude Code `totalTokens`/`usage`）→ 中（超时/重试/轮次上限：LangGraph `TimeoutPolicy`/`RetryPolicy`/`max_revisions`）→ 强（前置硬预算 + 深度上限 + 模型白名单：pi-subagents `usageBudget`/`toolBudget`/`maxSubagentDepth`/`modelScope`/`maxThinking`） |

---

## 4. 对自研 agent 的建议

结合本项目 `anvil` / `report_agent` 的既有实践，给出可直接落地的设计。

### 4.1 子代理契约（照抄 Claude Code `AgentInput`/`AgentOutput` 的成熟形状）

```python
class AgentInput(BaseModel):
    description: str          # 3-5 词摘要，用于 UI 与日志
    prompt: str               # 任务正文
    subagent_type: str | None # 角色
    model: str | None = None  # 覆盖；优先级：调用参数 > 定义 > 默认 > 继承父
    effort: str | None = None # low/medium/high/xhigh/max
    run_in_background: bool = True
    name: str | None = None   # 可寻址，支持后续 steer / follow_up
    isolation: Literal["none", "worktree", "remote"] = "none"
    cwd: str | None = None
    output_schema: dict | None = None  # 结构化输出契约
    output_path: str | None = None      # 产物落盘路径

class AgentOutput(BaseModel):
    status: Literal["completed", "async_launched", "remote_launched"]
    agent_id: str
    content: list[TextBlock]
    structured_output: dict | None
    output_reference: str | None        # 产物路径/URL
    tool_stats: dict | None             # read/search/bash/editFile/other 计数
    usage: Usage                        # input/output/cache tokens
    total_tool_use_count: int
    total_duration_ms: int
    worktree_path: str | None
    worktree_branch: str | None
```
要点：① `status` 三态区分「完成 / 已派发 / 云端派发」；② `usage` 必带，否则无法做预算；③ 产物用 `output_reference` 而非全文进上下文；④ `output_schema` 存在时强制结构化输出（对应 Claude Code 的 `structuredOutput`）。

### 4.2 隔离分层（借鉴 Claude Code 的三档）

| 档位 | 实现 | 适用 |
|---|---|---|
| `none` | 同进程独立 child session，共享 cwd/permission mode | 只读调研、评审 |
| `worktree` | `git worktree add` 临时分支 + 结束时捕获 patch / handoff manifest | 并行改代码（**必须**：多个 writer 并行写同一工作树必然冲突） |
| `remote` | 独立进程 / 容器 / 云端 session | 长任务、危险操作、需沙箱 |

**并行的铁律**：Claude Code 用 `isolation:"worktree"` 而不是默认给每个子代理开 worktree，说明**只有真正写代码的子代理才需要 worktree**。本项目 `report_agent` 的 fan-out（research/write/review/revise）全是「算完回状态、不写文件」，因此**不需要 worktree**，只需状态隔离。

### 4.3 上下文隔离：把「worker 输入」与「主图 state」解耦

采纳 LangGraph `Send(node, arg)` 的精髓：**worker 只拿它需要的最小参数**。本项目 `report_agent/state.py` 已做得很好——`ResearchTask`/`WriteTask`/`ReviewTask`/`ReviseTask` 四个独立 TypedDict，各自带 `topic/title/description/...`，**不含**其它章节的草稿与评审意见。建议把这条规则固化成自研框架的**强制约束**：子代理调用必须显式声明 input schema，框架据此裁剪 state，而非把整个 state 塞进去。

同时保留 `subagent_type:"fork"` 这类**显式共享**档位（Claude Code 的 fork / pi 的 `context: "forked"`），用于「需要父会话完整历史的连续推理」——但要**显式选择**，绝不默认。

### 4.4 结果回传：双通道 + 产物落盘

1. **默认双通道**：文本摘要进上下文（≤ 一定长度）+ 结构化 JSON（`output_schema` 校验后）供程序消费。
2. **大产物一律落盘**：子代理写文件，父代理只收路径/URL/分支名。参考 Claude Code 的 `persistedOutputPath`/`rawOutputPath`/`outputFile`/`transcriptDir` 组合。
3. **摘要超长也要截断并落盘**：给出 `[TRUNCATED: ... - full output at <path>]` 标记（pi-subagents 的做法，路径必须给），父代理可用 Read/Bash 按需回查。
4. **子代理 transcript 独立目录**：`transcriptDir` 便于事后审计与断点续跑。

### 4.5 预算控制：前置硬预算 + 事后计量（必须两档都有）

只做事后统计是不够的——Claude Code 的 `AgentOutput.usage` 就是事后计量；真正的护栏应学 LangGraph 的 `TimeoutPolicy` + pi-subagents 的 `usageBudget`：

```python
budget = Budget(
    timeout_ms=900_000,                    # 整体墙钟；LangGraph: run_timeout / idle_timeout
    tool_budget=ToolBudget(soft=40, hard=60),
    usage_budget=UsageBudget(tokens=UsageBudgetTokens(soft=100_000, hard=150_000)),
    max_depth=2,                           # 嵌套深度上限，防递归爆炸
)
```
规则：
- **soft 到达 → 提醒；hard 到达 → 拒绝后续子代理启动**（不强杀在跑的），返回 `status="partial"` + `reason="budget_exhausted"`，让父代理带着已有产物继续决策。
- **超时用协作式取消**（LangGraph 文档明确：依赖 asyncio 取消，同步阻塞代码不会及时触发）——所以**子代理内禁止长阻塞同步调用**，或强制走线程池。
- **重试只对可重试错误**：`RetryPolicy(max_attempts=3)` 语义；429/配额错误**不重试**（本项目 `report_agent` 已如此实现：额度用尽早点失败走降级）。

### 4.6 编排原语：三条层级，够用即可

| 层级 | 能力 | 参考 |
|---|---|---|
| L1 单发 | `run(agent, task)` → 结果 | 最简 |
| L2 并行 fan-out | `all([{key, agent, task}, ...])` → **有序数组**（按 index 对齐，不用 key map） | pi-subagents `runs.all` |
| L3 依赖图 | 阶段 fan-out → 汇合判定 → 条件回边（质量循环） | LangGraph `Send` + `Command(goto=...)` |

**推荐自研采用 LangGraph 式显式图**，理由：动态 fan-out 的数量由运行时决定（`plan` 出来几章就 fan-out 几个 worker），静态图表达不了；而且 reducer 归约天然解决「多 worker 并发写同一 channel 不互相覆盖」。

**关键工程细节**（LangGraph 一手确认）：
- `Send` 的 `arg` **必须**与主图 state 结构不同，否则隔离失效；
- reducer 必须显式声明（`operator.or_` 按 key 合并、`operator.add` 追加），框架**不会**自动去重或加锁；
- `Command(goto=...)` 可同时带 `update`，适合「节点内部决定下一步并回写状态」；
- `Command.PARENT` + 子图 checkpointer（`True`/`False`/`None`）是跨层级的标准做法。

### 4.7 上下文预算与「不塞爆」的具体做法

1. **子代理结果进上下文前先过一道长度闸**：超阈值 → 截断 + 落盘 + 给路径（4.4）。
2. **工具侧原生截断**：读文件用 `offset`/`limit` 分页；grep 命中数设上限（Claude Code 默认 250 行 / Glob 100 文件，可作为默认值参考）；网页抓取按字符偏移续读。
3. **trace 脱敏**：payload 大时只记摘要，不记全文（LangGraph `TracePolicy.process_inputs/outputs` + `omit_payload()`）。
4. **给父代理「查而不读」的能力**：像 Claude Code 那样，父代理用 Read/Bash 打开 `outputFile` / `persistedOutputPath` 按需取全文，而不是自动全量注入。
5. **prompt cache 友好**：本项目 `anvil` 已有严格约束（system prompt 字节级常量、模型名不进 prompt）。子代理同理——**子代理的 prompt 骨架应与子代理类型绑定并保持字节常量**，只让任务正文变化，否则 fan-out 会击穿 cache 收益。

### 4.8 必须现在就补的短板

- **子代理 prompt 来源**：定义文件（frontmatter + 正文）+ 目录/全局两层继承，与 Claude Code 的「agent 定义 frontmatter 可覆盖父会话 permission mode」同构。**继承矩阵需显式定义并测试**（本项目 `anvil` 尚缺）。
- **深度与递归护栏**：`max_depth` 默认 2，父→子→孙；更深直接拒绝并提示「就地完成当前任务」。
- **子代理不能编排子代理**（除非显式授权）：默认不给编排工具；授权时也必须受同一深度上限约束。这是 pi-subagents 明确采取的策略，值得照抄。
- **失败语义要显式**：`ok=true` 只代表「子代理正常结束」，**不代表「任务意图被完成」**。要求子代理返回带 `status` 字段的结构化输出，父代理只认该 verdict（pi-subagents 的做法）。否则子代理「 declines 但正常退出」会被误判为成功。
- **可复现性**：工作流脚本落盘（`scriptPath`）、每次派发留 transcript、`run_id` 可续跑（`resumeFromRunId`：未改的调用返回缓存结果，只重跑改过的）。

---

## 附录：证据等级说明

| 等级 | 含义 | 本文覆盖 |
|---|---|---|
| **直接证据** | 官方一手源码/类型定义中明确写出的字段与注释 | Claude Code 全部机制；LangGraph `Send`/`Command`/`RetryPolicy`/`TimeoutPolicy`/`CachePolicy`/`TracePolicy`/`Durability`/`Checkpointer`；本项目 `report_agent` 的 `Send`+`operator.or_` 聚合实践 |
| **来源解释** | 基于一手材料的推断性归类 | 3.5 四个维度的谱系划分 |
| **研究者推断** | 无一手材料支撑的定性判断 | Cursor/Windsurf/Cline/Roo/Continue、AutoGen/CrewAI、Aider/OpenHands/SWE-agent、云端 agent 的定位判断 |
| **未确认** | 本次无法取得一手材料 | Codex CLI 全部字段；上述所有「未确认」条目 |

---

## 附录 B：Claude Code agent 定义 frontmatter（一手复核）

调研报告中的 Claude Code 结论已由本人**独立复核**（不依赖调研者转述），
证据来自本机安装的 `@anthropic-ai/claude-code` 包：

- `sdk-tools.d.ts` —— `AgentInput` / `AgentOutput` 的 TypeScript 定义
- `bin/claude.exe` —— Bun 编译产物中内嵌的 schema 描述串

### `AgentInput`（`sdk-tools.d.ts:772-813`，逐字摘录）

```ts
export interface AgentInput {
  /** A short (3-5 word) description of the task */
  description: string;
  /** The task for the agent to perform */
  prompt: string;
  /** The type of specialized agent to use for this task */
  subagent_type?: string;
  /**
   * Optional model override ... Inherited from the parent unless a default
   * subagent model is configured. Ignored for subagent_type: "fork" —
   * forks always inherit the parent model.
   */
  model?: "sonnet" | "opus" | "haiku" | "fable";
  /**
   * Reasoning effort for this agent. Set this ONLY when the user, or
   * instructions such as CLAUDE.md or a skill, explicitly ask ...
   * Ignored for subagent_type: "fork": a fork runs at your own effort.
   */
  effort?: "low" | "medium" | "high" | "xhigh" | "max";
  /**
   * Agents run in the background by default; you will be notified when one
   * completes. Set to false only when your very next action depends on this
   * agent's result and nothing else could usefully happen while it runs.
   */
  run_in_background?: boolean;
  /** Name for the spawned agent. Makes it addressable via SendMessage({to: name}) */
  name?: string;
  /** Deprecated; ignored. The session has a single implicit team. */
  team_name?: string;
  /** Deprecated; ignored. Subagents inherit the parent session's permission
   *  mode; agent-definition frontmatter may override it. */
  mode?: "acceptEdits" | "auto" | "bypassPermissions" | "default" | "dontAsk" | "plan";
  /**
   * Isolation mode. "worktree" creates a temporary git worktree so the agent
   * works on an isolated copy of the repo. "remote" launches the agent in a
   * remote cloud environment (always runs in background).
   */
  isolation?: "worktree" | "remote";
}
```

### agent 定义文件的 frontmatter 字段（`bin/claude.exe` 内嵌 schema 描述串）

逐字摘录（相邻字段连读）：

| 字段 | 官方描述 |
|---|---|
| `description` | "Description of when to use this agent" |
| `model` | "Mode this agent uses: an alias or model ID, or 'inherit' for the parent's model. If omitted, uses the default subagent model when one is configured, else the parent's model" |
| `tools` | "Array of allowed tool names. **If omitted, inherits all tools from parent.** Note: passing 'Skill' here is deprecated — use the `skills` field instead." |
| `disallowedTools` | "Array of tool names to explicitly disallow for this agent. MCP server-level specs ..." |
| `skills` | "Array of skill names to preload into the agent context" |
| `name` | "Agent identifier. Required — this is how the Agent tool and `--agent` flag address it." |

另有若干内部字段：

| 字段 | 官方描述 |
|---|---|
| `init` | "Auto-submitted first message when this agent runs as the main session (via `--agent` or settings). **Not read when spawned as a subagent.**" |
| `background` | "Agent type auto-spawned as a background observer whenever this agent runs." |
| `depth` | "Deepest spawn: 1 = started by the main thread, 2 = by a depth-1 subagent." |
| `transcriptDir` | "Directory where subagent transcripts are written during execution" |
| `appendSystemPrompt` | "@internal Additional system prompt appended to every Task-tool subagent (and propagated to nested subagents). Gated by CLAUDE_CODE_ENABLE_APPEND_SUBAGENT_PROMPT." |
| `color` | "@internal — display color in the agents UI" |

### 复核结论（与调研报告一致的部分）

1. **Claude Code 的 subagent 不是完全隔离**：独立子会话，但共享父会话的
   permission mode（除非 frontmatter 覆盖）、工作目录、父项目上下文。
2. **`tools` 省略 = 继承父的全部工具**（不是空集！）。这与 anvil 现有
   `allowed_tools` 的 **fail-closed** 约定**方向相反** —— 见下节。
3. **`model` 可以 `'inherit'`**，且 fork 强制继承父模型。
4. **`depth` 字段内置在 agent 定义里**（1 = 主线程发起，2 = 一级子代理发起），
   说明深度上限是**声明式**的，不是运行时硬编码。
5. **`init` 在作为子代理时被忽略** —— 只有作为主会话时才读。

### 与 anvil 约定的冲突点（设计时必须显式决策）

| 维度 | Claude Code | anvil 现状 | 建议 |
|---|---|---|---|
| 工具缺省 | 继承父全部 | `allowed_tools=()` = 全部拒绝（fail-closed） | **保持 anvil 的 fail-closed**。子代理必须显式声明工具，否则全拒。理由：子代理的 prompt 常由父代理生成，模型可能误判该用什么工具；默认拒绝比默认全开安全。 |
| 深度限制 | frontmatter `depth` 声明 | 无 | 引入 `max_depth`，默认 2（父→子→孙），且**子代理默认不能编排子代理** |
| 工具继承 | `tools` 省略即继承 | `api_tools` 全量绑定 | **保持全量绑定**（缓存不变式）。子代理也绑全量 tools，靠护栏 `allowed_tools` 收窄执行权限 —— 与 build/plan/btw 完全一致 |
