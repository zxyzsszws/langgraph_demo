"""技能（渐进式加载）的测试。

两个重点:

1. **三级渐进** —— prompt 里只有 name/description/location, 正文靠 read
2. **prompt 恒定** —— 排序必须稳定；没有技能时字节与引入前相同

第 2 条是缓存护栏, 比功能本身更重要 —— 顺序不稳会让每次启动都
失效整个 prompt cache 前缀。
"""

from __future__ import annotations

import hashlib

import pytest

from anvil.context import build_system_prompt
from anvil.context.skills import (
    MAX_DESCRIPTION_LENGTH,
    discover_skills,
    find_skill,
    load_skill_body,
    parse_frontmatter,
    render_skills,
    skills_dirs,
)

#: 三个连字符, 写 frontmatter 分隔线用 (直接写字面量会和 shell 转义打架)
FENCE = "-" * 3


def skill_md(name: str, description: str = "does something", body: str = "body", extra: str = "") -> str:
    """拼一份 SKILL.md 文本。"""
    return f"{FENCE}\nname: {name}\ndescription: {description}\n{extra}{FENCE}\n\n{body}\n"


def make_skill(root, name, description="does something", body="body", extra=""):
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        skill_md(name, description, body, extra), encoding="utf-8"
    )
    return d / "SKILL.md"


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


# ---------------------------------------------------------------- frontmatter
def test_parse_frontmatter_basic():
    meta, body = parse_frontmatter(skill_md("x", "y", "hello"))
    assert meta == {"name": "x", "description": "y"}
    assert body.strip() == "hello"


def test_parse_frontmatter_absent():
    meta, body = parse_frontmatter("just text")
    assert meta == {}
    assert body == "just text"


def test_parse_frontmatter_multiline_description():
    """``description: |`` 这类多行写法不能翻车。"""
    text = f"{FENCE}\nname: x\ndescription: |\n  line one\n  line two\n{FENCE}\nbody"
    meta, _ = parse_frontmatter(text)
    assert "line one" in meta["description"]
    assert "line two" in meta["description"]


def test_parse_frontmatter_broken_yaml():
    """坏 YAML 当没有 frontmatter, 不抛异常。"""
    meta, _body = parse_frontmatter(f"{FENCE}\n: : :\n{FENCE}\nbody")
    assert isinstance(meta, dict)


# ---------------------------------------------------------------- 发现
def test_discover_finds_skill(home, project):
    make_skill(project / ".anvil" / "skills", "pdf-tools")
    skills, diags = discover_skills(cwd=project)
    assert [s.name for s in skills] == ["pdf-tools"]
    assert diags == []


def test_discover_user_level(home, project):
    make_skill(home / "skills", "global-skill")
    skills, _ = discover_skills(cwd=project)
    assert [s.name for s in skills] == ["global-skill"]


def test_discover_both_levels(home, project):
    make_skill(home / "skills", "user-one")
    make_skill(project / ".anvil" / "skills", "proj-one")
    skills, _ = discover_skills(cwd=project)
    assert [s.name for s in skills] == ["proj-one", "user-one"]


def test_discover_is_sorted_by_name(home, project):
    """**必须排序** —— 文件系统顺序不稳定, 直接影响 prompt 字节。"""
    root = project / ".anvil" / "skills"
    for n in ("zebra", "alpha", "mike", "bravo"):
        make_skill(root, n)
    skills, _ = discover_skills(cwd=project)
    assert [s.name for s in skills] == ["alpha", "bravo", "mike", "zebra"]


def test_discovery_is_deterministic(home, project):
    """反复扫描, prompt 哈希必须一致。"""
    root = project / ".anvil" / "skills"
    for n in ("c", "a", "b", "e", "d"):
        make_skill(root, n)
    hashes = {
        hashlib.md5(build_system_prompt(cwd=project).text.encode()).hexdigest()
        for _ in range(5)
    }
    assert len(hashes) == 1


def test_project_overrides_user(home, project):
    """同名时项目级赢 —— 项目先扫。"""
    make_skill(home / "skills", "dup", description="USER version")
    make_skill(project / ".anvil" / "skills", "dup", description="PROJECT version")

    skills, diags = discover_skills(cwd=project)
    assert len(skills) == 1
    assert skills[0].description == "PROJECT version"
    assert any(d.level == "collision" for d in diags)


def test_non_skill_dir_ignored(home, project):
    root = project / ".anvil" / "skills"
    root.mkdir(parents=True)
    (root / "not-a-skill").mkdir()
    (root / "not-a-skill" / "readme.txt").write_text("x", encoding="utf-8")
    skills, _ = discover_skills(cwd=project)
    assert skills == []


def test_skill_dir_does_not_recurse(home, project):
    """有 SKILL.md 就不再往里找 —— 父技能自带资源目录, 不能当子技能扫。"""
    root = project / ".anvil" / "skills"
    outer = root / "outer"
    outer.mkdir(parents=True)
    (outer / "SKILL.md").write_text(skill_md("outer", "o"), encoding="utf-8")

    # 资源目录里碰巧也有个 SKILL.md —— 不该被当成独立技能
    nested = outer / "examples"
    nested.mkdir()
    (nested / "SKILL.md").write_text(skill_md("inner", "i"), encoding="utf-8")

    skills, _ = discover_skills(cwd=project)
    assert [s.name for s in skills] == ["outer"]


def test_nested_discovery_without_top_skill(home, project):
    """中间层没 SKILL.md 时应该继续往下找。"""
    make_skill(project / ".anvil" / "skills" / "group" / "deep", "deep-skill")
    skills, _ = discover_skills(cwd=project)
    assert [s.name for s in skills] == ["deep-skill"]


def test_missing_name_falls_back_to_dirname(home, project):
    d = project / ".anvil" / "skills" / "dir-named"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"{FENCE}\ndescription: no name here\n{FENCE}\nbody", encoding="utf-8")
    skills, _ = discover_skills(cwd=project)
    assert [s.name for s in skills] == ["dir-named"]


def test_missing_description_rejected(home, project):
    """没 description 的技能不能路由, 所以不收录。"""
    d = project / ".anvil" / "skills" / "no-desc"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"{FENCE}\nname: no-desc\n{FENCE}\nbody", encoding="utf-8")
    skills, diags = discover_skills(cwd=project)
    assert skills == []
    assert any("description" in d.message for d in diags)


def test_invalid_name_rejected(home, project):
    make_skill(project / ".anvil" / "skills", "Bad_Name")
    skills, diags = discover_skills(cwd=project)
    assert skills == []
    assert any("name" in d.message for d in diags)


def test_name_consecutive_hyphens_rejected(home, project):
    make_skill(project / ".anvil" / "skills", "a--b")
    skills, _ = discover_skills(cwd=project)
    assert skills == []


def test_long_description_rejected(home, project):
    make_skill(
        project / ".anvil" / "skills",
        "too-long",
        description="x" * (MAX_DESCRIPTION_LENGTH + 1),
    )
    skills, _ = discover_skills(cwd=project)
    assert skills == []


def test_description_newlines_flattened(home, project):
    """多行 description 压平成一行, 免得撑爆 prompt。"""
    d = project / ".anvil" / "skills" / "multi"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        f"{FENCE}\nname: multi\ndescription: |\n  first\n  second\n{FENCE}\nbody",
        encoding="utf-8",
    )
    skills, _ = discover_skills(cwd=project)
    assert "\n" not in skills[0].description
    assert skills[0].description == "first second"


# ---------------------------------------------------------------- 渲染
def test_render_contains_three_fields(home, project):
    make_skill(project / ".anvil" / "skills", "demo", description="Demo skill.")
    skills, _ = discover_skills(cwd=project)
    out = render_skills(skills)
    assert "<name>demo</name>" in out
    assert "<description>Demo skill.</description>" in out
    assert "<location>" in out
    assert "SKILL.md" in out


def test_render_excludes_body(home, project):
    """级别 1 只有元信息 —— 正文绝不能进 prompt。"""
    make_skill(project / ".anvil" / "skills", "demo", body="SECRET_BODY_TEXT")
    skills, _ = discover_skills(cwd=project)
    assert "SECRET_BODY_TEXT" not in render_skills(skills)


def test_render_empty_for_no_skills():
    assert render_skills([]) == ""


def test_render_mentions_read_tool(home, project):
    make_skill(project / ".anvil" / "skills", "demo")
    skills, _ = discover_skills(cwd=project)
    assert "read" in render_skills(skills)


def test_render_escapes_xml(home, project):
    make_skill(project / ".anvil" / "skills", "esc", description="a < b & c > d")
    skills, _ = discover_skills(cwd=project)
    out = render_skills(skills)
    assert "&lt;" in out and "&amp;" in out
    assert "< b &" not in out


def test_disable_model_invocation_hidden(home, project):
    """``disable-model-invocation: true`` 的技能不进 prompt 列表。"""
    make_skill(
        project / ".anvil" / "skills",
        "hidden-one",
        description="hidden",
        extra="disable-model-invocation: true\n",
    )
    skills, _ = discover_skills(cwd=project)
    assert [s.name for s in skills] == ["hidden-one"]
    assert render_skills(skills) == ""


# ---------------------------------------------------------------- prompt 集成
def test_prompt_has_no_skills_section_without_skills(home, project):
    """没技能时不能出现 skills 段 —— 保证字节与引入前相同。"""
    sp = build_system_prompt(cwd=project)
    assert "skills" not in sp.sections
    assert "<skills>" not in sp.text


def test_prompt_includes_skills_section(home, project):
    make_skill(project / ".anvil" / "skills", "demo", description="Demo.")
    sp = build_system_prompt(cwd=project)
    assert "skills" in sp.sections
    assert "<skills>" in sp.text
    assert "<name>demo</name>" in sp.text


def test_prompt_skills_sorted(home, project):
    root = project / ".anvil" / "skills"
    for n in ("zeta", "alpha", "mid"):
        make_skill(root, n)
    sp = build_system_prompt(cwd=project)
    section = sp.sections["skills"]
    assert section.index("alpha") < section.index("mid") < section.index("zeta")


def test_prompt_skills_can_be_disabled(home, project):
    make_skill(project / ".anvil" / "skills", "demo")
    sp = build_system_prompt(cwd=project, load_skills=False)
    assert "skills" not in sp.sections


def test_skills_do_not_affect_tools_section(home, project):
    """技能不该污染 tools / rules 段。"""
    base = build_system_prompt(cwd=project)
    make_skill(project / ".anvil" / "skills", "demo")
    with_skill = build_system_prompt(cwd=project)
    assert base.sections["tools"] == with_skill.sections["tools"]
    assert base.sections["rules"] == with_skill.sections["rules"]


# ---------------------------------------------------------------- 正文加载
def test_load_skill_body_strips_frontmatter(home, project):
    make_skill(project / ".anvil" / "skills", "demo", body="instruction here")
    skills, _ = discover_skills(cwd=project)
    body = load_skill_body(skills[0])
    assert "instruction here" in body
    assert FENCE not in body
    assert "description:" not in body


def test_find_skill(home, project):
    make_skill(project / ".anvil" / "skills", "demo")
    skills, _ = discover_skills(cwd=project)
    assert find_skill(skills, "demo") is not None
    assert find_skill(skills, "nope") is None


def test_skill_dir_property(home, project):
    make_skill(project / ".anvil" / "skills", "demo")
    skills, _ = discover_skills(cwd=project)
    assert skills[0].dir.name == "demo"
    assert skills[0].dir == skills[0].path.parent


# ---------------------------------------------------------------- 路径
def test_skills_dirs_project_first(home, project):
    dirs = skills_dirs(cwd=project, home=home)
    assert dirs[0] == project / ".anvil" / "skills"
    assert dirs[1] == home / "skills"


# ---------------------------------------------------------------- 命令
def test_skill_command_via_registry(home, project):
    import asyncio

    from anvil.commands import CommandContext, default_registry

    make_skill(project / ".anvil" / "skills", "demo", body="do the thing")
    reg = default_registry()

    async def go():
        listed = await reg.execute("/skill", CommandContext(cwd=project))
        assert "demo" in listed.message

        loaded = await reg.execute("/skill:demo", CommandContext(cwd=project))
        assert loaded.success
        assert "do the thing" in loaded.message

        with_arg = await reg.execute("/skill demo extra req", CommandContext(cwd=project))
        assert "extra req" in with_arg.message

        missing = await reg.execute("/skill:nope", CommandContext(cwd=project))
        assert missing is not None and not missing.success

    asyncio.run(go())


def test_namespace_fallback_keeps_args(home, project):
    """``/skill:name args`` 的冒号后内容要变成 args 开头, 不能丢。"""
    import asyncio

    from anvil.commands import CommandContext, default_registry

    make_skill(project / ".anvil" / "skills", "demo", body="BODY")
    reg = default_registry()

    async def go():
        r = await reg.execute("/skill:demo 附加要求在这里", CommandContext(cwd=project))
        assert "附加要求在这里" in r.message

    asyncio.run(go())
