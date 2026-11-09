# 思考过程（thinking）

看模型的推理过程，但**不让它进入下一轮的 context**。

## 需求

一句话：前端要能看到 thinking，但它不能被加载回 context。

这句话拆成三个必须同时成立的事实：

1. 模型返回的 `reasoning_content` 被**保留**下来（否则前端看不到）
2. 它被**存进 checkpoint**（否则刷新就没了）
3. 它**不进入**发回模型的 prompt（否则用户的目的落空，还白烧 token）

第 3 条最容易做错 —— 顺手把 thinking 拼进 `content` 就全完了：模型会把
上一轮的思考当成自己说过的话，而且每轮都在累积。

## 怎么开启

```jsonc
// ~/.anvil/settings.json
{
  "reasoningEffort": "high"    // "low" / "medium" / "high"，留空表示不开启
}
```

或环境变量 `ANVIL_REASONING_EFFORT=high`。

**默认关闭**。开启后每次请求都会多花 thinking token（实测一道简单算术题
50 个），首字延迟变长。

## 为什么必须用 `reasoning_effort`

实测四种写法，只有一种真的生效：

| 参数 | HTTP | `completion_thinking_tokens` | 响应含 `reasoning_content` |
| --- | --- | --- | --- |
| `{"thinking": {"type": "enabled", "budget_tokens": 2000}}` | 200 | 0 | 否 |
| `{"enable_thinking": true}` | 200 | 0 | 否 |
| `{"thinking": true}` | 200 | 0 | 否 |
| **`{"reasoning_effort": "high"}`** | 200 | **50** | **是** |

前三种**被接受但静默忽略**。这是最坑的地方 —— 不报错，只是什么也不发生。
探针见 `tests/test_anvil_reasoning.py` 的说明和 `anvil/config/reasoning.py`。

`ChatOpenAI` 没有 `reasoning_effort` 的一等参数，只能走 `extra_body`。

## 为什么必须自己捞字段

LangChain 的 `ChatOpenAI` **只映射它认识的字段**。代理返回：

```text
message keys == ['content', 'reasoning_content', 'role']
```

转成 `AIMessage` 之后：

```text
additional_kwargs == {'refusal': None}     ← reasoning_content 没了
```

所以要覆盖两个钩子，在转换**之前**从原始 dict 里取：

- `StoringChatOpenAI._create_chat_result` —— 非流式
- `StoringChatOpenAI._convert_chunk_to_generation_chunk` —— 流式

两者拿到的都是 `model_dump()` 之后的 dict，字段还在。

## 存在哪里

`AIMessage.additional_kwargs["reasoning_content"]`。

- 不拼进 `content` —— 那样它会成为下一轮模型看到的正文
- 不新增消息类型 —— `additional_kwargs` 本来就是这个用途（模型特有、
  不进正文的元数据）
- 会被 checkpointer 原样序列化，所以刷新后还在

**为什么它不会被发回模型**：`ChatOpenAI._convert_message_to_dict` 只映射
已知字段，`additional_kwargs` 里的未知键不进 wire format。实测：

```python
msgs = [HumanMessage("hi"),
        AIMessage("hello", additional_kwargs={"reasoning_content": "SECRET"}),
        HumanMessage("?")]
payload = model._get_request_payload(msgs)
# payload 的三个 message 只有 content + role，"SECRET" 不在里面
```

这条是整个方案的**支点**，所以有测试盯着
（`test_not_sent_back`）—— 一旦上游开始透传未知键，thinking 就会悄悄
变成 context 的一部分，不报错、只是变贵、还会越滚越大。

## 流式增量的坑（已推翻「按累积处理」）

**已推翻**：早期实现假设 chunk 上的 `reasoning_content` 是**累积**的
（每个 chunk 带从头到现在的全文），于是按差量发：

```python
if full.startswith(prev_t) and len(full) > len(prev_t):
    yield Event.thinking(mid, full[len(prev_t):])
```

**实测这个代理发的是增量** —— 每个 chunk 只带自己那一段：

```text
chunk 1: len=60  'The user asks in Chinese: ...'
chunk 2: len=62  ' Simple answer.\n\nWait — is there a test angle? ...'
chunk 3: len=61  ' "1. test 2. bash" is vague. ...'
chunk 4: len=22  ' one sentence Chinese.'
```

第二个 chunk **不以**第一个开头 → `startswith` 守卫不成立 → **整段被
丢弃**。只有第一段发得出去。

### 用户看到的现象

> 模型回答过程中展示的思考过程要么不完整、要么完全不显示；
> 但刷新界面后，展示的思考过程却是完整的。

因为两条路径完全独立：

| 路径 | 怎么算 |
| --- | --- |
| 流式 | `ReasoningDelta` 逐块累加（**错**：前缀不成立就丢） |
| 历史 | LangChain 把 chunk 合并成 `AIMessage`（对：`merge_dicts` 拼接） |

浏览器实测（同一轮对话）：

```text
原实现  流式: 63 字   刷新后: 158 字   -> 内容相同: false
修复后  流式: 75 字   刷新后:  75 字   -> 内容相同: true
```

### 为什么会误以为是累积型

LangChain 的 chunk 合并（`merge_dicts`）对字符串是**拼接**：

```python
merged["reasoning_content"] += right_v
```

所以最终的 `AIMessage` 上是完整文本。看起来像「累积」，其实那是
**合并之后**的形态，不是单个 chunk 的形态。

两条路径的形态对照：

```text
单个 chunk:  增量   (只带自己那段)
最终消息:    拼接   (merge_dicts 把所有 chunk 加起来)
```

搞混这两个就等于用错了算法。

### `attach_reasoning` 里那个「累加」分支是无效的

早期实现以为同一个 chunk 对象会被反复 `attach_reasoning`，所以写了
「累加到同一个键上」的分支。但真实运行时里**每个 chunk 都是新对象、
新 `additional_kwargs` dict** —— 那个分支从来没生效过。

正是这个误解，让上层以为 chunk 上是累积形态，于是按差量算差量，
把后面几段全丢了。

现在 `attach_reasoning` 直接覆盖（每个 chunk 挂自己那段），拼接交给
LangChain。

### 累积型代理怎么办

**不用管** —— 累积型在**历史路径上同样是错的**：

```text
累积型 chunk: ['A', 'AB', 'ABC']  -> 拼接后 'AABABC'   # 垃圾
增量型 chunk: ['AAA', 'BBB', 'CCC'] -> 拼接后 'AAABBBCCC' # 正确
```

历史路径由 LangChain 的合并逻辑决定，改不了。要让累积型也正确，只能
在**模型层**把累积值转成增量（需要知道每轮的 completion id），复杂度
不该放到这里。

实测这个代理是增量型，按增量处理即可。若将来换成累积型代理，症状会
重新出现（流式重复显示 N 次），那时再在模型层做归一化。

### 每个回合要独立的实例

`ReasoningDelta` **每个 agent 回合**新建一个。老实现用
`think_seen["send"]` 一个 key 存所有轮次已发的内容 —— 第二轮的 thinking
会被当成「已经发过」而丢掉，表现为「只有第一轮有思考过程」。

## 事件与展示

新增 SSE 事件 `thinking`，与 `token` **分开**：

```text
event: thinking
data: {"id": "msg-2", "delta": "The user asks two arithmetic questions..."}
```

分开的理由：前端要分开放（思考折叠、正文展开），混在一个事件里只能靠猜。

前端用原生 `<details>` 折叠，默认收起，`summary` 显示字数。用原生元素
而不是自己写状态，是因为浏览器已经实现了键盘可达性、搜索命中后自动
展开、打印时展开。

thinking 按**纯文本**显示，不渲染 Markdown —— 思考过程里常有未成形的
标记，渲染出来会变成错误的格式。

## 接口变化

`MessageOut` 新增 `reasoning` 字段，**空串时不出现**（前端不用判空）：

```json
{
  "id": "msg-1",
  "role": "assistant",
  "type": "text",
  "content": "17 × 23 = 391",
  "reasoning": "The user asks a simple math question..."
}
```

## 实现位置

| 文件 | 职责 |
| --- | --- |
| `anvil/config/reasoning.py` | `StoringChatOpenAI` 两个钩子 + `reasoning_of()` + `ReasoningDelta` |
| `anvil/config/settings.py` | `reasoning_effort` / `store_reasoning` 配置 |
| `anvil/api/models.py` | `MessageOut.reasoning` / `EventType.THINKING` |
| `anvil/api/messages.py` | `_convert` 带出 reasoning；流式发增量事件 |
| `anvil/desktop/web/src/composables/useChat.js` | 处理 `thinking` 事件 |
| `anvil/desktop/web/src/components/MessageItem.vue` | `<details class="think">` |

## 回归测试

| 位置 | 盯住什么 |
| --- | --- |
| `tests/test_anvil_reasoning.py::TestReasoningDelta` | 增量型 chunk 一段都不能丢；不能按差量切片 |
| `tests/test_anvil_reasoning.py::TestStreamedReasoningMatchesHistory` | **流式发出去的 == 历史里的** |
| `tests/test_anvil_reasoning.py::TestThinkingAcrossTurns` | 每轮都有思考过程；每回合独立实例 |
| `anvil/desktop/web/tests/stream-seal.test.js` | 前端 thinking 事件挂到正确的气泡 |

反向验证脚本：`anvil/docs/probes/_verify_reasoning_invariants.py`
（3 条不变式，每条都靠**真的破坏实现**确认测试会变红）。

## 一期没做的事

- **不能按消息开关**。`reasoning_effort` 是全局配置，改它要重启服务
  （模型实例缓存在 `lru_cache` 里）。
- **thinking 不计入上下文面板的 token 统计**。它确实不进 context，
  但 `usage` 里的 `completion_thinking_tokens` 是真实消耗 —— 目前的
  `output_tokens` 只统计可见输出。
- **不能折叠/清理已存的 thinking**。它在 checkpoint 里，`/compact` 会
  把它一起压进摘要（摘要读的是全量 messages）。

## 前端展示（踩过的坑）

### 空的正文气泡

带 thinking 的回合会**先产出一条 content 为空、只有 reasoning 的 AI 消息**：

```
msg-1 text | reasoning: 64  | content: 0
msg-4 text | reasoning: 343 | content: 493
```

`MessageItem` 原来无差别渲染 `.text.md`，于是 `msg-1` 变成一个**空气泡**——
看上去像"回复丢了"，实际内容全在它下面的思考块里。

修法：`v-else-if="message.content"`，空正文不渲染容器。

### 空的 thinking 增量也不该造气泡

前端 `useChat` 原来无条件 `streamingTarget()` —— 收到空 `delta` 也会凭空
造出一条空气泡。服务端已经过滤了空的，但前端不该依赖这一点。

修法：空 `delta` 直接 `break`。

### 老会话里没有 reasoning 是正常的

`reasoning_effort` 默认关闭。开关打开**之前**跑的会话，checkpoint 里就没有
`reasoning_content`——不是 bug，也不会补历史。

实测那个 23 条消息的会话：`reasoning 条数: 0`。用
`ANVIL_REASONING_EFFORT=high` 起重跑一个回合才有：

```
msg-1 text | reasoning: 64 字
msg-4 text | reasoning: 343 字
```

## 默认开启（曾推翻过「默认关闭」）

**已推翻**：最初 `reasoning_effort` 默认是空串（关闭），理由是"多花
thinking token、首字延迟变长"。

那笔账算错了：

- 代价：实测一道简单算术题多 **42–50** 个 thinking token
- 收益：能看到模型在想什么

真正的代价是**功能隐形**。默认关闭、又没有任何界面开关，用户不读代码
就不知道有这个能力 —— 于是前端永远看不到思考块，只能怀疑「显示坏了」。
实测就发生过这件事。

现在默认 `"medium"`。要关掉：

```json
// ~/.anvil/settings.json
{ "model": { "reasoningEffort": "" } }
```

或 `ANVIL_REASONING_EFFORT=""`。空串是**合法的"关闭"值**，不等于"未设"——
`userconfig._MAY_BE_EMPTY` 专门放行它。没有这条区分，用户明确写空串会被
当成未设，又落回默认值：**明确要求关掉却被静默重新打开**。

`reasoningEffort` 之前不在 `_MODEL_KEYS` 白名单里，settings.json 写了也
会被静默忽略，只能靠环境变量。

## provider 侧只有 `reasoning_effort` 有效

实测同一个 prompt，五种写法：

| 参数 | `completion_thinking_tokens` | message 里的字段 |
|---|---|---|
| （无） | 0 | `content`, `role` |
| **`reasoning_effort: "high"`** | **42** | **`content`, `reasoning_content`, `role`** |
| `thinking: {type: enabled}` | 0 | `content`, `role` |
| `enable_thinking: true` | 0 | `content`, `role` |
| `extra_body.thinking` | 0 | `content`, `role` |

后三种**返回 200 但静默忽略** —— 不报错、不提示，只是什么都不发生。
所以"换了参数却没反应"时，先看 `completion_thinking_tokens`，不要相信
HTTP 状态码。

流式也是同一个字段，在 `choices[0].delta.reasoning_content`：

```
[0] delta keys=['reasoning_content'] reasoning='We need answer. 17*23 = 391...'
[3] delta keys=['content', 'extra_fields', ..., 'reasoning_content'] content='391'
```

注意第 3 个 chunk 的 `reasoning_content` 是**空串**（不是缺失）——
`ReasoningDelta` 直接忽略空串。

### chunk 的 `id` 相同不是「累积」的证据

同一轮的所有 chunk 带**同一个** id（实测 `lc_run--<uuid>`），
`add_messages` 靠它把 chunk 合并成一条 `AIMessage`。但「同一个 id」只
说明「这些 chunk 属于同一轮」，**不能**推出「每个 chunk 带全文」。

实测的 4 个 chunk 长度是 `[60, 62, 61, 22]` —— 累积型的话长度应该
单调递增且末位最长。
