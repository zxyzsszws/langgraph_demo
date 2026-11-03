"""子代理的测试。

四个重点:

1. **权限 fail-closed** —— ``tools`` 省略 = 一个工具都不给
2. **prompt 恒定** —— 子代理的 system prompt 与主会话**逐字节相同**
3. **深度护栏** —— 嵌套有上限
4. **结果结构化** —— ``ok`` 不等于「任务完成了」

第 1 条与 Claude Code **有意相反** (它省略即继承父的全部工具) ——
理由见 ``anvil/subagents/definition.py`` 的模块文档。
"""

from __future__ import annotations

import asyncio

import pytest

from anvil.context import build_system_prompt
from anvil.subagents.budget import Budget, BudgetState, TokenBudget, ToolBudget
from anvil.subagents.definition import (
    DEFAULT_DEPTH,
    MAX_DEPTH,
    SubagentDefinition,
    parse_definition,
)
from anvil.subagents.registry import (
    discover_subagents,
    find_subagent,
    render_subagents,
    subagents_dirs,
)
from anvil.subagents.result import (
    SubagentResult,
    Verdict,
    format_for_parent,
    persist,
)
from anvil.subagents.runner import (
    SubagentRunner,
    build_identity,
    build_task,
    new_run_id,
    subagent_thread_id,
)

#: 三个连字符 (直接写字面量会和 shell 转义打架)
FENCE = "-" * 3


def agent_md(
    name: str,
    description: str = "does something",
    body: str = "You are a test subagent.",
    extra: str = "",
) -> str:
    """拼一份子代理定义文本。"""
    return (
        f"{FENCE}\nname: {name}\ndescription: {description}\n"
        f"{extra}{FENCE}\n\n{body}\n"
    )


def make_agent(root, name, description="does something", body="You are a test subagent.", extra=""):
    """写一份**项目级**子代理定义文件, 返回路径。

    项目级 = ``<root>/.anvil/subagents/<name>.md``。
    """
    d = root / ".anvil" / "subagents"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{name}.md"
    path.write_text(agent_md(name, description, body, extra), encoding="utf-8")
    return path


def make_user_agent(home, name, description="does something", body="You are a test subagent.", extra=""):
    """写一份**用户级**子代理定义文件, 返回路径。

    用户级 = ``<home>/subagents/<name>.md`` (``home`` 就是 ``~/.anvil``)。
    """
    d = home / "subagents"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{name}.md"
    path.write_text(agent_md(name, description, body, extra), encoding="utf-8")
    return path


@pytest.fixture()
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("ANVIL_HOME", str(h))
    return h


@pytest.fixture()
def project(tmp_path):
    p = tmp_path / "proj"
    p.mkdir()
    return p


# ================================================================ 定义解析
class TestParseDefinition:
    def test_minimal_definition(self, tmp_path):
        d, diags = parse_definition(
            agent_md("alpha", "does alpha"), tmp_path / "alpha.md"
        )
        assert d is not None
        assert d.name == "alpha"
        assert d.description == "does alpha"
        assert d.body == "You are a test subagent."
        assert not diags

    def test_missing_name_is_rejected(self, tmp_path):
        text = f"{FENCE}\ndescription: no name\n{FENCE}\n\nbody\n"
        d, diags = parse_definition(text, tmp_path / "x.md")
        assert d is None
        assert any("name" in str(x) for x in diags)

    def test_missing_description_is_rejected(self, tmp_path):
        text = f"{FENCE}\nname: alpha\n{FENCE}\n\nbody\n"
        d, diags = parse_definition(text, tmp_path / "x.md")
        assert d is None
        assert any("description" in str(x) for x in diags)

    def test_illegal_name_is_rejected(self, tmp_path):
        text = f"{FENCE}\nname: Alpha_Bad\ndescription: x\n{FENCE}\n\nbody\n"
        d, diags = parse_definition(text, tmp_path / "x.md")
        assert d is None
        assert diags

    def test_tools_omitted_means_no_tools(self, tmp_path):
        """**核心不变式**: 省略 tools = 一个工具都不给 (fail-closed)。

        这与 Claude Code 相反 (它省略即继承父的全部工具)。
        """
        d, _ = parse_definition(agent_md("alpha"), tmp_path / "alpha.md")
        assert d is not None
        assert d.tools == ()
        assert d.effective_tools == ()

    def test_tools_list_is_parsed(self, tmp_path):
        d, _ = parse_definition(
            agent_md("alpha", extra="tools: [read, web_search]\n"),
            tmp_path / "alpha.md",
        )
        assert d is not None
        assert d.effective_tools == ("read", "web_search")

    def test_tools_comma_string_is_parsed(self, tmp_path):
        d, _ = parse_definition(
            agent_md("alpha", extra="tools: read, bash\n"), tmp_path / "alpha.md"
        )
        assert d is not None
        assert d.effective_tools == ("read", "bash")

    def test_malformed_tools_is_fail_closed(self, tmp_path):
        """写了但格式非法 -> 当空集, 不是「全部允许」。"""
        d, diags = parse_definition(
            agent_md("alpha", extra="tools: 12345\n"), tmp_path / "alpha.md"
        )
        assert d is not None
        assert d.effective_tools == ()
        assert diags, "malformed tools must produce a diagnostic"

    def test_disallowed_tools_narrows_allowlist(self, tmp_path):
        d, _ = parse_definition(
            agent_md(
                "alpha",
                extra="tools: [read, bash, web_search]\ndisallowedTools: [bash]\n",
            ),
            tmp_path / "alpha.md",
        )
        assert d is not None
        assert d.effective_tools == ("read", "web_search")

    def test_disallowed_cannot_widen_allowlist(self, tmp_path):
        """黑名单只能收紧, 不能凭空加权限。"""
        d, _ = parse_definition(
            agent_md("alpha", extra="tools: [read]\ndisallowedTools: [bash]\n"),
            tmp_path / "alpha.md",
        )
        assert d is not None
        assert d.effective_tools == ("read",)
        assert "bash" not in d.effective_tools

    def test_model_inherit_is_default(self, tmp_path):
        d, _ = parse_definition(agent_md("alpha"), tmp_path / "alpha.md")
        assert d is not None
        assert d.model == "inherit"

    def test_explicit_model(self, tmp_path):
        d, _ = parse_definition(
            agent_md("alpha", extra="model: some-model\n"), tmp_path / "alpha.md"
        )
        assert d is not None
        assert d.model == "some-model"

    def test_depth_default_is_one(self, tmp_path):
        d, _ = parse_definition(agent_md("alpha"), tmp_path / "alpha.md")
        assert d is not None
        assert d.depth == DEFAULT_DEPTH
        assert DEFAULT_DEPTH == 1, "默认不能让子代理再派子代理"

    def test_depth_is_capped(self, tmp_path):
        d, _ = parse_definition(
            agent_md("alpha", extra="depth: 99\n"), tmp_path / "alpha.md"
        )
        assert d is not None
        assert d.depth == MAX_DEPTH

    def test_invalid_depth_falls_back(self, tmp_path):
        d, diags = parse_definition(
            agent_md("alpha", extra="depth: abc\n"), tmp_path / "alpha.md"
        )
        assert d is not None
        assert d.depth == DEFAULT_DEPTH
        assert diags


# ================================================================ 发现
class TestDiscovery:
    def test_project_level_wins(self, tmp_path, home):
        make_user_agent(home, "alpha", description="global one")
        make_agent(tmp_path / "proj", "alpha", description="project one")
        defs, _ = discover_subagents(tmp_path / "proj", home)
        assert len(defs) == 1
        assert defs[0].description == "project one"

    def test_sorted_by_name(self, tmp_path, home):
        """**必须排序** —— 文件系统顺序不稳定, 直接影响 prompt 字节。

        这里故意让**文件名与 name 字段不一致**: ``a.md`` 叫 ``zebra``,
        ``z.md`` 叫 ``alpha``。这样无论文件系统按什么顺序返回, 只有
        真正按 name 排序才能得到稳定结果 ——
        靠「文件系统恰好也是有序的」蒙混过关的测试是假绿。
        """
        d = tmp_path / ".anvil" / "subagents"
        d.mkdir(parents=True, exist_ok=True)
        (d / "a.md").write_text(agent_md("zebra", "Z"), encoding="utf-8")
        (d / "z.md").write_text(agent_md("alpha", "A"), encoding="utf-8")
        (d / "m.md").write_text(agent_md("mid", "M"), encoding="utf-8")

        defs, _ = discover_subagents(tmp_path, home)
        assert [d.name for d in defs] == ["alpha", "mid", "zebra"]

    def test_file_name_and_name_field_can_differ(self, tmp_path, home):
        """文件名只是入口, 真正的身份是 frontmatter 里的 ``name``。"""
        d = tmp_path / ".anvil" / "subagents"
        d.mkdir(parents=True, exist_ok=True)
        (d / "weird-filename.md").write_text(agent_md("realname", "R"), encoding="utf-8")
        defs, _ = discover_subagents(tmp_path, home)
        assert [d.name for d in defs] == ["realname"]

    def test_collision_produces_diagnostic(self, tmp_path, home):
        make_user_agent(home, "alpha", description="global one")
        make_agent(tmp_path / "proj", "alpha", description="project one")
        defs, diags = discover_subagents(tmp_path / "proj", home)
        assert len(defs) == 1
        assert any(d.level == "collision" for d in diags)

    def test_user_level_is_found(self, tmp_path, home):
        make_user_agent(home, "alpha", description="global one")
        defs, _ = discover_subagents(tmp_path / "proj", home)
        assert [d.name for d in defs] == ["alpha"]
        assert defs[0].description == "global one"

    def test_bad_definition_is_skipped_not_fatal(self, tmp_path, home):
        make_agent(tmp_path / "proj", "good")
        bad = tmp_path / "proj" / ".anvil" / "subagents" / "bad.md"
        bad.write_text("no frontmatter at all", encoding="utf-8")
        defs, diags = discover_subagents(tmp_path / "proj", home)
        assert [d.name for d in defs] == ["good"]
        assert diags

    def test_find_subagent(self, tmp_path, home):
        make_agent(tmp_path / "proj", "alpha")
        defs, _ = discover_subagents(tmp_path / "proj", home)
        assert find_subagent(defs, "alpha") is not None
        assert find_subagent(defs, "nope") is None
        assert find_subagent(defs, "") is None

    def test_dirs_order_project_first(self, tmp_path, home):
        dirs = subagents_dirs(tmp_path / "proj", home)
        assert dirs[0] == (tmp_path / "proj" / ".anvil" / "subagents").resolve()
        assert dirs[-1] == (home / "subagents").resolve()


# ================================================================ prompt 恒定
class TestPromptStability:
    def test_no_subagents_means_no_section(self, tmp_path):
        """没装子代理 -> 不出现 ``<subagents>`` 段。

        这保证「没装子代理」的用户 prompt 与引入本功能前**逐字节相同**。
        """
        prompt = build_system_prompt(cwd=tmp_path)
        assert "subagents" not in prompt.sections
        assert "<subagents>" not in prompt.text

    def test_load_subagents_false_forces_no_section(self, tmp_path):
        """显式关掉发现 -> 一定没有这一段 (哪怕装了子代理)。"""
        make_agent(tmp_path, "alpha", description="Alpha agent")
        prompt = build_system_prompt(cwd=tmp_path, load_subagents=False)
        assert "subagents" not in prompt.sections
        assert "<subagents>" not in prompt.text

    def test_load_subagents_false_matches_empty_install(self, tmp_path):
        """关掉发现的字节 == 没装子代理的字节。

        这是「没装子代理的用户 prompt 与引入本功能前逐字节相同」的直接
        证据 —— 而不只是「段的名字不出现」。

        只比 ``subagents`` 段与「有没有这一段」: ``text`` 里含 ``<cwd>``,
        路径不同必然不同, 那是设计如此。
        """
        empty = tmp_path / "empty"
        empty.mkdir()
        make_agent(tmp_path, "alpha", description="Alpha agent")
        disabled = build_system_prompt(cwd=tmp_path, load_subagents=False)
        no_install = build_system_prompt(cwd=empty)
        assert "subagents" not in disabled.sections
        assert "subagents" not in no_install.sections
        assert set(disabled.sections) == set(no_install.sections)

    def test_section_appears_when_defined(self, tmp_path):
        make_agent(tmp_path, "alpha", description="Alpha agent")
        prompt = build_system_prompt(cwd=tmp_path)
        assert "subagents" in prompt.sections
        assert "alpha: Alpha agent" in prompt.sections["subagents"]

    def test_section_is_sorted(self, tmp_path):
        """清单按 **name** 排序, 不是按文件名排序。

        文件名故意与 name 反着来 —— 只有真正按 name 排序才稳。
        """
        d = tmp_path / ".anvil" / "subagents"
        d.mkdir(parents=True, exist_ok=True)
        (d / "a.md").write_text(agent_md("zeta", "Z"), encoding="utf-8")
        (d / "z.md").write_text(agent_md("alpha", "A"), encoding="utf-8")
        (d / "m.md").write_text(agent_md("mid", "M"), encoding="utf-8")

        prompt = build_system_prompt(cwd=tmp_path)
        rendered = prompt.sections["subagents"]
        assert rendered.index("alpha") < rendered.index("mid") < rendered.index("zeta")

    def test_subagent_prompt_is_byte_identical_to_parent(self, tmp_path):
        """**核心不变式**: 子代理的 system prompt 与主会话逐字节相同。

        这是缓存共享的前提 —— 引入子代理不能降低命中率。
        """
        make_agent(tmp_path, "alpha", extra="tools: [read]\n")
        defs, _ = discover_subagents(tmp_path)
        definition = {d.name: d for d in defs}["alpha"]

        from anvil.agents.build import BuildAgent

        agent = BuildAgent(cwd=tmp_path)
        agent.allowed_tools = definition.effective_tools

        assert agent.build_prompt().text == build_system_prompt(cwd=tmp_path).text

    def test_subagent_api_tools_match_parent(self, tmp_path):
        """子代理的 API 层工具声明与主会话相同 (只是权限收窄)。"""
        from anvil.agents.build import BuildAgent

        agent = BuildAgent(cwd=tmp_path)
        agent.allowed_tools = ("read",)

        mine = [getattr(t, "name", "") for t in agent.api_tools]
        theirs = [getattr(t, "name", "") for t in BuildAgent(cwd=tmp_path).api_tools]
        assert mine == theirs

    def test_render_empty_returns_empty_string(self):
        assert render_subagents([]) == ""


# ================================================================ 身份与任务
class TestIdentityAndTask:
    def test_identity_mentions_name(self):
        d = SubagentDefinition(
            name="alpha",
            description="does alpha",
            path="x.md",
            body="Be careful.",
        )
        text = build_identity(d)
        assert "alpha" in text
        assert "Be careful." in text

    def test_identity_contains_status_legend(self):
        d = SubagentDefinition(name="alpha", description="x", path="p.md")
        text = build_identity(d)
        for status in ("ok", "partial", "blocked", "error"):
            assert status in text

    def test_identity_falls_back_to_description(self):
        d = SubagentDefinition(name="alpha", description="does alpha", path="p.md")
        assert "does alpha" in build_identity(d)

    def test_identity_is_stable(self):
        """身份消息必须**恒定** —— 它是缓存前缀的一部分。"""
        d = SubagentDefinition(
            name="alpha", description="x", path="p.md", body="Body."
        )
        assert build_identity(d) == build_identity(d)

    def test_identity_has_no_runtime_info(self):
        """身份里不能带模型名/时间戳 —— 那会让每次派发都失效缓存。"""
        d = SubagentDefinition(name="alpha", description="x", path="p.md", body="B.")
        text = build_identity(d)
        assert "model" not in text.lower()
        assert "20" not in text.replace("subagent", "")

    def test_task_includes_context(self):
        d = SubagentDefinition(name="alpha", description="x", path="p.md")
        text = build_task(d, "Do the thing.", "Extra: we already know X.")
        assert "Do the thing." in text
        assert "Extra: we already know X." in text

    def test_task_without_context(self):
        d = SubagentDefinition(name="alpha", description="x", path="p.md")
        text = build_task(d, "Do the thing.")
        assert text.strip() == "Do the thing."


# ================================================================ 预算
class TestBudget:
    def test_tool_budget_soft_and_hard(self):
        state = BudgetState(budget=Budget(tool_budget=ToolBudget(soft=2, hard=4)))
        assert not state.soft_reached()
        state.record_tool()
        state.record_tool()
        assert state.soft_reached()
        assert not state.exhausted
        state.record_tool()
        state.record_tool()
        assert state.exhausted

    def test_token_budget(self):
        state = BudgetState(budget=Budget(token_budget=TokenBudget(soft=10, hard=20)))
        state.record_tokens(10)
        assert state.soft_reached()
        assert not state.exhausted
        state.record_tokens(10)
        assert state.exhausted

    def test_unlimited_budgets(self):
        state = BudgetState(
            budget=Budget(
                tool_budget=ToolBudget(soft=0, hard=0),
                token_budget=TokenBudget(soft=0, hard=0),
                timeout_ms=0,
            )
        )
        state.record_tool()
        state.record_tokens(10_000_000)
        assert not state.exhausted
        assert not state.soft_reached()
        assert state.reminder() is None

    def test_soft_reminder_text(self):
        state = BudgetState(budget=Budget(tool_budget=ToolBudget(soft=1, hard=5)))
        state.record_tool()
        reminder = state.reminder()
        assert reminder is not None
        assert "partial" in reminder

    def test_hard_budget_makes_soft_reached_true(self):
        """硬预算耗尽时 soft 也应视为到达 (否则不给提醒)。"""
        state = BudgetState(budget=Budget(tool_budget=ToolBudget(soft=2, hard=2)))
        state.record_tool()
        state.record_tool()
        assert state.soft_reached()

    def test_timeout(self):
        """墙钟超时。"""
        state = BudgetState(budget=Budget(timeout_ms=1))
        # 不用 sleep: 直接把起点往前推, 避免时序抖动。
        state.started_at -= 1.0
        assert state.timed_out
        assert state.exhausted

    def test_no_timeout_when_zero(self):
        """``timeout_ms=0`` = 不限。"""
        state = BudgetState(budget=Budget(timeout_ms=0))
        state.started_at -= 10_000.0
        assert not state.timed_out
        assert not state.exhausted

    def test_hard_below_soft_is_clamped(self):
        tb = ToolBudget(soft=10, hard=2)
        assert tb.hard == 10


# ================================================================ 结果
class TestResult:
    def test_format_contains_status(self):
        r = SubagentResult(run_id="r1", agent="alpha", summary="Did it.")
        text = format_for_parent(r)
        assert "STATUS: ok" in text
        assert "Did it." in text

    def test_format_lists_artifacts(self):
        r = SubagentResult(
            run_id="r1", agent="alpha", summary="s", artifacts=["/tmp/a.md"]
        )
        text = format_for_parent(r)
        assert "ARTIFACTS:" in text
        assert "/tmp/a.md" in text

    def test_format_truncates_long_summary(self):
        r = SubagentResult(run_id="r1", agent="alpha", summary="x" * 10_000)
        text = format_for_parent(r)
        assert "[truncated" in text
        assert len(text) < 6000

    def test_format_is_english(self):
        """一切发给模型的内容都是英文。

        这条不是口号: 中英混排会明显降低指令遵循度, 而子代理结果
        会**整段**进入父 agent 的上下文。
        """
        r = SubagentResult(
            run_id="r1",
            agent="alpha",
            summary="s",
            findings=["f"],
            artifacts=["/tmp/a.md"],
            notes="n",
        )
        text = format_for_parent(r)
        for ch in text:
            assert ord(ch) < 0x4E00, "Chinese characters must not reach the model"

    def test_verdict_hints_exist_for_all(self):
        from anvil.subagents.result import VERDICT_HINTS

        for v in Verdict:
            assert v in VERDICT_HINTS
            assert VERDICT_HINTS[v].isascii()

    def test_persist_writes_files(self, tmp_path, monkeypatch):
        monkeypatch.setenv("ANVIL_HOME", str(tmp_path / "home"))
        r = SubagentResult(
            run_id="run-1", agent="alpha", summary="s", output="full output"
        )
        directory = persist(r)
        assert (directory / "result.json").exists()
        assert (directory / "output.md").exists()
        assert (directory / "output.md").read_text(encoding="utf-8") == "full output"

    def test_result_roundtrip(self):
        r = SubagentResult(run_id="r", agent="a", status=Verdict.PARTIAL, summary="s")
        again = SubagentResult.from_dict(r.to_dict())
        assert again.status == Verdict.PARTIAL
        assert again.summary == "s"

    def test_unknown_status_becomes_error(self):
        r = SubagentResult.from_dict({"run_id": "r", "status": "bogus"})
        assert r.status == Verdict.ERROR


# ================================================================ 深度护栏
class TestDepthGuard:
    def _runner(self):
        return SubagentRunner()

    def test_depth_one_allows_depth_zero_parent(self):
        d = SubagentDefinition(name="a", description="x", path="p.md", depth=1)
        assert self._runner().check_depth(d, 0) is None

    def test_depth_one_rejects_depth_one_parent(self):
        d = SubagentDefinition(name="a", description="x", path="p.md", depth=1)
        reason = self._runner().check_depth(d, 1)
        assert reason is not None
        assert "depth" in reason

    def test_depth_two_allows_depth_one_parent(self):
        d = SubagentDefinition(name="a", description="x", path="p.md", depth=2)
        assert self._runner().check_depth(d, 1) is None

    def test_global_max_depth_caps(self):
        """全局 ``Budget.max_depth`` 是**硬上限**。

        它与定义里的 ``depth`` 是两道独立的闸门: 定义管「这个子代理
        愿意被派到多深」, 预算管「整个系统最深到哪」。
        """
        runner = SubagentRunner(budget=Budget(max_depth=1))
        d = SubagentDefinition(name="a", description="x", path="p.md", depth=3)
        reason = runner.check_depth(d, 1)
        assert reason is not None
        assert "Maximum subagent depth" in reason

    def test_global_max_depth_blocks_deeper_parent(self):
        """父已经在 depth=2 时, 即使定义允许更深也要被拦。"""
        runner = SubagentRunner(budget=Budget(max_depth=2))
        d = SubagentDefinition(name="a", description="x", path="p.md", depth=3)
        assert runner.check_depth(d, 2) is not None

    def test_definition_depth_blocks_before_global(self):
        """定义里的 depth 先拦 —— 报错信息要说清是哪一道闸门。"""
        runner = SubagentRunner(budget=Budget(max_depth=5))
        d = SubagentDefinition(name="a", description="x", path="p.md", depth=1)
        reason = runner.check_depth(d, 1)
        assert reason is not None
        assert "allows depth" in reason


# ================================================================ thread id
class TestThreadId:
    def test_uses_hash_prefix(self):
        tid = subagent_thread_id("20260101-abcd", "run1")
        assert tid == "20260101-abcd#sub-run1"

    def test_hash_is_not_a_valid_session_char(self):
        """``#`` 让它一眼看出是派生子线程, 且不会撞真实会话。"""
        assert "#" in subagent_thread_id("main", "r")
        assert "#" not in new_run_id()

    def test_run_id_shape(self):
        rid = new_run_id()
        assert len(rid) == len("20260101-abcd")
        assert "-" in rid


# ================================================================ 权限收窄
class TestPermissionNarrowing:
    def test_built_agent_has_narrowed_tools(self, tmp_path):
        from anvil.agents.build import BuildAgent

        d = SubagentDefinition(
            name="a", description="x", path="p.md", tools=("read", "web_search")
        )
        runner = SubagentRunner()
        agent = runner.build_agent(d, cwd=str(tmp_path))
        assert isinstance(agent, BuildAgent)
        assert agent.allowed_tools == ("read", "web_search")

    def test_no_tools_means_no_tools(self, tmp_path):
        d = SubagentDefinition(name="a", description="x", path="p.md")
        agent = SubagentRunner().build_agent(d, cwd=str(tmp_path))
        assert agent.allowed_tools == ()

    def test_api_tools_still_full(self, tmp_path):
        """API 层仍然绑全量工具 —— 缓存前缀共享的前提。"""
        from anvil.tools import ALL_TOOLS

        d = SubagentDefinition(name="a", description="x", path="p.md", tools=("read",))
        agent = SubagentRunner().build_agent(d, cwd=str(tmp_path))
        assert len(list(agent.api_tools)) == len(ALL_TOOLS)


# ================================================================ 工具注册
class TestToolRegistration:
    def test_tool_is_registered(self):
        from anvil.tools import ALL_TOOL_NAMES

        assert "subagent" in ALL_TOOL_NAMES

    def test_wire_schema_excludes_runtime(self):
        """``runtime`` 由框架注入, **不能**出现在模型看到的 schema 里。

        带 ``ToolRuntime`` 标注的工具, ``args_schema.model_json_schema()``
        会抛异常 —— 所以必须用 ``tool_call_schema``。
        """
        from anvil.tools.subagent import subagent

        schema = subagent.tool_call_schema.model_json_schema()
        assert "runtime" not in schema.get("properties", {})
        assert "agent" in schema.get("properties", {})

    def test_catalog_does_not_leak_runtime(self):
        """工具清单接口不能把 ``runtime`` 暴露给模型。"""
        from anvil.api.catalog import list_tools

        for info in list_tools():
            if info.name == "subagent":
                assert "runtime" not in info.args
                assert "agent" in info.args
                return
        pytest.fail("subagent tool not found in catalog")

    def test_catalog_lists_all_args(self):
        from anvil.api.catalog import list_tools

        for info in list_tools():
            assert "runtime" not in info.args, f"{info.name} leaks runtime"
