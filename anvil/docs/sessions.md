# anvil 会话持久化

> 状态：**已实现**。实现记录见第 10 节。
>
> 第 1-7 节是设计方案（含取舍对比），第 8-9 节是已确认的决定与实测数据，
> 第 10 节是实现记录。

## 1. 现状（选型时）

| 项 | 值 |
|---|---|
| `CompiledStateGraph.checkpointer` | `None` —— 无持久化 |
| 进程退出 | 全部消息丢失 |
| `langgraph` | 1.2.16 |
| `langgraph-checkpoint` | 4.3.0（已装） |
| `langgraph-checkpoint-sqlite` | **未装** |
| `langgraph-checkpoint-postgres` | **未装** |

### 已验证的机制

```
同一个 thread_id 连续调用
  turn1  -> 2 条消息  [Human, AI]
  turn2  -> 4 条消息  [Human, AI, Human, AI]   ← 累积，历史生效
  模型正确回答上一轮的数字 42
```

关键结论：**LangGraph 的 checkpointer 天然按 `thread_id` 累积消息**，
上游只管传新消息，不用自己拼历史。

### system message 不在 state 里

这是早前实验确认过的：`create_agent` 每次请求时**重建** system message，
放在位置 `[0]`，不进 `state["messages"]`。

对持久化的意义：

- ✅ 恢复会话时不用处理「system prompt 变了怎么办」
- ✅ 切换 `build` / `plan` 时历史消息可以直接复用
- ⚠️ 但反过来说，**历史里也没有记录当时用的是哪个 prompt**
  —— 如果要精确复现旧会话，得自己记 prompt 版本

### 消息体积特征

实测一轮「读文件」任务：

```
HumanMessage     30 B
AIMessage         0 B      ← 只有 tool_calls，正文为空
ToolMessage     876 B      ← 文件内容
AIMessage       796 B      ← 回答
合计           1702 B      (1.7 KB)

ToolMessage 占 51%
```

**单轮 1.7 KB，工具结果占一半。** 一个 100 轮的会话轻松到 170 KB。

这和之前 `_token_real.py` 的结论一致（工具结果占消息 token 的 79%）：
**存储膨胀的主要来源是工具输出，不是对话本身。**

### 另一个约束：bash 会把整段输出塞进 ToolMessage

`bash` 工具在输出超长时保留尾部 2000 行 / 50 KB。
如果一轮里有几条这样的命令，单条 ToolMessage 就能到 50 KB。
持久化时必须考虑这个上限，否则库会长得很快。

---

## 2. 需要存什么

### 最小集合

| 数据 | 说明 | 必须？ |
|---|---|---|
| `thread_id` | 会话标识（用户给的或自动生成） | ✅ |
| `messages` | 全部 LangChain 消息对象 | ✅ |
| `created_at` / `updated_at` | 排序、过期清理 | ✅ |
| `agent_profile` | `build` / `plan` | 建议 |
| `cwd` | 会话绑定哪个目录 | 建议 |
| `model` | 用的哪个模型 | 建议 |
| `title` | 会话列表展示用（首条消息截断，或模型生成） | 建议 |

### 可选

| 数据 | 用途 |
|---|---|
| `prompt_hash` | 记录当时的 system prompt 指纹，便于排查缓存/行为变化 |
| `token_usage` | 累计消耗，用于 `/context` 和成本统计 |
| `parent_thread_id` | 支持 fork（从某一轮分叉继续） |
| `metadata`（自由 dict） | 业务侧任意标注 |

### 消息序列化

LangChain 消息是 Pydantic 对象，不能直接塞 JSON。两条路：

**A. 用 `langchain_core.messages` 的内置序列化**

```python
from langchain_core.messages import message_to_dict, messages_from_dict

payload = [message_to_dict(m) for m in messages]      # -> list[dict]
restored = messages_from_dict(payload)                 # -> list[BaseMessage]
```

优点：官方维护，字段完整（`tool_calls`、`tool_call_id`、`usage_metadata`、
`response_metadata` 全保留）。

**B. 自己存 `model_dump()`**

优点：可控。缺点：要自己处理版本兼容。

**建议 A**，除非要跨 LangChain 大版本迁移。

---

## 3. 方案

### 方案 1：`InMemorySaver`（进程内，最快）

```python
from langgraph.checkpoint.memory import InMemorySaver
agent = BuildAgent().create(checkpointer=InMemorySaver())
```

| | |
|---|---|
| 依赖 | 无（已装） |
| 落盘 | ❌ |
| 多进程 | ❌ |
| 实现量 | **约 10 行** |

**适合**：先跑通「多轮对话」本身，验证 `thread_id` 语义。
**不适合**：真正的会话持久化 —— 进程一退就没了。

**评价**：这是**第一步必做**的，但不是最终方案。

---

### 方案 2：`SqliteSaver`（单机推荐）

```python
from langgraph.checkpoint.sqlite import SqliteSaver

with SqliteSaver.from_conn_string("~/.anvil/sessions.db") as saver:
    agent = BuildAgent().create(checkpointer=saver)
```

| | |
|---|---|
| 依赖 | `pip install langgraph-checkpoint-sqlite aiosqlite` |
| 落盘 | ✅ SQLite 文件 |
| 多进程 | ⚠️ 单写多读（SQLite 限制） |
| 实现量 | **约 40 行** |

**优点**
- 零服务、零运维，一个文件
- 事务安全，崩溃不坏库
- `WAL` 模式下读写并发够用
- 和 anvil「本地编码 agent」的定位相符

**缺点**
- Windows 上文件锁偶发问题（需 `timeout` + `WAL`）
- 不适合多机

**建议的目录布局**

```
~/.anvil/
  agent/            AGENTS.md（全局上下文，已有）
  sessions.db       ← 会话库
  blobs/            可选：大工具输出外置
```

**这是单机场景的推荐方案。**

---

### 方案 3：SQLite + 自建表（不用 checkpointer）

不用 LangGraph 的 checkpointer，自己建表存消息，每轮手动读写。

| | |
|---|---|
| 依赖 | 无（标准库 `sqlite3`） |
| 落盘 | ✅ |
| 可控性 | **最高** |
| 实现量 | **约 150 行** |

**优点**
- 完全掌控 schema，能做「会话列表 / 搜索 / 重命名 / 导出」这些 UI 需求
- 不受 LangGraph checkpoint 表结构约束（那套表是 KV + blob，不好查）
- 可以做增量存（只追加新消息，不重写全部）

**缺点**
- 要自己管「消息怎么拼回历史」
- LangGraph 的 `checkpointer` 还负责**中断/恢复**（`interrupt`、时间旅行）。
  自建表做不到，除非同时挂一个 `InMemorySaver`
- 失去了「回退到某一轮重跑」的能力

**适合**：确定只做「线性对话历史」，不需要时间旅行。

---

### 方案 4：SQLite checkpointer + 独立元数据表（**推荐**）

两者结合：**checkpointer 管状态，自建表管索引**。

```
┌────────────────────────────────────────┐
│  LangGraph checkpointer (SqliteSaver)  │
│  ─ 消息、中断状态、时间旅行             │
│  ─ 表结构由 LangGraph 管理，不直接查    │
└────────────────────────────────────────┘
                  +
┌────────────────────────────────────────┐
│  sessions 表（自建，可随意查/改）        │
│  thread_id, title, cwd, model,         │
│  agent_profile, created_at, updated_at,│
│  message_count, prompt_hash, archived  │
└────────────────────────────────────────┘
```

| | |
|---|---|
| 依赖 | `langgraph-checkpoint-sqlite` |
| 落盘 | ✅ |
| 可控性 | 高（元数据表随便查） |
| 断点恢复 | ✅（checkpointer 负责） |
| 实现量 | **约 80 行** |

**优点**
- 状态交给 LangGraph（省心、能时间旅行）
- 列表/搜索/改名查自己的表（快、好写）
- 两张表用 `thread_id` 关联，职责清晰

**缺点**
- 两处写入，需要保证一致（`sessions` 表是**派生索引**，
  丢了可以从 checkpointer 重建）
- 稍微多一点代码

**这是功能与成本最平衡的方案。**

---

### 方案 5：外部存储（Postgres / Redis）

| | |
|---|---|
| 依赖 | 服务 + 驱动 |
| 适合 | 多用户、多机、Web 部署 |

**评价**：anvil 是**本地**编码 agent，现在引入数据库服务是过度设计。
除非将来做团队共享或 Web 端（像 `report_agent/web.py` 那样），否则不考虑。

---

## 4. 方案对比

| 方案 | 落盘 | 多轮 | 时间旅行 | 可查询 | 实现量 | 依赖 |
|---|:--:|:--:|:--:|:--:|---|---|
| 1 InMemorySaver | ❌ | ✅ | ✅ | ❌ | ~10 行 | 无 |
| 2 SqliteSaver | ✅ | ✅ | ✅ | ❌ | ~40 行 | sqlite 包 |
| 3 自建表 | ✅ | ✅ | ❌ | ✅ | ~150 行 | 无 |
| **4 混合** | ✅ | ✅ | ✅ | ✅ | **~80 行** | sqlite 包 |
| 5 Postgres | ✅ | ✅ | ✅ | ✅ | ~100 行 | 服务 |

---

## 5. 分阶段建议

### 阶段 1：`InMemorySaver` + CLI 多轮循环

**目标**：先把「一个会话能连续对话」跑通。

- `anvil/cli/agent.py` 加交互式 REPL（现在只有一次性输入）
- 固定 `thread_id`，同一进程内累积
- 添加 `/clear`（换 `thread_id`）

**收益**：验证机制，改动极小。

### 阶段 2：换成 `SqliteSaver`

**目标**：退出后能续上。

- 加依赖 `langgraph-checkpoint-sqlite`
- `~/.anvil/sessions.db`
- CLI 加 `--continue` / `--resume <thread_id>`

**收益**：真正的持久化，代码几乎不变（换个 saver 实例）。

### 阶段 3：加 `sessions` 元数据表

**目标**：`/sessions` 列会话、`/resume`、重命名。

- 自建表，`thread_id` 关联
- 首条消息自动生成 title

**收益**：可用性。

---

## 6. 需要提前决定的几个问题

### Q1. `thread_id` 谁生成？

| 选项 | 说明 |
|---|---|
| 用户指定 | `/new my-task`，可读性好，可能撞名 |
| 自动 UUID | 无冲突，不可读 |
| **时间戳 + 短随机** | `20261028-a3f9`，兼顾可读与唯一 |

**建议**：默认自动，允许 `--thread` 覆盖。

### Q2. 工具结果要不要截断后再存？

单条 ToolMessage 可达 50 KB（`bash` 的上限）。

| 选项 | 后果 |
|---|---|
| 原样存 | 库长得快，但历史完整、能精确复现 |
| 截断存 | 库小，但恢复后模型看到的和当时不同 |
| 外置 blob | 库小且完整，实现复杂 |

**建议**：阶段 2 先原样存，超过阈值（如 100 KB）的单条消息外置到大文件表。

### Q3. `plan` 和 `build` 共用一条历史吗？

好消息：两者 system prompt 逐字节相同，API 工具也相同，
**历史消息可以无缝共用**。

**建议**：共用。`agent_profile` 只记录「最近一次用的哪个」，作提示用。

### Q4. 何时清理？

| 策略 | 说明 |
|---|---|
| 手动 `--prune` | 简单 |
| 按时间（30 天） | 自动，可能误删 |
| 按数量（保留最近 100 个会话） | 可预测 |

**建议**：手动为主，加 `--prune --older-than 30d` 供 cron 调用。

### Q5. 敏感信息？

工具结果里可能有密钥、`.env` 内容。SQLite 是**明文**。

**建议**：先不加密（本地单用户），但文档里明确说明。
如果将来要加密，用 SQLCipher，接口不变。

---

## 7. 结论

**推荐路线：方案 1 → 方案 2 → 方案 4。**

先 `InMemorySaver` 花 10 行验证机制，再换 `SqliteSaver` 拿到持久化
（几乎零改动），最后加 `sessions` 元数据表补上可查询性。

不要一开始就自建表（方案 3）—— 会失去 LangGraph 的断点恢复能力，
而那是它的核心价值之一。

---

## 8. 已经定下来的决定

### 存储位置：`~/.anvil/`

```text
~/.anvil/
  agent/
    AGENTS.md          ← 全局上下文（已有）
  sessions.db          ← 会话库（新增）
```

理由：和已有的全局上下文目录同源，一个地方管所有 anvil 状态。
环境变量 `ANVIL_HOME` 可覆盖（测试时用临时目录，不要碰真库）。

### 存储形式：**单个 SQLite 文件**

不用服务、不用多文件。

实测数据（模拟一轮完整「读文件」任务）：

```text
一轮会话 JSON        : 2169 B
× 100 轮            : 212 KB
SQLite 存 100 份     : 408 KB      (膨胀 1.93x)
```

膨胀来自 LangGraph checkpoint 的 KV 结构（每行存
`channel_values` + `channel_versions` 等元数据）。
**可以接受** —— 500 个中等会话约 2 MB。

### 依赖选择的实际问题

`pip install --dry-run` 实测，`langgraph-checkpoint-sqlite` 会带入：

```text
aiosqlite-0.22.1
langgraph-checkpoint-sqlite-3.1.2
sqlite-vec-0.1.9          ← 向量扩展，约 10 MB 原生库
```

`sqlite-vec` 是给语义检索用的，**anvil 不需要**。
但它是硬依赖，装不上就没有 `SqliteSaver`。

两个选择：

| 选项 | 代价 |
|---|---|
| 接受 `sqlite-vec` | 多半 MB 的无关依赖 |
| 自建表（方案 3） | 失去断点恢复，多写约 120 行 |

**倾向于接受** —— 10 MB 对本地 agent 不算事，
而断点恢复是实打实的能力。但这一点需要在阶段 2 开始前确认。

---

## 9. 实测验证（`SqliteSaver`）

> 以下均为本机实测，`langgraph-checkpoint-sqlite 3.1.2` + Windows。

### 9.1 跨进程持久化 —— 通过

```text
进程 A：turn1 记住数字 7 → turn2 消息数 4，回答「7」
db 大小 45 KB
=== 模拟进程重启 ===
进程 B：get_state 恢复 4 条消息 → 回答「7」
```

不需要传历史，`thread_id` 对上了就自动接上。

### 9.2 Windows 文件锁 —— **确实是问题**

4 线程 × 20 次写入，默认配置：

```text
并发写入错误数: 2
  t1: OperationalError: database is locked
  t2: OperationalError: database is locked
```

**这不是理论风险，会真的发生。**

### 9.3 开启 WAL + busy_timeout —— 完全解决

先建库时开 WAL：

```python
sqlite3.connect(db).execute('PRAGMA journal_mode=WAL')
```

结果：4 线程并发错误 **2 → 0**。

更严格的验证（6 线程 × 30 次，**每条连接**单独设 `busy_timeout`）：

```text
错误数: 0
```

### 9.4 实现时必须做的三件事

```python
# 1. 建库时开 WAL（一次性）
conn = sqlite3.connect(db_path)
conn.execute('PRAGMA journal_mode=WAL')
conn.close()

# 2. 每次开连接都要设 busy_timeout（否则默认 5s 不够）
with SqliteSaver.from_conn_string(db_path) as saver:
    saver.conn.execute('PRAGMA busy_timeout=5000')

# 3. 库文件与 -wal / -shm 同目录，不要单独拷贝 db 文件
```

> ⚠️ WAL 模式会额外生成 `sessions.db-wal` 和 `sessions.db-shm`。
> 备份/迁移时三个文件要一起拿，否则会丢最近的事务。

### 9.5 结论

`SqliteSaver` **可用且推荐**，但必须显式配 WAL。
不配的话在 Windows 上多进程/多线程会偶发失败。

那把「暂时不实现」的边界定清楚：下面这些**不在本阶段**做。

| 不做的事 | 原因 |
|---|---|
| 会话加密（SQLCipher） | 本地单用户，先明文 + 文档说明 |
| 消息压缩 / 去重 | 先原样存，观察真实增长再决定 |
| 语义检索（`sqlite-vec`） | 依赖带了但不用，不需要就不碰 |
| 多机同步 | 超出本地 agent 范围 |
| 会话 fork / 分支树 | `parent_thread_id` 字段先预留，不实现 |
| 大文件外置 blob | 先原样存，超过 100 KB 再考虑 |

---

## 10. 实现记录

> 阶段 1（`InMemorySaver` + REPL）与阶段 2（`SqliteSaver` + WAL）**合并实现**，
> 因为机制已实测验证，跳过 `InMemorySaver` 没有损失。

### 文件

```text
anvil/store/db.py              会话存储
anvil/cli/agent.py             CLI + 交互模式改造
tests/test_anvil_sessions.py   41 个测试
requirements.txt                anvil 独立依赖
```

### 库结构

```text
~/.anvil/sessions.db
├── anvil_sessions      自建元数据表（可查、可改、可清）
└── checkpoints 等      LangGraph 管的表（消息状态、时间旅行）
```

两者用 `thread_id` 关联。`anvil_sessions` 是**派生索引**，
丢了可以从 checkpointer 重建。

### 已实现的 API

```python
from anvil.sessions import SessionStore, new_thread_id

with SessionStore.open() as store:
    store.create(tid, title=..., cwd=..., model=..., agent_profile=...)
    store.get(tid)            # -> SessionInfo | None
    store.touch(tid, message_count=4)
    store.rename(tid, "新标题")
    store.set_archived(tid, True)
    store.delete(tid)
    store.list(limit=20)      # 最近活跃在前
    store.render_list()       # 给人看的表格
    store.prune(older_than_days=30, dry_run=True)
    store.stats() / store.render_stats()
    store.checkpointer()      # -> SqliteSaver（懒加载，同一个库）
```

### CLI

```bash
python -m anvil "问题"                          # 一次性，开新会话
python -m anvil --resume <id> "问题"            # 续会话
python -m anvil --sessions                      # 列会话
python -m anvil                                 # 交互模式（REPL）
```

REPL 内置命令：

```text
/help  /exit  /quit  /clear  /sessions  /stats  /rename  /resume <id>
```

其它 `/xxx` 会尝试匹配已注册的斜杠命令（如 `/init`），都不匹配时
整行作为普通消息发给模型。

### 实现中发现并修掉的两个真实 bug

#### 1. `SqliteSaver.from_conn_string().__enter__()` 会立即失效

```python
# ❌ 报 "Cannot operate on a closed database"
saver = SqliteSaver.from_conn_string(path).__enter__()
```

`from_conn_string` 是 `@contextmanager` 装饰的。直接 `__enter__()` 后
拿不到 generator 引用，会被 GC 回收并关闭连接。

```python
# ✅ 自己建连接
conn = sqlite3.connect(path, check_same_thread=False)
conn.execute("PRAGMA busy_timeout=5000")
conn.execute("PRAGMA journal_mode=WAL")
saver = SqliteSaver(conn)
saver.setup()
```

#### 2. 主连接漏了 `check_same_thread=False`

并发测试暴露的：

```text
ProgrammingError: SQLite objects created in a thread can only be
used in that same thread.
```

checkpointer 那个连接加了，元数据连接漏了。补上后**还不够** ——
`check_same_thread=False` 只关掉 sqlite3 的检查，**不代表线程安全**。
同一个连接被多线程并发写会破坏事务状态。

所以加了 `threading.RLock()`，并在 `_read` / `_write` 两个辅助方法里统一持有。

### Windows 并发实测（修复后）

```text
8 线程并发 create + touch  ->  0 错误
10 线程并发               ->  0 错误
```

### 已知限制

| 限制 | 说明 |
|---|---|
| 消息数上限 | `MAX_MESSAGES_PER_THREAD = 2000` 已定义但**未强制** |
| 无加密 | 库是明文 SQLite，工具结果里可能有密钥 |
| 备份要三个文件 | `sessions.db` + `-wal` + `-shm` 必须一起拿 |
| 一次性执行也建会话 | 会累积很多短会话，用 `prune` 清理 |

### 下一步（未实现）

- 阶段 3：`/sessions` 交互式选择、会话搜索
- 消息数上限的实际强制
- 超过 100 KB 的单条消息外置 blob
- `parent_thread_id` 会话 fork
