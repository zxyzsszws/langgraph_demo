"""旁路问答 (``/btw``) 的测试。

核心契约只有两条, 但每条都容易做错:

1. **btw 不写主会话历史** —— 这是整个功能的**目的**。做错了用户不会
   看到报错, 只会发现主会话莫名其妙多了一堆无关对话。
2. **btw 没有任何工具** —— 做错了模型会去读文件、跑命令, 而用户只是
   想随口问一句。

第 3 条是"别忘了"型的: btw 自己的历史要能读回来, 否则弹窗重新打开
就空了。

这里分三层:

- :class:`TestBtwAgent` —— agent 形状 (无工具、无模式提示)
- :class:`TestThreadId` —— 派生线程 ID 的格式
- :class:`TestBtwApi` —— HTTP 端到端 (历史隔离、清空、404)
"""

from __future__ import annotations

import json

import pytest

from anvil.agents import BtwAgent
from anvil.agents.btw import btw_thread_id


def arun(coro):
    """跑协程 —— 项目没装 pytest-asyncio, 与其它测试保持一致。"""
    import asyncio

    return asyncio.run(coro)


@pytest.fixture()
def client(tmp_path):
    """独立的 app + 独立的库, 与其它 API 测试同样做法。"""
    from anvil.api import ApiService
    from anvil.server.app import create_app
    from anvil.store.db import SessionStore
    from fastapi.testclient import TestClient

    store = SessionStore.open(tmp_path / "sessions.db")
    svc = ApiService(store=store, cwd=str(tmp_path))
    with TestClient(create_app(svc)) as c:
        yield c
    svc.close()


# ---------------------------------------------------------------- agent 形状
class TestBtwAgent:
    def test_has_no_tools(self):
        """一个工具都不给 —— 空**元组**, 不是 None。

        护栏把空集合解释为「全部拒绝」, 而 ``None`` 在历史实现里曾表示
        「不限制」。这里是 fail-closed 的唯一防线。
        """
        agent = BtwAgent()
        assert agent.allowed_tools == ()
        assert isinstance(agent.allowed_tools, tuple)

    def test_profile_name(self):
        assert BtwAgent().profile_name == "btw"

    def test_does_not_send_mode_reminder(self):
        """不发模式提示, 但**发自己的**提示。

        模式提示描述"当前模式允许做什么", btw 只有一种状态。发一条
        "你在 Build 模式"是噪音 —— 用户不在那个模式里。
        """
        agent = BtwAgent()
        assert agent.reminder_builder is None
        assert "Plan mode" not in (agent.reminder() or "")
        assert "Build mode" not in (agent.reminder() or "")

    def test_reminder_tells_model_there_are_no_tools(self):
        """这是取代"改 system prompt"的机制 —— 必须说清两件事。

        - **能力**: no tools are available（陈述事实）
        - **意图**: do not attempt to call（要求行为）

        只给前者, 模型会礼貌地问用户要不要读文件; 只给后者, 模型会不
        知道自己为什么被拒。
        """
        note = BtwAgent().reminder()
        assert note is not None
        assert "No tools are available" in note
        assert "Do not attempt" in note

    def test_reminder_is_wrapped_like_mode_reminder(self):
        """必须用同一个包裹格式, 否则 history() 过滤不掉它。

        ``_convert`` 用 :func:`is_reminder` 判断是否跳过 —— 格式不一致
        的话, 用户会在 btw 面板里看到那段内部提示。
        """
        from anvil.middleware.reminder import is_reminder

        note = BtwAgent().reminder()
        assert note.startswith("<system-reminder>")
        assert note.endswith("</system-reminder>")
        assert is_reminder(note)

    # ---- 以下四条是**被推翻**的旧设计, 保留断言以示对照 ----
    #
    # 旧做法: btw 换掉 preamble、关掉 AGENTS.md/技能、system prompt 里
    # 整段去掉 <tools>/<rules>。
    #
    # 推翻理由: 改动 system prompt 就是另起一条缓存链。实测 btw 第一轮
    # ``cached_tokens: 0`` —— 主会话刚建立的 2304 tokens 缓存前缀完全用
    # 不上。改成"prompt 一字不改 + 一条 reminder"后, 同一场景
    # ``cached_tokens: 2304``。
    #
    # 而且那种改法会蔓延: build_sections 多一个开关、BaseAgent 多两个
    # 类属性, 之后每个新 agent 都得想一遍要不要关掉它们。
    def test_system_prompt_is_identical_to_build(self):
        """**核心契约**: btw 的 system prompt 与 build 逐字节相同。

        这既是缓存命中率的前提, 也让"系统提示恒定"这条硬约束可审计 ——
        不需要检查每个 agent 有没有偷偷改 prompt。
        """
        from anvil.agents import BuildAgent

        assert BtwAgent().build_prompt().text == BuildAgent().build_prompt().text

    def test_system_prompt_still_has_tool_sections(self):
        """``<tools>``/``<rules>`` 保留原样（对照上面被推翻的旧设计）。"""
        sections = BtwAgent().build_prompt().sections
        assert "tools" in sections
        assert "rules" in sections
        assert "no_tools" not in sections

    def test_keeps_default_preamble(self):
        """preamble 不改 —— 它说"你通过读写文件、执行命令来帮助用户"。

        这句对 btw 确实不完全准确, 但"没有工具"由 reminder 说明。为了
        一句话的精确度去牺牲整段缓存前缀不值得。
        """
        from anvil.context import PREAMBLE

        assert BtwAgent().build_prompt().sections["preamble"] == PREAMBLE

    def test_loads_context_and_skills_like_build(self):
        """AGENTS.md / 技能段照常加载 —— 与主会话完全一致。

        它们的 token 成本已经付过一次（主会话），btw 复用同一前缀等于免费。
        反过来说, 关掉它们会让前缀不同, 那才是真花钱。
        """
        from anvil.agents import BuildAgent

        btw, build = BtwAgent(), BuildAgent()
        assert btw.load_context == build.load_context is True
        assert btw.load_skills == build.load_skills is True

    def test_api_tools_stay_bound(self):
        """``api_tools`` 仍然是全量。

        权限由护栏拦, 不由"不绑工具"实现 —— 不绑会让 tools 声明变化,
        那是 prompt cache 前缀的一部分 (见 prompt-cache.md)。
        """
        from anvil.agents import BuildAgent

        assert len(BtwAgent().api_tools) == len(BuildAgent().api_tools)


# ---------------------------------------------------------------- 线程 ID
class TestThreadId:
    def test_appends_hash_suffix(self):
        assert btw_thread_id("20261030-9a6b") == "20261030-9a6b#btw"

    def test_empty_thread_still_works(self):
        """没有主会话时也能问一句 —— CLI 里可能没有会话概念。"""
        assert btw_thread_id("") == "btw"
        assert btw_thread_id(None) == "btw"

    def test_is_not_a_valid_session_id(self):
        """``#`` 不是合法会话 ID 字符, 一眼能看出这是派生的子线程。

        用 ``-btw`` 后缀会让它看起来像另一个普通会话。
        """
        tid = btw_thread_id("20261030-9a6b")
        assert "#" in tid
        assert not tid.replace("#btw", "").endswith("-btw")

    def test_distinct_from_main(self):
        """必须与主会话不同 —— 否则就是写同一个 checkpoint。"""
        main = "20261030-9a6b"
        assert btw_thread_id(main) != main


# ---------------------------------------------------------------- HTTP 端到端
class TestBtwApi:
    def test_unknown_session_is_404(self, client):
        r = client.post("/api/sessions/nope/btw", json={"content": "hi"})
        assert r.status_code == 404

    def test_empty_content_is_400(self, client, make_session):
        tid = make_session(client)
        r = client.post(f"/api/sessions/{tid}/btw", json={"content": "   "})
        assert r.status_code == 400

    def test_history_starts_empty(self, client, make_session):
        """新会话的 btw 历史是空的 —— 不影响主会话。"""
        tid = make_session(client)
        r = client.get(f"/api/sessions/{tid}/btw")
        assert r.status_code == 200
        assert r.json()["messages"] == []

    def test_history_shape_matches_main_history(self, client, make_session):
        """btw 历史的字段形状要和主历史一致, 前端才能复用渲染组件。"""
        tid = make_session(client)
        r = client.get(f"/api/sessions/{tid}/btw")
        body = r.json()
        assert "messages" in body
        assert isinstance(body["messages"], list)

    def test_clear_is_idempotent(self, client, make_session):
        """清空一个本来就空的 btw 线程不该报错。"""
        tid = make_session(client)
        r = client.delete(f"/api/sessions/{tid}/btw")
        assert r.status_code == 200
        assert r.json()["cleared"] is False
        # 再删一次也一样
        assert client.delete(f"/api/sessions/{tid}/btw").status_code == 200

    def test_clear_purges_a_real_thread(self, tmp_path, make_session):
        """端到端: 往 ``#btw`` 线程写一条, 清空后必须读不回来。

        不用真实模型 —— 直接调 checkpointer 写一条, 然后走 HTTP 删除。
        这测的正是原来那个 bug: 清空只清内存, 刷新又回来。
        """
        from anvil.api import ApiService
        from anvil.server.app import create_app
        from anvil.store.db import SessionStore
        from fastapi.testclient import TestClient

        store = SessionStore.open(tmp_path / "sessions.db")
        svc = ApiService(store=store, cwd=str(tmp_path))
        try:
            with TestClient(create_app(svc)) as c:
                tid = make_session(c)
                btw_tid = f"{tid}#btw"

                # 直接写 checkpoint, 绕开模型
                arun(
                    _seed_btw(store, btw_tid)
                )

                # 确认写进去了
                before = c.get(f"/api/sessions/{tid}/btw").json()["messages"]
                assert len(before) == 2, before

                # 清空
                body = c.delete(f"/api/sessions/{tid}/btw").json()
                assert body["cleared"] is True

                # 关键断言: 读不回来
                after = c.get(f"/api/sessions/{tid}/btw").json()["messages"]
                assert after == []
        finally:
            svc.close()

    def test_clear_empty_thread_reports_false(self, client, make_session):
        """空线程删不到东西 —— returned False, 但不报错。"""
        tid = make_session(client)
        body = client.delete(f"/api/sessions/{tid}/btw").json()
        assert body["cleared"] is False
        assert body["btw_thread_id"] == f"{tid}#btw"

    def test_purge_helper_targets_checkpoint_tables(self):
        """三个表都要删: writes / checkpoints / checkpoint_blobs。

        漏任何一张都会留下残片。``writes`` 存的是每步的 pending writes,
        单删 ``checkpoints`` 后 LangGraph 仍可能读到写入链。
        """
        import inspect

        from anvil.api.messages import MessageService

        src = inspect.getsource(MessageService._purge_btw_checkpoints)
        for table in ("writes", "checkpoints", "checkpoint_blobs"):
            assert table in src
        assert "commit()" in src

    # ---- 历史裁剪 ----
    #
    # 实测的坑: ``#btw`` 线程的 checkpoint 里含主会话历史 (首轮为了
    # "能接着主对话说话"拼进去的)。``btw_history()`` 原样返回, 于是
    # "刷新后再打开 btw, 主对话内容全跑到侧边栏里了" —— 而首次打开
    # 是对的 (流式路径只 append 新内容)。
    def test_btw_history_excludes_main_history(self, seeded_btw_session):
        """btw 面板只显示 btw 自己的问答。"""
        from anvil.api import ApiService
        from anvil.store.db import SessionStore

        store, svc, tid = seeded_btw_session
        hist = arun(svc.messages.btw_history(tid))
        bodies = [m.to_dict()["content"] for m in hist]

        # 主会话那条秘密不能出现在 btw 面板里
        assert not any("BANANA42" in b for b in bodies), bodies
        # btw 自己的问题要在
        assert any("secret" in b.lower() for b in bodies), bodies

    def test_btw_thread_still_contains_main_history(self, seeded_btw_session):
        """裁剪只发生在**读历史时** —— 模型上下文不受影响。

        这是关键: 裁剪如果在写入时做, 模型就看不到主对话了。
        """
        store, svc, tid = seeded_btw_session
        raw = arun(svc.messages._raw_unchecked(f"{tid}#btw"))
        joined = " ".join(str(getattr(m, "content", "")) for m in raw)
        assert "BANANA42" in joined

    def test_reminder_appears_exactly_once(self, seeded_btw_session):
        """reminder 是裁剪的分界点, 必须只出现一次。"""
        store, svc, tid = seeded_btw_session
        raw = arun(svc.messages._raw_unchecked(f"{tid}#btw"))
        notes = [
            m for m in raw
            if type(m).__name__ == "HumanMessage"
            and "<system-reminder>" in str(getattr(m, "content", ""))
        ]
        assert len(notes) == 1

    def test_second_turn_does_not_resplice(self, seeded_btw_session):
        """第二轮不再把主历史拼进来。

        判据用**主历史里那条 HumanMessage 的出现次数**, 不是 "BANANA42"
        出现次数 —— 后者模型会在回答里复述, 数它会误判。也不是消息条数,
        那取决于 stub 模型产不产生回答。

        主历史那条消息的原文是唯一的、模型不会逐字复述的。
        """
        store, svc, tid = seeded_btw_session
        marker = "My secret is BANANA42. Just acknowledge briefly."
        arun(_drain(svc.messages.btw(tid, "And what about the number?")))
        raw = arun(svc.messages._raw_unchecked(f"{tid}#btw"))
        joined = " ".join(str(getattr(m, "content", "")) for m in raw)
        assert joined.count(marker) == 1, "主历史被重复拼接了"

    def test_reminder_not_reinjected_on_second_turn(self, seeded_btw_session):
        """reminder 全程只出现一次。"""
        store, svc, tid = seeded_btw_session
        arun(_drain(svc.messages.btw(tid, "And the number?")))
        raw = arun(svc.messages._raw_unchecked(f"{tid}#btw"))
        n = sum(
            1 for m in raw
            if "<system-reminder>" in str(getattr(m, "content", ""))
        )
        assert n == 1

    # ---- 级联删除 ----
    #
    # 实测的漏洞: 删掉全部会话之后, 库里还留着 8 个 ``#btw`` 线程共 80 个
    # checkpoint。会话列表看不到它们, ``/btw`` 也访问不到 (接口先校验主
    # 会话存在), 于是没有任何入口能清理 —— 只能一直占着磁盘。
    def test_deleting_session_cascades_to_btw(self, tmp_path):
        """删主会话时必须连 ``#btw`` 一起删。"""
        from anvil.api import ApiService
        from anvil.store.db import SessionStore

        store = SessionStore.open(tmp_path / "s.db")
        svc = ApiService(store=store, cwd=str(tmp_path))
        try:
            tid = "20261030-casc"
            arun(_seed_btw(store, f"{tid}#btw"))
            arun(_seed_btw(store, tid))

            assert arun(_count_rows(store, f"{tid}#btw")) > 0

            svc.sessions.delete_session(tid)

            # 两个线程都该清空
            assert arun(_count_rows(store, tid)) == 0
            assert arun(_count_rows(store, f"{tid}#btw")) == 0
        finally:
            svc.close()

    def test_purge_orphan_btw(self, tmp_path):
        """清理找不到主会话的 ``#btw`` 线程。"""
        from anvil.api import ApiService
        from anvil.store.db import SessionStore

        store = SessionStore.open(tmp_path / "s.db")
        svc = ApiService(store=store, cwd=str(tmp_path))
        try:
            # 一个有主会话, 一个没有
            arun(_seed_btw(store, "alive#btw"))
            svc.sessions.store.create(
                thread_id="alive", cwd=str(tmp_path), workspace_id="ws-x"
            )
            arun(_seed_btw(store, "dead#btw"))

            removed = svc.purge_orphan_btw()
            assert removed == 1

            # 活着的那条不能被动
            assert arun(_count_rows(store, "alive#btw")) > 0
            assert arun(_count_rows(store, "dead#btw")) == 0
        finally:
            svc.close()

    def test_prefix_match_is_not_greedy(self, tmp_path):
        """``abc`` 删掉时不能误伤 ``abcd#btw``。

        这就是为什么用完整后缀 ``'<id>#btw'`` 而不是 ``'<id>%'``。
        """
        from anvil.api import ApiService
        from anvil.store.db import SessionStore

        store = SessionStore.open(tmp_path / "s.db")
        svc = ApiService(store=store, cwd=str(tmp_path))
        try:
            arun(_seed_btw(store, "abc#btw"))
            arun(_seed_btw(store, "abcd#btw"))

            svc.sessions.delete_session("abc")

            assert arun(_count_rows(store, "abc#btw")) == 0
            assert arun(_count_rows(store, "abcd#btw")) > 0, "误伤了 abcd"
        finally:
            svc.close()

    def test_clear_evicts_cache_first(self):
        """先 evict 再删库 —— 反了会让缓存里的旧图复活。"""
        import inspect

        from anvil.api.messages import MessageService

        src = inspect.getsource(MessageService.clear_btw)
        assert src.index("evict") < src.index("_purge_btw_checkpoints")

    def test_clear_reports_thread_ids(self, client, make_session):
        tid = make_session(client)
        body = client.delete(f"/api/sessions/{tid}/btw").json()
        assert body["thread_id"] == tid
        assert body["btw_thread_id"] == f"{tid}#btw"

    def test_clear_unknown_session_is_404(self, client):
        assert client.delete("/api/sessions/nope/btw").status_code == 404


# ---------------------------------------------------------------- 存储隔离
class TestBtwContext:
    """btw 首轮会带上主会话的历史 —— 这样它能接着主对话说话。

    **这是被推翻的旧设计**: 第一版让它从空白开始 (理由是"题外话不依赖
    主对话")。推翻理由: 用户要的恰恰是"顺带问一句主对话里的东西",
    而看不见主对话时它会答"我不知道我们在聊什么" —— 那不是顺带问,
    那是另起一个对话。

    只拼**首轮**。拼进来之后 ``#btw`` 线程自己就有完整历史了, 每轮重拼
    会让上下文指数增长。
    """

    def _service(self):
        from anvil.api.service import ApiService

        return ApiService()

    def test_helper_exists_and_shapes_as_dicts(self):
        """必须转成 dict —— 与 ``send()`` 构造的 ``new_messages`` 同形。

        混用 dict 和 LangChain 消息对象时, 序列化行为依赖版本。
        """
        import inspect

        from anvil.api.messages import MessageService

        src = inspect.getsource(MessageService._btw_context)
        assert '"role": "user"' in src
        assert '"role": "assistant"' in src

    def test_skips_system_messages(self):
        """主会话的 system 消息不进 btw。

        btw 有自己的 system prompt, 混进来会出现两份身份说明 ——
        模型可能照着旧的那份回答。system 只出现在开头, 丢掉它不影响
        后续前缀的连续性(实测命中率不变)。
        """
        import inspect

        from anvil.api.messages import MessageService

        src = inspect.getsource(MessageService._btw_context)
        assert 'SystemMessage' in src

    def test_tool_calls_are_preserved_not_flattened(self):
        """工具交互必须**原样保留**, 不能压平成纯对话。

        这是 prompt cache 的关键。provider 按 ``tools -> system ->
        messages`` 的 token 序列逐块匹配, 这里只要改动任何一条消息的
        角色、内容或顺序, 从那一条起后面全部对不上。

        曾经把工具交互压平成 ``user: "[read result] ..."`` —— 看起来更
        干净, 但真实会话下命中率从 95% 掉到 19%, 而且如果同时给 btw
        传了相同的 tools, 前缀在 tools 段命中、messages 段立刻分叉,
        反而比完全不带 tools 更差。

        这里用**行为**验证, 不看源码文本 —— 源码断言之类的东西改个
        注释就会误报, 而且测不出真实形状。
        """
        import pathlib as _p
        import tempfile

        from anvil.api import ApiService
        from anvil.store.db import SessionStore

        with tempfile.TemporaryDirectory() as d:
            store = SessionStore.open(_p.Path(d) / "s.db")
            svc = ApiService(store=store, cwd=d)
            try:
                tid = "test-main-flat"
                arun(_seed_with_tool(store, tid))

                ctx = arun(svc.messages._btw_context(tid))
                roles = [c["role"] for c in ctx]
                assert roles == ["user", "assistant", "tool"], roles

                tool_msg = ctx[2]
                assert tool_msg["tool_call_id"] == "c1"
                assert tool_msg["name"] == "bash"
                assert tool_msg["content"] == "a.txt" + chr(10) + "b.txt", (
                    "工具结果被改写了: %r" % tool_msg["content"]
                )

                ai_msg = ctx[1]
                calls = ai_msg["tool_calls"]
                assert len(calls) == 1
                assert calls[0]["id"] == "c1"
                assert calls[0]["type"] == "function"
                assert calls[0]["function"]["name"] == "bash"
                # arguments 必须是 JSON 字符串, 与 OpenAI wire format 一致
                assert isinstance(calls[0]["function"]["arguments"], str)
                assert json.loads(calls[0]["function"]["arguments"]) == {}
            finally:
                svc.close()

    def test_context_only_on_first_turn(self):
        """靠 ``fresh`` 开关控制 —— 不是每轮都拼。"""
        import inspect

        from anvil.api.messages import MessageService

        src = inspect.getsource(MessageService.btw)
        # 主历史只在 fresh 分支里取
        assert 'if fresh:' in src
        assert src.index('_btw_context(thread_id)') > src.index('if fresh:')

    def test_reminder_comes_after_main_history(self):
        """reminder 在主历史**之后**、问题**之前**。

        放最前面的话, 模型读完一大段主对话后早就忘了这条约束。
        放最后作为紧邻问题的说明, 才是它真正会照着做的位置。
        """
        import inspect

        from anvil.api.messages import MessageService

        src = inspect.getsource(MessageService.btw)
        ctx = src.index('messages.extend(await self._btw_context(thread_id))')
        note = src.index('messages.append({"role": "user", "content": note})')
        ask = src.index('messages.append({"role": "user", "content": content})')
        assert ctx < note < ask

    def test_reads_back_main_conversation(self):
        """端到端离线版: 往主会话写一条, 取回来必须带上。

        不用真实模型 —— 直接调 checkpointer 写, 然后调 ``_btw_context``。
        这测的是"能不能看见主对话"这个契约本身。
        """
        import asyncio
        import pathlib as _p
        import tempfile

        from anvil.api import ApiService
        from anvil.store.db import SessionStore

        with tempfile.TemporaryDirectory() as d:
            store = SessionStore.open(_p.Path(d) / "s.db")
            svc = ApiService(store=store, cwd=d)
            try:
                tid = "test-main-1"
                arun(_seed_main(store, tid, "My code is BANANA42", "OK"))

                ctx = arun(svc.messages._btw_context(tid))
                assert len(ctx) == 2, ctx
                assert ctx[0] == {"role": "user", "content": "My code is BANANA42"}
                assert ctx[1] == {"role": "assistant", "content": "OK"}
            finally:
                svc.close()

    def test_tool_results_keep_their_wire_shape(self):
        """工具消息原样保留: 角色 tool + tool_call_id + name。

        这是缓存命中的前提。压平成 user 文本会让从那条起的前缀全部失效。
        """
        import pathlib as _p
        import tempfile

        from anvil.api import ApiService
        from anvil.store.db import SessionStore

        with tempfile.TemporaryDirectory() as d:
            store = SessionStore.open(_p.Path(d) / "s.db")
            svc = ApiService(store=store, cwd=d)
            try:
                tid = "test-main-2"
                arun(_seed_with_tool(store, tid))

                ctx = arun(svc.messages._btw_context(tid))
                tool_msgs = [c for c in ctx if c["role"] == "tool"]
                assert tool_msgs, f'工具消息丢了: {ctx}'
                for m in tool_msgs:
                    assert m["tool_call_id"], '缺 tool_call_id'
                    assert "name" in m
                    # 不该被塞进 "[bash result]" 这样的包装
                    assert not m["content"].startswith("[")

                # AI 的 tool_calls 也必须还在
                with_calls = [c for c in ctx if c.get("tool_calls")]
                assert with_calls, 'AI 的 tool_calls 丢了'
                call = with_calls[0]["tool_calls"][0]
                assert call["type"] == "function"
                assert call["function"]["name"]
                # arguments 必须是 JSON 字符串, 与 OpenAI wire format 一致
                import json as _j

                assert isinstance(call["function"]["arguments"], str)
                _j.loads(call["function"]["arguments"])  # 可解析
            finally:
                svc.close()

    def test_message_count_matches_main_history(self):
        """条数必须与主历史一致 —— 少一条就说明有消息被改写或丢弃。

        这是一个便宜的整体不变量: 压平、过滤、"跳过空气泡"之类的改动
        都会让条数对不上, 而条数一变前缀必然分叉。
        """
        import pathlib as _p
        import tempfile

        from anvil.api import ApiService
        from anvil.store.db import SessionStore

        with tempfile.TemporaryDirectory() as d:
            store = SessionStore.open(_p.Path(d) / "s.db")
            svc = ApiService(store=store, cwd=d)
            try:
                tid = "test-main-3"
                arun(_seed_with_tool(store, tid))

                raw = arun(svc.messages.raw_history(tid))
                ctx = arun(svc.messages._btw_context(tid))
                # 唯一允许的删减是 SystemMessage
                system = [m for m in raw if type(m).__name__ == "SystemMessage"]
                assert len(ctx) == len(raw) - len(system), (
                    f"主历史 {len(raw)} 条, btw {len(ctx)} 条, "
                    f"system {len(system)} 条"
                )
            finally:
                svc.close()

    def test_empty_main_session_is_harmless(self):
        """主会话为空时返回空列表, 不抛错。"""
        svc = self._service()
        assert arun(svc.messages._btw_context("never-existed")) == []


class TestReminderInjection:
    """提示只在该线程**刚建起来**时注入一次。

    重复注入的代价: 这段文字 40 tokens, 一段 btw 会话里模型被调用 2-4
    次 —— 每轮都塞就是白花。而它描述的是不变的前提（这里没有工具）,
    不是可变的状态（"你现在处于 X 模式"）。

    但完全不注入也不行: 模型多轮之后会忘掉自己没工具, 重新开始尝试。

    所以是"开头一次", 边界由 checkpointer 的真实状态判定 —— 用进程内
    标记在服务重启后会重复注入。
    """

    def _service(self):
        from anvil.api.service import ApiService

        return ApiService()

    def test_fresh_thread_reports_true(self):
        svc = self._service()
        assert arun(svc.messages._btw_is_fresh("never-used#btw")) is True

    def test_uses_checkpointer_not_memory(self):
        """必须问存储层 —— 内存标记在重启后就丢了。"""
        import inspect

        from anvil.api.messages import MessageService

        src = inspect.getsource(MessageService._btw_is_fresh)
        assert "_raw_unchecked" in src
        assert "_pending_reminder" not in src

    def test_checks_before_building_payload(self):
        """判断必须发生在调用模型**之前** —— 否则第一轮永远不含提示。"""
        import inspect

        from anvil.api.messages import MessageService

        src = inspect.getsource(MessageService.btw)
        assert src.index("_btw_is_fresh") < src.index("graph.astream")

    def test_history_filters_it_out(self):
        """提示是实现细节, 不该出现在面板里。

        靠 :func:`_wrap` 的统一格式 + ``_convert`` 里的 ``is_reminder``
        跳过实现。任一处不一致, 用户就会看到内部提示。
        """
        from anvil.middleware.reminder import is_reminder

        assert is_reminder(BtwAgent().reminder())


class TestBtwStorageIsolation:
    """直接对 service 层断言, 不经过 HTTP —— 这一层是"不污染主会话"的实现。"""

    def _service(self):
        from anvil.api.service import ApiService

        return ApiService()

    def test_btw_thread_is_not_a_registered_session(self):
        """``#btw`` 不该出现在会话表里 —— 它不是会话。"""
        svc = self._service()
        assert not svc.sessions.exists("20261030-9a6b#btw")

    def test_history_helper_skips_session_check(self):
        """``btw_history`` 必须走不校验会话的读法。

        否则 ``#btw`` 会被"会话不存在"挡住, 弹窗永远显示空。
        """
        import inspect

        from anvil.api.messages import MessageService

        src = inspect.getsource(MessageService.btw_history)
        assert "_history_unchecked" in src

    def test_runner_btw_does_not_use_cache(self):
        """btw 的一次性实例不该进 ``_cache``。

        缓存键是 ``(thread_id, mode, model, workspace_id)``, btw 用独立的
        线程 ID, 缓存下来只会占内存 —— 而且它的 checkpoint 线程只有一次
        生命。
        """
        import inspect

        from anvil.api.runner import AgentRunner

        src = inspect.getsource(AgentRunner.btw)
        assert "_cache" not in src

    def test_runner_btw_does_not_inject_compaction(self):
        """摘要描述的是主会话, 塞进题外话里会让模型混进主任务的上下文。"""
        import inspect

        from anvil.api.runner import AgentRunner

        src = inspect.getsource(AgentRunner.btw)
        assert "checkpoint=None" in src

    def test_send_message_busy_check_is_not_applied_to_btw(self):
        """btw 写的是另一个 checkpoint 线程, 主会话跑着也不该拦。

        用户就是想趁 agent 干活时问一句题外话。
        """
        import inspect

        from anvil.api.messages import MessageService

        src = inspect.getsource(MessageService.btw)
        assert "is_running" not in src
        assert "lock(thread_id)" not in src


class TestBtwWorkspaceCwd:
    """btw 的工具根目录必须跟主会话一致。

    曾经的 bug
    ==========

    ``AgentRunner.btw()`` 里写的是 ``cwd=self.cwd`` —— 进程的当前
    目录, 而不是主会话绑定的 workspace。

    现象: 主会话建在 WPS workspace 下, 一切正常; 一执行 ``/btw``,
    btw 里的工具根目录变成启动 anvil 的那个目录 (langgraph_demo)。

    为什么难发现: 两个面板长得一模一样, 都是 ``BtwAgent``, 唯一的
    区别就是 cwd。模型于是"能看见"另一个目录的文件, 而用户问的是
    "刚才那个目录里的东西" —— 问的和答的不是同一个世界。
    """

    def _runner(self, tmp_path, process_cwd: str):
        import os

        from anvil.api.runner import AgentRunner
        from anvil.config import Settings
        from anvil.store import SessionStore

        home = tmp_path / "home"
        home.mkdir()
        os.environ["ANVIL_HOME"] = str(home)
        store = SessionStore.open(str(home / "sessions.db"))
        runner = AgentRunner(store=store, settings=Settings(), cwd=process_cwd)
        # 记下来, 测完必须关。
        #
        # 不关的话**解释器退出会卡住** —— 异步 saver 的连接线程是非
        # daemon 的, pytest 跑完所有用例后进程不退出, 整个测试文件
        # 挂在 200s 超时上, 而不是某条用例失败。
        #
        # 症状极具迷惑性: 日志里明明写着 "57 passed", 但进程不退。
        # 其它测试文件用 ``svc.close()`` 关, 这里直接开 store, 得一并关。
        self._stores.append(store)
        return store, runner

    def setup_method(self):
        self._stores = []

    def teardown_method(self):
        for store in self._stores:
            try:
                store.close()
            except Exception:  # noqa: BLE001 - 清理失败不该掩盖用例结果
                pass
        self._stores = []

    def test_btw_uses_the_session_workspace_cwd(self, tmp_path):
        """btw 的 cwd = 主会话绑定 workspace 的 path。"""
        import os

        store, runner = self._runner(tmp_path, process_cwd=str(tmp_path / "process"))
        wps_dir = tmp_path / "wps"
        wps_dir.mkdir()
        ws = store.create_workspace(path=str(wps_dir), name="WPS")
        sid = store.create(workspace_id=ws.workspace_id, cwd=ws.path)

        agent, _graph = arun(runner.btw(sid.thread_id, None, ws.workspace_id))
        assert agent.cwd == str(tmp_path / "wps")

    def test_btw_cwd_matches_main_session_cwd(self, tmp_path):
        """主会话和 btw 必须指向同一个目录。"""
        store, runner = self._runner(tmp_path, process_cwd=str(tmp_path / "process"))
        wps_dir = tmp_path / "wps"
        wps_dir.mkdir()
        ws = store.create_workspace(path=str(wps_dir), name="WPS")
        sid = store.create(workspace_id=ws.workspace_id, cwd=ws.path)

        main_agent, _ = arun(runner.get(sid.thread_id, "build", None, ws.workspace_id))
        btw_agent, _ = arun(runner.btw(sid.thread_id, None, ws.workspace_id))
        assert main_agent.cwd == btw_agent.cwd

    def test_btw_without_workspace_falls_back_to_process_cwd(self, tmp_path):
        """没有 workspace 的会话退回进程 cwd —— 跟主会话同一套规则。"""
        store, runner = self._runner(tmp_path, process_cwd=str(tmp_path / "process"))
        sid = store.create(cwd=str(tmp_path / "process"))

        main_agent, _ = arun(runner.get(sid.thread_id, "build", None, ""))
        btw_agent, _ = arun(runner.btw(sid.thread_id, None, ""))
        assert main_agent.cwd == btw_agent.cwd == str(tmp_path / "process")

    def test_btw_with_deleted_workspace_falls_back(self, tmp_path):
        """绑着但已删除的 workspace: 退回默认, 不让会话失效。"""
        store, runner = self._runner(tmp_path, process_cwd=str(tmp_path / "process"))
        wps_dir = tmp_path / "wps"
        wps_dir.mkdir()
        ws = store.create_workspace(path=str(wps_dir), name="WPS")
        sid = store.create(workspace_id=ws.workspace_id, cwd=ws.path)
        store.delete_workspace(ws.workspace_id)

        main_agent, _ = arun(runner.get(sid.thread_id, "build", None, ws.workspace_id))
        btw_agent, _ = arun(runner.btw(sid.thread_id, None, ws.workspace_id))
        assert main_agent.cwd == btw_agent.cwd == str(tmp_path / "process")

    def test_message_service_passes_workspace_id(self):
        """静态守卫: ``MessageService.btw`` 必须把 workspace 传下去。

        光看 ``AgentRunner.btw`` 的实现不够 —— 调用方不传, 参数就是
        默认的空串, 于是又退回进程 cwd。
        """
        import inspect

        from anvil.api.messages import MessageService

        src = inspect.getsource(MessageService.btw)
        assert "workspace_id=info.workspace_id" in src

    def test_runner_btw_does_not_use_process_cwd_directly(self):
        """静态守卫: ``btw()`` 里不能直接用 ``self.cwd``。

        ``self.cwd`` 是进程级默认值, 不是会话的目录。
        """
        import inspect

        from anvil.api.runner import AgentRunner

        src = inspect.getsource(AgentRunner.btw)
        assert "cwd=self.cwd_for(" in src
        assert "cwd=self.cwd," not in src

    def test_btw_system_prompt_cwd_matches_main_session(self, tmp_path):
        """system prompt 里的 ``<cwd>`` 段也必须是 workspace 的路径。

        工具根目录对了还不够 —— prompt 里还有一段告诉模型"你在哪个
        目录"。两处不一致的话, 模型会一边读 A 目录的文件, 一边以为
        自己在 B 目录。
        """
        store, runner = self._runner(tmp_path, process_cwd=str(tmp_path / "process"))
        wps_dir = tmp_path / "wps"
        wps_dir.mkdir()
        ws = store.create_workspace(path=str(wps_dir), name="WPS")
        sid = store.create(workspace_id=ws.workspace_id, cwd=ws.path)

        main_agent, _ = arun(runner.get(sid.thread_id, "build", None, ws.workspace_id))
        btw_agent, _ = arun(runner.btw(sid.thread_id, None, ws.workspace_id))

        main_cwd = main_agent.build_prompt().sections.get("cwd")
        btw_cwd = btw_agent.build_prompt().sections.get("cwd")
        assert main_cwd == btw_cwd
        assert btw_cwd == str(wps_dir).replace("\\", "/")

    def test_btw_tool_scope_resolves_relative_paths_to_workspace(self, tmp_path):
        """实测: btw 的工具能把相对路径解析到 workspace 里。

        这是用户真正看到的现象 —— 不是"cwd 字段对不对", 而是
        "btw 里能不能看到主会话那个目录的文件"。
        """
        from anvil.tools import TOOLS

        store, runner = self._runner(tmp_path, process_cwd=str(tmp_path / "process"))
        wps_dir = tmp_path / "wps"
        wps_dir.mkdir()
        (wps_dir / "marker.txt").write_text("only in wps", encoding="utf-8")
        ws = store.create_workspace(path=str(wps_dir), name="WPS")
        sid = store.create(workspace_id=ws.workspace_id, cwd=ws.path)

        btw_agent, _ = arun(runner.btw(sid.thread_id, None, ws.workspace_id))
        read_tool = next(t for t in TOOLS if t.name == "read")

        with btw_agent.tool_scope():
            out = read_tool.invoke({"path": "marker.txt"})

        assert "only in wps" in str(out)


async def _seed_btw(store, btw_tid):
    """往一个 checkpoint 线程写两条消息 (user + ai)。

    模拟"用户问过一句"的最终状态。直接用 ``aput`` 而不是跑 agent ——
    这里只关心存储, 不关心模型。
    """
    from langchain_core.messages import AIMessage, HumanMessage

    saver = await store.async_checkpointer()
    cfg = {"configurable": {"thread_id": btw_tid, "checkpoint_ns": ""}}
    await saver.aput(
        cfg,
        {
            "v": 1,
            "id": "test-cp-1",
            "ts": "2026-01-01T00:00:00+00:00",
            "channel_values": {
                "messages": [
                    HumanMessage(content="hello"),
                    AIMessage(content="hi"),
                ]
            },
            "channel_versions": {},
            "versions_seen": {},
        },
        {"source": "loop", "step": 0},
        {},
    )


async def _seed_main(store, thread_id, human, ai):
    """往一个主会话线程写一问一答。"""
    from langchain_core.messages import AIMessage, HumanMessage

    saver = await store.async_checkpointer()
    await saver.aput(
        {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
        {
            "v": 1,
            "id": f"cp-{thread_id}",
            "ts": "2026-01-01T00:00:00+00:00",
            "channel_values": {
                "messages": [HumanMessage(content=human), AIMessage(content=ai)]
            },
            "channel_versions": {},
            "versions_seen": {},
        },
        {"source": "loop", "step": 0},
        {},
    )


async def _seed_with_tool(store, thread_id):
    """带一条工具调用和结果的线程。

    ``_btw_context`` 走 ``_raw_unchecked`` 不查会话表, 但 ``raw_history``
    要查。种子函数统一把会话记录也建上, 让两种取法都能用 —— 测试需要
    对比两者的条数。
    """
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    if store.get(thread_id) is None:
        store.create(thread_id=thread_id, title="seed", cwd=".", workspace_id="")

    saver = await store.async_checkpointer()
    await saver.aput(
        {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
        {
            "v": 1,
            "id": f"cp-{thread_id}",
            "ts": "2026-01-01T00:00:00+00:00",
            "channel_values": {
                "messages": [
                    HumanMessage(content="list files"),
                    AIMessage(content="", tool_calls=[{"id": "c1", "name": "bash", "args": {}}]),
                    ToolMessage(content="a.txt" + chr(10) + "b.txt", tool_call_id="c1", name="bash"),
                ]
            },
            "channel_versions": {},
            "versions_seen": {},
        },
        {"source": "loop", "step": 0},
        {},
    )


@pytest.fixture
def seeded_btw_session(tmp_path):
    """一个主会话 + 一条 btw 问答。"""
    from anvil.api import ApiService
    from anvil.store.db import SessionStore

    store = SessionStore.open(tmp_path / "s.db")
    svc = ApiService(store=store, cwd=str(tmp_path))
    tid = "20261030-btw1"
    store.create(thread_id=tid, cwd=str(tmp_path), workspace_id="ws-x")
    arun(_drain(svc.messages.send(tid, "My secret is BANANA42. Just acknowledge briefly.")))
    arun(_drain(svc.messages.btw(tid, "What is my secret?")))
    try:
        yield store, svc, tid
    finally:
        svc.close()


async def _drain(agen):
    """把事件流跑完, 不关心内容。"""
    out = []
    async for ev in agen:
        out.append(ev)
    return out


async def _count_rows(store, thread_id):
    """某个 thread 在 checkpoints 里的行数。"""
    conn = store.conn
    row = conn.execute(
        "SELECT COUNT(*) FROM checkpoints WHERE thread_id = ?", (thread_id,)
    ).fetchone()
    return row[0] if row else 0
