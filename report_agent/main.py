"""命令行入口。

用法:
    python -m report_agent.main "中国AI大模型发展现状" --output report.md
    python -m report_agent.main "主题" --max-revisions 1 --sections 4
    python -m report_agent.main --graph      # 只打印拓扑
    python -m report_agent.main --web        # 启动 Web 前端 (实时展示执行过程)

环境变量见 README (全部以 REPORT_ 开头)。
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .config import Settings, build_dependencies
from .graph import run


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="report_agent",
        description="输入一个主题, 自动联网调研并生成完整报告。",
    )
    parser.add_argument("topic", nargs="?", help="报告主题")
    parser.add_argument(
        "-o", "--output", default="report.md", help="输出文件 (默认 report.md)"
    )
    parser.add_argument(
        "--max-revisions",
        type=int,
        default=None,
        help="最大修订轮数 (默认读取 REPORT_MAX_REVISIONS, 即 2)",
    )
    parser.add_argument(
        "--sections", type=int, default=None, help="最多章节数 (默认 6)"
    )
    parser.add_argument("--model", default=None, help="覆盖主模型名")
    parser.add_argument(
        "--base-url", default=None, help="覆盖 OpenAI 兼容接口地址"
    )
    parser.add_argument(
        "--graph", action="store_true", help="只打印工作流拓扑 (Mermaid) 后退出"
    )
    parser.add_argument(
        "--web",
        action="store_true",
        help="启动 Web 前端, 在浏览器里实时查看执行过程",
    )
    parser.add_argument(
        "--port", type=int, default=8000, help="Web 服务端口 (默认 8000)"
    )
    parser.add_argument(
        "--host", default="127.0.0.1", help="Web 服务监听地址 (默认 127.0.0.1)"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")
    return parser


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )
    # 降低第三方库噪音
    for noisy in ("httpx", "openai", "urllib3", "requests"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    _configure_logging(args.verbose)

    if args.graph:
        from .graph import build_graph

        settings = Settings()
        settings.llm_factory = lambda *_: _NullLLM()  # 只为编译图, 不建真实模型
        settings.search_retriever = _NullSearch()
        settings.research_agent = _NullAgent()
        print(build_graph(settings).get_graph().draw_mermaid())
        return 0

    if args.web:
        return _serve(args.host, args.port)

    if not args.topic:
        print("错误: 缺少主题。示例: python -m report_agent.main \"中国AI大模型发展现状\"", file=sys.stderr)
        return 2

    overrides: dict[str, object] = {}
    if args.max_revisions is not None:
        overrides["max_revisions"] = args.max_revisions
    if args.sections is not None:
        overrides["max_sections"] = args.sections
    if args.model:
        overrides["chat_model_name"] = args.model
    if args.base_url:
        overrides["openai_api_url"] = args.base_url

    settings = build_dependencies(Settings(**overrides))

    logging.getLogger(__name__).info(
        "主题: %s | 模型: %s | 接口: %s",
        args.topic,
        settings.chat_model_name,
        settings.openai_api_url,
    )

    result = run(args.topic, settings)
    report = result.get("final_report", "")

    if not report.strip():
        print("错误: 工作流没有产出报告内容。", file=sys.stderr)
        return 1

    output = Path(args.output)
    if output.parent and not output.parent.exists():
        output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(report, encoding="utf-8")

    print(f"\n✔ 报告已写入: {output.resolve()}")
    print(f"  字符数: {len(report)} | 修订轮数: {result.get('current_revision', 0)}")
    return 0


def _serve(host: str, port: int) -> int:
    """启动 Web 前端。"""
    try:
        import uvicorn
    except ImportError:
        print(
            "错误: 需要 uvicorn 才能启动 Web 前端。\n"
            "  pip install uvicorn fastapi",
            file=sys.stderr,
        )
        return 2

    print(f"\n  Report Agent 前端已启动:  http://{host}:{port}\n")
    uvicorn.run(
        "report_agent.web:app",
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
    )
    return 0


# ---- --graph 模式用的空实现 (只要求能编译图)
class _NullLLM:
    def with_structured_output(self, *args, **kwargs):  # noqa: ARG002
        raise NotImplementedError

    def bind_tools(self, *args, **kwargs):  # noqa: ARG002
        return self


class _NullSearch:
    def invoke(self, query: str) -> str:  # noqa: ARG002
        return ""


class _NullAgent:
    def invoke(self, *args, **kwargs):  # noqa: ARG002
        return {"messages": []}


if __name__ == "__main__":
    raise SystemExit(main())
