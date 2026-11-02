# Prompt 缓存实测报告

代理：`http://127.0.0.1:3065/v1`（agent2api 网关）
模型：`workbuddycn-deepseek-v4.1-flash`
时间：2026-10-27

探针脚本：`anvil/docs/probes/_cache_probe{,2,3,4,5,6,7,8}.py`
(可重复运行验证)

---

## 核心结论

### 1. 缓存是 block-based，块大小 128 tokens

所有命中数都是 128 的整数倍：

```
128 / 256 / 384 / 512 / 640 / 768 / 1536
```

### 2. 最小可缓存长度 ≈ 1024 tokens

| system prompt 长度 | prompt_tokens | 命中 |
|---|---|---|
| 243 字符 | 57 | ✗ |
| 457 字符 | 101 | ✗ |
| 671 字符 | 145 | ✗ |
| 885 字符 | 189 | ✗ |
| 1099 字符 | 233 | ✗ |
| **1313 字符** | **277** | **✓ 128** |

不足约 1024 tokens 的前缀**完全不缓存**。

### 3. ⚠️ tools 声明在 system prompt **之后**

这是最重要的发现：

```
system only        tokens=454  cached=256
system + tools     tokens=702  cached=384   ← 加 tools，缓存反而增加
system only        tokens=454  cached=256   ← 去掉 tools，回到原值
```

**tools 不会破坏 system prompt 的缓存。**

### 4. ⚠️ 但 tools 列表本身**共用**同一批缓存条目

```
1 tool  (1st)  tokens=707  cached=512
2 tools (1st)  tokens=752  cached=512   ← 2 tools 命中数没涨
3 tools (1st)  tokens=800  cached=640
4 tools (1st)  tokens=852  cached=640
```

tools 从 1 个加到 2 个，命中数**不变**（都是 512）——说明缓存是按
**整个前缀**（system + tools）一起索引的，不是 system 和 tools 各自独立。

**推论**：改 tools 会让**含 tools 的那段前缀**失效，但因为 tools 在
system 之后，**system prompt 那一段仍然命中**。

### 5. 交替使用两套 tools 互不影响

```
round 0: 只读 tools    tokens=708  cached=512
round 0: 全部 tools    tokens=853  cached=640
round 1: 只读 tools    tokens=708  cached=512   ← 依然 512
round 1: 全部 tools    tokens=853  cached=640   ← 依然 640
round 2: 只读 tools    tokens=708  cached=512
round 2: 全部 tools    tokens=853  cached=640
```

**两套 tools 各自有稳定的缓存条目，反复切换不会互相破坏。**

这是方案 2 可行的关键证据。

### 6. system prompt 变了会丢缓存，但能恢复

```
system=v1           tokens=852  cached=640
system=v2 (变了)     tokens=858  cached=384   ← 掉了一半
system=v1 (变回来)   tokens=852  cached=640   ← 完全恢复
```

缓存按内容索引，旧条目还在。

### 7. 多轮对话缓存稳定

```
turn 0 (msgs=1)  tokens=853  cached=640
turn 1 (msgs=3)  tokens=861  cached=640
turn 2 (msgs=5)  tokens=869  cached=640
turn 3 (msgs=7)  tokens=877  cached=640
```

消息累积**不影响**缓存命中——只增长未命中部分。

---

## 🎯 真实 anvil 的实测（最关键的一组）

用**真实**的 anvil system prompt（1720 字符）+ **真实**的 LangChain
tools payload（`convert_to_openai_tool`），两套工具集交替：

```
round0 全量    tokens=1457  cached=1280   87.9%
round0 只读    tokens=1081  cached= 640   59.2%   ← 首次建缓存
round1 全量    tokens=1457  cached=1280   87.9%   ← 几乎没降
round1 只读    tokens=1081  cached= 896   82.9%   ← 接近全量
round2 全量    tokens=1457  cached=1280   87.9%
round2 只读    tokens=1081  cached= 896   82.9%
```

### ~~结论：换工具集只降约 5 个百分点~~ **【此结论是错的，见第 11 节】**

当时看到只降 5 个点就下了结论。问题是：**对话太短了**。

上面这组数据只有 2 轮，messages 一共才 ~200 tokens。
在这么短的上下文里，tools 的变化影响的尾部内容太少，
损失被「system prompt 始终命中」掩盖了。

长对话下真实情况完全不同，详见下面的第 11 节。

---

## ~~结论：方案 2（init 用只读工具）可以放心做~~ **【已推翻】**

~~理由：~~

1. ~~**tools 在 system prompt 之后** → 换 tools 不会让 system prompt 缓存失效~~
2. ~~**两套 tools 各自有独立缓存条目** → 反复切换都稳定命中~~
3. ~~**init 是一次性操作** → 首次重建缓存的成本可接受~~

**上面三条全部有错**，正确结论见第 11 节。

---

## 必须遵守的规则

| 规则 | 原因 |
|---|---|
| system prompt **不要**放时间戳/随机数 | 每轮前缀都变 → 缓存全丢 |
| system prompt **不要**放每轮重算的扫描结果 | 同上 |
| 换 tools 时**不要**顺手动 system prompt | 两者独立，没必要一起动 |
| 工具声明**顺序固定** | 顺序变了等于内容变了 |
| system prompt + tools 总长保持 **> 1024 tokens** | 低于门槛不缓存 |
| 进入上下文的文本**一律用英文** | 见下节：中英混用会干扰指令跟随 |
| 模型名**不得**写进 system prompt | 换模型时 prompt 不变，前缀缓存才能继续命中 |

### 换模型与缓存

模型名会改变**服务端**的缓存分区（不同模型不共享 KV），但它**不进
system prompt**，所以 prompt 字节不变 —— 换回去时前缀还能命中。

这也是「模型放在会话上而不是全局设置」不破坏缓存的原因：`Settings`
的副本只改了 `chat_model_name`，`build_prompt()` 的输入（cwd / AGENTS.md /
skills）一律没动。见 `anvil/api/runner.py` 的 `settings_for()`。

> 注意 `Settings.model_name` 是**只读属性**，真实字段叫 `chat_model_name`。
> 用 `model_copy(update={"model_name": ...})` 会静默无效 —— 实测踩过。

### 语言统一：进入上下文的内容一律英文

**范围**（全部随每次请求发送）：

| 位置 | 进哪里 | 文件 |
|---|---|---|
| 工具描述 + 参数说明 | API `tools` 参数 | `anvil/tools/*.py` 的 docstring |
| 工具返回文本 / 异常信息 | `ToolMessage` | `anvil/tools/*.py` |
| 护栏拒绝消息 | `ToolMessage` | `anvil/middleware/guard.py` |
| 模式提示 | 消息末尾 | `anvil/middleware/reminder.py` |
| 项目指南 | `<project_context>` | `AGENTS.md` |
| 技能元信息 + 正文 | prompt / 按需读取 | `.anvil/skills/**/SKILL.md` |

**为什么**：system prompt 本来就是英文，如果工具 schema 是中文，模型要在
两种语言间切换着理解指令，实测会影响工具调用的准确性和输出语言的一致性。
统一英文后，整个上下文只有一种指令语言。

> 只给人看的东西（`anvil/docs/`、代码里的中文注释、CLI 交互文案、
> 报错给用户的提示）保持中文即可 —— 它们不进上下文。

**同步风险**：`anvil/api/messages.py` 的 `_REJECT_MARKERS` 用字符串前缀
识别「这次工具调用被拒绝」。改 `guard.py` 的措辞时**必须**同步改它，
否则前端会把拒绝渲染成普通结果（本轮改英文时就踩到了）。

---

## ⚠️ 修正：tools 在 system prompt 之后，**但改 system prompt 会级联失效**

本节是对上面结论的重要补充。**在 anvil 的真实实现里，
「限制可用工具」确实需要改 system prompt**，这是用户指出的关键点，
实测确认影响远大于最初估计。

### 7. system prompt 改动会**级联失效**

缓存按 128-token 块对齐。改动 system prompt 里的任意一段，
会���致**该段所在块 + 后面所有块**全部失效。

实测 (真实 anvil prompt, 40 轮长会话):

```
全量 (基线)            total=2500  cached=2304   92.2%
只改 API tools 参数      total=2124  cached=1024   48.2%
改 system 的 <tools> 段  total=1977  cached=   0    0.0%   ← 归零!
改回原样               total=2500  cached=2304   92.2%   ← 恢复
```

**结论：system prompt 必须逐字节恒定。**

### 8. 段的位置决定失效范围

anvil 真实 system prompt 的布局：

```
@0     <preamble>            172 字符
@197   <tools>        ← 变   322 字符
@538   <rules>        ← 变   787 字符   ← 变动的段里最靠后，失效范围最大
@1344  <cwd>                 39 字符
@1398  <project_context>    285 字符
总长                        1720 字符
```

`<rules>` 段在 @538，改它会让后面 **1182 字符**全部级联失效
(包括 cwd 和 project_context)。

注意：**`<tools>` 段放在哪里都不影响失效范围**。
实测把 `<tools>` 移到 system 末尾，改动它反而掉得更多
(90% → 13%)，因为末尾那段所在块之后的全部内容都废了。

### 9. 三种「让 system prompt 恒定」的方案表现一致

切换 API tools 参数时的表现 (40 轮长会话):

| 方案 | system 长度 | 切换时命中率 | 稳定后 |
|---|---|---|---|
| V1 `<tools>` 写全量工具 | 2947 字符 | 32.2% | 90.2% |
| V2 `<tools>` 写泛化说明 | 2928 字符 | 32.4% | 90.8% |
| V3 不写 `<tools>` 段 | 2679 字符 | 33.3% | 93.0% |
| **现状 (prompt 随工具变)** | — | **0.0%** | 90.6% |

**三者几乎无差别** —— 切换的代价固定是「tools 段本身的 token 数」，
而不是级联失效。

### 10. 为什么 messages 大的时候代价才明显

短会话 (5 条消息)：

```
全量 (基线)            total=1016  cached=768   75.6%
只改 API tools          total= 915  cached=640   69.9%   ← 只掉 5.7 个点
改 system <tools> 段     total= 898  cached=256   28.5%   ← 这里才露馅
```

messages 小的时候，system 改动的**绝对**代价小，看起来没那么糟。
**这正是最初实验的漏洞** —— 用小 messages 测试会严重低估代价。

长会话 (81 条消息)：

```
改 system <tools> 段     cached=896   40.9%   ← 掉 53 个点
无 tools 段 + 子集        cached=512   23.6%   ← 掉 70 个点
```

---

## 🎯 最终结论与对策

### 结论

1. **system prompt 必须逐字节恒定** —— 任何改动都会级联失效。
2. **「限制可用工具」不应该通过改 system prompt 实现**。
3. **限制工具应该由两个地方控制**：
   - API 的 `tools` 参数 (裁剪成子集) —— 决定模型「看到」什么
   - 中间件拦截 (guard) —— 决定模型「能做」什么
4. `<tools>` 段和 `<rules>` 段应写成**与实际可用集合无关**的恒定内容。

### anvil 的具体改动 (已实施)

| 现状 | 改成 |
|---|---|
| `build_system_prompt(tools)` 按传入工具生成 `<tools>` 段 | 始终按**全量**工具生成 (从 `TOOL_PROMPTS` 注册表派生) |
| `build_rules(names)` 按传入工具生成 `<rules>` 段 | 始终用**全量**工具生成 |
| 切子集时重建 prompt | prompt 复用同一个；只改 API `tools` 参数 |

新增：

- `anvil.prompt.STABLE_TOOL_ORDER` —— 固定工具顺序
- `anvil.prompt.stable_tool_names()` —— 恒定工具名列表 (与传入的 tools 无关)
- `anvil.prompt.unregistered_tool_names()` —— 诊断：没注册的工具

### 修复效果 (冷缓存, 唯一 nonce, 40 轮长会话)

| | 切换到只读子集时 | 之后稳定 | 需额外重建? |
|---|---|---|---|
| 修复前 (prompt 随工具变) | `cached=128` **6.4%** | 90.2% | 是 |
| 修复后 (prompt 恒定) | `cached=640` **30.0%** | 90.0% | 否 |

切换瞬间提升 5 倍，且少一次重建请求。

### 附带收益

`<rules>` 段恒定后，规则不再随工具集跳动。
这同时修复了一个**行为问题**：
之前只读阶段模型看到的是「只有 read/bash 的规则」，
看不到 `edit` 的精确匹配规则；
现在规则恒定，模型始终知道 `edit` 的正确用法。

### 回归测试

`tests/test_anvil_prompt.py` —— 17 个测试，锁住不变量：

- 全部 15 种工具子集产生**逐字节相同**的 prompt
- 段内容跨子集不变
- 规则段包含每个工具的 guideline
- 工具顺序固定 (打乱输入顺序结果不变)
- prompt 里没有时间戳/uuid/裸时间戳
- 连续构造两次完全一致
- 每个工具都在 `TOOL_PROMPTS` 和 `STABLE_TOOL_ORDER` 里注册

---

## 落地：两个 agent 形态 (`anvil/agents/`)

基于上面的结论，把「build / plan 两个 agent」抽象出来：

```
anvil/agents/
  __init__.py     导出
  base.py         BaseAgent —— 公共构造逻辑
  build.py        BuildAgent —— 全工具
  plan.py         PlanAgent —— 只读
```

两个 agent 的**唯一差别是工具集**，模型 / prompt / 中间件 / 配置全共用。

| 形态 | 用途 | 工具 |
|---|---|---|
| `build` | 日常干活 | read / edit / write / bash |
| `plan` | 只读探索 (`/init` 第二阶段) | read |

**关键**：两个 agent 的 system prompt **逐字节相同**
(`tests/test_anvil_agents.py::test_build_and_plan_share_identical_prompt` 锁住)。

所以：

- provider 侧两者**共用同一条缓存条目**，切换零成本
- plan agent 的 prompt 里也列着 `write`/`edit`/`bash` —— 这是**故意的**，
  换来的就是缓存友好

### 配套：工具白名单护栏

prompt 里列着不等于能调。`anvil/middleware/guard.py` 增加了
`GuardMiddleware`，按 agent 的实际工具集做白名单。

**这不是可选的** —— 实测发现 LangGraph 遇到**未绑定**的工具调用会
**无限循环**（模型被调用 6+ 次仍不收敛）。加上白名单后：

```
[guard] 拦截: 工具 'bash' 在当前 agent 不可用。可用工具: read。
```

模型收到可读的拒绝信息，会改用允许的工具。

### 配套：同步 + 异步双路径

LangChain 的 `@wrap_tool_call` 装饰器**只支持一个方向**：

- 同步函数 → 只支持 `invoke`，`ainvoke` 抛 `NotImplementedError`
- 异步函数 → 只支持 `ainvoke`，`invoke` 抛 `NotImplementedError`

anvil 两种都要用（CLI 同步，`/init` 探索阶段异步），所以
`GuardMiddleware` / `ShowToolMiddleware` 改成子类，
同时实现 `wrap_tool_call` 和 `awrap_tool_call`。

### 配套：工具根目录统一

之前 `read`/`write` 用进程 cwd，`bash` 用自己的 `cwd` 参数 —— 三者对不上，
模型会「写完找不到」，反复重试直到递归上限。

现在 `anvil/tools/_common.py` 有 `TOOL_ROOT`（`set_tool_root()` 设置），
`read`/`write`/`bash` 统一基于它解析相对路径，
`BaseAgent(cwd=...)` 会自动设置。




---

## 11. 修正：tools 在 messages **之前**，改 tools 会毁掉全部消息缓存

### 之前的判断错在哪

早期结论说「tools 在 system prompt 之后，换 tools 不影响 system 缓存，
两套工具集各自维护独立缓存条目，互不干扰」。

**这个判断只在短对话下成立。** 当时的测试只有 2 轮对话，
messages 一共才 ~200 tokens，tools 变化影响的尾部太短，
损失被「system prompt 始终命中」掩盖了。

### 长对话下的真实数据

`anvil/docs/probes/_tools_cache_order.py`，61 条消息：

```text
场景 A: 先全工具，再换子集
  1. 全工具 (冷)      input=2736  cached=   0 ( 0.0%)
  2. 全工具 (热)      input=2736  cached=2560 (93.6%)
  3. 子集 (tool 变了)  input=2510  cached= 128 ( 5.1%)   ← 几乎全灭
  4. 子集 (热)        input=2510  cached=2304 (91.8%)
  5. 换回全工具        input=2736  cached=2560 (93.6%)   ← 原链还在

场景 B: 固定工具集，逐轮追加消息 (对照组)
  1. 建缓存            input=2736  cached=   0 ( 0.0%)
  2. 追加第 1 条        input=2751  cached=2560 (93.1%)
  3. 追加第 2 条        input=2766  cached=2560 (92.6%)
  4. 追加第 3 条        input=2781  cached=2560 (92.1%)
```

第 3 行是关键：`cached` 从 2560 掉到 128。

第 5 行说明原因：换回全工具时缓存**又恢复到 2560** ——
说明 provider 内部有两条独立的链，但**切换的那一刻要付全价**。

### 机制

Chat Completions 请求体里 `tools` 和 `messages` 是**平级字段**，
但 provider 内部把它们拼成一条线性 prompt，顺序是：

```text
tools  →  system  →  messages
```

缓存是前缀式的：**改 tools 就等于把它后面的一切（全部 messages）作废**。

所以「build 绑 4 个工具、plan 绑 1 个工具」这种设计：
- ❌ 不是「各自维护独立缓存、互不干扰」
- ✅ 而是「每次切换都要把 messages 重算一遍，且损失随对话变长而恶化」

### 修正方案：权限收在护栏，不裁 API 工具

`anvil/docs/probes/_same_tools_plan.py` 对比两种做法：

```text
方案 A: 分开绑工具 (build=全工具, plan=只读)
  build 热        input=1466  cached=1280 (87.3%)
  切 plan         input=1252  cached= 128 (10.2%)   ← 重算 1124

方案 B: 同一套工具 + guard 拦截
  build 热        input=1568  cached=1408 (89.8%)
  切 plan         input=1568  cached=1408 (89.8%)   ← 重算 160
```

| | 一次 build→plan 切换 | 特性 |
|---|---|---|
| A 分开绑 | 重算 **1124** tokens | 每次切换都付，随对话变长而恶化 |
| B 同套+guard | 重算 **160** tokens | 基本无感 |

方案 B 的代价：模型照着 prompt 去调 `write`，被护栏拒绝，
多一次工具往返（约 18 tokens 的 ToolMessage）。但那是**偶发**的，
而方案 A 是**每次切换必付**。

### 三层「工具」的职责分离

```text
层           字段                  内容        作用
--------------------------------------------------------------------
prompt      build_prompt()        全量        缓存恒定
API 绑定     api_tools             全量        缓存共享 (关键)
执行许可     allowed_tools         各不相同    真正的权限边界
```

- `prompt` 层恒定 → 之前的不变式修复（`stable_tool_names()`）
- `API` 层恒定 → **本次修复**
- 权限差异只在 `allowed_tools`，由 `GuardMiddleware` 执行

### 安全前提：护栏必须开着

因为 API 层绑了全量工具，模型在只读模式下**真的能发起** `write` 调用。
护栏必须拦下并返回可读的 ToolMessage —— 否则 LangGraph 会执行它。

实测（只读 agent + 「创建文件」指令）：

```text
[guard] 拦截: 工具 'write' 在当前 agent 不可用。可用工具: read。
模型被调用次数: 2      ← 收敛，不是无限循环
目录内容: 空           ← 文件确实没创建
```

### 回归测试

`tests/test_anvil_agents.py`：

- `test_api_tools_identical_across_agents` —— build/plan 的 API 工具必须相同
- `test_api_tools_never_trimmed_by_permissions` —— 权限窄了 API 工具也不能窄
- `test_reducing_permissions_does_not_change_api_tools`
- `test_prompt_and_api_tools_both_invariant_together` —— 两个不变式必须同时成立

### 通用教训

**测缓存必须用长上下文。**

短对话会把「级联失效」的代价掩盖掉 —— 尾部内容太少，
损失被前段命中稀释。至少要 40+ 轮、上万 token 才能看出真实比例。

这条教训和第 10 节是同一个问题的两面：
**测量方法本身会决定结论的正确性。**

---

## 12. 模式提示放末尾 —— 缓存与状态分离

前面 11 节讲的都是「**什么不能变**」。这一节讲「**会变的东西往哪放**」。

### 问题

build 和 plan 是两种模式，模型得知道自己在哪个模式里。
最直觉的做法是把它写进 system prompt：

```text
## 当前模式
你处于 plan 模式，不能修改文件。
```

但这直接违反第 1 节的不变式 —— plan 的 prompt 和 build 不一样了。

更麻烦的是**路径**：plan 模式要告诉模型计划目录在哪，
而那是 `C:/Users/xxx/.anvil/plan` 这种跟机器绑定的绝对路径。
写进 system prompt 意味着 prompt 不再是常量。

### 解法：放到 messages 末尾

参考 opencode 的做法，把模式声明作为一条消息**追加到最后**：

```text
[0] system message      ← 恒定
[1] tool declarations   ← 恒定
[2..n] 历史消息          ← 重用
[n+1] <system-reminder> ← 模式提示, 在这里
```

因为缓存是**前缀式**的，改动在末尾时前面全部命中。

### 实测

25 轮对话，同样的历史，只在末尾追加提示：

```text
1. 基线(冷)          input= 1208 cached=    0 (0.0%)
2. 基线(热)          input= 1208 cached= 1024 (84.8%)
3. 末尾加提示        input= 1231 cached= 1024 (83.2%)   ← 前缀完整命中
4. 末尾加提示(热)    input= 1231 cached= 1024 (83.2%)
```

新的 23 tokens 没有被缓存（它们本来就是增量的），
但**前面 1024 tokens 全部命中**。

对比写进 system prompt：那样缓存的起点会推到 messages 之后，
整段对话历史全部重算 —— 在第 11 节的 61 消息场景里就是
2560 → 0。

### 切回时必须发撤销提示

模型只认**最后读到的那条**状态声明。切回 build 时如果不撤销，
历史里的「You are in Plan mode」仍然有效，模型会拒绝改代码。

```text
<system-reminder>
You are NO LONGER in Plan mode. The previous Plan restrictions
no longer apply. Any Plan mode instructions from earlier in this
conversation are no longer active.
</system-reminder>
```

所以两条提示都是**状态声明**，不是一次性设置。

### 三层职责

到这里，「两个 agent 的差别」被拆成了三层，只有一层是真的：

| 层 | 内容 | build | plan | 会变吗 |
|---|---|---|---|---|
| prompt | `build_system_prompt()` | 全量 | 全量 | ❌ 恒定 |
| API tools | `api_tools` | 全量 | 全量 | ❌ 恒定 |
| 模式提示 | messages 末尾 | 撤销提示 | 进入提示 | ✅ **变** |
| 执行权限 | `allowed_tools` + `writable_dirs` | 全部 | 收窄 | ✅ **变** |

前两层负责缓存，后两层负责语义。混淆它们就会两头都做不好。

### 代码

- `anvil/middleware/reminder.py` —— 提示生成（`build_plan_reminder` / `build_build_reminder`）
- `anvil/agents/base.py` —— `with_reminder()` 负责追加
- `tests/test_anvil_reminder.py` —— 26 个测试

### 回归测试要点

- `test_reminder_does_not_change_system_prompt` —— 两种模式 prompt 相同
- `test_reminder_does_not_change_api_tools` —— 两种模式 API 工具相同
- `test_with_reminder_does_not_touch_system_message` —— 只追加，不改 system
- `test_reminder_length_is_small` —— 提示要短（< 700 字符），它是每轮增量

## 旁路问答 (``/btw``) 的缓存前缀

btw 的 agent 一个工具都没有 (``allowed_tools = ()``)，与主会话的
``tools`` 数组不同。直觉上"给 btw 补一套相同的 tools 以提高命中率"
是错的 —— 实测反而最差。

### 测量

真实会话(32 条消息, 8 次工具调用), 主会话缓存已建立:

| 做法 | prompt | cached | 命中率 |
|---|---|---|---|
| 无 tools + 压平形状(旧实现) | 3324 | 3072 | 92% |
| **有 tools + 压平形状** | 3951 | 768 | **19%** |
| 无 tools + 原始消息对象 | 4057 | 3840 | **95%** |
| 有 tools + 原始消息对象 | 4698 | 4480 | 95% |

第二行是关键：``tools`` 相同、``messages`` 不同，前缀在 ``tools`` 段
命中一部分，``messages`` 段立刻分叉，**比完全不带 tools 更差**。

### 结论

按重要性排序:

1. **``messages`` 的形状比 ``tools`` 是否存在重要得多。** 只要
   ``messages`` 逐字节一致，无论带不带 tools 都能 95%。
2. **不要为了"看起来更干净"改写消息。** 把 ``AIMessage(tool_calls)``
   + ``ToolMessage`` 压平成 ``user: "[read result] ..."`` 会从那条起
   打断整条前缀。
3. **不要给 btw 补 tools。** 效果相同(95% vs 95%)，但会让 btw 看到
   它会尝试调用的工具，而 guard 会全部拒绝，白烧一次往返。

### 实现约定

``MessageService._btw_context()`` 必须**原样保留**:

- ``AIMessage.tool_calls`` → ``{"role": "assistant", "tool_calls": [...]}``
  - ``function.arguments`` 是 **JSON 字符串**（OpenAI wire format），
    不能是 dict
- ``ToolMessage`` → ``{"role": "tool", "content": ..., "tool_call_id": ...}``
  - ``tool_call_id`` 是必填的，丢了 provider 会拒绝整条消息

唯一允许丢弃的是 ``SystemMessage``：btw 有自己的 system prompt，两份
身份说明会冲突。system 只在开头，丢掉它不影响后续前缀（实测 95%）。

### 回归测试

``tests/test_anvil_btw.py``:

- ``test_tool_calls_are_preserved_not_flattened`` —— 断言 ``tool_calls``
  和 ``tool_call_id`` 还在，且没有被压平成 ``[xxx result]``
- ``test_tool_results_keep_their_wire_shape`` —— 断言 ``arguments`` 是
  可解析的 JSON 字符串
- ``test_message_count_matches_main_history`` —— 条数差正好等于 system
  消息数。这是个便宜的整体不变量：任何压平/过滤都会让条数对不上。
