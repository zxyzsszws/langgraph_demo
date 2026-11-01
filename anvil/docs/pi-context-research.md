# pi agent 的 context 注入机制调研

## 结论先行

**pi 1.2.0 内置的 24 条斜杠命令里没有 `/init`。**

```
dist/core/slash-commands.js
  settings / model / tree / thinking / scoped-models / export / import
  share / bug / copy / name / session / changelog / hotkeys
  fork / clone / trust / login / logout / new / compact
  resume / reload / quit
```

`/init` 是 Claude Code / Cursor 的惯例，pi 没实现。

但 pi 有一个**机制**正好覆盖你的需求——`/reload`：

```js
{ name: "reload", description: "Reload keybindings, extensions, skills, prompts, themes, and context files" }
```

## pi 的完整链路

```
reload()                                    agent-session.js:2968
  └→ resourceLoader.reload()                重新读 AGENTS.md / skills / extensions
  └→ _buildRuntime()
  └→ _rebuildSystemPrompt(toolNames)        agent-session.js:1272
       └→ buildSystemPromptSections(options)  system-prompt.js
       └→ diffSystemPromptSections(prev, cur)  只在变化时打 patch
  └→ messages.unshift(updateMessage)         agent-session.js:1496 ← 关键
```

### 1. system prompt 是**分段存储**的

`system-prompt.js` 把 prompt 拆成独立 section：

```js
preamble / tools / rules / docs / project_context / skills / cwd
```

每段独立可替换，渲染成 `<name>...</name>`。

### 2. system message 放在**消息列表最前面**

```js
messages.unshift(updateMessage);
```

这是缓存前缀稳定的关键——system prompt 永远是第一个 token，后面追加的
对话消息不会影响它的缓存命中。

### 3. 只在变化时打 patch

```js
const patch = diffSystemPromptSections(previous, current);
if (patch) messages.unshift(systemMessagePatch);
```

AGENTS.md 没变 → 不产生新的 system message → 缓存前缀完全不动。

## 缓存命中率的实践要点

| 做法 | 缓存影响 |
|---|---|
| system prompt 分段 + 放最前 | ✅ 前缀稳定 |
| 内容不变就不重新生成 | ✅ 避免前缀抖动 |
| project context 放**最后一段** | ✅ 变了只影响尾部 |
| 动态内容（时间戳、随机数）注入 system prompt | ❌ **每轮都失效** |
| 工具声明顺序固定 | ✅ 稳定 |

> ⚠️ 陷阱：如果把「当前时间」「随机 session id」放进 system prompt，
> 每轮请求的前缀都不同，**缓存全部失效**。这类信息应该放
> messages 里，或者干脆不放。

## 你环境里的额外线索

`~/.pi/agent/extensions/` 下有两个扩展：

- **`context.ts`** —— `/context` 命令，显示上下文明细（system prompt 各段
  token 占用、工具声明、消息分类、context files、skills）
- **`cache-usage-fix.ts`** —— 修 OpenAI 兼容网关的 Anthropic 风格缓存字段
  （`cache_read_input_tokens` → `cached_tokens`），注释里提到
  「input 4951/cacheRead 0 → input 88/cacheRead 4864（命中率 98.2%）」

说明缓存命中率是你真实在意的指标。

## 对 anvil 的设计启示

1. **`/init` 应该分两步**：
   - 扫描（纯本地，确定性，不花 token）
   - 生成（调模型）
2. **生成结果写入 AGENTS.md**，而不是直接注入 system prompt——
   这样内容稳定，缓存命中率高。
3. **如果要在 system prompt 里加「项目目的」**，
   应该：
   - 放在**独立的 section**（比如 `<project_purpose>`）
   - 内容由**显式命令或配置文件**决定，不是每次运行现算
   - 变化时通过 **reload 机制**重建，而不是每轮重算
4. **init 过程是否给 AI 工具权限？**
   见下面的方案对比。
