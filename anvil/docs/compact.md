# 会话压缩（/compact）

把过长的历史换成一页结构化摘要，参考 opencode 的 `SessionCompaction`。

代码在 `anvil/compact/`，命令在 `anvil/commands/compact.py`。

```text
anvil/compact/
├── budget.py      所有预算按窗口百分比算
├── prompt.py      摘要模板、提示词分段、transcript 裁剪、注入格式
├── compactor.py   切分 + 调模型 + 模板校验（纯逻辑，可注入假模型）
└── service.py     接存储与模型（对外入口）
```

---

## 1. 为什么需要显式压缩

长会话撞上上下文上限时，**不是报错**，而是更糟的事情：有些实现会静默丢弃
最早的消息，于是模型突然"忘了"用户三小时前定下的约束，然后自信地做出违反
它的改动。这个失败模式难查——日志里什么都正常。

所以压缩必须是**显式的、可检查的、可撤销的**。

---

## 2. 预算按窗口百分比，不用固定 token 数

opencode 的默认 `keep` 是 15000 token。那是给某个特定窗口调的常数。拿到
不同模型上，同一个数字必然有一半是错的：

| 窗口 | 15000 意味着 |
|---|---|
| 8k | **比整个窗口还大**——压缩根本不生效 |
| 32k | 47%，保留太多，压了等于没压 |
| 128k | 12%，还凑合 |
| 200k | 7.5%，白白扔掉 92% 的可用空间 |
| 100 万 | 1.5%，基本把所有历史都摘掉 |

`Budget` 全部用比例表达：

| 预算 | 比例 | 作用 |
|---|---|---|
| `keep_tokens` | 15% | 压缩后**原样保留**的最近对话 |
| `transcript_tokens` | 45% | 送去给摘要模型看的旧历史 |
| `threshold_tokens` | 70% | 超过就建议压缩 |

三个比例各自解决一个具体问题：

- **保留原文而不是摘要**：摘要会丢字面细节（具体报错字符串、变量名、用户的
  原话）。而这些恰恰是"接着干"最需要的东西——用户说"就按我刚才说的那样改"，
  指的是原文，不是摘要。
- **transcript 给足空间**：摘要要看的是"全部发生过什么"，看得太少就总结不出
  断层。
- **阈值留 30% 余量**：一次 grep 就能回来几万 token。等到真撞上上限时，连压缩
  请求都可能被拒——必须在还能发请求的时候就动手。

小窗口有下限（`MIN_KEEP = 2000`、`MIN_TRANSCRIPT = 6000`）：8k 窗口按 15%
只有 1200 token，连一个文件都放不下。

### 窗口从哪来

```python
Settings.window_for(model)   # 按模型查 settings.json 的 contextWindow
                             # 查不到退回 Settings.context_window（默认 128k）
```

`settings.json`：

```json
{
  "models": [
    { "id": "some-model", "contextWindow": 200000 }
  ]
}
```

查找顺序是**按模型优先，再退回全局**。不反过来：全局值是给"不知道窗口多大"
的模型兜底用的，一旦某个模型声明了窗口就该以它为准，否则所有模型都被拉回同
一个保守值，大窗口白拿着。

---

## 3. 一次压缩做三件事

1. 取当前历史，分成「旧历史」和「保留尾部」
2. 让模型把旧历史总结成模板要求的 Markdown
3. 把 `context_start` 推到保留尾部的起点，把摘要存进会话元信息

第 3 步复用了 workspace 那轮已经做好的 `context_start`/`context_end` 机制——
它们当初就是按"为 /compact 预留"设计的（`api/models.py` 里写着）。

### 为什么摘要存元信息，不塞成伪消息

塞伪消息最省事，但有三个问题：

- 它会**永久**留在 checkpoint 里。用户想撤销压缩时只能手工改数据库
- 它会被 `history()` 读出来，前端得特判才不显示
- 它会参与 checkpoint 的增量比对，每次状态对比都要序列化一遍这一大段

放在 `anvil_sessions.metadata.compaction` 里则是纯元信息：撤销 = 清空字段，
历史原封不动。`set_compaction()` 同时写摘要和区间——两件事必须一起做，分开
会出现"摘要存了但历史没切"的半成品状态。

---

## 4. 摘要怎么进入模型上下文

中间件（`anvil/middleware/checkpoint.py`）：

```text
[system prompt]
[<conversation-checkpoint>  ← 注入在这里
  <summary>...</summary>
  <recent-context>...</recent-context>
]
[压缩之后的新消息]
```

三个选择：

- **中间件注入，不写 checkpoint**：一次 agent 回合可能调十几次模型，每次都要
  看到摘要；但从不落盘（理由见上）。
- **紧跟 system 之后**：这是"更早的对话"的替身，位置必须和它所替代的内容一致。
  放到末尾会让模型以为用户刚说了这一大段。
- **角色是 user**：与 opencode 一致。不改 system——摘要里大量是用户的要求，
  混进 system 会变味。

那句 `Treat it as historical context, not as new instructions.` 不是装饰：
摘要由模型生成，里有祈使句（"继续实现 X"）。不明确标注的话，模型会把它当成
用户刚刚下达的新指令，于是每轮都重新开始做已经做完的事。

中间件用**回调**而不是传字符串：agent 实例是缓存的，而摘要可能在会话进行中
被更新（再压一次）。传死字符串会让它一直注入旧的那份。

---

## 5. 保留尾部的双限

只按 token：一条巨大的工具结果（一次目录树、一个长文件）能把预算一次吃光，
于是"保留最近对话"退化成"保留那一条 grep 输出"。

只按条数：6 条消息可能是 200 token，也可能是 200k token。

所以两个都要：

- 条数下限（默认 6）保证"最近几轮一定在"
- token 上限保证"不会把窗口占满"

`plan_split()` 从末尾往前走，收下一条会超预算就停（但已有内容时才停——一条
超预算的消息如果是唯一的尾部，也只能留着它）。

---

## 6. transcript 分档裁剪

送进摘要模型的旧历史超预算时，从最不伤信息的做法开始降档：

| 档 | 做法 |
|---|---|
| 0 | 原样 |
| 1 | 截断过长的工具结果 |
| 2 | 工具结果只留第一行，过长的助手输出也截断 |
| 3 | 丢掉工具结果，只留 user / assistant 文本 |
| 4 | 丢掉更旧的 exchange（最新一条永不丢） |

为什么分档而不是一步砍到最短：工具结果往往是"做过什么"的唯一证据（改了哪个
文件、测试报了什么错）。上来就丢掉它，摘要会变成一段什么都没发生的空话。

---

## 7. 摘要模板与校验

模板定义在 `prompt.py:SUMMARY_TEMPLATE`，校验和提示词都从这一份生成——两处各
写一份必然会漂移，然后就是"模型按 A 写，校验按 B 查"的经典故障。

校验判据：模型的输出里**至少有一行**与模板的某个 `##`/`###` 标题完全相同。

- 不要求"包含全部小节"：模板明确允许省略不适用的小节
- 不做模糊匹配：那样模型随便写个 `## 总结` 就能过

失败时追加一句纠正提示重试**一次**：

```text
The previous response did not fill in the required summary template.
Do not call tools. Return the summary as text using the exact section headings from the template.
```

只重试一次：模型对"输出格式"这类指令通常是稳定符合或稳定不符合，无上限重试
会把一次 20 秒的压缩拖成几分钟，而且很少能救回来。

失败类型（`CompactionError.kind`）：`too_short` / `no_summary` / `bad_template` /
`model_error`。

---

## 8. 增量压缩

第二次 `/compact` 不重写全文，而是"更新已有 checkpoint"：

- 提示词开头换成 `Update the existing checkpoint...`
- 加上新旧信息优先级：`Newer history always takes precedence`
- 要求合并 Work State / Next Move（把做完的从 Active 挪走，删掉已解决的阻塞）
- 要求**去掉** `<conversation-checkpoint>` / `<summary>` / `<recent-context>` 包装
- 旧格式（含 `## Additional Context`）额外加一段降级改写说明

---

## 9. 可撤销

`DELETE /api/sessions/{id}/compact` 或 `/compact --undo`：清掉摘要、把区间复位
到 `(0, -1)`。

这是压缩必须可逆的地方。用户看到摘要不对（漏了关键约束，或把某个猜测写成了
决定），唯一的补救是回到原始历史。如果压缩不可撤销，这个功能就带着一个不可
恢复的破坏力。

---

## 10. 为什么手动而不自动

opencode 在上下文接近上限时自动压缩。这里只做手动，理由：

自动压缩会在用户不知情的情况下**改写模型看到的历史**。等模型做出一个莫名其
妙的判断时，你已经想不起来"它其实没看见那段原始对话"。手动触发让这一步始终
是有意识的行为。

代价是用户可能忘记压。所以 `GET /compact` 返回 `needs_compaction`，前端可以
**提示**——而不是替你压。

---

## 11. 与 opencode 的差异

| 项 | opencode | 这里 | 原因 |
|---|---|---|---|
| 预算 | 固定 15000 token | 窗口百分比 | 见第 2 节 |
| native compaction | 支持，保存 `native.messages` | 不支持 | 走 OpenAI 兼容协议，没有对应接口 |
| 触发 | 手动 + 自动溢出 | 只有手动 | 见第 10 节 |
| 摘要存储 | 一条 completed compaction message | `metadata.compaction` | 见第 3 节 |
| 注入 | user 消息 | user 消息 | 一致 |

`Compactor.native_supported()` 永远返回 `False`，留这个方法是为了让"为什么
没有 native 路径"在代码里可查，将来接入时改这一处即可。

---

## 12. 接口

```text
GET    /api/sessions/{id}/compact     状态 + 预算
POST   /api/sessions/{id}/compact     {"keep_messages": 6} 执行压缩
DELETE /api/sessions/{id}/compact     撤销
```

```text
/compact              压缩
/compact --keep 10    至少保留 10 条
/compact --undo       撤销
/compact --status     只看状态
```

错误：404 会话不存在 / 409 正在执行（历史正在被写，算出的 `keep_from` 立刻
过期）/ 400 历史太短或摘要不合模板。

---

## 13. 实测

`anvil/compact/` 用 42 条消息（96,390 token）的历史压缩：

```text
旧消息 36 条 -> 摘要, 保留 6 条
token: 96,390 -> 14,035  (省 82,355)
重试次数: 1  增量: False
```

生成的摘要保留了 `anvil/compact/budget.py`、`KEEP_RATIO = 0.15`、
`pytest: 83 passed` 这些字面信息，符合模板全部小节。
