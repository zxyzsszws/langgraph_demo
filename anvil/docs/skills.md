# 技能（渐进式加载）

技能 = 一个含 `SKILL.md` 的目录，等于给 agent 装了一块**按需加载的专门知识**。

本文记录**为什么这么设计**；实现细节看 `anvil/context/skills.py` 的注释。

## 为什么必须渐进

一个技能正文动辄几千 token。装十个技能，如果全塞进 system prompt，
上下文直接吃光，而且 90% 的内容跟当前任务无关。

但模型**得知道技能存在、什么时候该用** —— 否则它永远不会去读。
这两件事的性价比完全不同：

| | 内容 | 成本 |
|---|---|---|
| 知道它存在 | name + description | ~40 token/技能 |
| 知道怎么做 | SKILL.md 正文 | 数千 token |

所以拆成三级：

| 级别 | 内容 | 何时进上下文 | 由谁决定 |
|---|---|---|---|
| 1 | `name` / `description` / `location` | **始终**（system prompt 的 `<skills>` 段） | 加载器 |
| 2 | `SKILL.md` 正文 | 任务匹配时 | **模型**用 `read` 读 |
| 3 | `scripts/` `references/` 等 | 正文里再引用时 | 模型按需再读 |

级别 2 交给模型自己判断，这是关键 —— 加载器不该猜哪个技能相关。
`description` 就是路由依据，所以它对措辞很敏感：要同时说清
**做什么**和**什么时候适用**。

## 目录结构

```text
pdf-tools/
├── SKILL.md          必需: frontmatter + 正文
├── scripts/
│   └── extract.sh
└── references/
    └── formats.md
```

`SKILL.md` 的 frontmatter：

```yaml
---
name: pdf-tools
description: Extract text, tables, and metadata from PDF files. Use when reading, converting, splitting, or inspecting PDFs.
---
```

| 字段 | 必需 | 约束 |
|---|---|---|
| `name` | 否（缺省用目录名） | ≤64 字符；小写字母/数字/连字符；首尾不能是连字符；不能连续连字符 |
| `description` | **是** | ≤1024 字符。缺了技能无法路由，直接不收录 |
| `disable-model-invocation` | 否 | `true` = 不进 prompt 列表，只能用 `/skill:<name>` 显式触发 |

非法字段是**警告**不是崩溃 —— 一个坏技能不该让 agent 起不来。
诊断信息在 `discover_skills()` 的第二个返回值里。

## 搜索位置

```text
<cwd>/.anvil/skills/<name>/SKILL.md     项目级（优先）
~/.anvil/skills/<name>/SKILL.md         用户级
```

项目级先扫，**同名时项目级赢**。理由：项目内应该能固定住自己依赖的
技能版本，不被全局配置漂移影响。

> 注意：这一点和 pi 的实际实现相反。pi 文档说项目级优先，但代码里
> 用户级先扫且 `if (existing) ... else set`，实际是**先发现的赢** ——
> 即用户级赢。anvil 按文档的意图做，不照抄这个 bug。

递归规则：目录里有 `SKILL.md` 就当技能，**不再往里递归**；没有才往下找。
否则技能的 `examples/` 里放个样例 `SKILL.md` 会被误认成独立技能。

## prompt cache 约束

`<skills>` 段直接进 system prompt，所以它必须服从缓存纪律。

### 1. 必须显式排序

`discover_skills()` 返回前按 `name` 排序，**这不是美观问题**。

文件系统返回的顺序不保证稳定（跨平台、跨文件系统、增删文件后都可能变）。
直接遍历会让 system prompt 字节随机变化，每次启动都失效整个缓存前缀。

pi 在这里没排序，是个隐患，不能照抄。

护栏测试：

```python
def test_discovery_is_deterministic(home, project):
    hashes = {
        hashlib.md5(build_system_prompt(cwd=project).text.encode()).hexdigest()
        for _ in range(5)
    }
    assert len(hashes) == 1
```

### 2. 无技能时整段不出现

没装技能的用户，prompt 必须和引入本模块前**逐字节相同**。
所以 `render_skills([])` 返回空串，`build_sections` 判断为空就不加段。

护栏测试：`test_prompt_has_no_skills_section_without_skills`

### 3. 技能集合变化 = 缓存失效

加/删一个技能会失效整个前缀。这是渐进的代价，可以接受 ——
技能集合本来就不该频繁变。但**不要**把技能做成每次请求动态查询，
那等于每次都在冷启动。

### 4. 正文绝不进 prompt

`render_skills()` 只输出三个字段。正文由模型用 `read` 读
（级别 2），这是渐进的全部意义所在。

护栏测试：`test_render_excludes_body`

## 与已有设计的配合

技能不走工具层，所以和三层工具分离（prompt / api_tools / guard）
没有冲突：

- 技能**不改变** `<tools>` 段，也不改变 API 的 `tools` 参数
- 技能只是 prompt 里多一段文本
- 模型读技能用的是已有的 `read` 工具，不需要新工具

这意味着 `plan` 模式下技能照样可用（`read` 在 allowlist 里），
但技能正文里如果让你改文件，仍然会被 guard 挡住 —— 权限始终是
执行层的事，prompt 里的任何文本都改不了它。

## 显式触发：`/skill:<name>`

模型通常会用 `read` 自己加载匹配的技能，但它**可能漏**。
`/skill:<name>` 让用户强制加载：

```text
/skill                  列出所有技能
/skill:pdf-tools        加载正文
/skill pdf-tools 附加要求   加载正文 + 把要求拼在后面
/skills                 别名（打复数的人不少）
```

命令名解析上，`/skill:pdf-tools` 的冒号后面是**参数**不是命令名的一部分 ——
`CommandRegistry.execute()` 里做了回落：查不到 `skill:pdf-tools` 就取
`skill` 当命令、`pdf-tools` 前置到 args。

## 文件

| 文件 | 作用 |
|---|---|
| `anvil/context/skills.py` | 发现 / 解析 / 渲染 |
| `anvil/context/prompt.py` | `<skills>` 段接入（`skills=` 参数、`load_skills` 开关） |
| `anvil/commands/skill.py` | `/skill` 与 `/skill:<name>` |
| `anvil/api/catalog.py` | `list_skills()` → `GET /api/skills` |
| `tests/test_anvil_skills.py` | 36 个测试 |

## 未来

- `.gitignore` 感知：pi 会跳过被忽略的目录，anvil 还没做
- 符号链接去重：目前只按 `resolve()` 后的路径去重，没做规范化比较
- 技能内的脚本执行：需要 `bash` 在工作目录外的白名单，等 guard 支持路径检查

## 技能不是命令：`/pdf-tools` 为什么没反应

技能和命令长得一样（都是斜杠 + 名字），但走的是两条完全不同的路：

| 写法 | 结果 |
|---|---|
| `/skill` | 列出全部技能 |
| `/skill:pdf-tools` | 加载 `pdf-tools` 正文 |
| `/skill pdf-tools` | 同上（空格分隔也行） |
| **`/pdf-tools`** | **不是命令** |

`/pdf-tools` 会被 `registry.is_command()` 判为 `False`，`run_command` 返回
`handled: false`。

### 真正的坑：前端静默失败

```js
if (r.handled && r.output) addNote(r.output, ...)
else if (r.error) addNote(r.error, true)
// ← handled=false 且 error=null 时，什么都不做
```

于是 `/pdf-tools` 发出去后**毫无反应** —— 用户只能猜是"没实现"还是"坏了"。
静默失败比报错更难查。

现在改成：`handled: false` 时必须吭声，并且**认出这是技能名**：

```
「pdf-tools」是技能, 不是命令。用 /skill:pdf-tools 加载。
未知命令: /nonsense。输入 / 查看全部命令。
```

判断依据是 `/api/skills` 的列表 —— 为此 `loadCatalog()` 多拉了一个接口。

### 没有让 `/pdf-tools` 直接生效的原因

那样更"顺手"，但会污染命令空间：技能名和命令名可以撞车，而两者的
语义不同（命令产出一次性结果，技能是给模型加载的上下文）。pi 也是
这个设计。比起偷偷让它能用，明确告诉用户正确写法更可预期。

## `/skill:<name> 我的问题` 什么都没发（踩过的坑）

`SkillCommand` 一直在 `result.data["prompt"]` 里拼好了「技能正文 + 用户问题」，
但**整条链路上有三个断点**：

```
SkillCommand.execute()          → data["prompt"]        ✓ 有
catalog.run_command()           → CommandResultOut(...)  ✗ 丢掉了
前端 if (r.handled && r.prompt)                          ✗ 永远 false
```

`CommandResultOut` 根本没有 `prompt` 字段。于是 `/skill:pdf-tools xxx`：

- 技能加载了 ✓
- 界面显示了技能正文 ✓
- **模型一个字都没收到** ✗

表现就是"没反应"。

### 修法

1. `CommandResultOut` 加 `prompt: str = ""`
2. `catalog.run_command()` 从 `result.data["prompt"]` 取出来
3. 前端 `if (r.handled && r.prompt) onSend(r.prompt)` 这才真正成立

### 顺带修的两个显示问题

**技能正文不该显示在界面上。** `output` 是整篇技能文档，拼进 `prompt` 又发给
模型。两边都显示会看到一大段重复文本。现在有 `prompt` 的命令只给一行确认
（`已加载技能 pdf-tools`）。

**用户气泡该显示"我问的话"，不是发出的 prompt。** `send()` 加了 `display`
选项：

```js
addMessage({ role: 'user', type: 'text', content: opts.display || content })
```

否则用户气泡里会出现 500 字技能正文，自己问的那句话被压在底下。

实测最终效果：

```
POST /api/commands  {"line": "/skill:pdf-tools can I use this skill to do something?"}
POST /messages      {"content": "<skill name=\"pdf-tools\">...整篇正文...</skill>\n\ncan I use this skill to do something?"}
界面用户气泡         "can I use this skill to do something?"
notes               "已加载技能 pdf-tools"
```
