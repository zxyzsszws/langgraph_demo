
### 流式增量必须按消息类型过滤（踩过的坑）

`stream_mode="messages"` **不只发 token**。它会把流经图的**所有**消息都推出来，
包括 `ToolMessage` —— 而 `ToolMessage.content` 就是完整的工具结果。

不过滤的后果：

```
async for mode, chunk in stream:
    if mode == "messages":
        msg, _ = chunk
        delta = _content_to_text(msg.content)   # ← ToolMessage 也进来了
        yield Event.token(..., delta)           # ← 工具结果变成正文 token
```

前端把 `token` 一律拼进 assistant 正文气泡（`streamingTarget()`），于是工具结果
被 Markdown 渲染成正文的一部分。而**刷新后又看不到了** —— 历史重走 `_convert`，
它按消息类型分开发 `tool_call` / `tool_result`。

同一个会话两种表现，看起来像渲染 bug，实际是两条路径的数据源不一致。

修法：只转发模型自己的输出。

```python
_MODEL_OUTPUT_TYPES = frozenset({"AIMessageChunk", "AIMessage"})

def _is_model_output(msg) -> bool:
    return type(msg).__name__ in _MODEL_OUTPUT_TYPES
```

用类名而不是 `isinstance`：`AIMessageChunk` 在不同版本里继承链不一样。

`send()` 和 `btw()` 两条路径都要守这条规则。btw 现在没有工具、理论上遇不到，
但共用同一套流式代码就该有同一个前提，否则以后给 btw 开工具时这个坑会静默复活。

实测（Playwright，同一个会话四个阶段）：

| 阶段 | 正文气泡 | 工具卡片 | 工具原始格式泄漏 |
|---|---|---|---|
| 刷新前（回放） | 1 | 1 | 否 |
| 流式中 | 1 | 2 | 否 |
| 流式结束 | 2 | 2 | 否 |
| 刷新后 | 2 | 2 | 否 |

四个阶段完全一致。判据用工具结果的**原始特征**（`^\s+\d+\t` 行号前缀、
`exit=N`），而不是内容里的标记字符串 —— 后者模型会在回答里正常复述，会误报。

#### 附带发现：`v-else` 把不认识的类型当普通消息

```vue
<ToolCard v-if="m.type === 'tool_call'" :message="m" />
<MessageItem v-else :message="m" />          <!-- ← tool_result 也进来了 -->
```

历史接口把 `tool_result` 作为**独立条目**返回，由 `replaceMessages` 按 `call_id`
合并到卡片上。合并成功时它已被 `continue` 掉；但 `call_id` 对不上时（旧数据、
没有 id 的工具结果）它会漏到模板，被 `v-else` 渲染成一大坨工具输出正文。

改成 `v-else-if="m.type !== 'tool_result'"`。想当然的 `v-else` 会把「不认识的」
当成「普通消息」——这个默认值方向是错的。

#### 附带发现：`tool_start` 封口只看最后一条

```js
const last = messages[messages.length - 1]
if (last && last.streaming) last.streaming = false   // ← 只看最后一条
```

一旦中间夹了别的东西（比如漏出来的 `tool_result`），前面那个还在 `streaming`
的正文气泡就漏掉了，后续 token 继续往它里拼 —— 表现为「工具之后的内容被写进
了工具调用之前的正文气泡」。

改成 `sealStreaming()`（遍历全部消息），并在 `tool_start` **和** `tool_end`
两处都调用。`tool_end` 也必须封口：工具返回后模型会接着说，必须开新气泡。
