# 调研 → 报告 多智能体工作流 (LangChain + LangGraph)

输入一个主题，工作流自动联网调研并生成一份完整报告。

> **本目录是独立子项目。** 与 `anvil/`（编码 agent + Web 界面）
> 完全独立，可以整体搬迁到别处 —— 搬迁后只需保证 `report_agent` 包名不变。
>
> 所有 report 相关内容都在这里：代码、测试、依赖、调试产物。

## 工作流拓扑

```
START → plan
        → research_fanout ──Send(并行)──▶ research_single ×N  [搜索引擎 + ReAct 调研 agent]
        → write_fanout    ──Send(并行)──▶ write_single   ×N  [基于调研笔记成稿]
        → review_fanout   ──Send(并行)──▶ review_single  ×N  [结构化评审]
        → assess ──(有待修订 且 未达 max_revisions)──▶ revise_fanout ──Send(并行)──▶ revise_single ×N ──▶ 回 review
        │
        └──(无问题 或 已达上限)──▶ assemble → 完整报告 (Markdown) → END
```

- **map-reduce 并行**: 用 `StateGraph` + `Send` 把各章节在 research / write / review / revise
  各阶段并行处理，`dict[str, T]` + `operator.or_` 归约器把各 worker 的产物按“章节标题”合并回主状态。
- **多轮修订循环**: `assess` 汇合评审意见；只要还有章节有待修订且轮次未达 `max_revisions`，
  就回到 revise 阶段再来一轮，形成 quality loop。
- **结构化输出**: 所有阶段都用 `with_structured_output(PydanticModel)` 保证可解析。
  `plan` / `write` / `review` / `revise` / `assemble` 各用一个模型。

## 目录结构

```
report_agent/
  __init__.py     导出 build_graph
  config.py       Settings + 依赖注入 (LLM 工厂 / 搜索引擎 / 调研 agent)
  schemas.py      Pydantic 结构化模型
  state.py        LangGraph 状态 (TypedDict + 归约器)
  prompter.py     所有提示词模板
  nodes.py        各阶段节点与 fan-out 逻辑
  graph.py        StateGraph 组装 + 流式执行 (arun_stream)
  main.py         命令行入口 (含 --web)
  web.py          FastAPI 后端 (SSE 推送执行进度)
  static/
    index.html    单页前端 (无构建步骤, 直接开箱即用)
  tests/
    test_workflow.py  离线集成测试 (FakeLLM, 不依赖真实网络/LLM)
    test_units.py     离线单元测试 (配置/搜索降级/提示词/容错逻辑)
    test_web.py       Web 后端 (FastAPI + SSE) 测试
  requirements.txt  本子项目的依赖
  README.md         本文件
```

## 安装与运行

```bash
python -m venv .venv && .venv/Scripts/activate
pip install -r requirements.txt
```

配置环境变量 (均有内置默认值, 可直接跑):

| 变量                      | 默认                                | 说明                                        |
| ----------------------- | --------------------------------- | ----------------------------------------- |
| `REPORT_OPENAI_API_URL` | `http://127.0.0.1:3065/v1`        | OpenAI 兼容 LLM 地址 (Chat Completions 协议)      |
| `REPORT_OPENAI_API_KEY` | `sk-a2a-e8343f4fa956f521026e6f65de52b163` | API Key                         |
| `REPORT_CHAT_MODEL`     | `workbuddycn-deepseek-v4.1-flash` | 主模型 (flash 系列最稳最快)                   |
| `REPORT_WRITER_MODEL`   | 同 `REPORT_CHAT_MODEL`               | 撰写/修订/组装阶段可选模型                            |
| `REPORT_TAVILY_API_KEY` | 空                                 | 提供则用 Tavily, 否则用内置多源降级搜索                 |
| `REPORT_MAX_REVISIONS`  | `2`                               | 最大修订轮数                                      |
| `REPORT_MAX_SECTIONS`   | `6`                               | 最大章节数                                        |
| `REPORT_SEARCH_TIMEOUT` | `30`                              | 单次搜索墙钟上限 (秒)                               |
| `REPORT_STAGE_TIMEOUT`  | `300`                             | 单个 LLM 阶段墙钟预算 (秒), 超时走降级路径                |

### 搜索层

本机网络对公网搜索引擎限流很凶, 搜索层是按**实测**设计的:

| 源                | 说明                                        |
| ----------------- | ----------------------------------------- |
| `sm` (神马/夸克移动) | 移动站反爬最宽松, 通常 1-3s 返回, 链接是真实地址, 排最前 |
| `360-m` (360 移动)  | 桌面版按 IP 封禁后, 移动版仍可用                   |
| `360` / `sogou` / `sogou-m` / `baidu` | 桌面站, 常返回「访问异常」或 antispider      |
| `bing-rss` / `ddg` | 兜底; DDGS 在本机常被限流 (20-30s 后失败)         |

配套机制:

- **会话 + cookie 预热**: 裸请求会被当爬虫, 先访问首页拿 cookie 再搜。
- **全局节流**: 限流按 IP 算, 所以所有源共用一个请求间隔 (2.5s), 且同时只放行一个搜索。
- **反爬识别 + 冷却**: 命中「访问异常」/ `antispider` 的源进入冷却期, 期间直接跳过。
- **近似 query 复用**: 换个词重搜同一件事时直接复用缓存, 不再打网络。
- **stale 兜底**: 所有源都被限流时, 退回最近一次成功的结果 (需与当前 query 相关)。
- **相关性闸门**: 只看最相关的那一条结果, 用来识别「返回成功但整页无关」的源。

### 容错

任何单点失败都不会让整轮工作流崩掉:

- `plan` 失败 → 用默认单章节计划; `write` 失败 → 用调研笔记成稿;
  `review` 失败 → 视为通过; `assemble` 失败 → 本地拼接; `research` 失败 → 保留原始素材。
- 每个 LLM 阶段有墙钟预算 (`REPORT_STAGE_TIMEOUT`), 超过即走降级路径, 不会把整轮拖死。
- 额度用尽 (429/billing) 这类错误不重试 —— 重试也没用, 早点失败走降级更划算。

运行:

在**项目根目录**运行 (需要先启动本机代理并配置环境变量):

```bash
python -m report_agent.main "中国AI大模型发展现状" --output report.md
```

## Web 前端 (实时展示执行过程)

启动一个简易前端, 在浏览器里实时看到 agent 的每一步:

```bash
python -m report_agent.main --web            # 默认 http://127.0.0.1:8000
python -m report_agent.main --web --port 8080 --host 0.0.0.0
```

浏览器打开后填主题点「开始」即可。页面实时展示:

- **阶段进度条**: 规划 → 调研 → 撰写 → 评审 → 修订 → 组装, 逐段点亮。
- **执行时间线**: 每个节点事件一行 (带时间戳、阶段标签、章节名、来源数/字数/问题数)。
- **章节卡片**: 每个章节一张卡, 实时显示「待调研 → 已调研 → 已成稿 → 评审通过/待改」。
  展开可看调研笔记、章节正文、评审意见。
- **最终报告**: 实时渲染的 Markdown, 来源 URL 可点击。

实现方式:

- 后端 `report_agent/web.py` 用 FastAPI + SSE (`text/event-stream`)。
  `graph.arun_stream()` 同时订阅 LangGraph 的 `updates` 与 `values` 两种流:
  `updates` 给出节点刚写入的增量 (含 `progress` 事件), `values` 给出完整状态快照。
- 节点进度通过 state 里的 `progress` 通道 (`Annotated[list[dict], operator.add]`) 上报,
  只用于可视化, 不参与业务逻辑。
- 断线重连会把历史事件补发一遍; 空闲时发 keep-alive 防中间代理断连。

API:

| 方法   | 路径                  | 说明                     |
| ---- | ------------------- | ---------------------- |
| `GET`  | `/`                  | 前端页面                    |
| `POST` | `/api/run`          | 启动任务, 返回 job id        |
| `GET`  | `/api/stream/{id}`  | SSE 实时进度流                |
| `GET`  | `/api/report/{id}`  | 取最终报告 (Markdown)          |
| `GET`  | `/api/jobs`         | 任务列表                    |
| `GET`  | `/api/graph`        | Mermaid 拓扑图               |

## 测试

```bash
# report_agent 的测试 (50 个, 全部离线)
.venv/Scripts/python.exe -m pytest report_agent/tests/ -q
```

注意 `report_agent/tests/` 与根目录 `tests/` 有同名文件
(`test_units.py` 等), 所以**不要**把它们放在同一次 pytest 调用里 ——
pytest 会因模块名冲突只收集其中一份。分开跑。

# 
