# anvil 文档

设计决策与实测数据的存档。

代码结构见下节，各包的职责写在包自己的 ``__init__.py`` 里。

```text
anvil/                        编码 agent
├── config/                   配置（Settings + ~/.anvil/settings.json）
├── context/                  system prompt（prompt / AGENTS.md / skills 占位）
├── store/                    会话与 checkpoint 存储（SQLite）
├── agents/                   agent 形态（build / plan）
├── compact/                  会话压缩（预算 / 模板 / 切分 / 服务）
├── middleware/               观测 / 护栏 / 上下文 / 模式提示
├── tools/                    read / edit / write / bash / web / subagent
├── commands/                 斜杠命令
├── search/                   联网搜索与网页抓取
├── subagents/                子代理：定义、注册表、结果、预算、运行器
├── api/                      业务服务层（无 web 框架依赖）
├── server/                   HTTP/SSE 协议层
├── cli/                      命令行入口（agent / server）
├── desktop/                  Web 前端
└── docs/                     ← 本目录

anvil/docs/
├── README.md                 ← 本文件（索引）
├── prompt-cache.md           Prompt 缓存机制与不变式（12 节）
├── sessions.md               会话持久化：方案对比 + 实现记录
├── user-settings.md          用户配置：settings.json 与优先级
├── skills.md                 技能：三级渐进加载与 prompt 稳定性
├── workspace.md              工作区绑定 + 上下文区间（为 compact 预留）
├── btw.md                    旁路问答 /btw：无工具、独立线程、不进主历史
├── thinking.md               思考过程：前后端可见、绝不进 context
├── compact.md                会话压缩 /compact：预算、模板、注入、撤销
├── frontend.md               前端：Vue 3 + Element Plus，壳换库内容不换
├── themes.md                 主题：四套配色、变量结构、color-mix 派生
├── search.md                 联网搜索：URL 保留、多源降级、网页抓取、SSRF
├── subagents.md              子代理：定义、派发、权限隔离、结果（已实现）
├── subagents-design.md       子代理设计提案（决策依据）
├── research/                 调研：主流 subagent 实现的市场对比
├── pi-context-research.md    调研 pi 的 context 注入与斜杠命令
└── probes/                   实测脚本（产出上述数据）
```

## 文档

### [prompt-cache.md](prompt-cache.md) — Prompt 缓存

为什么 system prompt 必须**逐字节恒定**，以及三层工具的职责分离。

关键结论：

- provider 的缓存前缀顺序是 **`tools → system → messages`**
- 改 tools 会让它后面全部 messages 失效（实测 93.6% → 5.1%）
- 所以 `build` / `plan` 两个 agent 绑**同一套**工具，权限差异只在护栏
- 缓存块 128 tokens 对齐，最小可缓存前缀约 1024 tokens
- **会变的状态放 messages 末尾**（模式提示），实测前缀仍 100% 命中

> 第 11 节推翻了早期「两套工具集互不干扰」的错误结论。
> 错因是当时测试只用了 2 轮对话，损失被稀释了 —— 见第 10 节。

### [sessions.md](sessions.md) — 会话持久化

四种存储方案的对比与最终实现。

关键结论：

- 存储位置 `~/.anvil/sessions.db`（`ANVIL_HOME` 可覆盖）
- `SqliteSaver` 管状态，自建 `anvil_sessions` 表管索引
- **Windows 上必须开 WAL**，否则并发写会 `database is locked`（实测 2/4 线程失败）
- `check_same_thread=False` 加锁，否则多线程会破坏事务状态

### [thinking.md](thinking.md) — 思考过程

把模型的 thinking 显示出来，但**不让它进入下一轮 context**。

关键结论：

- **只有 `reasoning_effort` 生效**。`{"thinking": {...}}` / `{"enable_thinking": true}`
  / `{"thinking": true}` 全部返回 200 但被静默忽略（`thinking_tokens: 0`）
- **LangChain 会丢掉这个字段**，必须覆盖 `_create_chat_result` 和
  `_convert_chunk_to_generation_chunk`，从原始 dict 里捞
- **存 `additional_kwargs` 就不进 context** —— `ChatOpenAI` 的
  `_convert_message_to_dict` 只映射已知字段。这是整个方案的支点，有测试盯着
- **流式增量要判 `startswith`**：代理把整段思考放在第一个 chunk，只用长度
  比较会在后续 chunk 复用时切出错位内容

### [btw.md](btw.md) — 旁路问答

`/btw` 如何在"不打扰主线"的前提下让用户问一句题外话。

关键结论：

- **独立 checkpoint 线程 `<id>#btw`**，不是"先写进主历史再删"——那样任何一步
  失败都会留下痕迹，且压缩/导出/上下文面板都得各自记得跳过它
- **`allowed_tools` 是空元组**（护栏的全部拒绝），但 `api_tools` 仍是全量——
  权限由护栏拦，不绑工具会改变 tools 声明，那是 cache 前缀
- **system prompt 与 build 逐字节相同** —— 不改 prompt，只加一条 reminder。
  实测改 prompt 时 btw 首轮 `cached_tokens: 0`（另起缓存链），不改则 `2304`
- **reminder 只在 `#btw` 线程刚建起来时注入一次**，由 checkpointer 判空。
  它描述不变的前提，不是可变状态；用内存标记在服务重启后会重复注入
- **首轮继承主会话历史**（旧设计"从空白开始"已推翻）。实测：不继承时问
  「我的密码是什么」答不知道；继承后答 `BANANA42`，且 `cached_tokens` 都是 2304
- **只拼首轮**，不是每轮——否则上下文指数增长（实测第二轮只涨 13 tokens）
- **不做 busy 检查**：btw 写另一个线程，主会话跑着也不冲突

### [compact.md](compact.md) — 会话压缩

`/compact` 如何把长历史换成一页结构化摘要。

关键结论：

- **预算按窗口百分比算**，不用固定 token 数——15000 在 8k 窗口上比整个窗口
  还大（压缩不生效），在 200k 窗口上只占 7.5%（浪费 92%）
- 三个比例各解决一个问题：keep 15% 保留原文（摘要会丢字面细节）、transcript
  45% 让摘要看得全、threshold 70% 留余量（撞上限时连压缩请求都发不出去）
- 摘要存 `metadata` 不存伪消息——撤销只需清字段，历史原封不动
- 中间件注入每次模型调用生效，但不落盘；放在 system 之后、历史之前
- 校验只要求命中**一个**模板标题（模板允许省略不适用小节），失败重试一次
- 手动触发不自动：自动压缩在用户不知情时改写历史，事后无法归因
- 实测 96,390 → 14,035 token

### [frontend.md](frontend.md) — 前端

界面用 Vue 3 + vue-cli，交互控件用 Element Plus，内容渲染（消息/Markdown/
工具结果/思考块）保持自定义。文档记录了这条分界线的理由、主题映射方式、
按需引入的体积账，以及三个具体的坑：vitest 要单独配插件、`@update:model-value`
写成 `visible && ...` 会把面板凭空关掉、`opacity: 0` 的按钮仍然可点。

### [themes.md](themes.md) — 主题

四套配色（深色 / 浅色 / 暖色 / 高对比），顶栏切换，存 localStorage。
换主题等于换 `<html data-theme>`，组件只看 CSS 变量，不知道主题存在。
文档记录了为什么放 CSS 不放 JS（首帧闪白）、为什么每个主题完整列一遍变量、
Element 的派生色怎么用 color-mix 跟着主题走，以及 sepia 对比度差 0.05 的返工。

### [pi-context-research.md](pi-context-research.md) — pi 机制调研

pi coding agent 1.2.0 的 context 注入与斜杠命令实现。

关键结论：

- pi **没有**内置 `/init`（anvil 的 `/init` 是自研）
- pi 有 `/reload`：重建 sections → 对比差异 → 只补变更部分
- system message 始终放在消息序列首位，这是缓存前缀稳定的基础

### [skills.md](skills.md) — 技能（渐进式加载）

为什么技能不能全塞进 prompt、三级分层各由谁触发、以及为什么
`discover_skills()` **必须**显式排序（不排序 = 每次启动缓存全失效）。

### [workspace.md](workspace.md) — 工作区与上下文区间

会话级的两组属性：绑定的 workspace（决定工具根目录）和进上下文的消息区间
（为将来的 `/compact` 预留）。

关键结论：
- 工具根目录曾经是**模块全局变量**，导致多会话互相覆盖 cwd —— 已改成
  `ContextVar` + 执行期作用域（`agent.tool_scope()`）
- 区间存的是 **checkpointer 原生数组下标**，不是 UI 序号：UI 会过滤
  `<system-reminder>`，序号会平移，用 UI 序号存的边界会指向错误的消息
- 删除 workspace **级联删掉它下面的会话**（旧结论「只解绑」已推翻）——
  确认框已经写明会一起删，用户点了确认就是授权；不级联会留下悬空会话
  （工作区没了但会话还在列表里，工具根目录已经退回进程 cwd）
- 切换 workspace 会让 `<cwd>` 段变，**打破该会话的缓存前缀** —— 这是
  必要代价，不能让 `<cwd>` 保持不变

### [user-settings.md](user-settings.md) — 用户配置

`~/.anvil/settings.json` 的格式、优先级与容错。

关键结论：

- 优先级 **环境变量 > settings.json > 代码默认值**（与 pi 一致）
- 靠 `pydantic` 的 `model_fields_set` 判断「哪些字段是环境给的」
- 配置坏了**静默回退**，不让 agent 起不来
- **模型名绝不能进 system prompt** —— 切模型会破坏缓存前缀
- `health.settings` 报告配置来源，排查「改了没生效」先看这里

> 早期想过「文件字段一律覆盖」，那样环境变量就失效了。
> 见文档里的「已推翻」小节。

### [search.md](search.md) — 联网搜索

给 agent 加 `web_search` / `fetch_url` 两个工具。

关键结论：

- **URL 为空的命中一律丢弃** —— 没出处的结果没法引用。早期 `sm` 源解析
  标题时选错了节点（地址在父级 `<a>` 上），两层过滤叠在一起导致一次都
  返回不了可用结果
- **降级链是串行的** —— 搜索引擎按 IP 限流，并发会让所有源同时被封
- **相关性判定看最相关的那一条**，不是整页平均 —— 检索式长，整页命中
  1/3 的词会把真结果误杀
- **JS 重定向的壳页必须跟过去** —— 文档站常用 `<script>location.href`，
  不跟就只拿到一句 `Redirecting...`
- **抓取要挡 SSRF** —— 检查的是解析后的真实 IP，不只是域名
- 加工具**没破坏缓存不变式**：6 个工具的全部 63 个子集，system prompt
  逐字节一致

> 踩过的坑都在文档里：漏了「反爬」「验证码」两个限流 marker，导致被限流
> 的源进不了冷却表；跳转壳的正则不匹配尾部的省略号。

### [subagents.md](subagents.md) — 子代理（已实现）

派一个独立的子代理去干活，拿回一份报告。定义在
`<cwd>/.anvil/subagents/<name>.md`，通过 `subagent` 工具派活。

关键结论：

- **子代理复用 `BaseAgent` 的三层工具结构** —— `api_tools` 绑全量、
  `allowed_tools` 收窄，于是子代理的 system prompt 与主会话**逐字节相同**，
  缓存前缀共享
- **身份信息走 messages 不走 system prompt** —— 与 btw 完全同构
- **`tools` 省略 = 全部拒绝**（fail-closed）—— **有意偏离 Claude Code**
  （它省略即继承父的全部工具）。anvil 的子代理类型会越来越多，漏写
  权限字段的后果是「静默获得全部权限」
- **结果双通道**：小结果给文本，大产物落盘 + 回传路径
- **verdict 必须结构化** —— `ok=true` 只代表子代理正常结束，不代表任务
  被完成
- **深度护栏三道**：子代理默认**没有** `subagent` 工具（物理隔离）+
  定义里的 `depth` + 全局 `Budget.max_depth`
- **同步 / 异步双实现** —— CLI 走 `invoke()`，Web 走 `astream()`，
  工具用 `StructuredTool.from_function(func, coroutine)` 同时提供

实测：真模型跑通「父 → 子 → 报告 → 父作答」完整链路。

### [subagents-design.md](subagents-design.md) — 子代理设计（提案与决策依据）

给 anvil 加真正的子代理：父 agent 派专注的子任务，子代理有独立上下文、
独立权限、结构化结果。

关键结论：

- **子代理复用 `BaseAgent` 的三层工具结构** —— `api_tools` 绑全量、
  `allowed_tools` 收窄，于是子代理的 system prompt 与主会话**逐字节相同**，
  缓存前缀共享
- **身份信息走 messages 不走 system prompt** —— 与 btw 完全同构
- **`tools` 省略 = 全部拒绝**（fail-closed）—— **有意偏离 Claude Code**
  （它省略即继承父的全部工具）。anvil 的子代理类型会越来越多，漏写
  权限字段的后果是「静默获得全部权限」
- **结果双通道**：小结果给文本，大产物落盘 + 回传路径
- **verdict 必须结构化** —— `ok=true` 只代表子代理正常结束，不代表任务
  被完成
- **深度护栏两道**：子代理默认**没有** `subagent` 工具（物理隔离）+
  `depth` 运行时校验

> 已实测：`TOOL_ROOT` 不会被并发子代理串台（LangChain 走
> `copy_context().run` 线程池，context 会拷贝）。

调研底稿见 [research/subagent-market-survey.md](research/subagent-market-survey.md)，
含 Claude Code 的 `AgentInput` 与 agent 定义 frontmatter 的逐字 schema 摘录。

## 实测脚本

`probes/` 里是产出上述数据的脚本，**不是生产代码**，随时可删。

| 脚本 | 验证什么 |
|---|---|
| `_cache_probe{,2..8}.py` | 缓存块大小、门槛、失效范围（逐步演进） |
| `_cache_verify_fix.py` | 修复前后的冷缓存对比 |
| `_tools_cache_order.py` | tools 位于 messages 之前（决定性实验） |
| `_same_tools_plan.py` | 分开绑工具 vs 同一套+护栏的成本对比 |
| `_token_dist.py` | 模拟会话的 token 分布 |
| `_token_real.py` | 真实会话的 token 分布 |
| `_where_are_messages.py` | 消息存储位置与 system message 归属 |
| `_settings_priority.py` | settings.json 三层优先级与容错分支 |
| `_verify_reasoning_invariants.py` | 思考过程不变式（3 条） |
| `_verify_subagent_invariants.py` | 子代理不变式（15 条） |
| `_verify_cascade_invariants.py` | 级联删除与子代理展示不变式（8 条） |
| `_verify_subagent_panel.mjs` | 子代理面板前端不变式（5 条） |

运行前需要本地代理可用（`http://127.0.0.1:3065/v1`）。

## 目录划分的理由

| 包 | 放什么 | 为什么单独成包 |
|---|---|---|
| `config/` | Settings + settings.json | 改的是同一件事，分两个文件会来回跳 |
| `context/` | prompt、AGENTS.md、skills | 都决定「模型开局看到什么」；prompt cache 的主战场 |
| `store/` | SessionStore、checkpointer | 跨层共享设施，被 api/agents/cli 同时引用 |
| `cli/` | agent、server 入口 | 都是薄壳；加第三个入口（doctor）时有地方放 |

**`store/sessions.py` 与 `api/sessions.py` 的区别**（名字容易混）：

- `store/db.py` —— **怎么存**（SQLite、WAL、checkpointer）
- `api/sessions.py` —— **存什么业务**（创建/重命名的校验与 DTO）

依赖方向 `api → store`，`store` 不知道 api 存在。

**兼容入口**：`anvil/agent.py` 只做转发，让 `python -m anvil.agent`
继续可用。新代码用 `python -m anvil`。

## 维护约定

- 文档记录**为什么**，代码注释记录**怎么做**
- 推翻旧结论时**不要删除**旧内容，标上「已推翻」并说明错因 ——
  否则后来者会重新踩同一个坑
- 实测数据必须附上脚本路径，便于复现
- 代码里引用文档用相对仓库根的路径（``anvil/docs/xxx.md``），
  不要用绝对路径
