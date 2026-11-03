# langgraph-demo

三个互相独立的子项目，共享一个虚拟环境。

```
langgraph-demo/
├── anvil/           编码 agent（Python 包）
│   ├── config/      配置（Settings + settings.json）
│   ├── context/     system prompt（含 AGENTS.md、skills 占位）
│   ├── store/       会话存储（SQLite）
│   ├── agents/ middleware/ tools/ commands/
│   ├── search/      联网搜索（多源降级 + 网页抓取）
│   ├── api/         业务服务层（无 web 框架依赖）
│   ├── server/      HTTP/SSE 层（FastAPI 后端）
│   ├── cli/         命令行入口
│   └── desktop/     Web 前端（单页 HTML + vendor 库）
├── report_agent/    研究→报告工作流（独立子项目）
└── tests/           anvil 的测试
```

## [anvil](anvil/) — 编码 agent

带工具调用、中间件、会话持久化的编码助手。

```bash
python -m anvil "你的问题"              # 一次性
python -m anvil                         # 交互模式
python -m anvil --plan "..."            # 计划模式（只读）
python -m anvil --sessions              # 会话列表
```

核心设计：

- **两种 agent 形态**：`build`（全工具）/ `plan`（只读 + 可写计划目录）
- **三层工具分离**：prompt / API 绑定恒定，权限只在护栏收窄 —— 保证 prompt cache 命中
- **会话持久化**：`~/.anvil/sessions.db`（SQLite + WAL）
- **斜杠命令**：`/init`、`/plan`、`/build`、`/sessions` 等
- **联网能力**：`web_search` 检索（保留来源 URL）/ `fetch_url` 读正文
- **子代理**：派独立子代理跑专注子任务，拿回结构化报告（`/subagents` 查看）

设计文档见 [anvil/docs/](anvil/docs/)，索引在 [anvil/docs/README.md](anvil/docs/README.md)。

## 配置

改模型 / 端点不用改代码，写 `~/.anvil/settings.json` 即可：

```bash
.venv/Scripts/python.exe -X utf8 -m anvil --init-settings   # 生成模板
.venv/Scripts/python.exe -X utf8 -m anvil --settings        # 看当前生效值
.venv/Scripts/python.exe -X utf8 -m anvil --models          # 列可选模型
```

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
  ]
}
```

优先级：**环境变量 > settings.json > 代码默认值**。文件损坏或字段类型
不对会静默回退，不会让 agent 起不来。

## anvil.server — Web 界面

在浏览器里操作 anvil，含实时执行可视化。

```bash
.venv/Scripts/python.exe -X utf8 -m anvil server
# 或指定端口/工作目录
.venv/Scripts/python.exe -X utf8 -m anvil server --port 8080 --cwd /path/to/project
```

浏览器打开 http://127.0.0.1:8010 即可。功能：

- 会话管理（新建 / 切换 / 归档 / 删除）
- 流式对话（逐字输出）+ **Markdown 渲染**（表格、标题、列表、代码块）
- 用户消息靠右 / 助手靠左，气泡区分
- 工具调用卡片，展开看参数与结果，被护栏拦截的标红
- build / plan 模式切换
- `/` 开头的命令补全

接口文档见 [anvil/desktop/docs/](anvil/desktop/docs/)。

## [report_agent](report_agent/) — 研究→报告工作流

输入主题，自动联网调研并生成结构化报告。含 CLI 和自带前端。

```bash
python -m report_agent.main "中国AI大模型发展现状" --output report.md
python -m report_agent.main --web    # http://127.0.0.1:8000
```

详见 [report_agent/README.md](report_agent/README.md)。

## 安装

```bash
python -m venv .venv && .venv/Scripts/activate
pip install -r requirements.txt                # anvil
pip install -r report_agent/requirements.txt   # report_agent（可选）
```

## 测试

```bash
pytest tests/ -q                 # anvil + desktop（217）
pytest report_agent/tests/ -q    # report_agent（50）
```

两个目录有同名测试文件，必须分开调用 —— 否则 pytest 会因模块名冲突漏收集。
