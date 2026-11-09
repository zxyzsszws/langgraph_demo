"""兼容入口 —— ``python -m anvil.agent``。

实际实现在 :mod:`anvil.cli.agent`。这里只做转发，让老命令继续可用。

新代码请用 ``python -m anvil``（交互模式）或 ``python -m anvil.cli.agent``。
"""

from __future__ import annotations

import sys

from .cli.agent import *  # noqa: F401,F403
from .cli.agent import main

if __name__ == "__main__":
    sys.exit(main())
