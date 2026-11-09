"""anvil 的 system prompt 不变量测试。

核心不变量: **system prompt 必须逐字节恒定**。

provider 的 prompt cache 按 128-token 块对齐, system prompt 改动任意一段
会导致该段所在块 + 后面所有块级联失效。实测 (见
``anvil/docs/prompt-cache.md``) 切换可用工具集时:

- prompt 随工具变 -> 切换瞬间 cached 掉到 6.4%
- prompt 恒定     -> 切换瞬间 cached 保持 30%, 且不需要额外重建一轮

所以「限制可用工具」必须通过 API 的 ``tools`` 参数 + 中间件拦截实现,
不能靠改 prompt。
"""

from __future__ import annotations

import itertools

import pytest

from anvil.context import (
    STABLE_TOOL_ORDER,
    TOOL_PROMPTS,
    build_rules,
    build_sections,
    build_system_prompt,
    render_sections,
    stable_tool_names,
    unregistered_tool_names,
)
from anvil.tools import TOOLS


TOOL_NAMES = [t.name for t in TOOLS]


# ---------------------------------------------------------------- 恒定性
def test_system_prompt_is_invariant_across_all_tool_subsets():
    """所有工具子集必须产生**逐字节相同**的 system prompt。"""
    baseline = build_system_prompt(TOOLS).text

    for size in range(1, len(TOOL_NAMES) + 1):
        for combo in itertools.combinations(TOOL_NAMES, size):
            subset = [t for t in TOOLS if t.name in combo]
            assert build_system_prompt(subset).text == baseline, (
                f"工具子集 {combo} 改变了 system prompt, 会毁掉 prompt cache 前缀"
            )


def test_system_prompt_default_matches_full_toolset():
    assert build_system_prompt().text == build_system_prompt(TOOLS).text


def test_sections_are_invariant_across_tool_subsets():
    baseline = build_sections(TOOLS)
    subset = build_sections([t for t in TOOLS if t.name in ("read", "bash")])

    assert set(baseline) == set(subset)
    for key in baseline:
        assert baseline[key] == subset[key], f"段 {key} 随工具集变化了"


def test_rules_section_contains_all_tool_guidelines():
    """规则段必须包含每个工具的 guideline, 不按可用性过滤。"""
    rules = build_rules(stable_tool_names())
    rules_text = "\n".join(rules)

    for name, meta in TOOL_PROMPTS.items():
        for guideline in meta.guidelines:
            assert guideline in rules_text, f"规则里缺少 {name} 的 guideline"


# ---------------------------------------------------------------- 顺序固定
def test_stable_tool_order_is_fixed():
    """顺序必须固定 —— 顺序变了等于内容变了, 同样会毁掉缓存。"""
    assert stable_tool_names() == list(STABLE_TOOL_ORDER)


def test_stable_tool_names_independent_of_input_order():
    """打乱传入顺序, 结果不变。"""
    shuffled = list(reversed(TOOLS))
    assert stable_tool_names(shuffled) == stable_tool_names(TOOLS)


def test_stable_tool_names_covers_registered_tools():
    assert set(stable_tool_names()) == set(TOOL_PROMPTS)


def test_unregistered_tools_are_reported():
    """没注册的工具不会出现在 prompt 里, 应该能被检出。"""
    assert unregistered_tool_names(TOOLS) == []


# ---------------------------------------------------------------- 段结构
def test_sections_have_expected_keys():
    sections = build_sections(TOOLS, cwd="/tmp/x", context_files=[])
    assert set(sections) == {"preamble", "tools", "rules", "cwd"}


def test_render_sections_wraps_with_key_names():
    sections = {"preamble": "P", "tools": "T", "rules": "R", "cwd": "C"}
    text = render_sections(sections)
    for name in sections:
        assert f"<{name}>" in text
        assert f"</{name}>" in text


def test_render_sections_skips_empty_sections():
    text = render_sections({"preamble": "P", "tools": "", "rules": "R"})
    assert "<tools>" not in text
    assert "<preamble>" in text


def test_wrap_preamble_false_has_no_tag():
    text = render_sections({"preamble": "P", "tools": "T"}, wrap_preamble=False)
    assert "<preamble>" not in text
    assert "P" in text


# ---------------------------------------------------------------- 缓存相关
def test_prompt_has_no_timestamp_or_random_values():
    """system prompt 里不能有时间戳/随机值 —— 每次重算就等于每次改前缀。"""
    import re

    text = build_system_prompt(TOOLS).text

    # ISO 时间戳
    assert not re.search(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", text)
    # unix 时间戳 (10 位裸数字, 排除版本号之类的短数字)
    assert not re.search(r"\b1[6-9]\d{8}\b", text)
    # uuid
    assert not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}", text)


def test_prompt_is_stable_across_repeated_builds():
    """连续构造两次必须完全一样 (没有随机/时间成分)。"""
    a = build_system_prompt(TOOLS).text
    b = build_system_prompt(TOOLS).text
    assert a == b


def test_cwd_section_is_normalized():
    sections = build_sections(TOOLS, cwd="C:\\Users\\test\\proj", context_files=[])
    assert sections["cwd"] == "C:/Users/test/proj"
    assert "\\" not in sections["cwd"]


# ---------------------------------------------------------------- 注册表
def test_every_tool_has_prompt_metadata():
    for name in TOOL_NAMES:
        assert name in TOOL_PROMPTS, f"工具 {name} 没在 TOOL_PROMPTS 注册"


def test_every_tool_in_stable_order():
    for name in TOOL_NAMES:
        assert name in STABLE_TOOL_ORDER, f"工具 {name} 没在 STABLE_TOOL_ORDER 里"


# ---------------------------------------------------------------- 规则段整洁性
def test_rules_have_no_duplicates():
    """规则必须真的去重 (不是靠巧合)。"""
    from anvil.context import build_rules

    rules = build_rules(list(STABLE_TOOL_ORDER))
    assert len(rules) == len(set(rules)), f"有重复规则: {rules}"


def test_rules_are_punctuation_consistent():
    """规则不以句号结尾 —— 混排短句时不割裂。"""
    from anvil.context import build_rules

    offenders = [r for r in build_rules(list(STABLE_TOOL_ORDER)) if r.endswith(".")]
    assert not offenders, f"这些规则以句号结尾: {offenders}"


def test_bash_conditional_rule_respects_dedicated_tools():
    """有专用搜索工具时, 不该再提示用 bash 翻文件 (对齐 pi)。"""
    from anvil.context import build_rules

    with_dedicated = build_rules(["bash", "grep"])
    assert not any("ls, rg, find" in r for r in with_dedicated)


def test_bash_conditional_rule_present_without_dedicated_tools():
    from anvil.context import build_rules

    assert any("ls, rg, find" in r for r in build_rules(["read", "bash"]))


def test_rules_order_follows_tool_order():
    """规则按 STABLE_TOOL_ORDER 分组, 与 <tools> 段顺序一致。"""
    from anvil.context import build_rules

    rules = build_rules(list(STABLE_TOOL_ORDER))
    read_idx = next(i for i, r in enumerate(rules) if "instead of cat" in r)
    edit_idx = next(i for i, r in enumerate(rules) if "oldText must match" in r)
    write_idx = next(i for i, r in enumerate(rules) if "complete rewrites" in r)
    assert read_idx < edit_idx < write_idx


def test_no_near_duplicate_write_rules():
    """write 的规则不该出现两个变体。"""
    from anvil.context import build_rules

    write_rules = [r for r in build_rules(list(STABLE_TOOL_ORDER)) if "rewrites" in r]
    assert len(write_rules) == 1, f"write 规则重复: {write_rules}"


def test_tool_snippets_are_distinct():
    """<tools> 段里每个工具的说明不能雷同。"""
    snippets = [TOOL_PROMPTS[n].snippet for n in STABLE_TOOL_ORDER]
    assert len(snippets) == len(set(snippets))


def test_read_snippet_mentions_directory_listing():
    """read 能列目录, 说明里要体现 (否则模型不知道)。"""
    assert "director" in TOOL_PROMPTS["read"].snippet.lower()


# ---------------------------------------------------------------- 上下文段格式
def test_project_context_has_no_trailing_blank_line():
    """文件常以换行结尾, 装载后不该在闭合标签前多出空行。"""
    from anvil.context import ContextFile, render_project_context
    from pathlib import Path

    files = [ContextFile(path=Path("C:/x/AGENTS.md"), content="内容\n")]
    rendered = render_project_context(files)
    assert "\n\n</project_instructions>" not in rendered
    assert rendered.endswith("\n</project_instructions>")


def test_project_context_empty_for_no_files():
    from anvil.context import render_project_context

    assert render_project_context([]) == ""


# ---------------------------------------------------------------- 诊断辅助
def test_system_prompt_reports_sizes():
    prompt = build_system_prompt()
    sizes = prompt.sizes()
    assert set(sizes) == set(prompt.section_names())
    assert all(v > 0 for v in sizes.values())
    assert sum(sizes.values()) <= len(prompt.text)
