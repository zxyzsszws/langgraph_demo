"""/init 命令 —— 生成项目指南文件 (AGENTS.md)。

业界惯例 (Claude Code / Cursor 等) 里 ``/init`` 的作用是: 扫描代码库,
生成一份项目说明, 写进 AGENTS.md, 让后续会话一开始就了解项目。

这里分三阶段:

1. **扫描** —— 纯本地收集项目结构 (目录树、语言分布、关键文件)。不花 token。
2. **探索** —— 用 **plan agent** (只读, 只有 ``read``) 让模型自己翻代码,
   搞清楚「这个项目到底怎么跑、有什么坑」。模型改不了任何东西。
3. **生成** —— 综合扫描结果 + 探索笔记, 写出 AGENTS.md。

第 2 阶段用 plan agent 而不是直接把扫描结果丢给模型, 是因为
**模型自己读过的代码, 写出来的指南准得多** —— 它知道「测试怎么跑」
这类光看目录树看不出来的信息。

.. note::

   plan agent 的 system prompt 与 build agent **逐字节相同**
   (为了 prompt cache), 所以它的 prompt 里也列着 ``write``/``edit``/``bash``。
   工具白名单护栏 (``anvil.middleware.guard.make_guard``) 会挡住这些调用。

用法::

    /init              # 扫描当前目录
    /init src/        # 扫描指定子目录
    /init --dry-run   # 只扫描并预览, 不写文件
    /init --no-explore  # 跳过探索阶段 (只用扫描结果生成)
    /init --force     # 覆盖已存在的 AGENTS.md
"""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .base import CommandContext, CommandResult, SlashCommand


#: 生成指南时忽略的目录
IGNORE_DIRS = {
    ".git", ".hg", ".svn", ".idea", ".vscode", ".venv", "venv", "env",
    "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "dist", "build", ".next", ".nuxt", "target", "out", ".cache",
    ".tox", ".eggs", "*.egg-info", "site-packages", ".gradle", ".terraform",
    "coverage", ".coverage", "htmlcov", ".DS_Store", ".ipynb_checkpoints",
}

#: 忽略的文件
IGNORE_FILES = {
    ".DS_Store", "Thumbs.db", ".env", ".env.local",
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock",
    "uv.lock", "Cargo.lock", "composer.lock",
}

#: 各语言对应的标识文件 —— 用来判断项目类型
LANGUAGE_MARKERS = {
    "Python": ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "Pipfile"),
    "Node.js": ("package.json", "tsconfig.json"),
    "Rust": ("Cargo.toml",),
    "Go": ("go.mod",),
    "Java": ("pom.xml", "build.gradle", "build.gradle.kts"),
    "C#": ("*.csproj", "*.sln"),
    "Ruby": ("Gemfile", "Rakefile"),
    "PHP": ("composer.json",),
    "Swift": ("Package.swift",),
    "CMake": ("CMakeLists.txt",),
}

#: 值得单独列出来的关键文件
KEY_FILES = (
    "README.md", "AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md",
    "Makefile", "justfile", "Dockerfile", "docker-compose.yml",
)


@dataclass
class ScanResult:
    """扫描结果。"""

    root: Path
    files: list[Path] = field(default_factory=list)
    """相对 root 的所有文件。"""

    directories: list[Path] = field(default_factory=list)
    """相对 root 的所有目录。"""

    extensions: Counter = field(default_factory=Counter)
    """文件扩展名统计。"""

    languages: list[str] = field(default_factory=list)
    """检测到的语言/技术栈。"""

    key_files: list[str] = field(default_factory=list)
    """找到的关键文件名。"""

    total_bytes: int = 0

    def tree(self, max_depth: int = 2, max_entries: int = 40) -> str:
        """生成目录树文本。

        **基于扫描结果画**, 不重新遍历文件系统 ——
        否则会把被忽略的目录 (.venv 等) 又画出来, 和统计对不上。
        """
        lines = [self.root.name or str(self.root)]
        shown = 0

        # 把扫描到的文件/目录按路径组织成树
        children: dict[str, list[str]] = {}
        for path in self.files:
            parent = str(path.parent).replace("\\", "/")
            children.setdefault(parent, []).append(path.name)
        for path in self.directories:
            parent = str(path.parent).replace("\\", "/")
            children.setdefault(parent, []).append(path.name + "/")

        def render(directory: str, prefix: str, depth: int) -> None:
            nonlocal shown
            if depth > max_depth:
                return
            entries = sorted(children.get(directory, []))
            for entry in entries:
                if shown >= max_entries:
                    lines.append(f"{prefix}...")
                    return
                lines.append(f"{prefix}{entry}")
                shown += 1
                if entry.endswith("/"):
                    child = (
                        f"{directory}/{entry[:-1]}"
                        if directory != "."
                        else entry[:-1]
                    )
                    render(child, prefix + "  ", depth + 1)

        render(".", "  ", 1)
        return "\n".join(lines)

    def summary(self) -> str:
        """生成文字摘要, 供模型参考。"""
        parts: list[str] = []

        parts.append(f"项目根目录: {self.root}")
        parts.append(f"文件总数: {len(self.files)}")
        parts.append(f"目录总数: {len(self.directories)}")
        parts.append(f"总大小: {self.total_bytes / 1024:.1f} KB")

        if self.languages:
            parts.append(f"技术栈: {', '.join(self.languages)}")

        if self.extensions:
            top = self.extensions.most_common(10)
            parts.append(
                "文件类型分布: "
                + ", ".join(f"{ext or '(无扩展名)'}×{n}" for ext, n in top)
            )

        if self.key_files:
            parts.append(f"关键文件: {', '.join(self.key_files)}")

        return "\n".join(parts)


def scan_project(root: Path, max_files: int = 2000) -> ScanResult:
    """扫描项目结构。"""
    result = ScanResult(root=root)
    result.root = root

    if not root.is_dir():
        return result

    for current, dirs, files in os.walk(root):
        current_path = Path(current)

        # 原地过滤忽略目录 (os.walk 的 topdown=True 才会生效)
        dirs[:] = [
            d for d in dirs
            if d not in IGNORE_DIRS and not d.endswith(".egg-info")
        ]

        for filename in files:
            if filename in IGNORE_FILES:
                continue
            path = current_path / filename
            try:
                size = path.stat().st_size
            except OSError:
                continue
            result.files.append(path.relative_to(root))
            result.total_bytes += size
            result.extensions[path.suffix.lower()] += 1

            if filename in KEY_FILES:
                result.key_files.append(str(path.relative_to(root)).replace("\\", "/"))

        for dirname in dirs:
            result.directories.append((current_path / dirname).relative_to(root))

        if len(result.files) >= max_files:
            break

    # 技术栈检测
    root_names = {p.name for p in root.iterdir()} if root.is_dir() else set()
    for language, markers in LANGUAGE_MARKERS.items():
        if any(marker in root_names for marker in markers):
            result.languages.append(language)

    result.key_files = sorted(set(result.key_files))
    return result


class InitCommand(SlashCommand):
    """/init —— 扫描项目并生成 AGENTS.md。"""

    name = "init"
    description = "扫描项目并生成 AGENTS.md 项目指南"
    argument_hint = "[path] [--dry-run] [--no-explore] [--force]"

    #: 默认写入的文件名
    target_filename = "AGENTS.md"

    async def execute(self, args: str, ctx: CommandContext) -> CommandResult:
        """执行。

        Args:
            args: 可选 —— 目标子目录, 或各种开关。
            ctx: 上下文。
        """
        parts = args.split()
        dry_run = "--dry-run" in parts
        no_explore = "--no-explore" in parts
        force = "--force" in parts
        paths = [p for p in parts if not p.startswith("--")]

        target_dir = ctx._resolve(paths[0]) if paths else ctx.cwd
        if not target_dir.is_dir():
            return CommandResult(
                message=f"目录不存在: {target_dir}",
                success=False,
            )

        # --- 1. 扫描 ---
        scan = scan_project(target_dir)

        if not scan.files:
            return CommandResult(
                message=f"目录里没有找到文件: {target_dir}",
                success=False,
            )

        ctx.emit(scan.summary())
        ctx.emit("")
        ctx.emit("目录结构:")
        ctx.emit(scan.tree())

        if dry_run:
            return CommandResult(
                message=(
                    f"[dry-run] 扫描完成, 共 {len(scan.files)} 个文件。\n"
                    "去掉 --dry-run 即可生成 " + self.target_filename + "。"
                ),
                data={"files": len(scan.files), "dry_run": True},
            )

        # --- 默认不覆盖已存在的 AGENTS.md ---
        target = target_dir / self.target_filename
        if target.exists() and not force:
            return CommandResult(
                message=(
                    f"{target} 已存在, 没有覆盖。\n"
                    "要重新生成请加 --force。"
                ),
                success=False,
                data={"files": len(scan.files), "exists": True},
            )

        # --- 2. 生成需要模型 ---
        model = getattr(ctx, "model", None)
        if model is None:
            return CommandResult(
                message=(
                    "扫描完成, 但当前上下文没有可用的模型, 无法生成指南。\n"
                    "扫描结果:\n" + scan.summary()
                ),
                success=False,
                data={"files": len(scan.files), "scanned": True},
            )

        # --- 3. 探索 (plan agent, 只读) ---
        notes = ""
        if not no_explore:
            notes = await self._explore(scan, ctx)
            if notes:
                ctx.emit("")
                ctx.emit("探索笔记:")
                ctx.emit(notes)

        # --- 4. 生成 ---
        content = await self._generate(scan, notes, model)

        ctx.write_file(target, content)

        return CommandResult(
            message=f"已生成 {target}\n\n扫描了 {len(scan.files)} 个文件。",
            data={
                "files": len(scan.files),
                "path": str(target),
                "explored": bool(notes),
            },
        )

    async def _explore(self, scan: ScanResult, ctx: CommandContext) -> str:
        """用 plan agent (只读) 让模型自己翻代码, 收集笔记。

        模型只能 ``read``, 改不了任何东西。工具白名单护栏会挡住
        其它调用。

        失败不致命 —— 探索只是锦上添花, 失败了就只用扫描结果生成。
        """
        from ..agents import PlanAgent

        try:
            agent = PlanAgent(cwd=str(scan.root)).create()
            prompt = self._explore_prompt(scan)
            result = await agent.ainvoke(
                {"messages": [{"role": "user", "content": prompt}]},
                config={"recursion_limit": 30},
            )
        except Exception as exc:  # 探索失败不该阻断生成
            return f"(探索阶段失败: {exc})"

        messages = result.get("messages", []) if isinstance(result, dict) else []
        # 取最后一条有文本内容的 AI 消息
        for msg in reversed(messages):
            content = getattr(msg, "content", "")
            if isinstance(content, str) and content.strip():
                return content.strip()
        return ""

    def _explore_prompt(self, scan: ScanResult) -> str:
        """构造探索阶段的 prompt。"""
        return (
            "你正在探索一个代码库, 目的是写一份给 AI 助手看的项目指南。\n"
            "你只能读文件 (read), 不能修改任何东西。\n\n"
            "请主动读关键文件 (README、配置文件、入口文件、测试文件等), "
            "搞清楚以下几件事:\n"
            "- 这个项目是干什么的\n"
            "- 依赖怎么装、测试怎么跑\n"
            "- 代码风格和约定\n"
            "- 有哪些坑 / 注意事项\n\n"
            "最后用中文写一份**笔记** (不是给用户看的最终文档, 是你自己的调研记录), "
            "控制在 40 行以内, 要具体 (比如「测试命令是 pytest tests/ -q」)。\n\n"
            f"项目根目录: {scan.root}\n\n"
            f"目录结构:\n{scan.tree()}\n\n"
            f"统计:\n{scan.summary()}"
        )

    async def _generate(
        self, scan: ScanResult, notes: str, model
    ) -> str:
        """调模型生成指南内容。"""
        notes_block = ""
        if notes:
            notes_block = (
                "\n\n探索笔记 (模型自己读代码后的调研记录):\n"
                f"{notes}\n"
            )

        prompt = (
            "根据以下项目信息, 写一份简洁的 AGENTS.md 项目指南。\n"
            "要求:\n"
            "- 用中文\n"
            "- 只写对 AI 助手有用的信息 (怎么跑测试、代码风格、注意事项)\n"
            "- 不要罗列文件清单, 不要写'这是一个 X 项目'这种废话\n"
            "- 控制在 40 行以内\n\n"
            "项目信息:\n"
            f"{scan.summary()}\n\n"
            f"目录结构:\n{scan.tree()}"
            f"{notes_block}"
        )

        response = await model.ainvoke(prompt)
        return _extract_text(response)


def _extract_text(response) -> str:
    """从模型响应里取文本。"""
    content = getattr(response, "content", response)

    # 多模态响应是 block 列表
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
            elif isinstance(block, str):
                parts.append(block)
        content = "\n".join(parts)

    return _strip_code_fence(str(content).strip())


def _strip_code_fence(text: str) -> str:
    """剥掉 markdown 代码围栏。

    模型经常把整篇文档包在 ```markdown ... ``` 里,
    直接写进文件会带上围栏, 不干净。
    """
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped

    lines = stripped.splitlines()
    # 第一行是 ``` 开头 (可能带语言标记)
    if len(lines) < 2:
        return stripped
    # 最后一行是 ```
    if lines[-1].strip() != "```":
        return stripped

    return "\n".join(lines[1:-1]).strip()
