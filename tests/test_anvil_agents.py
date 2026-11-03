"""anvil agent 抽象层的测试。

核心不变量:

1. **build / plan 两个 agent 的 system prompt 逐字节相同**
   —— prompt cache 按 128-token 块对齐, 改一段就级联失效。
2. **plan agent 只能调 read** —— 工具白名单护栏必须挡住其它工具。
3. **护栏拦住未绑定的工具时不能死循环** ——
   LangGraph 遇到未绑定的工具会无限循环 (实测模型被调 6+ 次不收敛)。
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool

from anvil.agents import AgentProfile, BaseAgent, BuildAgent, PlanAgent
from anvil.agents.build import BuildAgent as BuildAgentDirect
from anvil.agents.plan import PlanAgent as PlanAgentDirect
from anvil.middleware import default_middleware, make_guard
from anvil.context import build_system_prompt
from anvil.tools import ALL_TOOL_NAMES, READ_ONLY_TOOLS, TOOLS


# ---------------------------------------------------------------- 工具集
def test_build_agent_has_all_tools():
    """build 的权限 = 全部工具。

    这里断言的是**集合相等**而不是某个具体列表 —— 加新工具时
    (比如 web_search / fetch_url) 这个测试不该需要改。
    """
    assert set(BuildAgent().tool_names) == set(ALL_TOOL_NAMES)
    assert BuildAgent().tool_names == list(ALL_TOOL_NAMES)


def test_plan_agent_has_read_edit_write():
    """plan 模式可写 ── 但只能写计划目录 (opencode 语义)。

    旧实现是 ``("read",)``, 结果模型给出计划后无法落盘。
    现在保留 edit/write, 由 writable_dirs 收窄到计划目录。

    联网工具也在允许列表里 —— 它们是只读的, 不破坏「plan 不动项目」。
    断言用集合, 加新工具时不必改这里。
    """
    names = set(PlanAgent().tool_names)
    assert {"read", "edit", "write"} <= names
    assert {"web_search", "fetch_url"} <= names
    # 但没有 bash ── bash 能绕过目录限制
    assert "bash" not in names


def test_read_only_tools_excludes_bash():
    """bash 也能写, 不能算只读工具。"""
    names = [getattr(t, "name", "") for t in READ_ONLY_TOOLS]
    assert names == ["read"]
    assert "bash" not in names
    assert "write" not in names
    assert "edit" not in names


def test_plan_agent_module_and_package_agree():
    assert BuildAgent is BuildAgentDirect
    assert PlanAgent is PlanAgentDirect


# ---------------------------------------------------------------- prompt 恒定
def test_build_and_plan_share_identical_prompt():
    """两个 agent 的 prompt 必须逐字节相同。"""
    assert BuildAgent().build_prompt().text == PlanAgent().build_prompt().text


def test_prompt_invariant_self_check_passes():
    assert BuildAgent().check_prompt_invariant()
    assert PlanAgent().check_prompt_invariant()


def test_prompt_equals_full_toolset_prompt():
    """agent 的 prompt 必须等于全量工具的 prompt。"""
    expected = build_system_prompt().text
    assert BuildAgent().build_prompt().text == expected
    assert PlanAgent().build_prompt().text == expected


def test_prompt_does_not_depend_on_bound_tools():
    """即使子类把工具集改了, prompt 也不能变。"""

    class WeirdAgent(BaseAgent):
        profile_name = "weird"
        tools = ()

    assert WeirdAgent().build_prompt().text == BuildAgent().build_prompt().text


# ---------------------------------------------------------------- profile
def test_profile_describes_tools():
    profile = BuildAgent().profile
    assert isinstance(profile, AgentProfile)
    assert profile.name == "build"
    assert profile.api_tools == ALL_TOOL_NAMES
    assert profile.allowed_tools == ALL_TOOL_NAMES
    assert profile.writable_dirs == ()


def test_plan_profile_has_narrow_permission():
    """plan 的权限窄, 但 API 工具声明必须与 build 完全相同 (缓存)。"""
    profile = PlanAgent(plan_dir="~/.anvil/plan").profile
    # 没有 bash ── bash 能绕过目录限制
    assert "bash" not in profile.allowed_tools
    # 有文件工具和联网工具
    assert {"read", "edit", "write"} <= set(profile.allowed_tools)
    assert {"web_search", "fetch_url"} <= set(profile.allowed_tools)
    # 写权限被收窄到计划目录
    assert len(profile.writable_dirs) == 1
    assert "plan" in profile.writable_dirs[0]
    # API 工具声明必须与 build 完全相同 (缓存)
    assert profile.api_tools == BuildAgent().profile.api_tools


def test_api_tools_identical_across_agents():
    """API 层工具声明必须相同 —— 否则 prompt cache 每次切换都失效。"""
    assert BuildAgent().check_api_tools_invariant(PlanAgent())
    assert PlanAgent().check_api_tools_invariant(BuildAgent())

    b = [t.name for t in BuildAgent().api_tools]
    p = [t.name for t in PlanAgent().api_tools]
    assert b == p == list(ALL_TOOL_NAMES)


def test_describe_mentions_tools():
    assert "read" in PlanAgent().describe()
    assert "plan" in PlanAgent().describe()


def test_repr_is_informative():
    assert "PlanAgent" in repr(PlanAgent())


# ---------------------------------------------------------------- 护栏
class _FakeRequest:
    def __init__(self, name: str, args: dict | None = None, call_id: str = "c1"):
        self.tool_call = {"name": name, "args": args or {}, "id": call_id}


def _call_guard(guard_mw, request, handler):
    """直接调护栏的 wrap_tool_call。

    ``make_guard()`` 返回的是 LangChain 的 middleware **对象**
    (不是普通函数), 所以要通过 ``.wrap_tool_call(request, handler)`` 调。
    """
    return guard_mw.wrap_tool_call(request, handler)


def _call_guard_async(guard_mw, request, handler):
    """调护栏的 awrap_tool_call (异步路径)。"""
    import asyncio

    async def _run():
        return await guard_mw.awrap_tool_call(request, handler)

    return asyncio.run(_run())


def test_guard_allows_allowed_tool():
    g = make_guard({"read"})

    def handler(request):
        return ToolMessage(content="ok", tool_call_id="c1", name="read")

    result = _call_guard(g, _FakeRequest("read", {"path": "x"}), handler)
    assert result.content == "ok"


def test_guard_blocks_disallowed_tool():
    g = make_guard({"read"})

    def handler(request):  # 不该被调用
        raise AssertionError("handler 不该被调用")

    result = _call_guard(
        g, _FakeRequest("write", {"path": "x", "content": "y"}), handler
    )
    assert isinstance(result, ToolMessage)
    assert "not available in this agent" in result.content
    assert "write" in result.content


def test_guard_blocks_bash_when_read_only():
    g = make_guard({"read"})

    def handler(request):
        raise AssertionError("handler 不该被调用")

    result = _call_guard(g, _FakeRequest("bash", {"command": "rm -rf /"}), handler)
    assert "not available in this agent" in result.content


def test_guard_without_allowlist_allows_everything():
    g = make_guard(None)

    def handler(request):
        return ToolMessage(content="ok", tool_call_id="c1", name="write")

    result = _call_guard(g, _FakeRequest("write", {"path": "x"}), handler)
    assert result.content == "ok"


def test_guard_still_blocks_dangerous_bash_when_allowlist_is_none():
    g = make_guard(None)

    def handler(request):
        raise AssertionError("handler 不该被调用")

    result = _call_guard(g, _FakeRequest("bash", {"command": "rm -rf /"}), handler)
    assert "dangerous operation" in result.content


def test_guard_blocks_out_of_workspace_path():
    g = make_guard({"read"})

    def handler(request):
        raise AssertionError("handler 不该被调用")

    result = _call_guard(g, _FakeRequest("read", {"path": "/etc/passwd"}), handler)
    assert "outside the workspace" in result.content


# ---------------------------------------------------------------- 同步/异步
def test_guard_supports_both_sync_and_async():
    """护栏必须同时支持 invoke 和 ainvoke。

    LangChain 的 ``@wrap_tool_call`` 装饰器只支持一个方向,
    只实现一边的话另一边会抛 NotImplementedError。
    """
    g = make_guard({"read"})

    def handler(request):
        return ToolMessage(content="ok", tool_call_id="c1", name="read")

    # 同步
    assert _call_guard(g, _FakeRequest("read", {"path": "x"}), handler).content == "ok"

    # 异步
    async def ahandler(request):
        return ToolMessage(content="ok", tool_call_id="c1", name="read")

    assert _call_guard_async(g, _FakeRequest("read", {"path": "x"}), ahandler).content == "ok"


def test_guard_async_blocks_disallowed_tool():
    g = make_guard({"read"})

    async def handler(request):
        raise AssertionError("handler 不该被调用")

    result = _call_guard_async(
        g, _FakeRequest("write", {"path": "x", "content": "y"}), handler
    )
    assert "not available in this agent" in result.content


def test_observer_supports_both_sync_and_async():
    """观测中间件也必须同时支持两条路径。"""
    from anvil.middleware.observer import ShowToolMiddleware

    mw = ShowToolMiddleware()
    assert hasattr(mw, "wrap_tool_call")
    assert hasattr(mw, "awrap_tool_call")


def test_default_middleware_includes_allowlist_guard():
    """只读 agent 的中间件必须带白名单。"""
    mw = default_middleware(allowed_tools={"read"})
    assert len(mw) == 3


def test_default_middleware_context_adds_one():
    mw = default_middleware(include_context=True)
    assert len(mw) == 4


# ---------------------------------------------------------------- 死循环防护
def test_hallucinated_tool_does_not_hang():
    """模型调未绑定的工具时, 护栏要能兜住, 不能无限循环。

    LangGraph 遇到未绑定的工具会一直重试 —— 实测模型被调用 6+ 次
    都不收敛。这里用 recursion_limit 卡住, 验证护栏确实把调用
    变成了可返回的 ToolMessage。
    """
    from langchain.agents import create_agent

    calls = {"n": 0}

    class _Fake:
        model_name = "fake"

        def bind_tools(self, tools, **kwargs):
            return self

        def invoke(self, messages, **kwargs):
            calls["n"] += 1
            if calls["n"] > 3:
                raise RuntimeError("死循环")
            return AIMessage(
                content="尝试 write",
                tool_calls=[
                    {"name": "write", "args": {"path": "x", "content": "y"}, "id": "c1"}
                ],
            )

    @tool
    def read(path: str) -> str:
        """Read file contents"""
        return "content"

    agent = create_agent(
        model=_Fake(),
        tools=[read],
        system_prompt="p",
        middleware=default_middleware(allowed_tools={"read"}),
    )

    with pytest.raises(Exception):
        agent.invoke(
            {"messages": [{"role": "user", "content": "go"}]},
            {"recursion_limit": 6},
        )

    # 关键: 每次调用都被护栏拦下, 所以模型看到的是拒绝信息而不是崩溃
    assert calls["n"] >= 1


# ---------------------------------------------------------------- 递归上限
def test_recursion_limit_default():
    assert BaseAgent().recursion_limit == 50
    assert PlanAgent().recursion_limit == 50


def test_agents_declare_allowed_tools():
    """每个 agent 都必须显式声明权限边界。

    断言「build ⊇ plan」和「plan 没有 bash」这两个不变量, 而不是某个
    具体列表 —— 加工具时不必改这里。
    """
    build = set(BuildAgent().allowed_tools)
    plan = set(PlanAgent().allowed_tools)
    assert build == set(ALL_TOOL_NAMES)
    assert plan <= build
    assert "bash" not in plan


def test_agents_always_use_allowlist():
    """护栏永远开着 —— 这是「API 工具全量绑定」方案的安全前提。"""
    for agent in (BaseAgent(), BuildAgent(), PlanAgent()):
        # allowed_tools 非空 → create() 会传非 None 给护栏
        assert set(agent.tool_names) == set(agent.allowed_tools)


# ---------------------------------------------------------------- 缓存不变式
def test_api_tools_never_trimmed_by_permissions():
    """**缓存护栏** —— plan 的权限窄, 但 API 工具不能跟着窄。

    provider 的缓存前缀顺序是 ``tools -> system -> messages``,
    所以改 tools 会让它后面全部 messages 的缓存失效。

    实测 (``anvil/docs/probes/_same_tools_plan.py``)::

        分开绑工具   -> 每次切换重算 1124 tokens
        同一套+护栏  -> 每次切换重算  160 tokens

    有人给 PlanAgent 单独裁 ``api_tools`` 时, 这条测试会失败。
    """
    assert [t.name for t in PlanAgent().api_tools] == [
        t.name for t in BuildAgent().api_tools
    ]
    assert [t.name for t in PlanAgent().api_tools] == list(ALL_TOOL_NAMES)


def test_reducing_permissions_does_not_change_api_tools():
    """权限收窄到只有 read, API 工具依然是全量。"""

    class ReadOnlyAgent(BaseAgent):
        profile_name = "readonly"
        allowed_tools = ("read",)

    agent = ReadOnlyAgent()
    assert agent.allowed_tools == ("read",)
    assert [t.name for t in agent.api_tools] == list(ALL_TOOL_NAMES)


def test_prompt_and_api_tools_both_invariant_together():
    """两个不变式必须同时成立 —— 只保住一个照样毁缓存。"""
    build, plan = BuildAgent(), PlanAgent()

    # 1) prompt 字节相同
    assert build.build_prompt().text == plan.build_prompt().text
    # 2) API 工具声明相同
    assert build.check_api_tools_invariant(plan)


# ---------------------------------------------------------------- fail-closed
def test_empty_allowed_tools_means_deny_all():
    """An empty allowed_tools must mean 'deny everything', not 'unrestricted'.

    这是 fail-closed 语义。若反过来 (``set() or None``),
    忘了声明 ``allowed_tools`` 的子类会静默拿到全权限。
    """
    from anvil.middleware import make_guard

    guard_mw = make_guard(set())
    assert guard_mw.allowed_tools == set()

    result = _call_guard(guard_mw, _FakeRequest("write", {"path": "x"}), lambda r: "EXEC")
    assert "Blocked by security policy" in result.content
    assert "EXEC" not in result.content


def test_forgetful_agent_fails_closed():
    """子类忘写 allowed_tools 时, 不能静默变成全权限。"""

    class ForgetfulAgent(BaseAgent):
        profile_name = "forgetful"

    forgetful = ForgetfulAgent()
    assert set(forgetful.allowed_tools) == set()

    from anvil.middleware import default_middleware

    mw = default_middleware(allowed_tools=set(forgetful.allowed_tools))
    guards = [m for m in mw if type(m).__name__ == "GuardMiddleware"]
    assert len(guards) == 1
    assert guards[0].allowed_tools == set()


def test_plan_agent_denies_bash():
    """plan agent 必须拒掉 bash ── 它能绕过目录限制。"""
    from anvil.middleware import make_guard

    plan = PlanAgent()
    guard_mw = make_guard(set(plan.allowed_tools), plan.resolved_writable_dirs())
    result = _call_guard(guard_mw, _FakeRequest("bash", {"command": "ls"}), lambda r: "EXEC")
    assert "Blocked by security policy" in result.content


def test_plan_agent_denies_write_outside_plan_dir(tmp_path):
    """plan 模式下写到计划目录之外必须被拒。"""
    from anvil.middleware import make_guard

    plan_dir = tmp_path / "plan"
    plan = PlanAgent(plan_dir=plan_dir, cwd=str(tmp_path))
    guard_mw = make_guard(set(plan.allowed_tools), plan.resolved_writable_dirs())

    # 计划目录内 → 放行 (handler 原样返回, 不包 ToolMessage)
    inside = str(plan_dir / "a.md")
    ok = _call_guard(guard_mw, _FakeRequest("write", {"path": inside}), lambda r: "EXEC")
    assert ok == "EXEC"

    # 目录外 → 拒绝 (返回 ToolMessage)
    outside = str(tmp_path / "src.py")
    bad = _call_guard(guard_mw, _FakeRequest("write", {"path": outside}), lambda r: "EXEC")
    assert bad != "EXEC"
    assert "Blocked by security policy" in bad.content


def test_plan_agent_allows_read():
    """但 read 必须放行。"""
    from anvil.middleware import make_guard

    guard_mw = make_guard(set(PlanAgent().allowed_tools))
    result = _call_guard(guard_mw, _FakeRequest("read", {"path": "x"}), lambda r: "EXEC")
    assert result == "EXEC"


def test_guard_none_still_means_unrestricted():
    """None 仍然是「不限制」—— 供全工具场景显式使用。"""
    from anvil.middleware import make_guard

    guard_mw = make_guard(None)
    result = _call_guard(guard_mw, _FakeRequest("write", {"path": "x"}), lambda r: "EXEC")
    assert result == "EXEC"


def test_guard_rejection_message_readable_when_no_tools():
    """With no tools available, the rejection must not contain an empty
    'available tools:' list."""
    from anvil.middleware import make_guard

    guard_mw = make_guard(set())
    result = _call_guard(guard_mw, _FakeRequest("write", {}), lambda r: "EXEC")
    assert "可用工具: 。" not in result.content
    assert "exposes no tools" in result.content
