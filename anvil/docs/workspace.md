# Workspace 与上下文区间

记录两个会话级属性：**绑定的 workspace** 和**进上下文的消息区间**。

> 区间是为将来的 `/compact` 预留的元数据，目前**只存不用** —— 不影响
> 实际发给模型的消息。这一点在下面「区间」一节会重复强调，因为它最容易
> 被误认为已经生效。

---

## 1. 为什么需要 workspace

在这之前，`ApiService.cwd` 是**进程级**的一个目录，所有会话共用。会话表里
虽然有 `cwd` 字段，但没有任何地方用它：agent 的工具根目录来自 runner，
不是来自会话。

结果是「一个进程只能服务一个项目」。workspace 把这个选择变成会话级的、
有名字的实体。

### 顺带修掉的一个静默 bug

`BaseAgent.__init__` 里原本有：

```python
if cwd:
    set_tool_root(cwd)      # ← 模块级全局变量
```

这意味**最后构造的 agent 决定所有 agent 的工具根目录**。实测：

```text
BuildAgent(cwd=a)  ->  rooot = a   ✅
BuildAgent(cwd=b)  ->  rooot = b   ✅
a 还在用 a 吗      ->  False       ❌
```

单进程单会话时看不出来。但 Web 服务里多个会话同时活着，如果它们各绑不同
workspace，A 会话的 `write` 会写进 B 的目录 —— 静默的跨会话数据损坏。

修法：把 `TOOL_ROOT` 从模块全局改成 `ContextVar`，并由
`BaseAgent.tool_scope()` 在执行期圈定作用域。`ApiService.send` 里的
`astream` 外面包一层：

```python
with agent.tool_scope():
    async for mode, chunk in graph.astream(...):
        ...
```

> `ContextVar` 而不是 `threading.local`：工具在 asyncio 任务里执行，
> 而同一线程会交替处理多个会话。

---

## 2. 数据模型

### 表 `anvil_workspaces`

| 列 | 说明 |
|---|---|
| `workspace_id` | `ws-` + 8 位 uuid。用 uuid 而不是日期格式：workspace 是长期实体，不需要按天排序，也不需要被人念出来 |
| `name` | 显示名。留空时回退成目录名 |
| `path` | **已 resolve 的绝对路径** |
| `created_at` / `updated_at` | 时间戳 |

### `anvil_sessions` 新增三列

| 列 | 默认 | 说明 |
|---|---|---|
| `workspace_id` | `''` | 所属 workspace。**新会话必填**；空只出现在 workspace 功能之前建的历史数据里 |
| `context_start` | `0` | 区间起点（含）|
| `context_end` | `-1` | 区间终点（不含）；`-1` 表示到结尾 |

### 为什么 `path` 必须 resolve

相对路径在换一个进程 cwd 之后就指到别的地方了。存相对路径等于存了一个
"取决于你怎么启动"的值。`create_workspace()` 里 `Path(raw).resolve()`
一次，之后所有地方都只用绝对值。

### 为什么校验路径存在

允许记录一个不存在的路径，只会把失败推后到第一次工具调用 —— 那时报错是
"文件找不到"，离真正的原因（路径打错）已经很远了。所以建 workspace 时
就检查：存在、且是目录。

---

## 3. 绑定语义

- **建会话必须指定 `workspace_id`**，且该 workspace 必须存在
- **绑定不可更改** —— 没有任何接口能换或解绑
- 绑定的 workspace 进 `AgentRunner` 的缓存键：

```python
key = (thread_id, mode, model, workspace_id)
```

不进键的话，换了 workspace 之后 agent 实例还是旧的，工具的根目录还指着
老地方 —— 看起来"改了没生效"。

### 「会话可以换 workspace」——已推翻

早期实现提供了 `PATCH {workspace_id}`、`set_session_workspace()` 和
`bind_session()`，可以随时换绑定或解绑。**已全部移除。**

推翻原因：绑定决定工具根目录，而历史消息里工具调用记的是**相对路径**
（`anvil/tools/read.py`）。换根目录之后，这些路径指向的是另一个项目里
同名但无关的文件。模型带着"我之前读过这个文件"的上下文继续推理，读到
的是完全不同的内容 —— 不报错、不冲突，只是结论全错。

这不是"少了一个功能"，而是**移除了一个会静默产生错误数据的入口**。
要换目录请新建一个会话。

配套的三处改动：

- `SessionStore.set_session_workspace()` 删除，原位置留注释说明
- `SessionService.create_session()` 在 `workspace_id` 为空或不存在时报错
  （`store.create()` 本身不校验 —— 存储层要服务迁移、测试和 CLI，业务
  约束放在服务层）
- `PATCH /api/sessions/{id}` 收到 `workspace_id` 直接返回 400

### 为什么必填而不是"默认绑第一个 workspace"

默认值会让"忘了指定"看起来像"指定对了"。会话建在错误的目录里，第一轮
对话就可能读写到无关文件。宁可让调用方报错。

### 删除 workspace 会级联删掉会话（已推翻）

**旧结论（已推翻）**：删除 workspace **不删会话**，只解绑。

> 当时的理由是「用户点删除时想的是『去掉这个目录』，不是『扔掉我的对话』」，
> 而且删除是 workspace 的**默认副作用**，不该顺手删掉别的东西。

**推翻理由**：

1. **确认框已经写明了。** 前端删除前弹的框写着「下面 N 个会话会一并删除
   （连同它们的旁路问答和子代理对话），无法恢复」，用户点了「删除」——
   那就是明确授权。老行为（只解绑）反而与确认框的措辞对不上。
2. **不级联会留下悬空会话。** 工作区没了，会话还在列表里，但它的工具根目录
   已经退回进程 cwd —— 用户看到的还是「一切正常」的会话列表，不知道
   里面的对话已经在别的目录里跑了。
3. **保留数据的正确做法不是「藏在删除的副作用里」。** 真要防手滑，就该提供
   「归档」—— 它已经有了，而且可恢复。

**现在的规则**：删工作区 → 删掉它下面**所有**会话 → 每个会话再连带删掉
自己的派生线程（btw + 子代理）。目录本身不删。

实现见 [`anvil/api/cascade.py`](../api/cascade.py)，它同时管会话级和
工作区级的级联。

### 绑着但已被删的 workspace

`AgentRunner.cwd_for()` 遇到查不到的 workspace 会退回默认 cwd，而不是
抛错。会话不该因为一个元数据悬空就整个不能用。

---

## 4. 上下文区间

### 存的是 checkpointer 数组下标，不是 UI 序号

这一点是设计上的关键，写错的后果很隐蔽。

`MessageService.history()` 在转换历史时**会跳过** `<system-reminder>`
那类消息（它们是实现细节，不该出现在前端历史里）。所以：

```text
checkpointer 数组:  [user, reminder, assistant, user, ...]
                     0     1         2          3
UI 显示序号:         [user, assistant, user, ...]
                     0     1          2
```

用 UI 序号存边界，只要中途过滤掉一条，后面全部平移，存下来的
`context_start` 会指向错误的**另一条**消息。压缩时删错范围比不压缩更糟。

所以区间一律按 `channel_values["messages"]` 的**原生下标**，不做任何过滤。

### 夹取

消息可能被删（线程被清），存下来的区间会越界。`context_range(total)`
负责夹到合法范围内：

```python
start = max(0, min(self.context_start, total))
end   = total if self.context_end < 0 else min(self.context_end, total)
return start, max(start, end)      # 保证 end >= start
```

最后那个 `max(start, end)` 是为了让越界时得到**空区间**而不是负长度 ——
Python 的负切片是"从尾部倒数"，会静默返回完全错误的内容。

### 目前不生效

**区间只是元数据。** `history()` 和发给模型的消息都不看它。原因：先有
可靠的数据结构和边界语义，再实现压缩逻辑；反过来会边写边改表结构。

将来 `/compact` 要做的事：把 `[0, context_start)` 的消息摘要成一段，
写回 `context_start`，让上下文从摘要之后开始。

---

## 5. 和 prompt 缓存的关系

`<cwd>` 段会跟着 workspace 变：

```text
<cwd>
D:/edge/projects/project/langgraph-demo/report_agent
</cwd>
```

这是**正确且必要**的 —— 不同 workspace 是不同的项目上下文，模型需要知道
自己在哪个目录。但它意味着：

> **切换 workspace 会让 system prompt 变，从而打破该会话的 prompt 缓存前缀。**

这是可接受的：换 workspace 是低频的显式操作（不像切模式那样来回切），
而且换完之后前缀重新稳定。不要为了"保住缓存"就让 `<cwd>` 保持不变 ——
那样模型会去错误的目录找文件。

另外 note：prompt 里的路径统一用**正斜杠**。Windows 反斜杠在文本里容易被
当成转义序列，正斜杠对模型同样可读。

---

## 6. 老数据库迁移

`CREATE TABLE IF NOT EXISTS` 对**已存在**的表是空操作，所以给
`anvil_sessions` 加列后，老的 `sessions.db` 不会自动多出新列，
之后任何 `SELECT workspace_id` 都会抛 `no such column`。

`SessionStore._migrate()` 每列单独判断再 `ALTER TABLE ADD COLUMN`
（SQLite 没有 `ADD COLUMN IF NOT EXISTS`）。只增不改，老数据全部保留：

```text
迁移前: thread_id, title, cwd, ..., metadata
迁移后: ... , workspace_id, context_start, context_end
老会话读出来: workspace_id='' , 区间=(0, -1)  → 等价于"未绑定、全量"
```

迁移是幂等的，重复打开不会失败。

---

## 7. 已知未做

- **`/compact` 本身**：数据结构已就位，压缩逻辑未实现。
- **workspace 内文件浏览**：前端只能手输路径。浏览器拿不到
  `<input type=file>` 的真实路径（安全限制），所以没有"点选目录"的体验。
  要做只能走服务端目录浏览接口。
- **workspace 级别的默认模型/模式**：目前绑定只影响 cwd。
- **多路径 workspace**：一个 workspace 对应一个目录。如果需要"一次写多个
  项目"，应该扩展成 workspace 下挂多个路径，而不是让会话绑多个 workspace。


---

## 8. 目录浏览替代手输路径

前端添加 workspace 时**不提供文本框**，而是调
`GET /api/workspaces/browse?path=...` 逐层点选。

### 为什么不能手输

手输路径有两个问题，而且都不在输入的那一刻暴露：

1. **打错一个字符**，要等到第一次工具调用才报错，而那时的错误是
   "文件找不到"，离"路径打错"已经很远
2. 浏览器拿不到 `<input type=file>` 选中的真实路径（安全限制），
   所以也没有更省事的替代方案

所以只能由服务端列目录。接口返回：

```json
{ "path": "/abs/current", "parent": "/abs", "entries": [{"name": "...", "path": "..."}], "roots": ["/"] }
```

### 三个实现细节

- **只列目录**：workspace 只能是目录，列文件只会让选择器变吵
- **跳过 `.`/`$`/`__` 开头的项**：`.git`、`__pycache__`、`$RECYCLE.BIN`
  永远不是 workspace，却会挤满列表
- **`path` 为空时列磁盘根**：Windows 下 `Path("C:\\").name` 是空串，
  所以 `name` 要回退成完整路径，否则界面上是一行空白
- **路由顺序**：`/api/workspaces/browse` 必须比 `/api/workspaces/{id}`
  先注册，否则 `browse` 会被当成一个 workspace id

## 未绑定工作区的会话（踩过的坑）

workspace 功能上线前创建的会话没有 `workspace_id`。侧栏按 workspaces
遍历渲染，所以它们**在任何组里都找不到** —— 库里还在、`GET /api/sessions`
还返回、界面上完全看不见。

后果不是"少显示几行"：用户看不到就没法删，以为删干净了，但数据还在。
如果它正好是上次打开的那个（前端会恢复），进页面就会看到 68 条消息，
而侧栏里找不到是哪条会话对应的。

修法：`WorkspaceList.vue` 加一个「未绑定工作区」分组，把这些会话放进去，
可点开、可删除。用虚线左边框和斜体灰字表示"这不是正常分组"。

## btw 的 cwd 跟主会话不一致（踩过的坑）

**现象**：主会话建在 WPS workspace 下，一切正常；一执行 `/btw`，
btw 里的工具根目录变成启动 anvil 的那个目录（`langgraph_demo`）。

**根因**：`AgentRunner.btw()` 里写的是 `cwd=self.cwd` —— 进程的当前
目录，而不是主会话绑定的 workspace。

```python
# 修复前
agent = BtwAgent(
    settings=self.settings_for(model),
    cwd=self.cwd,          # ❌ 进程 cwd, 不是会话的 workspace
    checkpoint=None,
)
```

`self.cwd` 是 **runner 级**的默认值（进程启动时的目录）。主会话走的是
`get()`，那里用的是 `cwd_for(workspace_id)` —— 绑定优先、绑着但已删除
则退回默认。btw 抄这段代码时漏掉了。

**为什么难发现**：两个面板长得一模一样，都是 `BtwAgent`，**唯一的区别
就是 cwd**。模型于是"能看见"另一个目录的文件，而用户问的是"刚才那个
目录里的东西" —— 问的和答的不是同一个世界。而且没有任何报错。

**修法**：btw 走同一套解析逻辑。

```python
agent = BtwAgent(
    settings=self.settings_for(model),
    cwd=self.cwd_for(workspace_id),   # ✅
    checkpoint=None,
)
```

**两处都要改**

`btw()` 的签名要加 `workspace_id`，而且**调用方必须传**：

```python
# anvil/api/messages.py
agent, graph = await self.runner.btw(
    thread_id,
    info.model or None,
    workspace_id=info.workspace_id,   # ← 漏了这行, 参数就是空串
)
```

只改 `btw()` 不够 —— 参数默认是空串，`cwd_for("")` 又退回进程 cwd。
所以有**两道防线**，反向验证脚本 `anvil/docs/probes/_verify_btw_cwd_invariants.py`
要分别破坏这两处，确认测试都变红。

**两处 cwd 都要对**

不光是工具根目录，system prompt 里还有一段 `<cwd>` 告诉模型"你在哪个
目录"。工具对了但 prompt 里的路径不对的话，模型会一边读 A 目录的
文件、一边以为自己在 B 目录。

因为两者都来自 `agent.cwd`，改一处就都对了 —— 但测试要**分别**盯住：

- `agent.cwd` —— 决定工具的相对路径解析
- `build_prompt().sections["cwd"]` —— 决定模型以为自己在哪

**子代理本来是对的**

`SubagentContext` 走的是 `subagent_context(workspace_id)` → `cwd_for()`，
所以子代理的 cwd 一直跟主会话一致。同一个坑在两处，一处本来就做对了 ——
所以要检查全部会构造 agent 的地方，而不是只修出问题的那一个。

**顺带发现的测试陷阱**

写这个测试时踩到一个**极难定位**的问题：新增的测试类让 pytest 跑完之后
**进程不退出**。

```
.........................................................  [100%]
57 passed in 36.60s
<进程卡在这里，200s 后被 kill>
```

日志明明写着 "57 passed"，但进程不退。原因是测试里直接
`SessionStore.open()` 开了库，却**没关** —— 异步 saver 的连接线程是非
daemon 的，pytest 跑完所有用例后进程就一直挂着。

其它测试文件用 `svc.close()` 关，这个测试直接开 store，得一并关。

**教训**：新写的测试如果自己管资源，`teardown` 里必须释放。症状
（"全过了但进程不退"）和原因（有个连接没关）之间的距离非常远。
