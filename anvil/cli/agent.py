"""Agent 入口 —— CLI + 交互模式。

组装方式: 真实模型 + 文件工具 + 中间件 + 会话持久化。

两个 agent 形态 (见 ``anvil/agents/``):

- **build** —— 全工具 (read/edit/write/bash), 日常干活用
- **plan**  —— 只读 (只有 read), 安全探索项目用

它们共用同一个 system prompt (逐字节恒定, prompt cache 友好),
API 层也绑同一套工具 (请求字节恒定), 差别只在中间件的白名单。

中间件全部在 ``anvil/middleware/`` 里, 按职责拆分:
- ``observer.py`` —— 观测执行过程
- ``guard.py``    —— 安全护栏 (唯一的权限边界)
- ``context.py``  —— 打印完整请求上下文 (调试用)

system prompt 由 ``anvil/context/prompt.py`` 构造, 会自动把
AGENTS.md 之类的项目上下文文件注入 ``<project_context>`` 段。

会话持久化在 ``anvil/store/db.py``, 库在 ``~/.anvil/sessions.db``
(``ANVIL_HOME`` 可覆盖)。

用法::

    python -m anvil.agent "列出当前目录的文件"
    python -m anvil.agent --plan "只读探索: 看看项目结构"
    python -m anvil.agent --context "..."        # 打印完整上下文
    python -m anvil.agent --full-context "..."   # 上下文不截断

    # 会话
    python -m anvil.agent --sessions             # 列出最近会话
    python -m anvil.agent --resume 20261028-a3f9 "继续上次的话题"
    python -m anvil.agent --new "开一个新会话"
    python -m anvil.agent                        # 进入交互模式

交互模式里以 ``/`` 开头的输入**先**匹配斜杠命令, 匹配不到才当普通消息
发给模型 (与 pi 一致)。内置 ``/help`` ``/exit`` ``/clear`` ``/sessions``。
"""

from __future__ import annotations

import asyncio
import os
import re
import sys

from ..agents import BuildAgent, PlanAgent
from ..commands import CommandContext, default_registry
from ..config import Settings, create_chat_model
from ..store import SessionStore, new_thread_id


def _subagent_context(cwd: str) -> object:
    """构造 CLI 用的 :class:`SubagentContext`。

    CLI 与 Web 走**同一个** ``subagent`` 工具, 所以上下文结构必须一致 ——
    工具从 ``runtime.context`` 拿 runner / cwd / depth。

    为什么 CLI 要自己造
    =================

    Web 路径的 ``ApiService`` 持有 :class:`AgentRunner`, 里面有
    ``subagent_runner()`` (共享并发闸门) 和 ``cwd_for()``。CLI 没有那套
    服务层, 所以这里直接建一个 :class:`SubagentRunner`。

    不建的话, CLI 里的 ``subagent`` 工具会因为拿不到 context 而返回
    「工具在此环境不可用」—— 用户在 CLI 里用子代理, 却没有任何提示说
    ��什么用不了。

    Args:
        cwd: 子代理的工作目录 (CLI 只有一个, 就是进程 cwd)。
    """
    from ..subagents.runner import SubagentRunner
    from ..tools.subagent import SubagentContext

    settings = Settings()
    runner = SubagentRunner(settings=settings, cwd=cwd, store=None)
    return SubagentContext(runner=runner, cwd=cwd, depth=0)


#: Git Bash (MSYS) 会把 ``/init`` 这种看起来像绝对路径的参数转成
#: ``C:/Program Files/Git/init``。用这个模式把被误转的参数还原。
#:
#: 特征: 盘符 + 路径, 且路径的第一段是 MSYS 挂载点 (Git 的安装目录)。
_MSYSPATH_RE = re.compile(r"^[A-Za-z]:/(?:Program Files/Git|msys|usr|mingw64)(/.*)?$")


def _unmangle_msys_arg(arg: str) -> str:
    """还原被 Git Bash 误转的路径参数。

    ``C:/Program Files/Git/init`` → ``/init``

    不像路径的 (比如 ``C:/Users/foo``) 原样返回。
    """
    if not _MSYSPATH_RE.match(arg):
        return arg

    rest = arg.split(":/", 1)[1] if ":/" in arg else arg.split(":", 1)[1]
    for prefix in ("Program Files/Git/", "msys/", "usr/", "mingw64/"):
        if rest.startswith(prefix):
            rest = rest[len(prefix) :]
            break
    return "/" + rest


def _sanitize_args(args: list[str]) -> list[str]:
    """处理命令行参数里的 MSYS 路径误转。"""
    if not sys.platform.startswith("win"):
        return args
    if "MSYSTEM" not in os.environ:
        return args
    return [_unmangle_msys_arg(a) for a in args]


#: ``--help`` 输出。纯文本手写, 不引 argparse —— 参数解析是手搓的
#: (``take`` / ``take_value``), 用 argparse 会两套解析并存反而更乱。
_HELP = """\
用法: python -m anvil [server] [选项] [问题]

无参数进入交互模式; 给了问题则一次性执行后退出。

选项:
  --plan              只读模式 (只有 read 工具), 安全探索项目
  --context           打印每次请求的完整上下文 (调试用)
  --full-context      同上, 且不截断
  --sessions          列出最近会话
  --resume <id>       续上指定会话
  --new               开新会话 (一次性执行本就是新会话, 保留旗标)
  --settings          查看当前生效配置
  --init-settings     生成配置模板 (加 --force 覆盖)
  --models            列出可用模型
  -h, --help          显示本帮助

子命令:
  server              启动 Web 服务 (python -m anvil server --help)

示例:
  python -m anvil \"列出当前目录的文件\"
  python -m anvil --plan \"看看项目结构\"
  python -m anvil --resume 20261028-a3f9 \"继续上次的话题\"
"""


def build_agent(
    include_context: bool = False,
    read_only: bool = False,
    full_context: bool = False,
    checkpointer=None,
):
    """拼一个 agent: 真实模型 + 工具 + 中间件 (+ 可选持久化)。

    Args:
        include_context: 挂上 ``dump_context`` 中间件, 打印每次请求的完整上下文。
        read_only: 用只读 agent (权限只有 read)。
        full_context: 上下文输出不截断。
        checkpointer: LangGraph checkpointer。给了就能按 ``thread_id`` 续会话。
    """
    cls = PlanAgent if read_only else BuildAgent
    instance = cls(
        include_context=include_context,
        full_context=full_context,
    )
    if checkpointer is not None:
        return instance.create(checkpointer=checkpointer)
    return instance.create()


def _make_context(model=None) -> CommandContext:
    """建命令上下文, 把模型挂上 (``/init`` 生成指南时要用)。"""
    return CommandContext(model=model)


async def _run_command(text: str, model=None) -> int:
    """尝试把输入当命令执行。

    Returns:
        0 = 执行成功, 1 = 执行失败, 2 = 不是命令。
    """
    registry = default_registry()
    ctx = _make_context(model)

    result = await registry.execute(text, ctx)
    if result is None:
        return 2

    if result.message:
        print(result.message)
    if not result.success:
        return 1
    return 0


# ---------------------------------------------------------------- 会话辅助
def _session_title(text: str, limit: int = 50) -> str:
    """用首条消息生成会话标题。"""
    title = " ".join(text.split())
    return title[:limit] + ("…" if len(title) > limit else "")


def _prompt_hash(agent) -> str:
    """system prompt 的短指纹, 便于排查行为变化。"""
    import hashlib

    return hashlib.sha256(agent.build_prompt().text.encode("utf-8")).hexdigest()[:12]


def _print_reply(messages: list, since: int = 0) -> None:
    """打印本次新增的模型回复。

    Args:
        messages: 完整消息列表 (含历史)。
        since: 从第几条开始算「本次新增」。续会话时必须传历史长度,
            否则会把往轮回复一起重打一遍。
    """
    print("\n--- 最终回复 ---")
    printed = False
    for msg in messages[since:]:
        if type(msg).__name__ != "AIMessage":
            continue
        if getattr(msg, "tool_calls", None):
            continue
        content = getattr(msg, "content", "")
        if content:
            print(f"  {content}")
            printed = True
    if not printed:
        print("  (模型没有输出文本)")


def _history_len(store: SessionStore, thread_id: str) -> int:
    """当前会话已有的消息条数 (调模型前用它算 ``since``)。"""
    try:
        state = store.checkpointer().get(
            {"configurable": {"thread_id": thread_id}}
        )
    except Exception:  # noqa: BLE001 - 取不到就当新会话
        return 0
    if not state:
        return 0
    values = state.get("channel_values", {}) if isinstance(state, dict) else {}
    return len(values.get("messages", []) or [])


# ---------------------------------------------------------------- 交互模式
_HELP_TEXT = """\
可用命令:
  /help              显示本帮助
  /exit  /quit       退出
  /clear             换一个新会话 (旧会话保留)
  /sessions          列出最近会话
  /resume <id>       切换到指定会话
  /rename <标题>     给当前会话改名
  /stats             会话库统计
  /plan              切到计划模式 (只读, 只能写计划目录)
  /build             切回全工具模式

其它以 / 开头的输入会尝试匹配已注册的斜杠命令 (如 /init)。
都不匹配时, 整行会作为普通消息发给模型。
"""


def _handle_local_command(
    line: str, store: SessionStore, state: dict
) -> bool:
    """处理交互模式的内置命令。

    Returns:
        True = 已处理 (不要再发给模型), False = 不是内置命令。
    """
    text = line.strip()
    name, _, arg = text.partition(" ")
    arg = arg.strip()

    if name in ("/exit", "/quit"):
        raise SystemExit(0)

    if name == "/help":
        print(_HELP_TEXT)
        return True

    if name == "/clear":
        state["thread_id"] = new_thread_id()
        store.create(state["thread_id"], cwd=str(os.getcwd()))
        print(f"已切换到新会话: {state['thread_id']}")
        return True

    if name in ("/plan", "/build"):
        want = name[1:]
        if state.get("mode") == want:
            print(f"已经是 {want} 模式")
            return True
        state["mode"] = want
        if want == "plan":
            plan_dir = PlanAgent().ensure_plan_dir()
            print(f"已切到 plan 模式（只读 + 只能写 {plan_dir}）")
            print("  切回: /build")
        else:
            print("已切到 build 模式（全工具）")
        return True

    if name == "/sessions":
        print(store.render_list())
        return True

    if name == "/stats":
        print(store.render_stats())
        return True

    if name == "/resume":
        if not arg:
            print("用法: /resume <会话ID>")
            return True
        if not store.exists(arg):
            print(f"没有这个会话: {arg}")
            return True
        state["thread_id"] = arg
        info = store.get(arg)
        print(f"已切换到会话: {arg} ({info.message_count if info else 0} 条消息)")
        return True

    if name == "/rename":
        if not arg:
            print("用法: /rename <新标题>")
            return True
        store.rename(state["thread_id"], arg)
        print(f"已改名为: {arg}")
        return True

    return False


def _repl(
    store: SessionStore,
    thread_id: str,
    *,
    include_context: bool = False,
    read_only: bool = False,
    full_context: bool = False,
) -> None:
    """交互式循环: 读一行 → 命令或模型 → 打印 → 再读。"""
    settings = Settings()
    model = create_chat_model(settings, purpose="chat")
    state = {"thread_id": thread_id, "mode": "plan" if read_only else "build"}

    # agent 缓存 —— 只在**切模式时**重建 (build / plan 权限不同)。
    # 同一模式下复用, 避免每轮重建 prompt 和中间件。
    cache: dict[str, tuple] = {}

    def current_agent():
        mode = state["mode"]
        if mode not in cache:
            instance = PlanAgent() if mode == "plan" else BuildAgent()
            cache[mode] = (instance, instance.create(checkpointer=store.checkpointer()))
        return cache[mode]

    while True:
        try:
            line = input(f"\n[{state['thread_id']} {state['mode']}] > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return

        if not line:
            continue

        # --- 内置命令 ---
        try:
            if _handle_local_command(line, store, state):
                continue
        except SystemExit:
            return

        # --- 已注册的斜杠命令 ---
        if line.startswith("/"):
            try:
                code = asyncio.run(_run_command(line, model))
            except SystemExit:
                return
            if code != 2:
                continue
            # 不匹配任何命令 → 当作普通消息

        # --- 发给模型 ---
        tid = state["thread_id"]
        since = _history_len(store, tid)
        agent_instance, agent = current_agent()

        # 模式提示追加到消息末尾 (不进 system prompt, 不破坏缓存)
        payload = agent_instance.with_reminder(
            {"messages": [{"role": "user", "content": line}]}
        )

        try:
            result = agent.invoke(
                payload,
                config={"configurable": {"thread_id": tid}, "recursion_limit": 50},
                # 子代理工具的运行时上下文 (runner / cwd / depth)。
                #
                # 不传的话, CLI 里的 ``subagent`` 工具会答「工具在此环境
                # 不可用」—— 用户在 CLI 里用子代理, 却没有任何提示说为什么。
                context=_subagent_context(os.getcwd()),
            )
        except KeyboardInterrupt:
            print("\n(已中断)")
            continue
        except Exception as exc:  # noqa: BLE001 - 交互模式不能因一次失败退出
            print(f"\n[错误] {type(exc).__name__}: {exc}")
            continue

        messages = result.get("messages", [])
        _print_reply(messages, since=since)

        # 更新会话元数据
        info = store.get(tid)
        store.touch(
            tid,
            title=info.title if info and info.title else _session_title(line),
            agent_profile=agent_instance.profile_name,
            message_count=len(messages),
        )


# ---------------------------------------------------------------- 主入口
def main() -> None:
    args = _sanitize_args(sys.argv[1:])

    def take(flag: str) -> bool:
        if flag in args:
            args.remove(flag)
            return True
        return False

    def take_value(flag: str) -> str | None:
        """取出 ``--flag value`` 形式的参数。"""
        if flag not in args:
            return None
        idx = args.index(flag)
        args.pop(idx)
        if idx < len(args):
            return args.pop(idx)
        return ""

    if take("--help") or take("-h"):
        print(_HELP, end="")
        return

    include_context = take("--context")
    full_context = take("--full-context")
    if full_context:
        include_context = True
    read_only = take("--plan")

    resume_id = take_value("--resume")
    take("--new")  # 保留旗标以免报错; 一次性执行本来就是新会话
    list_sessions = take("--sessions")
    show_settings = take("--settings")
    init_settings = take("--init-settings")
    show_models = take("--models")
    force = take("--force")  # 只对 --init-settings 有意义

    # ---- 配置 ----
    if init_settings:
        from ..config.userconfig import settings_path, write_default_settings

        path = write_default_settings(overwrite=force)
        if path is None:
            print(f"已存在, 未覆盖: {settings_path()}")
            print("  想重写请加 --init-settings --force")
        else:
            print(f"已写入模板: {path}")
            print("  填好 apiKey 后即可使用。")
        return

    if show_settings:
        from ..config import describe

        st = Settings()
        info = describe(st.user_settings)
        print(f"配置文件: {info['path']}")
        print(f"  存在: {'是' if info['exists'] else '否 (全部使用默认值 / 环境变量)'}")
        if info["keys"]:
            print(f"  生效字段: {', '.join(info['keys'])}")
        print(f"  可用模型: {info['models']} 个")
        print()
        print("当前生效值 (环境变量 > settings.json > 默认值):")
        print(f"  base_url  {st.openai_api_url}")
        print(f"  model     {st.model_name}")
        print(f"  temperature {st.temperature}")
        print(f"  timeout   {st.request_timeout}s")
        print(f"  api_key   {'*' * 8 + st.openai_api_key[-4:] if st.openai_api_key else '(空)'}")
        return

    if show_models:
        st = Settings()
        for item in st.available_models():
            mark = " *" if item["id"] == st.model_name else ""
            print(f"  {item['id']}{mark}")
            if item["label"] != item["id"]:
                print(f"      {item['label']}")
        return

    # ---- 只列会话 ----
    if list_sessions:
        with SessionStore.open() as store:
            print(store.render_list())
        return

    question = " ".join(args).strip()

    # ---- 交互模式: 无参数 ----
    if not question:
        with SessionStore.open() as store:
            if resume_id:
                if not store.exists(resume_id):
                    print(f"没有这个会话: {resume_id}")
                    return
                tid = resume_id
                print(f"继续会话 {tid}")
            else:
                tid = new_thread_id()
                store.create(
                    tid,
                    cwd=str(os.getcwd()),
                    model=Settings().model_name,
                )
                print(f"新会话 {tid}")
            try:
                _repl(
                    store,
                    tid,
                    include_context=include_context,
                    read_only=read_only,
                    full_context=full_context,
                )
            finally:
                info = store.get(tid)
                if info and info.message_count:
                    print(f"\n会话 {tid} 已保存 ({info.message_count} 条消息)")
                print(f"续上这个会话: --resume {tid}")
        return

    # ---- 一次性执行 ----
    settings = Settings()
    model = create_chat_model(settings, purpose="chat")

    # 斜杠命令优先 (对齐 pi: 命令先于模型)
    if question.startswith("/"):
        code = asyncio.run(_run_command(question, model))
        if code != 2:
            return

    agent_cls = PlanAgent if read_only else BuildAgent
    agent_instance = agent_cls(
        include_context=include_context,
        full_context=full_context,
    )

    with SessionStore.open() as store:
        # 决定用哪个会话
        if resume_id:
            if not store.exists(resume_id):
                print(f"没有这个会话: {resume_id}")
                return
            tid = resume_id
        else:
            # 一次性执行默认也开新会话 —— 保留历史便于事后查看
            tid = new_thread_id()
            store.create(
                tid,
                title=_session_title(question),
                cwd=str(os.getcwd()),
                model=settings.model_name,
                agent_profile=agent_instance.profile_name,
                prompt_hash=_prompt_hash(agent_instance),
            )

        agent = agent_instance.create(checkpointer=store.checkpointer())
        since = _history_len(store, tid)
        try:
            result = agent.invoke(
                {"messages": [{"role": "user", "content": question}]},
                config={"configurable": {"thread_id": tid}, "recursion_limit": 50},
                # 见交互模式的同名调用 —— CLI 也要能派子代理。
                context=_subagent_context(os.getcwd()),
            )
        except KeyboardInterrupt:
            print("\n(已中断)")
            return

        messages = result.get("messages", [])
        _print_reply(messages, since=since)

        info = store.get(tid)
        store.touch(
            tid,
            title=info.title if info and info.title else _session_title(question),
            agent_profile=agent_instance.profile_name,
            message_count=len(messages),
        )
        print(f"\n会话 {tid} 已保存 ({len(messages)} 条消息)")
        print(f"续上这个会话: --resume {tid}")


if __name__ == "__main__":
    main()
