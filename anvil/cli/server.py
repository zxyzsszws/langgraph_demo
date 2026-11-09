"""CLI 入口。

::

    python -m anvil.server                 # 默认 127.0.0.1:8010
    python -m anvil.server --port 8080
    python -m anvil.server --cwd /path/to/project
"""

from __future__ import annotations

import argparse
import os
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="anvil.server", description="anvil Web 界面")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--cwd", default=None, help="agent 工作目录")
    parser.add_argument("--reload", action="store_true", help="开发模式自动重载")
    args = parser.parse_args(argv)

    import uvicorn

    from anvil.api import ApiService
    from anvil.server.app import create_app

    cwd = args.cwd or os.getcwd()
    print(f"anvil  http://{args.host}:{args.port}")
    print(f"  工作目录: {cwd}")

    if args.reload:
        # uvicorn 的 reload 必须传 import string, 没法直接传 app 对象。
        # 工厂函数从环境变量拿 cwd —— 这是 uvicorn 的既定限制。
        os.environ["ANVIL_SERVER_CWD"] = cwd
        uvicorn.run(
            "anvil.server.app:_factory_for_reload",
            factory=True,
            host=args.host,
            port=args.port,
            reload=True,
        )
        return 0

    uvicorn.run(create_app(ApiService(cwd=cwd)), host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
