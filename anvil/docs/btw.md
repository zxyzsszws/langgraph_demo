# 旁路问答 (`/btw`)

问一句题外话，不打扰主线。

## 是什么

`/btw` 打开一个侧边面板，里面的对话：

- **没有工具** —— 不会读文件、不会跑命令
- **能看到主对话** —— 首轮会把主会话历史作为背景拼进去
- **不进入主会话历史** —— 主对话窗口看不到它
- **不影响主会话** —— 主会话的 `message_count` / `updated_at` 不变

典型用途：agent 正在跑长任务，你想顺带问一句「刚才那个参数是什么意思」，
不希望它去翻文件，也不希望这句话留在主对话里。

## 怎么用

Web UI：

```text
/btw              打开面板
/btw --clear      清空这段问答
```

面板里 Enter 发送，Shift+Enter 换行，Esc 关闭。

关闭面板**不清空**历史 —— 再点 `/btw` 会从服务端恢复。清空要显式
`--clear`（会弹确认框）。

CLI 里 `/btw` 只返回一句提示：它需要持续的多轮流式交互，命令层
（一次调用 → 一段文本）装不下。

## 为什么是独立线程，而不是"事后删掉"

btw 的消息写进 `<主会话ID>#btw` 这个**独立 checkpoint 线程**：

```text
20261030-9a6b        主会话的 checkpoint
20261030-9a6b#btw    btw 的 checkpoint
```

主会话的 `history()` 读的是 `20261030-9a6b`，所以这里写多少条都不会
出现在主会话里。`/compact` 也碰不到它。

**不是**"先写进主历史再删" —— 那样任何一步失败都会留下痕迹，而且
压缩、导出、上下文面板都得各自记得跳过它。从根上分开就没有这个问题。

`#` 不是合法会话 ID 字符，所以 `#btw` 线程一眼能看出是派生的，也永远
不会和真实会话撞名。

## btw 继承主会话的历史（已推翻的旧设计）

btw **首轮**会把主会话的历史拼进 payload，这样它能接着主对话说话。

### 推翻的旧设计

第一版让 btw 从**空白**开始，理由写了三条：

- 慢（每次都要重新编码整段历史）
- 会把主任务上下文混进来
- prompt cache 命中不了

**推翻理由**：这三条站不住，而且第一条是错的。

用户要的恰恰是「顺带问一句主对话里的东西」。看不见主对话时，它只能答
「我不知道我们在聊什么」——那不是顺带问，那是另起一个对话。

实测（主对话说「My secret code is BANANA42」，btw 问「我的密码是什么」）：

| | 回答 | `cached_tokens` |
| --- | --- | --- |
| 不继承（旧） | 不知道 | 2304 |
| 继承（新） | **BANANA42** | **2304** |

第三条也错了：`system + tools` 前缀没变，缓存照样命中。多出来的只有
`messages` 段那几个 token。

### 只拼首轮

拼进来之后 `#btw` 线程自己就有完整历史了。每轮重拼会让上下文指数增长
——第二轮会变成「主历史 + 问答 + 主历史 + 问答」。

实测第二轮 `input_tokens` 只涨 13（2505 → 2543），确认没有重拼。

代价：主会话在 btw 开始之后**继续说，btw 看不到**。这是快照语义。想要
最新上下文就清空重开。换成每轮同步会带来「要不要去重」「两边消息怎么
对齐」这些没有正确答案的问题。

### payload 的组装顺序

```text
[主历史快照...]            ← 只首轮
<system-reminder>…         ← 只首轮
你的问题
```

reminder 在主历史**之后**：放最前面的话，模型读完一大段主对话后早就
忘了这条约束；放最后作为紧邻问题的说明，才是它真正会照着做的位置。

实测的 `#btw` checkpoint 结构：

```text
0 HumanMessage | My secret code is BANANA42. Just acknowledge with OK
1 AIMessage    | OK
2 HumanMessage | <system-reminder> This is a side conversation...
3 HumanMessage | What is my secret code? Answer with just the code.
4 AIMessage    | BANANA42
5 HumanMessage | Repeat it once more.
6 AIMessage    | BANANA42
```

### 转换规则

`_btw_context()` 把主历史转成 `{"role", "content"}` 的 dict 列表
（与 `send()` 构造 `new_messages` 同形，避免混用两种序列化路径）：

| 原类型 | 处理 |
| --- | --- |
| `HumanMessage` | `role: user` |
| `AIMessage` | `role: assistant` |
| `SystemMessage` | **跳过** —— btw 有自己的 system prompt，混进来会有两份身份说明 |
| `ToolMessage` | 折成 `role: user`，正文加 `[name result]` 前缀 |
| 其他 | 跳过 |

工具结果**不裁掉**：保留它们是为了让模型看到「主对话里查过什么」，这与
「它不能自己调工具」不矛盾 —— 前者是历史记录，后者是当前能力。裁掉反而
会让主对话的来龙去脉断掉。

## 设计取向：除了权限，什么都不改

`BtwAgent` 继承 `BuildAgent`，只有两处不同：

1. **`allowed_tools = ()`** —— 护栏拒绝一切工具调用（fail-closed）
2. **一条 `<system-reminder>` 消息** —— 告诉模型这轮没有工具

system prompt、tools 声明、AGENTS.md、技能段、preamble —— 全部与主会话
**逐字节相同**。

### 为什么不改 system prompt（已推翻的旧设计）

第一版把 system prompt 改了：`no_tools=True` 时整段去掉 `<tools>`/`<rules>`，
换成一句 `<no_tools>`，并换掉 preamble。

**推翻理由（实测）**：

| 做法 | btw 第一轮 `cached_tokens` |
| --- | --- |
| 改 system prompt | **0** |
| prompt 一字不改 + reminder | **2304** |

provider 按 `system + tools` 整体前缀索引缓存。改 system 就是另起一条
缓存链 —— 而 btw 和主会话是交替使用的，每次切换都要重新处理整段前缀。

旧做法还会蔓延：`build_sections` 多一个开关、`BaseAgent` 多两个类属性
（`no_tools` / `preamble`），之后每个新 agent 都得想一遍要不要关掉它们。
现已在 `anvil/context/prompt.py` 和 `anvil/agents/base.py` 中删除。

### 为什么改提示而不是改上下文

`<tools>` 段列出全部工具声明，对无权限的 agent 并没有害处 —— 有害的是
模型**不知道**自己没权限。而这件事一条消息就能说清。

所以把「能不能调」和「知不知道能不能调」分开：

- 能不能调 → 护栏（唯一执行点）
- 知不知道 → reminder 消息

这也与 build/plan 的模式提示策略一致：提示追加到**消息**里，不进 system
prompt。追加只污染 `messages` 段，`system` 前缀仍可复用。

### 提示只注入一次

由 `MessageService._btw_is_fresh()` 判定，条件是**这套 btw 线程还没有
任何消息**。

- 为什么只一次：它描述的是不变的前提（这里没有工具），不是可变的状态
  （「你现在处于 X 模式」）。40 tokens × 每轮 2-4 次调用 = 白烧。
- 为什么不完全不注入：模型多轮之后会把这前提忘掉，重新开始尝试调用，
  白跑一趟再被护栏拒。
- 为什么问 checkpointer 而不是内存标记：服务重启后线程还在、内存标记
  没了 —— 用内存标记会重复注入。

实测一段两轮的 btw 会话，checkpoint 里 5 条消息，reminder 出现 **1 次**：

```text
0 HumanMessage | <system-reminder> This is a side conversation...   ← 提示
1 HumanMessage | Reply with exactly: A1
2 AIMessage    | A1
3 HumanMessage | Reply with exactly: A2
4 AIMessage    | A2
```

放在**第一条之前**而不是追加到末尾：追加等于「用户先问了问题，系统事后
再补充说明」，模型会把它当成对已作答内容的更正。放开头才是背景前提。

提示用 `_wrap()` 包裹成与模式提示相同的格式，`history()` 的 `_convert`
靠 `is_reminder()` 跳过它 —— 否则面板里会出现内部提示。

## 为什么不做 busy 检查

主会话正在跑时，btw **仍然可用**。

`send()` 检查 `is_running` 是因为两条消息写同一个 checkpoint 会打架；
btw 写的是另一个线程，不冲突。用户就是想趁 agent 干活时问一句。

例外是**同一个 btw 线程**连点两次 —— 那个由 runner 的 task 注册保证，
第二次会覆盖第一次的任务句柄（等同上一条被 abort）。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/sessions/{id}/btw` | 发一句，SSE 流式（`{"content", "mode", "stream"}`） |
| `GET` | `/api/sessions/{id}/btw` | 读这段问答的历史 |
| `DELETE` | `/api/sessions/{id}/btw` | 清空（只删 `#btw` 线程） |

### 清空必须删 checkpoint（踩过的坑）

`SessionStore.delete()` 的注释写得很清楚：**"删除会话元数据（消息由调用方
另外清 checkpointer）"**。它只 `DELETE FROM anvil_sessions`，从不碰 checkpoint。

第一版 `clear_btw()` 只调了它。对 `#btw` 来说这是彻底的空操作——
`#btw` 根本不在 `anvil_sessions` 表里，`rowcount == 0`，
**checkpoint 一个字节没动**。

表现：清空后列表变空（内存清了），一刷新全回来。

正确做法是两步，与 `SessionService.delete_session()` 一致：

```python
self.runner.evict(btw_tid)              # 先清缓存, 免得陈旧图复活
self.store.delete(btw_tid)              # 元数据 (对 #btw 是空操作)
self._purge_btw_checkpoints(btw_tid)    # 真正存对话的地方
```

`_purge_btw_checkpoints()` 手写 `DELETE` 扫三张表：
`writes` / `checkpoints` / `checkpoint_blobs`。不用 `SqliteSaver` 的接口
—— LangGraph 没有公开的"删一个 thread"API。这与
`SessionService._purge_checkpoints()` 的做法一致。

`cleared` 的语义是**"确实删掉了东西"**，不是"请求成功"。前端据此提示，
避免"删失败了但界面上看起来成功了"。

`POST` 的 `stream: false` 返回 `{"reply", "usage", "btw_thread_id"}`。

事件流与 `/messages` 同构，但**没有** `tool_start` / `tool_end` ——
btw 没有任何工具。

## 实现位置

| 文件 | 职责 |
| --- | --- |
| `anvil/agents/btw.py` | `BtwAgent`（无工具）+ `btw_thread_id()` |
| `anvil/context/prompt.py` | `NO_TOOLS_PREAMBLE` / `NO_TOOLS_NOTE`，`no_tools` 参数 |
| `anvil/api/messages.py` | `btw()` 流 / `btw_history()` / `clear_btw()` |
| `anvil/api/runner.py` | `AgentRunner.btw()`（不进缓存、无压缩摘要） |
| `anvil/server/app.py` | 三个路由 + `_collect_btw()` |
| `anvil/commands/btw.py` | 占位命令（让 `/btw` 出现在补全和 `/help` 里） |
| `anvil/desktop/web/src/components/BtwPanel.vue` | 侧边抽屉 |

前端复用主对话的 `useChat` 实例，只把端点换成 `/btw`
（`useChat` 的 `hooks.endpoint`）。复制一份流式逻辑会让「工具结果按
`call_id` 合并」「`done` 时 flush」这些细节有两处要维护，迟早不一致。

## 输入区：跟主会话一样高（已推翻的旧设计）

旧设计里 btw 面板的输入区是 Element 的 `el-input type="textarea"`，跟
主会话的输入框**长得完全不一样**：

| | 主会话 | btw 面板（旧） |
|---|---|---|
| 输入框高 | 26px | **51.6px** |
| 发送按钮高 | 32px | **67.6px** |

两个面板并排时，同一个「输入 + 发送」一边矮一半一边高两倍，像是两个
不同的产品。

**三个原因叠在一起**

1. `min-height: 56px` —— 直接写死的下限
2. `rows=2` —— Element 的 `calcTextareaHeight` 拿 `rows` 算 min-height，
   写在**行内样式**上，样式表里的 `min-height` 压不住它
3. `height: 100%` + 按钮也是 `height: 100%` —— 格子有多高按钮就有多高

**为什么不能直接压 CSS**

Element 的 `autosize` 是拿 **placeholder** 去量高度的：

```html
placeholder="问点什么…（Enter 发送，Shift+Enter 换行）"
```

侧边面板的输入框只有 ~130px 宽（440px 抽屉 − 按钮 − padding − 边距），
这句话会**折成三行** —— 于是输入框天生就比一行高。实测最小高度 47px。

**改法：换回原生 textarea**

跟主会话的 `Composer.vue` 一样用原生 `<textarea>`，高度完全由我们的
`autoSize()` 决定：

```js
function autoSize() {
  const el = inputEl.value
  if (!el) return
  el.style.height = 'auto'          // 先归零, 内容变短时才能缩回去
  el.style.height = Math.min(el.scrollHeight, 120) + 'px'
}
```

快捷键提示（Enter 发送 / Shift+Enter 换行）从 placeholder 里**提出来**，
放到输入框下面（`.btw-hints`）—— 跟主会话的 `.hints` 一样。放在
placeholder 里会被 `scrollHeight` 量进去。

**顺带修的**

`main.css` 里当时还留着一整套全局的 `.btw-foot` / `.btw-input` /
`.btw-send` 规则（Element 时代的写法），而组件的 scoped 样式里也有
一份。两份同时存在，而**全局的那份赢了**（main.css 在 scoped 之后
加载）。

结果就是：改了组件里的 scoped 样式**一点用都没有** —— 输入框 47px、
按钮 67.6px、提示文字跑到输入框右边、输入框只剩 133px 宽。

跟 frontend.md 里记的「scoped 赢了，改 main.css 不生效」是同一个坑的
反面：**全局赢了，改 scoped 不生效**。

现在全局那套删掉了，真值统一在组件里，并有测试盯着
（`tests/btw-panel.test.js` 的「单一真值来源」）。

## 一期没做的事

- **btw 用主会话的模型**。切模型要重开面板才生效，因为 agent 实例在
  每次 `openBtw()` 时新建。
- **不能把 btw 的结论"提升"到主对话**。想问「那按你说的改吧」得自己
  复制过去。做提升需要一个明确的边界（提升哪几条、要不要连带摘要），
  暂时没做。
- **btw 历史不计入上下文面板**。它不在主会话的 checkpoint 里。

- **主会话后续变化 btw 看不到**。首轮做的是快照，之后主对话继续说的话
  btw 不知道。要最新上下文就清空重开。

## 级联删除（踩过的坑）

删主会话时要连 `<id>#btw` 一起删，否则 btw 线程变**孤儿**：会话列表看不到
（按 `anvil_sessions` 渲染）、`/btw` 也访问不到（接口先校验主会话存在），
但磁盘上一直占着。

实测：删掉全部会话后，库里还留着 **8 个 `#btw` 线程共 80 个 checkpoint**，
没有任何入口能清理。

两处修法：

- `SessionService._purge_checkpoints()` 现在删 `[thread_id, f"{thread_id}#btw"]`
- `purge_orphan_btw()` 扫一遍历史遗留（服务启动时自动跑）

匹配用**完整后缀** `'<id>#btw'` 而不是 `'<id>%'` —— 后者在 `abc` 和
`abcd` 同时存在时会误伤另一个会话。有测试盯着这条
（`test_prefix_match_is_not_greedy`）。

## 历史裁剪：btw 面板不该显示主对话（踩过的坑）

`#btw` 线程的 checkpoint 里**含主会话历史**——首轮为了让 btw 能接着主
对话说话，把主历史整段拼进了 payload。那是给**模型**看的上下文。

`btw_history()` 原来直接 `_history_unchecked(btw_tid)` 返回全部，于是：

```
btw 线程原始：7 条  (4 主历史 + reminder + 问 + 答)
btw_history  → 7 条  ← 主对话全跑到侧边栏里了
```

**表现**：首次打开 btw 是对的（流式路径只 append 新内容），
**刷新后再打开**主对话的内容就都进来了。

### 修法：用 reminder 作分界

btw 的 `<system-reminder>` 严格位于「主历史之后、第一个问题之前」，
且整个线程里只出现一次。所以第一条 reminder 之后的内容就是 btw 自己的。

```python
for i, msg in enumerate(raw):
    if type(msg).__name__ == "HumanMessage" and is_reminder(...):
        start = i + 1
        break
kept = raw[start:]
```

不用「记住拼了 N 条」：那要在 checkpoint state 里加字段（等于改
`create_agent` 的 schema），而 reminder 本来就存在、本来就只出现一次、
还正好在边界上。

找不到 reminder 时**全部返回**——旧数据或被外部写入的线程，宁可多显示
也不要因为猜错边界把用户的问答砍掉。

### 关键：裁剪只在读取时做

模型上下文不受影响。有测试盯着这条（`test_btw_thread_still_contains_main_history`）：
如果在写入时裁掉主历史，btw 就答不出主对话里说过的事了。

### 时间戳要跟着偏移

`_timestamps()` 返回的下标是**原始数组**的。裁剪后必须平移：

```python
shifted = {i: stamps.get(start + i, 0.0) for i in range(len(kept))}
```

不平移的话，每条消息会显示成前面主历史那条的时间。

### 测试断言的坑

判据不能用「`BANANA42` 出现次数」——**模型会在回答里复述它**，数出来是 2。
用主历史那条消息的**完整原文**（模型不会逐字复述）：

```python
marker = "My secret is BANANA42. Just acknowledge briefly."
assert joined.count(marker) == 1
```
