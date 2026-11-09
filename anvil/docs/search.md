# 联网搜索与网页抓取

给 agent 加了两个联网能力：

| 工具 | 作用 | 产出 |
|---|---|---|
| `web_search` | 检索 | 标题 + **URL** + 摘要 |
| `fetch_url` | 读页面 | 正文纯文本 |

两个工具在 `anvil/tools/web.py`，检索逻辑在 `anvil/search/`。

---

## 一、URL 必须留住

**这是整个模块的第一不变量。**

搜索结果如果没有来源地址，模型没法引用，用户也没法点开验证。所以规则是
硬性的：**URL 为空的命中一律丢弃**。

### 踩过的坑

早期版本里，源列表排第一的 `sm`（神马搜索）解析标题时选的是

```html
<div class="qk-title-text">Some title</div>
```

但真正的地址在它的**父级** `<a href>` 上：

```html
<a href="https://example.com/real">
  <div class="qk-title-text">Some title</div>
</a>
```

于是 `url` 恒为空。而格式化时又有一句「URL 为空就跳过」——两层过滤叠
在一起，结果是**一次搜索返回了 0 条可用结果**。

修复见 `anvil/search/providers.py::_pick_href`：先看节点自己的 `href`，
没有就向上找最近的带 `href` 的 `<a>`。

### 两道防线

现在 URL 过滤有**两道**，缺一不可：

1. **源头** —— `providers._mk()` 造 `SearchHit` 时就拒绝无 URL 的命中
2. **检索器** —— `retriever.search()` 里再滤一次 `if h.url`

第二道看着冗余，但它保证了「无论源怎么写，没 URL 的结果不会流到模型
面前」。将来加新源时忘了在源头过滤，第二道还能接住。

> **反验证**：把检索器那层过滤去掉，测试 `test_hit_without_url_is_filtered_out`
> 会变红。测试里用一个**直接绕过 `_mk()`** 的假源来验证这道防线 ——
> 否则测试没有区分力（因为 `_mk` 已经滤过了）。

### 实测

2025-09 三个真实查询，5 条结果全部带 URL：

```
[LangGraph Send API 是什么] 0.7s  5 条, 有URL 5
[2025 国产 AI 芯片 市占率]   2.4s  5 条, 有URL 5
[python asyncio gather vs wait] 2.5s  5 条, 有URL 5
```

---

## 二、搜索源与降级链

八个源，按可靠性排：

```text
sm → 360-m → sogou-m → 360 → bing-rss → sogou → baidu → ddg
```

**为什么是这个顺序**：实测每个源在当前网络下的表现差别很大。

| 源 | 成功率 | 有 URL | 中文相关性 | 备注 |
|---|---|---|---|---|
| `360-m` | 3/3 | 3/3 | 3/3 | 最稳 |
| `360` | 3/3 | 3/3 | 3/3 | 偶尔跳反爬 |
| `sogou-m` | 3/3 | 3/3 | 3/3 | 稳 |
| `bing-rss` | 3/3 | 3/3 | 2/3 | RSS 格式，好解析 |
| `sm` | 3/3 | 3/3 | 3/3 | 修好 URL 提取后可用 |
| `baidu` | 0/3 | — | — | 当前网络全被拦 |
| `sogou` | 1/3 | 1/3 | 1/3 | 限流严重 |
| `ddg` | 2/3 | 2/3 | 2/3 | 慢且不稳定 |

降级是**串行**的：第一个源失败就试下一个，直到有源返回可用结果。

**为什么不并发**：搜索引擎按 IP 限流。并发搜索会让所有源同时被封，
反而更慢，而且拿回来的结果质量下降。串行降级 + 全局节流（两次请求
之间至少隔 2.5 秒）实测 0.7–2.5 秒返回。

---

## 三、相关性命中的坑

有些源会**假装成功但整页无关**。典型是 Bing HTML 版：中文查询被降级成
「中华人民共和国_百度百科」这种百科首页。

所以有一层粗粒度相关性检查：

1. 比对前抹掉「汉字之间的空格」（360 会把「国产算力芯片」渲染成
   「国产 智能 算力芯片」）
2. 中文按 2 字滑窗切分，只要一个片段命中就算这个词相关
3. 判定看**最相关的那一条**，不是整页平均 —— 检索式往往很长，要求
   整页命中 1/3 的词会把真正相关的结果误杀

判定不通过就**跳过这个源继续降级**。

---

## 四、限流与冷却

各家被限流的表现不一样：

| 现象 | 例子 |
|---|---|
| HTTP 状态码 | `403`、`429` |
| 页面文案 | 「访问异常」「反爬」「antispider」「验证码」 |
| 特殊形态 | ddgs 的 `No results found`（它把限流也归到这里） |

被判定为限流的源进**冷却表**（默认 120 秒，见 `retriever.py` 的
`COOLDOWN`），冷却期内直接跳过，不再浪费一次超时。

> **踩过的坑**：第一版的 marker 列表漏了「反爬」和「验证码」。少了它们，
> 被限流的源进不了冷却表，**每次搜索都要在它身上浪费一次超时**。
> 这两个词不是猜的，是实际被拦时页面的原文。

---

## 五、网页抓取（`fetch_url`）

搜索只给标题和摘要。要回答「这篇文章具体说了什么」，模型得能读到正文。

### 正文提取

1. **剥噪音** —— `script` / `style` / `nav` / `header` / `footer` / `aside`
   / `form` / `iframe` / `svg` / `button` 直接丢掉
2. **挑容器** —— 优先 `<article>` / `<main>` / `[role=main]` / `#content` 等；
   找不到退回整页
3. **压空白** —— HTML 的换行缩进对模型没有信息量
4. **截断** —— 默认 20000 字符，超出时附上「全文多少字符、只显示了前多少」

### JS 重定向的坑

很多文档站点（GitHub Pages、ReadTheDocs、Netlify）不用 HTTP 3xx，而是
返回一个 561 字节的**跳转壳**：

```html
<title>Redirecting...</title>
<link rel="canonical" href="https://docs.langchain.com/oss/...">
<script>var anchor=...;location.href = "https://docs.langchain.com/oss/..."</script>
```

不跟过去的话，模型拿到的正文就是一句 `Redirecting...`。

现在会识别这种壳（看 `<title>` + 正文长度），然后从三处找目标：

1. `<meta http-equiv="refresh" content="0; url=...">`
2. `<script>` 里的 `location.replace(...)` / `location.href = ...`
3. `<link rel="canonical">`

跟随上限 3 层（防环）。

> **踩过的坑**：识别壳的正则第一版是 `^(redirect(ing)?|...)$`，**不匹配
> 尾部的省略号**。实际页面写的是 `Redirecting...`，所以壳识别不出来。
> 修正是加 `[.…]*`。
>
> `canonical` 排最后但不能省 —— langchain-ai.github.io 的壳里 canonical
> 才是可靠来源。

### SSRF 防护

`fetch_url` 是 SSRF 入口，必须挡住内网地址：

- 非 `http(s)` 协议（`file://`、`gopher://` …）
- 字面量内网 IP（`127.0.0.1`、`10.x`、`192.168.x`、`169.254.169.254`）
- **域名解析到内网 IP**（`http://evil.com/` 完全可以解析到 `127.0.0.1`）

检查的是**解析后的真实 IP**，不只是域名。跟随重定向时也会重新检查目标。

---

## 六、权限

| agent | `allowed_tools` | 说明 |
|---|---|---|
| `build` | `read edit write bash web_search fetch_url` | 全量 |
| `plan` | `read edit write web_search fetch_url` | 无 `bash` |
| `btw` | `()` | 全部拒绝 |

**`plan` 允许联网**：做计划经常需要查外部资料（库的当前版本、某个 API 的
现状），而这两个工具是只读的 —— 既不改本地文件，也不执行命令，不破坏
「plan 不动项目」的语义。

**`btw` 不允许**：旁路问答的前提就是「不打扰主线」，而且 `btw` 的
system prompt 与 `build` 逐字节相同（缓存要求），它的无工具状态靠一条
reminder 消息说明。

---

## 七、与 prompt cache 的关系

**加这两个工具没有破坏缓存不变式。**

`api_tools` 始终绑定**全量**工具，不按 agent 裁剪。所以：

- `build` / `plan` / `btw` 三个 agent 的 tools 声明完全相同
- system prompt 里 `<tools>` / `<rules>` 段按 `STABLE_TOOL_ORDER` 生成，
  与「当前实际可调用哪些工具」无关

`STABLE_TOOL_ORDER` 从 4 个变成 6 个：

```python
STABLE_TOOL_ORDER = ("read", "edit", "write", "bash", "web_search", "fetch_url")
```

**顺序也必须固定** —— 顺序变了等于内容变了，同样会毁掉缓存。

实测验证：6 个工具的**全部 63 个子集**，system prompt 逐字节一致。

```text
子集总数: 63  不一致: 0
```

> 加固这条不变式时还发现了一个**命名冲突**：工具函数叫 `web_search`，
> 模块也叫 `web_search` 的话，`anvil/tools/__init__.py` 的
> `from .web_search import web_search` 会把包属性覆盖成工具对象，于是
> `import anvil.tools.web_search as m` 拿到的是**工具**不是模块。
> 模块改名成 `web.py`（与其余工具模块的动词命名一致）。

---

## 八、配置

`settings.json` 新增 `search` 段：

```json
{
  "search": {
    "enabled": true,
    "maxResults": 6,
    "timeout": 25,
    "deadline": 25,
    "sources": ["sm", "360-m"]
  }
}
```

| 键 | 环境变量 | 默认 | 说明 |
|---|---|---|---|
| `enabled` | `ANVIL_SEARCH_ENABLED` | `true` | 关掉后工具直接返回说明，不打网络 |
| `maxResults` | `ANVIL_SEARCH_MAX_RESULTS` | `6` | 一次返回多少条 |
| `timeout` | `ANVIL_SEARCH_TIMEOUT` | `25` | 单个源超时（秒） |
| `deadline` | `ANVIL_SEARCH_DEADLINE` | `25` | 整个检索的时间预算（秒） |
| `sources` | — | 内置顺序 | 降级顺序（**按优先级排**） |

优先级和其他配置一致：**环境变量 > settings.json > 代码默认**。

**为什么需要 `deadline`**：降级链有 8 个源，每个都可能卡满超时。没有总
预算的话，一次失败的搜索要等 `8 × timeout` 秒 —— 而 agent 的单轮延迟
预算往往比这还短。

**为什么 `enabled=false` 要直接返回说明**：用户显式关掉搜索时，每次都
去打网络再报错只是浪费往返。

---

## 九、缓存与并发

`SearchRetriever` 是**进程内单例**，身上带着：

- **query 级 LRU 缓存**（256 条）—— 同一个检索式只打一次网络
- **并发闸门**（默认 1）—— 同一时刻只允许一个搜索请求在飞
- **全局节流** —— 两次请求之间至少隔 2.5 秒（限流按 IP 算）
- **冷却表** —— 被限流的源自动跳过
- **stale 兜底** —— 全军覆没时退回最近一次成功的结果

---

## 十、测试

`tests/test_anvil_search.py`，**70 个测试，全部离线**。

不联网的原因有两条：

1. 公网搜索站点按 IP 限流，单元测试打多了会把这个 IP 打到「访问异常
   页面」，连带手工测试也用不了
2. 测试结果会随网络状态飘 —— 今天绿明天红，但代码没变

所以测的是**逻辑**：降级链怎么走、URL 丢了怎么办、相关性怎么判、内网
地址挡不挡得住。

### 反验证

关键不变式都做过反验证 —— 确认旧 bug 恢复时测试会变红：

| 变异 | 变红的测试 |
|---|---|
| `_pick_href` 去掉父级 `<a>` 查找 | `test_pick_href_finds_ancestor_anchor` |
| 检索器去掉「丢弃无 URL 命中」 | `test_hit_without_url_is_filtered_out` |
| `fetch` 去掉 SSRF 检查 | `test_fetch_refuses_unsafe_url` |
| 检索器去掉冷却 | `test_throttled_source_is_cooled_down` |

---

## 十一、实测脚本

| 脚本 | 验证什么 |
|---|---|
| `_probe_new.py` | 新实现：URL 产出率 + 延迟 |
| `_probe_rel.py` | 相关性判定 |
| `_probe_fetch.py` | 网页抓取 + JS 重定向 |
| `_probe_e2e_search.py` | 端到端：agent 真的调用 `web_search` |

（这些在仓库根，跑完可删。）

端到端实测里，agent 调了 `web_search`，拿到带 URL 的结果，并且**主动
标注了「这些都不是官方文档」**，还提议再搜一次 —— 说明 URL 保留确实让
模型能判断结果质量。
