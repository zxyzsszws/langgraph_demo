# 用户配置

`~/.anvil/settings.json` —— 让**会随环境变化**的参数可改，而不用翻源码或
每次都 `export` 环境变量。

实现：`anvil/config/userconfig.py` 负责读写，`anvil/config/settings.py` 的 `Settings`
通过 `model_validator` 把它叠到默认值之上。

## 为什么需要

开发 agent 本身时，试不同模型看表现是常态。原来的做法只有环境变量：

```bash
ANVIL_CHAT_MODEL=workbuddycn-glm-5.3-flash python -m anvil "..."
```

这有三个问题：

1. **Web 界面没法用**。浏览器打开时进程已经起来了，改不了环境变量
2. **改了就忘**。临时试完切回去要重敲一遍
3. **api_key 明文进 shell 历史**

一个 JSON 文件改完就生效，CLI 和 Web 都能读到。

## 格式

```json
{
  "model": {
    "baseUrl": "http://127.0.0.1:3065/v1",
    "apiKey": "sk-...",
    "default": "workbuddycn-deepseek-v4.1-flash",
    "temperature": 0.3,
    "timeout": 180
  },
  "models": [
    { "id": "workbuddycn-deepseek-v4.1-flash", "label": "DeepSeek Flash" },
    { "id": "workbuddycn-glm-5.3-flash", "label": "GLM Flash" }
  ],
  "search": {
    "enabled": true,
    "maxResults": 6,
    "timeout": 25,
    "deadline": 25,
    "sources": ["sm", "360-m"]
  }
}
```

`model` 段对应 `Settings` 的五个字段：

| JSON 键 | Settings 字段 | 环境变量 |
|---|---|---|
| `baseUrl` | `openai_api_url` | `ANVIL_OPENAI_API_URL` |
| `apiKey` | `openai_api_key` | `ANVIL_OPENAI_API_KEY` |
| `default` | `chat_model_name` | `ANVIL_CHAT_MODEL` |
| `temperature` | `temperature` | `ANVIL_TEMPERATURE` |
| `timeout` | `request_timeout` | `ANVIL_REQUEST_TIMEOUT` |

`search` 段控制联网搜索（详见 [search.md](search.md)）：

| JSON 键 | Settings 字段 | 环境变量 | 默认 |
|---|---|---|---|
| `enabled` | `search_enabled` | `ANVIL_SEARCH_ENABLED` | `true` |
| `maxResults` | `search_max_results` | `ANVIL_SEARCH_MAX_RESULTS` | `6` |
| `timeout` | `search_timeout` | `ANVIL_SEARCH_TIMEOUT` | `25` |
| `deadline` | `search_deadline` | `ANVIL_SEARCH_DEADLINE` | `25` |
| `sources` | `search_sources` | — | 内置降级顺序 |

`sources` 是**按优先级排的降级顺序**，第一个先试。空列表表示用内置默认。

`models` 段是给 UI 和 `--models` 用的**候选列表**，不参与实际调用 ——
实际用哪个由 `model.default` 决定。

## 优先级

**环境变量 > settings.json > 代码默认值**

与 pi 一致。理由：环境变量是「这一次运行」的临时覆盖（CI、脚本、临时
调试），文件是「长期偏好」。临时的不该被长期的压住。

实现上靠 `pydantic` 的 `model_fields_set`：

```python
@model_validator(mode="after")
def _apply_user_settings(self) -> "Settings":
    cfg = model_config(load_settings())
    for attr, key in mapping.items():
        if key not in cfg or attr in self.model_fields_set:
            continue          # 环境变量给的值，不覆盖
        setattr(self, attr, cfg[key])
    return self
```

`model_fields_set` 精确记录「哪些字段是外部显式给的」。环境里设了
`ANVIL_CHAT_MODEL` 它就在里面；只吃默认值的字段不在。所以对着
「不在集合里」的字段填文件值，环境变量自然压住文件。

> **已推翻的早期想法**：曾打算用「文件字段一律覆盖」的简单做法，
> 即不看 `model_fields_set` 直接赋所有值。问题是这样一来环境变量
> 就失效了 —— 而 CI 里恰恰只能靠环境变量传配置。不要回到这个做法。

## 容错

配置坏了**不该让 agent 起不来**。所有异常路径都静默回退：

| 情况 | 行为 |
|---|---|
| 文件不存在 | 返回 `{}`，全部用默认值 |
| JSON 语法错误 | 返回 `{}` |
| 顶层不是对象 | 返回 `{}` |
| 字段类型不对 | 丢弃**该字段**，其余照用 |
| 未知键 | 忽略（手写 JSON 容易多打一个字） |
| 空字符串 / 全空白 | 当作没写 |

类型校验在 `_model_section()` 里做。注意 `bool` 是 `int` 的子类，
`isinstance(True, int)` 为真 —— 所以显式排除了 `bool`，否则
`"timeout": true` 会被当成 `timeout=1`。

## 与 prompt cache 的关系

**模型名绝不能进 system prompt。**

`Settings` 的所有字段都不参与 `build_system_prompt()`，这是刻意的：
一旦模型名、base_url 出现在 prompt 里，切换模型就会改变 system prompt
字节，缓存前缀全部失效（机制见 `anvil/docs/prompt-cache.md`）。

`tests/test_anvil_prompt.py` 里的不变式测试会拦住这类改动。

## CLI

```bash
python -m anvil --init-settings          # 生成模板（已存在则跳过）
python -m anvil --init-settings --force  # 强制重写
python -m anvil --settings               # 看当前生效值和来源
python -m anvil --models                 # 列候选模型，* 标当前
```

`--init-settings` 生成的模板里 `apiKey` 是空字符串 —— 不把代码里的
默认 key 落到磁盘上。

## HTTP

```text
GET /api/models     → {"models": [{"id": "...", "label": "..."}]}
GET /api/health     → 含 settings 段：path / exists / keys / models
```

`health.settings` 是排查「我明明改了配置怎么没生效」的第一站：
能看到路径对不对、文件在不在、哪几个字段真的生效了。

没配 `models` 段时 `/api/models` 返回「当前这一个」而不是空数组 ——
UI 的下拉框不该是空的。

## 实测

三层优先级验证（`ANVIL_HOME` 指向临时目录）：

```text
=== 1) 仅文件 ===
 base_url: http://file-override:9999/v1
 model: file-model
 temp: 0.9
 timeout: 42

=== 2) 文件 + 环境变量 ===
 base_url: http://env-wins:1111/v1   ← env 压住文件
 model: env-model                     ← env 压住文件
 temp: 0.9                            ← env 没设，仍吃文件值
```

复现脚本见 `anvil/docs/probes/_settings_priority.py`。

### 端到端：值有没有真的传下去

上面的验证只证明 **`Settings` 对象读到了**，但那是个中间层。
`_apply_user_settings` 把文件值 setattr 到字段上，`create_chat_model` 再把
字段展开成构造参数 —— 任何一步漏掉，用户改配置都不生效，而单看
`Settings` 又完全正常。

在真实 `~/.anvil/settings.json` 里写一组可区分的值
（`temperature: 0.77`、`timeout: 240`、`reasoningEffort: "low"`），
然后检查**客户端对象自己的属性**：

```text
Settings.temperature        = 0.77
Settings.request_timeout    = 240
Settings.reasoning_effort   = 'low'

ChatOpenAI.temperature      = 0.77
ChatOpenAI.request_timeout  = 240.0
ChatOpenAI.extra_body       = {'reasoning_effort': 'low'}
```

`reasoning_effort` 没有一等参数，只能走 `extra_body` —— 所以断言的是
`extra_body` 的内容，不是某个属性。

真实调用验证（`reasoningEffort` 是否真的改变了响应）：

```text
low  -> reasoning_content 56 字符
''   -> reasoning_content  0 字符     ← 空串确实关闭
high -> reasoning_content 38 字符
```

`contextWindow` 的影响（它是压缩预算的唯一来源）：

```text
workbuddycn-deepseek-v4.1-flash  window= 65536  keep= 9830  threshold=45875
workbuddycn-glm-5.3-flash        window= 32768  keep= 4915  threshold=22937
未声明的模型                     window=128000  keep=19200  threshold=89600
```

如果 `contextWindow` 没被读取，三个模型的数字会完全一样。

### 容错

11 种异常输入全部静默回退，无一抛出：文件不存在、非法 JSON、顶层不是
dict、`model` 段不是 dict、`temperature` 是字符串或 bool、`timeout` 是
"5m"、`models` 不是 list、`models` 项缺 id、项是纯字符串、未知键。
损坏文件下 `Settings()` 仍可构造，字段回退到代码默认值。

这些行为由 `tests/test_anvil_userconfig.py` 的 `TestReachesTheClient` 与
`TestContextWindow` 两个类守住（8 个用例，4 项做过反向验证）。

## 后续可加

当前只做了 LLM 连接参数。参照 pi 的 `settings.md`，还有几类适合搬进来：

- `defaultTools` —— 启动时启用哪些工具（现在是代码常量）
- `sessionDir` —— 会话语义库位置（现在只认 `ANVIL_HOME`）
- 按用途分模型（`purpose` 参数已经预留，还没用上）
