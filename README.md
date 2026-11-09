# langgraph-demo

`anvil` —— 一个带工具调用、中间件、会话持久化、联网搜索和子代理的编码 agent。

```
langgraph-demo/
├── anvil/           编码 agent（Python 包）
│   ├── config/      配置（Settings + settings.json）
│   ├── context/     system prompt（含 AGENTS.md、skills）
│   ├── store/       会话存储（SQLite）
│   ├── agents/ middleware/ tools/ commands/
│   ├── compact/     会话压缩
│   ├── search/      联网搜索（多源降级 + 网页抓取）
│   ├── subagents/   子代理（定义 / 注册表 / 预算 / 运行器）
│   ├── api/         业务服务层（无 web 框架依赖）
│   ├── server/      HTTP/SSE 层（FastAPI 后端）
│   ├── cli/         命令行入口
│   └── desktop/     Web 前端（Vue 3）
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

- **三种 agent 形态**：`build`（全工具）/ `plan`（只读 + 可写计划目录）/ `btw`（旁路问答，无工具）
- **三层工具分离**：prompt / API 绑定恒定，权限只在护栏收窄 —— 保证 prompt cache 命中
- **会话持久化**：`~/.anvil/sessions.db`（SQLite + WAL）
- **斜杠命令**：`/init`、`/plan`、`/build`、`/compact`、`/btw`、`/sessions` 等
- **联网能力**：`web_search` 检索（保留来源 URL）/ `fetch_url` 读正文
- **子代理**：派独立子代理跑专注子任务，拿回结构化报告（`/subagents` 查看）
- **工作区**：会话绑定到 workspace，工具根目录跟着走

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
- 侧栏与右侧抽屉都能拖拉调整宽度

接口文档见 [anvil/desktop/docs/](anvil/desktop/docs/)。

## 安装

```bash
python -m venv .venv && .venv/Scripts/activate
pip install -r requirements.txt
```

## 测试

```bash
pytest tests/ -q       # anvil（817）
cd anvil/desktop/web && npx vitest run   # 前端（402）
```
