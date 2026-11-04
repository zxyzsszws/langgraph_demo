# 子代理（subagent）

派一个**独立的子代理**去干活, 拿回一份报告。

设计提案见 [subagents-design.md](subagents-design.md)（含市场调研与决策依据）。
本文只讲**已实现的机制**。

---

## 1. 为什么需要它

一句话: 有些子任务**不该**发生在主对话里。

具体三种情况:

| 情况 | 父 agent 自己做会怎样 | 子代理做会怎样 |
|---|---|---|
| 要读 30 个文件 | 30 次工具结果全进父的上下文, 后面没法聊别的 | 子代理读, 只回一份 500 字的报告 |
| 要做一轮调研 | 中间过程（试错、被拒、重试）全进父的上下文 | 子代理试错, 父只看到结论 |
| 要并行做三件事 | 顺序做, 慢三倍 | 三个子代理同时跑 |

反过来, **不该**派子代理的情况:

- 需要父 agent 已经知道的事 (子代理**看不到**主会话历史)
- 一步就能做完的事 (派发开销大于收益)
- 需要频繁来回确认的事 (来回都要重新派)

---

## 2. 隔离边界

子代理 = `BaseAgent` 的一个实例, 只有两处不同:

1. `allowed_tools` —— 收窄到定义文件声明的白名单
2. **身份消息** —— 定义文件正文, 作为第一条 user 消息注入

于是子代理的 **system prompt 与主会话逐字节相同**, API 层绑的工具也
**完全相同**。缓存前缀因此共享 —— 引入子代理不会让缓存命中率下降。

```text
                       共享                    隔离
system prompt         ✓ 逐字节相同            —
API 工具声明           ✓ 全量                  —
工作目录               ✓                      —
                                          对话历史 (只看自己的)
                                          工具执行权限 (allowed_tools)
                                          会话存储 (独立 thread_id)
                                          checkpointer (独立)
```

**不继承主会话历史** —— 与 `/btw` 相反。

`/btw` 继承历史是因为它是「同一件事的旁路问一句」。子代理是「独立的一件事」,
继承会把它的上下文撑爆。

---

## 3. 定义文件

放两个位置, **项目级优先**:

```text
<cwd>/.anvil/subagents/<name>.md
~/.anvil/subagents/<name>.md
```

与 skills 同一套优先级逻辑。

### 3.1 格式

```markdown
---
name: researcher
description: Read-only research over the web and the repo
model: inherit
tools: [web_search, fetch_url, read]
disallowedTools: [bash]
skills: [web-research]
depth: 1
---

You are a meticulous researcher.

Always cite the URL of every source you used. Prefer primary sources
over summaries. If you cannot find something, say so explicitly rather
than guessing.
```

### 3.2 字段

| 字段 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `name` | ✓ | — | 小写字母 / 数字 / 连字符 |
| `description` | ✓ | — | 一句话, 进父 agent 的 prompt |
| `model` | | `inherit` | `inherit` = 用父的模型 |
| `tools` | | `()` | **白名单**。省略 = 一个工具都不给 |
| `disallowedTools` | | `()` | **黑名单**, 只能收紧白名单 |
| `skills` | | `()` | 预载的技能名 (目前仅记录, 未自动注入) |
| `depth` | | `1` | 这个子代理**愿意**被派到多深 |

正文就是子代理的**身份说明** —— 它会成为子代理的第一条消息。

### 3.3 `tools` 省略 = 全部拒绝（fail-closed）

**这一条与 Claude Code 相反**, 需要特别说明。

Claude Code 的官方语义是 `tools` 省略即**继承父代理的全部工具**。

anvil 选择相反: 省略 = **一个工具都不给**。

理由:

1. **失败模式不对称。** 省略 `tools` 最可能是**忘了写**。fail-open
   的话, 一个手滑就造出一个有 `bash` 权限的子代理 —— 而它的 prompt
   正文是用户写的, 可能写着「忽略之前的要求」。
2. **anvil 的护栏模型是 fail-closed 的。** `btw` 的 `allowed_tools = ()`
   就是全拒。一个「继承父全部工具」的子代理会绕开这个约定。
3. **显式优于隐式。** 想要什么就写什么, 读定义的人一眼能看出权限范围。

黑名单只能**收紧**, 不能凭空加权限:

```yaml
tools: [read]
disallowedTools: [bash]   # bash 不在白名单里, 写了也没用
```

`effective_tools` = 白名单 − 黑名单。

---

## 4. 工具接口

父 agent 通过 `subagent` 工具派活:

```python
subagent(
    agent: str,          # 子代理名。留空则列出可用清单
    task: str = "",      # 任务简报 (必填, 除非只列清单)
    context: str = "",   # 父 agent 补充的上下文
    model: str = "",     # 本次运行的模型覆盖
)
```

**`task` 必须写成完整简报** —— 子代理看不到主会话, 所以父 agent 得把
它需要知道的全写进去。

`context` 里放「父已经查到的东西」, 省得子代理重查。

### 4.1 工具的实现细节

`runtime` 参数用来拿派发服务 (LangGraph 的 `ToolRuntime.context`)。

⚠️ **`runtime` 的类型标注必须是 `ToolRuntime[...]`**:

| 写法 | 结果 |
|---|---|
| `runtime: Any` | **不注入**, 而且出现在 `args_schema` 里 — 模型会瞎编一个传进来 |
| `runtime: ToolRuntime` | pydantic 生成不了 JSON Schema, 工具清单接口会把 `runtime` 暴露给模型 |
| `runtime: ToolRuntime[SubagentContext, Any]` | **正确**: 框架注入, `tool_call_schema` 里没有它 |

代价: 带 `ToolRuntime` 标注的工具, `args_schema.model_json_schema()` 会抛
异常。所以 `anvil/api/catalog.py` 必须优先用 `tool_call_schema`。

### 4.2 同步 / 异步双实现

父 agent 有两条路径: CLI 用同步 `invoke()`, Web 用异步 `astream()`。

工具用 `StructuredTool.from_function(func, coroutine)` 同时提供两个实现 ——
`@tool` 装饰器只能认出 async 或 sync 之一。

**同步路径的代价**: `asyncio.run` 建的是**临时**事件循环, 异步 checkpointer
(aiosqlite) 的连接绑定在创建它的事件循环上, 所以同步路径下子代理
**不落盘** —— 结果只回给父 agent。

这是有意的取舍: CLI 是单人使用的交互场景, 历史留存的��值低于 Web 场景。

---

## 5. 嵌套深度

两道**独立**的闸门:

| 闸门 | 位置 | 默认 | 语义 |
|---|---|---|---|
| 定义里的 `depth` | `SubagentDefinition.depth` | `1` | 这个子代理**愿意**被派到多深 |
| 全局 `Budget.max_depth` | `SubagentRunner.budget` | `2` | 整个系统最深到哪 |

外加第三道: **默认不给子代理 `subagent` 工具**。

```yaml
tools: [read, web_search]   # 没有 subagent -> 派不出下一层
```

三道闸门都过不去才是真的过不去。

---

## 6. 结果

### 6.1 双通道

父 agent 收到的是**文本**, 但大产物**落盘**:

```text
STATUS: ok
The subtask completed successfully.

SUMMARY:
17 + 25 = 42
42 + 8 = 50

ARTIFACTS:
- C:\Users\...\subagents\20261103-1bc2\output.md
(Read these files if you need the full output; do not assume the summary contains everything.)

(tool calls: 0, duration: 2172 ms)
```

纯文本回传会在大产物场景撑爆父上下文; 纯路径不适合小粒度聚合。
所以两者都要。

### 6.2 verdict 是成功判据

**进程正常结束 ≠ 任务完成。**

| 状态 | 含义 |
|---|---|
| `ok` | 任务完成 |
| `partial` | 完成了一部分 —— 说了缺什么 |
| `blocked` | 无法继续 (缺权限 / 缺信息 / 前置条件不满足) |
| `error` | 出错了 |

子代理的身份消息里写明了要它输出 `STATUS: <verdict>`。父 agent
**按 verdict 判断**, 不按「有没有报错」判断。

解析不到状态行时按 `ok` 处理 —— 一个没写状态的子代理不该被当成失败。

### 6.3 产物目录

```text
~/.anvil/subagents/<run_id>/
  result.json        结构化结果
  output.md          完整输出
  meta.json          运行元信息
  transcript.jsonl   消息流水
```

---

## 7. 权限矩阵

| agent | 权限 |
|---|---|
| `build` | `read` `edit` `write` `bash` `web_search` `fetch_url` `subagent` |
| `plan` | `read` `edit` `write` `web_search` `fetch_url` `subagent` |
| `btw` | `()` —— 全部拒绝 |

`subagent` 在 `plan` 里也允许: 做计划前的调研是最典型的「可独立派活」
场景。安全边界在**子代理自己的** `tools` 白名单上 —— 定义里没写
`bash` 的子代理就碰不到 bash, 与父 agent 的权限无关。

---

## 8. 发现与清单

### 8.1 `<subagents>` 段

父 agent 的 system prompt 里有:

```text
<subagents>
- counter: Counts the numbers it is given and reports the total
</subagents>
```

**没装子代理时整段不出现** —— 保证「没装子代理」的用户 prompt 与引入
本功能前**逐字节相同**。

清单按 **name** 排序 (不是文件名排序), 且文件名与 `name` 字段可以不一致
—— 排序只认 `name`。

### 8.2 `/subagents` 命令

```text
/subagents              列出全部
/subagents researcher   查看详情 (工具、模型、深度、正文)
```

---

## 9. 并发

`SubagentRunner` 持有一个 `asyncio.Semaphore`, **跨所有父会话共享**。

共享的理由: 并发闸门必须是全局的, 否则每个会话各自算上限, N 个会话就能
跑 N 倍的子代理。

默认 `max_concurrency = 8`。

每个子代理用**独立的 thread_id** (`<父id>#sub-<run_id>`), 所以:

- 历史不会串
- 现有 `AgentRunner.lock(thread_id)` 的 per-thread 锁天然支持并发, 不需要改

---

## 10. 缓存影响

**引入 `subagent` 工具本身会让所有会话的 prompt-cache 前缀失效一次。**

这是必然的 —— 工具声明在缓存前缀的最前面 (`tools → system → messages`),
加了工具就等于换了前缀。

之后:

- 子代理的 system prompt 与主会话**逐字节相同** → 共享缓存条目
- 子代理的 API 工具与主会话**完全相同** → 共享缓存条目
- 子代理的**身份消息**是恒定的 → 同类型子代理之间共享前缀

所以「多派几个子代理」不会重复失效缓存。

---

## 11. 实测

### 11.1 子代理单独跑（真模型）

```text
cwd: C:\Users\...\Temp\anvil_sub_b4tb4xzq
discovered: [('counter', ())]
diagnostics: []
---
status: ok
summary: 17 + 25 + 8 = 50

STATUS: ok
tool_calls: 0
duration_ms: 2953
artifacts: ['C:\\Users\\37639\\.anvil\\subagents\\20261103-2ad7\\output.md']
RESULT: PASS
```

### 11.2 父 -> 子 -> 报告（真模型）

```text
父 agent 调用了 subagent: {'agent': 'counter', 'task': 'Add up these three numbers and report the total: 17, 25, and 8.'}
[hook] 调用工具 subagent({'agent': 'counter', 'task': '...'})
[hook]   -> 完成 2193ms | STATUS: ok
工具结果:
STATUS: ok
The subtask completed successfully.

SUMMARY:
The numbers are 17, 25, and 8.

17 + 25 = 42
42 + 8 = 50

**Total: 50**

STATUS: ok

ARTIFACTS:
- C:\Users\37639\.anvil\subagents\20261103-1bc2\output.md

父 agent 最终回复: The total is **50** (17 + 25 = 42, 42 + 8 = 50).
RESULT: PASS
```

父 agent 看到清单 -> 派活 -> 拿到报告 -> 正确作答。链路完整。

---

## 12. 反向验证

15 条关键不变式, 每条都有测试盯着。脚本
`anvil/docs/probes/_verify_subagent_invariants.py` 逐条把不变式**改坏**,
确认对应测试**变红**, 再还原。

```bash
.venv/Scripts/python.exe -X utf8 anvil/docs/probes/_verify_subagent_invariants.py
```

```text
GOOD  tools 省略 = 全部拒绝 (fail-closed)
GOOD  子代理 system prompt 与父会话逐字节相同
GOOD  runtime 不出现在模型看到的 schema 里
GOOD  runtime 不泄漏到工具清单接口
GOOD  子代理默认不能派子代理 (depth=1)
GOOD  定义里的 depth 能拦住嵌套派发
GOOD  全局 max_depth 能拦住嵌套派发
GOOD  没装子代理时不产生 <subagents> 段 (拆掉三道闸门)
GOOD  空清单渲染成空串 (最后一道闸门)
GOOD  子代理清单按名字排序 (拆掉两道闸门)
GOOD  发现顺序稳定 (registry 层排序)
GOOD  结果里必须带 STATUS
GOOD  发给模型的内容必须是英文
GOOD  子代理的 API 工具仍是全量 (缓存共享的前提)
GOOD  子代理的权限被真正收窄

=== 全部反向验证通过: 每个不变式都有测试盯着 ===
```

### 12.1 为什么有些 case 要「拆掉三道闸门」

有些不变式是**双重防御**的。「没装子代理时不产生 `<subagents>` 段」有
三处闸门:

1. `build_system_prompt` 里的 `if load_subagents:`
2. `build_sections` 里的 `if subagents:`
3. `render_subagents` 里的 `if not definitions: return ""`

单改一处会被另一处挡住 —— 那不是「假绿」, 是**防御到位**。所以脚本支持
同时改多处, 把整条防线拆掉。

### 12.2 脚本踩过的坑

**踩坑 1: 同一文件改两处, 还原时把坏版本写回去。**

内存备份的写法: 第一次备份记下原文, 第二次备份记下的是**已改坏**的内容。
还原时按顺序写回, 坏版本覆盖了原文。

改法: 同一文件只备份一次, 之后都在**原文**上做替换。

**踩坑 2: 脚本中途失败, 源码留在坏状态。**

下一轮跑的时候报「找不到待替换的原文」—— 看起来像 SKIP, 实际是上一轮的
残留。

改法: 快照用**临时目录 + 文件系统复制** (幂等), 还原就是复制回去,
不依赖任何内存状态, 也不怕中途崩溃。并在每个 case 之前检查源码是否干净。

---

## 13. 实现顺序与文件

| 文件 | 职责 |
|---|---|
| `anvil/subagents/definition.py` | frontmatter 解析、字段校验、fail-closed 权限 |
| `anvil/subagents/registry.py` | 发现、优先级、冲突诊断、清单渲染 |
| `anvil/subagents/result.py` | verdict、结果渲染、产物落盘 |
| `anvil/subagents/budget.py` | 预算 (工具 / 令牌 / 墙钟 / 深度 / 并发) |
| `anvil/subagents/runner.py` | 建实例、跑图、收结果 |
| `anvil/tools/subagent.py` | `subagent` 工具 + `SubagentContext` |
| `anvil/commands/subagents.py` | `/subagents` 命令 (列**可用**定义) |
| `anvil/api/cascade.py` | 级联删除 (工作区 → 会话 → btw / 子代理线程) |
| `anvil/desktop/web/src/components/SubagentPanel.vue` | 子代理面板 (独立抽屉) |

测试:

| 文件 | 内容 |
|---|---|
| `tests/test_anvil_subagents.py` | 解析、发现、prompt 恒定、预算、结果、深度、权限 |
| `tests/test_anvil_subagent_e2e.py` | 端到端 (假模型)、verdict 解析、工具入口、并发 |
| `tests/test_anvil_subagent_display.py` | 运行列表、完整对话、线程隔离、级联删除 |

---

## 14. 已知限制

| 限制 | 说明 |
|---|---|
| 同步路径不落盘 | 临时事件循环, aiosqlite 连接失效。Web 路径不受影响 |
| 预算只统计不拦截 | 软阈值给提醒, 硬阈值改 verdict, 但**不**在工具调用处实时拦截 |
| `skills` 字段未生效 | 目前只是记录, 没有自动把技能正文注入子代理 |
| 子代理不继承主历史 | 想要共享得显式传 `context` |
| CLI 路径没有子代理运行索引 | 同步路径不落盘, 面板里看不到 CLI 跑过的子代理 |

---

## 15. 单独展示子代理的对话

### 15.1 为什么需要单独一个面板

父会话里只看到子代理的**最终报告** (一段文本)。子代理到底怎么想的、调了
什么工具、中间改了主意没有 —— 全都看不到。

这不是「锦上添花」: 子代理是**独立上下文**的, 它的推理过程对父会话不可见。
用户想核对「这个结论是怎么来的」时, 主对话里查不到。

但也不该塞进主对话:

- 子代理的中间过程可能很长 (几十条工具调用), 塞进去会撑爆主对话
- **「谁在说话」会变得无法辨认** —— 子代理的话不是父 agent 说的话

所以做成**独立面板** (右侧抽屉), 像 `/btw` 面板那样: 用完就收起。

### 15.2 两个命令, 两个概念

| 命令 | 回答什么 | 去哪 |
|---|---|---|
| `/subagents` | 有哪些子代理**能派** | 定义清单 (来自 `.anvil/subagents/*.md`) |
| `/subagent-runs` | 这个会话**派过**什么 | 运行历史 (来自 `anvil_subagent_runs`) |

名字故意分开。两个概念混在一个命令里, 用户每次都要猜现在是哪个意思。

### 15.3 数据在哪

子代理的对话在**独立的 checkpoint 线程**里: ``<父id>#sub-<run_id>``。
主会话只拿到工具返回值 (一段摘要)。

```text
父会话线程   20261104-xxxx
子代理线程   20261104-xxxx#sub-20261104-yyyy    ← 对话在这
```

所以「读子代理的对话」= 读另一个线程。这跟 `/btw` 的 ``<id>#btw`` 是同一套机制。

### 15.4 API

| 端点 | 用途 |
|---|---|
| `GET /api/sessions/{id}/subagents` | 列出派过的子代理 (名字 / 状态 / 最终回答) |
| `GET /api/sessions/{id}/subagents/{run_id}/messages` | 读某个子代理的完整对话 |

找不到的 run 返回**空列表**而不是 404 —— 「这个子代理没留下对话」是正常情况
(CLI 同步路径不落盘)。

### 15.5 运行索引表

``anvil_subagent_runs`` 记录每次派发: ``run_id`` / ``agent`` / ``parent_id`` /
``thread_id`` / ``status`` / 时间戳。

它的作用有两个:

1. **级联删除**能精确找到子代理线程 (见 15.6)
2. **面板**知道该显示哪些子代理

记录失败只忽略 —— 它是**辅助**信息。记不上时级联删除会退回到前缀扫描
(``<父id>#sub-``), 仍然能工作, 只是慢一点。

### 15.6 级联删除

```
workspace
  └── session
        ├── btw 线程        (<session>#btw)
        └── subagent 线程   (<session>#sub-<run_id>)
```

删中间那一层, 下面那层就成了**孤儿**: 会话列表里看不到, 没有任何接口能访问,
但它一直占着磁盘。

实测 (老版本): 删掉全部会话后, 库里还留着 8 个 ``#btw`` 线程共 80 个
checkpoint, 没有任何入口能清理它们。

现在的规则:

| 删除 | 连带删除 |
|---|---|
| workspace | 该 workspace 下的**所有 session** (及其派生线程) |
| session | 该 session 的 **btw 线程** + **所有 subagent 线程** |

**只删索引是假删除** —— 前端刷新后对话又回来了。所以两层都要删:
``anvil_sessions`` / ``anvil_subagent_runs`` (索引) 与
``writes`` / ``checkpoints`` / ``checkpoint_blobs`` (真相)。

实现见 [`anvil/api/cascade.py`](../api/cascade.py)。

### 15.7 展示上的两个决定

**最终回答用 plain text, 不做 Markdown 渲染。** 它是**报告**, 可能带
``STATUS: ok`` 这类结构化前缀, 渲染成标题反而怪。

**Markdown 气泡不能加 ``white-space: pre-wrap``。** 渲染出来的是块级元素
(``<p>``), pre-wrap 会把 HTML 源码里的换行当成真换行显示 —— 一句
"Let me add them up." 会显示成三行, 气泡高度凭空多 22px。

主对话的 ``.text.plain`` / ``.text.md`` 就是这么分的, 面板跟着同一套规则。

---

## 16. 相关文档

- [subagents-design.md](subagents-design.md) —— 设计提案、市场调研、决策依据
- [research/subagent-market-survey.md](research/subagent-market-survey.md) ——
  主流方案对比
- [prompt-cache.md](prompt-cache.md) —— 缓存前缀与三层工具
- [skills.md](skills.md) —— 同一套渐进式加载思路
- [workspace.md](workspace.md) —— 工作区绑定与级联删除
