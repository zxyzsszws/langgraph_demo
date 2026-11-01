"""模式提示 (system-reminder) 的回归测试。

参考 opencode 的实现：模式差异走 messages **末尾**，不进 system prompt。

测试重点：

1. 提示格式与内容
2. 不破坏 prompt 不变式
3. build 发撤销提示
4. **去重** —— 只在模式真的变了时追加。曾经的实现每条消息都发一次,
   一个会话里堆了 12 条相同的提示 (912 tokens, 占全部 token 的 68%)。
5. 切回 build 后模型不再受 plan 限制 (端到端, 离线)
"""

from __future__ import annotations

import inspect

import pytest

from anvil.agents import BuildAgent, PlanAgent
from anvil.middleware.reminder import (
    PLAN_REMINDER_TAG,
    build_build_reminder,
    build_plan_reminder,
    is_reminder,
    reminder_kind,
)


# ---------------------------------------------------------------- 基本格式
def test_plan_reminder_wrapped_in_tag():
    text = build_plan_reminder("/tmp/plan")
    assert text.startswith(f"<{PLAN_REMINDER_TAG}>")
    assert text.endswith(f"</{PLAN_REMINDER_TAG}>")


def test_plan_reminder_states_mode():
    text = build_plan_reminder("/tmp/plan")
    assert "Plan mode" in text
    # 关键约束必须在
    assert "Do not modify any other files" in text
    # 要告诉模型怎么让用户脱离
    assert "switch agents" in text


def test_plan_reminder_contains_absolute_dir():
    text = build_plan_reminder("~/.anvil/plan")
    # 展开后不应再出现 ~
    assert "~" not in text
    assert "plan" in text


def test_plan_reminder_uses_forward_slashes():
    """Windows 路径统一成正斜杠，避免模型拼路径时出错。"""
    text = build_plan_reminder("C:/Users/x/plan")
    assert "\\" not in text


def test_build_reminder_revokes_plan():
    text = build_build_reminder()
    assert "NO LONGER in Plan mode" in text
    assert "no longer active" in text


def test_is_reminder_detects_both():
    assert is_reminder(build_plan_reminder("/tmp/p"))
    assert is_reminder(build_build_reminder())
    assert not is_reminder("普通消息")


# ---------------------------------------------------------------- 追加位置
# ---------------------------------------------------------------------------
# 追加位置 —— 已改由 ReminderMiddleware 负责
#
# 下面这几条原本断言 ``with_reminder`` 会往消息列表末尾追加一条提示。
# 那个契约**已推翻**:
#
#   ``with_reminder`` 只看得到本轮新增的消息, 看不到 checkpoint 历史,
#   于是每条消息都追加一次。实测一个会话堆了 12 条完全相同的
#   "You are NO LONGER in Plan mode", 约 912 tokens —— 占全部 token 的
#   68%, 比整个 system prompt (1343 tokens) 还多。
#
#   而且那个会话从没进过 plan 模式。历史里还堆着互相矛盾的声明, 模型只能
#   靠"最后一条优先"猜模式 —— 猜错就会在 plan 下改代码, 或在 build 下
#   拒绝改代码。
#
# 现在追加由 ReminderMiddleware 在 wrap_model_call 里做 —— 那里能拿到
# 完整消息列表, 才可能去重。详见 TestReminderDedup / TestReminderMiddleware。
# ---------------------------------------------------------------------------


def test_with_reminder_is_now_a_noop():
    """``with_reminder`` 不再追加 —— 提示由中间件负责。"""
    agent = PlanAgent(plan_dir="/tmp/plan")
    data = {"messages": [{"role": "user", "content": "hello"}]}
    out = agent.with_reminder(data)
    assert out == data
    assert len(out["messages"]) == 1


def test_with_reminder_passes_string_through():
    agent = PlanAgent(plan_dir="/tmp/plan")
    assert agent.with_reminder("你好") == "你好"


def test_with_reminder_passes_list_through():
    agent = PlanAgent(plan_dir="/tmp/plan")
    msgs = [{"role": "user", "content": "hi"}]
    assert agent.with_reminder(msgs) is msgs


def test_agents_still_expose_a_reminder():
    """提示文本的**来源**没变, 只是追加它的位置变了。"""
    plan = PlanAgent(plan_dir="/tmp/plan")
    assert is_reminder(plan.reminder())
    assert "Plan mode" in plan.reminder()

    build = BuildAgent()
    assert is_reminder(build.reminder())
    assert "NO LONGER" in build.reminder()


def test_invoke_does_not_append_by_itself():
    """``invoke`` 之前的输入不该被改动 —— 去重发生在模型调用时。"""
    agent = BuildAgent()
    data = {"messages": [{"role": "user", "content": "hi"}]}
    assert agent.with_reminder(data) == data


# ---------------------------------------------------------------- 缓存不变式
def test_reminder_does_not_change_system_prompt():
    """两种模式的 system prompt 必须逐字节相同。"""
    assert BuildAgent().build_prompt().text == PlanAgent().build_prompt().text


def test_reminder_does_not_change_api_tools():
    """两种模式的 API 工具声明必须相同。"""
    assert BuildAgent().check_api_tools_invariant(PlanAgent())


def test_reminder_length_is_small():
    """提示要短 —— 它是每轮都发的增量 token。"""
    assert len(build_plan_reminder("/tmp/plan")) < 700
    assert len(build_build_reminder()) < 400


# ---------------------------------------------------------------- 配置
def test_plan_agent_default_dir_under_anvil_home(tmp_path, monkeypatch):
    monkeypatch.setenv("ANVIL_HOME", str(tmp_path))
    agent = PlanAgent()
    assert agent.plan_dir == (tmp_path / "plan").resolve()


def test_plan_agent_custom_dir(tmp_path):
    agent = PlanAgent(plan_dir=tmp_path / "myplan", cwd=str(tmp_path))
    assert agent.plan_dir == (tmp_path / "myplan").resolve()


def test_plan_agent_ensure_plan_dir(tmp_path):
    target = tmp_path / "deep" / "plan"
    agent = PlanAgent(plan_dir=target, cwd=str(tmp_path))
    created = agent.ensure_plan_dir()
    assert created.exists() and created.is_dir()


def test_plan_agent_has_no_bash():
    """bash 能绕过目录限制 (`echo > /etc/x`), plan 不能有。"""
    assert "bash" not in PlanAgent().allowed_tools


def test_plan_agent_keeps_write_tools():
    """计划要能落盘 —— 这是 opencode 方案的核心。"""
    names = PlanAgent().allowed_tools
    assert "write" in names
    assert "edit" in names


def test_build_agent_has_all_tools():
    from anvil.tools import ALL_TOOL_NAMES

    assert tuple(BuildAgent().allowed_tools) == tuple(ALL_TOOL_NAMES)


# ---------------------------------------------------------------- 护栏联动
class _FakeRequest:
    def __init__(self, name: str, args: dict) -> None:
        self.tool_call = {"name": name, "args": args, "id": "call-1"}


def test_guard_allows_write_inside_plan_dir(tmp_path):
    from anvil.middleware import make_guard

    plan = PlanAgent(plan_dir=tmp_path / "plan", cwd=str(tmp_path))
    g = make_guard(set(plan.allowed_tools), plan.resolved_writable_dirs())
    req = _FakeRequest("write", {"path": str(tmp_path / "plan" / "a.md")})
    assert g.wrap_tool_call(req, lambda r: "EXEC") == "EXEC"


def test_guard_denies_write_outside_plan_dir(tmp_path):
    from anvil.middleware import make_guard

    plan = PlanAgent(plan_dir=tmp_path / "plan", cwd=str(tmp_path))
    g = make_guard(set(plan.allowed_tools), plan.resolved_writable_dirs())
    req = _FakeRequest("write", {"path": str(tmp_path / "src.py")})
    result = g.wrap_tool_call(req, lambda r: "EXEC")
    assert result != "EXEC"
    assert "Blocked by security policy" in result.content


def test_guard_denies_bash_in_plan_mode(tmp_path):
    from anvil.middleware import make_guard

    plan = PlanAgent(plan_dir=tmp_path / "plan", cwd=str(tmp_path))
    g = make_guard(set(plan.allowed_tools), plan.resolved_writable_dirs())
    req = _FakeRequest("bash", {"command": "ls"})
    result = g.wrap_tool_call(req, lambda r: "EXEC")
    assert result != "EXEC"


def test_guard_tool_exception_becomes_message():
    """工具抛 ValueError 时应返回 ToolMessage，而不是让整轮崩掉。"""
    from anvil.middleware import make_guard

    g = make_guard(None)

    def boom(_request):
        raise ValueError("文件不存在: x.py")

    raw = _FakeRequest("read", {"path": "x.py"})
    raw.tool_call["id"] = "call-9"
    result = g.wrap_tool_call(raw, boom)
    assert "文件不存在" in result.content
    assert result.tool_call_id == "call-9"


def test_guard_unexpected_exception_keeps_type_name():
    from anvil.middleware import make_guard

    g = make_guard(None)

    def boom(_request):
        raise RuntimeError("内部炸了")

    result = g.wrap_tool_call(_FakeRequest("read", {"path": "x"}), boom)
    assert "RuntimeError" in result.content


# ---------------------------------------------------------------- 注入时机
#
# 契约（当前实现）:
#
#   **只在模式真正切换时注入一条**, 由 MessageService.set_mode() 准备、
#   下一次 send() 拼进消息并落盘。
#
# 被推翻的旧契约与中间件方案都记录在 anvil/middleware/reminder.py 的
# 模块说明里。下面测的是新契约。


def test_reminder_kind_classification():
    assert reminder_kind(build_plan_reminder("/tmp/plan")) == "plan"
    assert reminder_kind(build_build_reminder()) == "build"
    assert reminder_kind("普通消息") is None
    assert reminder_kind(None) is None


def test_set_mode_records_a_pending_reminder():
    """切换模式时准备好一条提示, 等下一次 send 落盘。"""
    from anvil.api.messages import MessageService

    src = inspect.getsource(MessageService.set_mode)
    assert "_pending_reminder[thread_id] = reminder" in src, (
        "set_mode 必须把提示记下来, 交给下一次 send"
    )


def test_repeated_switch_to_same_mode_does_nothing():
    """重复点同一个模式不该往上下文里塞重复声明。

    这是"只在切换时注入"最容易漏掉的分支: 用户点了两次 plan,
    第二次 prev_mode == mode, 不该再准备提示。
    """
    from anvil.api.messages import MessageService
    src = inspect.getsource(MessageService.set_mode)
    assert "if mode != prev_mode:" in src.replace("'", '"'), (
        "set_mode 必须判断模式是否真的变了"
    )


def test_send_consumes_the_pending_reminder_once():
    """取走即删 —— 第二次提问不再重复注入。"""
    from anvil.api.messages import MessageService

    src = inspect.getsource(MessageService.send)
    # pop 而不是 get: pop 会删掉, 保证只注入一次
    assert "_pending_reminder.pop(" in src, "必须用 pop 取走, 否则会重复注入"


def test_reminder_is_not_injected_by_with_reminder():
    """``with_reminder`` 不再负责注入 —— 它看不到历史, 判断不了是否重复。"""
    agent = BuildAgent()
    data = {"messages": [{"role": "user", "content": "hi"}]}
    assert agent.with_reminder(data) == data


def test_middleware_does_not_inject_reminders():
    """模式提示不走中间件。

    中间件每次模型调用都跑一遍, 一次提问可能十几次 —— 除非落盘否则
    判断不出"这次是不是已经发过了"。
    """
    from anvil.middleware import default_middleware

    names = [type(m).__name__ for m in default_middleware()]
    assert not any("Reminder" in n for n in names)
