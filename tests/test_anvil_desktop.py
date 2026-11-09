"""anvil 服务层的测试。

用 FastAPI 的 TestClient 走真实 HTTP 路径 —— 验证路由、状态码、
SSE 格式。不依赖真实模型。
"""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from anvil.tools import ALL_TOOL_NAMES
from anvil.api import ApiService
from anvil.store import SessionStore
from anvil.server.app import STATIC_DIR, create_app
from anvil.server.sse import fmt as sse_fmt


@pytest.fixture()
def client(tmp_path):
    store = SessionStore.open(tmp_path / "sessions.db")
    svc = ApiService(store=store, cwd=str(tmp_path))
    app = create_app(svc)
    with TestClient(app) as c:
        yield c
    svc.close()


# ---------------------------------------------------------------- 健康
def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


# ---------------------------------------------------------------- 会话
def test_create_and_get_session(client, make_workspace):
    ws = make_workspace(client)
    r = client.post(
        "/api/sessions",
        json={"title": "测试", "agent_profile": "build", "workspace_id": ws},
    )
    assert r.status_code == 201
    data = r.json()
    tid = data["thread_id"]
    assert data["title"] == "测试"

    r2 = client.get(f"/api/sessions/{tid}")
    assert r2.status_code == 200
    assert r2.json()["thread_id"] == tid


def test_create_session_bad_mode(client, make_workspace):
    ws = make_workspace(client)
    r = client.post(
        "/api/sessions", json={"agent_profile": "nope", "workspace_id": ws}
    )
    assert r.status_code == 400
    assert r.json()["error"]["kind"] == "bad_request"


def test_create_session_requires_workspace(client):
    """会话不能脱离工作区 —— 没有它 agent 不知道该在哪读写文件。"""
    r = client.post("/api/sessions", json={})
    assert r.status_code == 400
    assert "workspace" in r.json()["error"]["message"]


def test_create_session_rejects_unknown_workspace(client):
    r = client.post("/api/sessions", json={"workspace_id": "ws-nope"})
    # not_found, not bad_request: the id is well-formed, the target is missing
    assert r.status_code == 404


def test_list_sessions(client, make_session):
    make_session(client, title="a")
    make_session(client, title="b")
    r = client.get("/api/sessions")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    assert len(body["sessions"]) == 2


def test_get_missing_session_404(client):
    r = client.get("/api/sessions/nope")
    assert r.status_code == 404
    assert r.json()["error"]["kind"] == "not_found"


def test_rename_session(client, make_session):
    tid = make_session(client, title="旧")
    r = client.patch(f"/api/sessions/{tid}", json={"title": "新"})
    assert r.status_code == 200
    assert r.json()["title"] == "新"


def test_delete_session_idempotent(client, make_session):
    tid = make_session(client)
    assert client.delete(f"/api/sessions/{tid}").status_code == 204
    assert client.delete(f"/api/sessions/{tid}").status_code == 204


def test_archive_session(client, make_session):
    tid = make_session(client)
    r = client.post(f"/api/sessions/{tid}/archive", json={"archived": True})
    assert r.status_code == 200
    assert r.json()["archived"] is True

    listed = client.get("/api/sessions").json()
    assert tid not in [s["thread_id"] for s in listed["sessions"]]


def test_stats(client, make_session):
    make_session(client)
    r = client.get("/api/stats")
    assert r.status_code == 200
    assert r.json()["sessions"] == 1


def test_messages_empty(client, make_session):
    tid = make_session(client)
    r = client.get(f"/api/sessions/{tid}/messages")
    assert r.status_code == 200
    assert r.json()["messages"] == []


def test_messages_missing_session(client):
    r = client.get("/api/sessions/nope/messages")
    assert r.status_code == 404


# ---------------------------------------------------------------- 清单
def test_tools(client):
    r = client.get("/api/tools")
    assert r.status_code == 200
    names = [t["name"] for t in r.json()["tools"]]
    assert names == list(ALL_TOOL_NAMES)


def test_modes(client):
    r = client.get("/api/modes")
    assert r.status_code == 200
    modes = {m["name"]: m for m in r.json()["modes"]}
    assert "bash" not in modes["plan"]["allowed_tools"]
    assert modes["plan"]["writable_dirs"]


def test_commands(client):
    r = client.get("/api/commands")
    assert r.status_code == 200
    assert any(c["name"] == "/init" for c in r.json()["commands"])


def test_command_namespace_is_handled(client):
    """``/skill:xxx`` 必须被识别成命令, 而不是普通消息。

    漏了这条的话前端会把它当聊天内容发给模型 —— 表现为"命令没反应"。
    """
    r = client.post("/api/commands", json={"line": "/skill:nope"})
    assert r.status_code == 200
    body = r.json()
    assert body["handled"] is True
    assert body["name"] == "skill"


def test_command_namespace_keeps_argument(client):
    """冒号后的内容要作为参数传下去, 不能被当成命令名的一部分丢掉。"""
    r = client.post("/api/commands", json={"line": "/skill:不存在的技能"})
    body = r.json()
    assert body["handled"] is True
    assert "不存在的技能" in (body["error"] or body["output"])


def test_unknown_command_is_not_handled(client):
    r = client.post("/api/commands", json={"line": "/nosuchcommand"})
    assert r.json()["handled"] is False


def test_plain_text_is_not_handled(client):
    r = client.post("/api/commands", json={"line": "随便说句话"})
    assert r.json()["handled"] is False


def test_set_mode(client, make_session):
    tid = make_session(client)
    r = client.post(f"/api/sessions/{tid}/mode", json={"mode": "plan"})
    assert r.status_code == 200
    assert r.json()["mode"] == "plan"
    assert r.json()["plan_dir"]


def test_set_mode_bad(client, make_session):
    tid = make_session(client)
    r = client.post(f"/api/sessions/{tid}/mode", json={"mode": "nope"})
    assert r.status_code == 400


# ---------------------------------------------------------------- 参数校验
def test_send_message_empty_content(client, make_session):
    tid = make_session(client)
    r = client.post(f"/api/sessions/{tid}/messages", json={"content": "  "})
    assert r.status_code == 400


def test_send_message_missing_session(client):
    r = client.post("/api/sessions/nope/messages", json={"content": "hi"})
    assert r.status_code == 404


# ---------------------------------------------------------------- SSE
def test_sse_format():
    """SSE 单条消息的格式。"""
    out = sse_fmt("token", {"id": "m1", "delta": "你"})
    assert out.startswith("event: token\n")
    assert out.endswith("\n\n")
    # 中文不转义
    assert "你" in out


def test_sse_fmt_json_roundtrip():
    payload = {"a": 1, "b": "中文", "c": [1, 2]}
    out = sse_fmt("x", payload)
    data_line = [ln for ln in out.split("\n") if ln.startswith("data: ")][0]
    assert json.loads(data_line[6:]) == payload


# ---------------------------------------------------------------- 静态
def test_index_served(client):
    r = client.get("/")
    # 前端文件存在时返回 200
    if r.status_code == 200:
        assert "text/html" in r.headers["content-type"]


# ---------------------------------------------------------------- 构建产物
#
# 前端是 Vue 单页应用 (anvil/desktop/web/), 由 vue-cli 构建到
# anvil/desktop/static/。构建产物**提交进仓库**, 所以 clone 下来不用装 node
# 也能直接跑服务。
#
# 组件行为由前端测试覆盖 (anvil/desktop/web/tests/, 用 `npm test` 跑)。
# 这里只验证 Python 侧真正依赖的东西: 产物存在、路径对、服务能发出去。

WEB_DIR = STATIC_DIR.parent / "web"
ASSETS = STATIC_DIR / "js"
CSS = STATIC_DIR / "css"


def test_build_output_exists():
    """产物必须提交 —— 否则 clone 之后 Web 界面直接 404。"""
    assert (STATIC_DIR / "index.html").exists()
    assert list(ASSETS.glob("*.js")), "缺少 js 产物"
    assert list(CSS.glob("*.css")), "缺少 css 产物"


def test_index_served_by_server(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]


def test_index_uses_absolute_asset_paths():
    """资源必须用 /static/ 绝对前缀。

    页面在 `/`, 资源在 `/static/` —— 两个不同层级。用相对路径 `./js/x.js`
    会被解析成 `/js/x.js`, 直接 404。实测踩过这个坑, 所以钉住。
    """
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert 'src="/static/js/' in html
    assert 'href="/static/css/' in html
    assert 'src="./js/' not in html
    assert 'href="./css/' not in html


def test_assets_served_over_http(client):
    """产物里的每个 js/css 都要能通过 HTTP 取到。"""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    refs = re.findall(r'(?:src|href)="(/static/[^"]+)"', html)
    assert refs, "index.html 没有引用任何静态资源"
    for ref in refs:
        r = client.get(ref)
        assert r.status_code == 200, f"{ref} -> {r.status_code}"


def test_no_cdn_references():
    """离线也要能用 —— 依赖必须打进 bundle, 不能走 CDN。"""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for bad in ("cdn.jsdelivr", "unpkg.com", "cdnjs."):
        assert bad not in html, f"index.html 引用了 CDN: {bad}"


def test_markdown_libs_are_bundled():
    """marked 和 DOMPurify 必须真的进了产物, 不是只剩空壳。"""
    bundle = "".join(f.read_text(encoding="utf-8", errors="ignore") for f in ASSETS.glob("*.js"))
    # DOMPurify 带有这段标志性代码; marked 有自己的解析器标识
    assert "DOMPurify" in bundle or "sanitize" in bundle
    assert len(bundle) > 100_000, f"bundle 只有 {len(bundle)} 字节, 可能没打包依赖"


def test_markdown_css_present():
    """表格/标题/列表的样式必须在 —— 没样式的话渲染了也看不出区别。"""
    css = "".join(f.read_text(encoding="utf-8", errors="ignore") for f in CSS.glob("*.css"))
    for sel in (".md table", ".md h1", ".md ul", ".md blockquote", ".md th"):
        assert sel in css, f"缺少样式 {sel}"


def test_vue_sources_present():
    """源码仓 —— 产物可重建。"""
    assert (WEB_DIR / "package.json").exists()
    assert (WEB_DIR / "vue.config.js").exists()
    assert (WEB_DIR / "src" / "App.vue").exists()
    assert (WEB_DIR / "src" / "main.js").exists()


# ---------------------------------------------------------------- 品牌图标
#
# 图标由 anvil/desktop/web/tools/make_logo.py 从 anvil@logotyp.us.ico 生成。
# 源图是 4.71:1 的横向文字标识, 直接塞进方形 favicon 会缩成一条认不出的
# 墨线 —— 所以方形图标用的是切出来的首字母。下面几条守住这个约定。

IMG_DIR = STATIC_DIR / "img"


def test_logo_assets_exist():
    """横向标识和 favicon 都要在产物里。"""
    for name in ("logo-light.png", "logo-dark.png", "favicon-16.png", "favicon-32.png"):
        assert (IMG_DIR / name).exists(), f"缺少 {name}"


def test_logo_assets_are_real_png():
    """产物必须是合法 PNG —— 生成脚本出错时最容易留下空文件。"""
    for path in sorted(IMG_DIR.glob("*.png")):
        data = path.read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n", f"{path.name} 不是 PNG"
        assert len(data) > 100, f"{path.name} 只有 {len(data)} 字节, 可能是空图"


def _png_size(path):
    import struct

    data = path.read_bytes()
    # IHDR 紧跟在 8 字节签名之后: 4 字节长度 + 4 字节 tag + width + height
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def test_horizontal_logo_keeps_aspect_ratio():
    """横向标识必须保持 4.71:1, 变形说明生成脚本的缩放算错了。"""
    width, height = _png_size(IMG_DIR / "logo-light.png")
    assert height > 0
    assert abs(width / height - 4.71) < 0.1, f"比例 {width/height:.2f}, 应为 4.71"


def test_favicons_are_square():
    """方形 favicon 被浏览器按方形处理, 不是方的会被拉伸。"""
    for size in (16, 32, 48, 64, 180, 192):
        path = IMG_DIR / f"favicon-{size}.png"
        assert path.exists(), f"缺少 favicon-{size}.png"
        width, height = _png_size(path)
        assert width == height == size, f"favicon-{size} 实际是 {width}x{height}"


def test_favicon_has_visible_content():
    """方形图标里的内容要有足够占比。

    曾经用整排文字做 favicon, 结果 16px 下只有 5.9% 像素不透明 —— 标签栏里
    是一条认不出的墨线。单字母版本约 30%, 才算"看得见"。
    """
    width, height, alpha = _read_png_alpha(IMG_DIR / "favicon-32.png")
    opaque = sum(1 for a in alpha if a > 128)
    ratio = opaque / (width * height)
    assert ratio > 0.15, f"favicon 只有 {ratio*100:.1f}% 不透明, 太小看不清"


def test_index_declares_multiple_favicon_sizes():
    """只给一个尺寸时浏览器会暴力缩放, 边缘发糊。"""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    icons = re.findall(r'<link[^>]+rel="[^"]*icon[^"]*"[^>]*>', html)
    assert len(icons) >= 3, f"只声明了 {len(icons)} 个图标"
    sizes = set(re.findall(r'sizes="(\d+)x\d+"', html))
    assert {"16", "32"} <= sizes, f"缺少常用尺寸, 实际 {sizes}"


def test_index_favicons_resolve_over_http(client):
    """index.html 里引用的每个图标都要能取到 —— 路径打错是静默 404。"""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    refs = [r for r in re.findall(r'href="(/static/img/[^"]+)"', html)]
    assert refs, "index.html 没引用任何图标"
    for ref in refs:
        assert client.get(ref).status_code == 200, f"{ref} 取不到"


def test_sidebar_uses_logo_image():
    """侧栏品牌区用标识图, 不再是一段纯文字。"""
    src = (WEB_DIR / "src" / "components" / "AppSidebar.vue").read_text(encoding="utf-8")
    assert "brand-logo" in src
    assert "logo-light.png" in src
    # 深色主题用浅色版; 用原色版 (#202020) 会完全融进背景
    assert "logo-dark.png" not in src


def test_logo_css_keeps_aspect_ratio():
    """CSS 必须靠 height 约束宽度。

    写死 width 会在侧栏宽度变化时把 4.71:1 的横图压扁 —— 这个变形的具体
    表现是字母变窄, 不容易联想到是 CSS 的问题。
    """
    css = (WEB_DIR / "src" / "styles" / "main.css").read_text(encoding="utf-8")
    block = css[css.index(".brand-logo"):]
    block = block[: block.index("}")]
    assert "height:" in block
    assert "width: auto" in block
    assert "width:" not in block.replace("width: auto", "")


def _read_png_alpha(path):
    """读 PNG 的尺寸和 alpha 通道 (只支持本项目的产物: 8bit RGBA, 无交错)。"""
    import struct
    import zlib

    data = path.read_bytes()
    pos = 8
    width = height = None
    idat = b""
    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        tag = data[pos + 4 : pos + 8]
        payload = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            width, height = struct.unpack(">II", payload[:8])
        elif tag == b"IDAT":
            idat += payload
        elif tag == b"IEND":
            break

    raw = zlib.decompress(idat)
    stride = width * 4
    alphas = []
    prev = bytearray(stride)
    p = 0
    for _ in range(height):
        filt = raw[p]
        p += 1
        line = bytearray(raw[p : p + stride])
        p += stride
        # 还原 PNG 滤波 (产物里只出现 0 和 2, 但把 1/3/4 也写上免得脆)
        if filt == 1:
            for i in range(4, stride):
                line[i] = (line[i] + line[i - 4]) & 0xFF
        elif filt == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif filt == 3:
            for i in range(stride):
                left = line[i - 4] if i >= 4 else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif filt == 4:
            for i in range(stride):
                a = line[i - 4] if i >= 4 else 0
                b = prev[i]
                c = prev[i - 4] if i >= 4 else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
        prev = line
        for x in range(width):
            alphas.append(line[x * 4 + 3])
    return width, height, alphas


# ------------------------------------------------------------ 侧栏高度契约
#
# 侧栏底部曾经有一大块死白: #ws-section 写了 max-height: 34vh, 900px 屏幕
# 下钉死在 306px, 下方 540px 全是空白。侧栏里没有别的东西跟它争高度, 那个
# 上限唯一的效果就是留白。
#
# jsdom 不做布局计算, 所以这里断言的是 CSS 规则本身 —— 真正的几何由浏览器
# 实测过 (见 anvil/desktop/web/README.md「侧栏高度」)。


def _css_rule(css, selector):
    """取出某个选择器的第一条规则块内容。"""
    idx = css.find(selector + " {")
    if idx == -1:
        idx = css.find(selector + "{")
    assert idx != -1, f"找不到规则 {selector}"
    start = css.index("{", idx) + 1
    end = css.index("}", start)
    return css[start:end]


def test_workspace_section_fills_sidebar_height():
    """工作区树必须吃掉侧栏剩余高度, 否则底部留白。"""
    css = (WEB_DIR / "src" / "styles" / "main.css").read_text(encoding="utf-8")
    block = _css_rule(css, "#ws-section")
    assert "flex: 1" in block or "flex-grow: 1" in block, (
        "#ws-section 没有 flex: 1, 侧栏底部会留一块死白"
    )
    # 曾经的 max-height: 34vh —— 在 900px 下就是 306px, 下面全空
    assert "max-height" not in block or "34vh" not in block, (
        "#ws-section 又有高度上限了, 这会在底部留白"
    )


def test_workspace_section_is_a_flex_column():
    """内部要能纵向分配: 头部固定, 列表吃掉剩余。"""
    css = (WEB_DIR / "src" / "styles" / "main.css").read_text(encoding="utf-8")
    block = _css_rule(css, "#ws-section")
    assert "display: flex" in block
    assert "flex-direction: column" in block


def test_workspace_list_can_actually_scroll():
    """长列表要内部滚动, 而不是把区块顶出侧栏。

    滚动责任在 ``.ws-scroll``（Element 的 el-scrollbar），**不在** ``#ws-list``。

    这里曾经断言的正是后来被修掉的 bug：``id="ws-list"`` 写在
    ``<el-scrollbar>`` 上，Vue 把它穿透到 ``.el-scrollbar__view``，于是
    ``overflow-y: auto`` 作用在内容元素上 —— view 自己滚一遍、wrap 再滚
    一遍（双层滚动），flex 又把 view 拉成内容自然高度撑破容器。

    所以现在断言两件相反的事：滚动容器有全套属性，内容容器一个都没有。
    """
    css = (WEB_DIR / "src" / "styles" / "main.css").read_text(encoding="utf-8")

    scroll = _css_rule(css, ".ws-scroll")
    assert "flex: 1" in scroll, "滚动容器没吃掉剩余高度, 侧栏底部会留白"
    assert "min-height: 0" in scroll, "缺 min-height: 0, flex 子项不会缩到内容高度以下"
    assert "overflow: hidden" in scroll

    content = _css_rule(css, "#ws-list")
    assert "overflow-y" not in content, "#ws-list 不能再滚, 否则恢复双层滚动条"
    assert "flex: 1" not in content, "#ws-list 是内容容器, 不能抢高度"
