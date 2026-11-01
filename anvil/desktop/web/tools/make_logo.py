"""从 anvil@logotyp.us.ico 生成 Web UI 用的 logo 资源。

为什么需要这个脚本而不是手工切图
================================

源文件是一张 256x256 的 ICO, 但内容只占中间 198x42 (宽高比 4.71:1) ——
它是个横向文字标识, 上下全是透明留白。直接当 favicon 用会在方形画布里
缩成一条模糊的墨点; 直接当侧栏 logo 用会带一圈看不见的空白, 对齐全乱。

所以必须:
  1. 裁掉透明留白, 得到紧凑的横向图
  2. 生成反色版本 —— 原图主色是 #202020 近黑, 而 UI 是深色主题
     (--panel: #171a21), 直接放上去会完全融进背景
  3. 单独生成 favicon (深色 + 浅色两版, 浏览器标签栏深浅都有)

用法::

    .venv/Scripts/python.exe -X utf8 anvil/desktop/web/tools/make_logo.py
"""

from __future__ import annotations

import struct
import zlib
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve()
# make_logo.py -> tools -> web -> desktop -> anvil(pkg) -> langgraph-demo
ROOT = HERE.parents[4]           # langgraph-demo/
SOURCE = HERE.parent / "source" / "anvil@logotyp.us.ico"
OUT = HERE.parents[1] / "public" / "img"   # web/public/img

#: 裁剪时保留的边距 (像素)。不留边距会让字母紧贴边缘, 放进 flex 布局里
#: 看起来像被裁掉了。
PADDING = 4

#: 判定"不透明"的 alpha 阈值。抗锯齿边缘有一圈低 alpha 像素, 算进边界会
#: 把框撑大。
ALPHA_THRESHOLD = 64

#: 反色后的前景色。不用纯白: 纯白在高对比度下比原图的近黑更刺眼,
#: 用 --text 的 #e6e9ef 与界面文字保持一致。
INVERTED = (0xE6, 0xE9, 0xEF)


# ---------------------------------------------------------------------------
# 读 ICO
# ---------------------------------------------------------------------------
def load_ico_frames(data: bytes) -> list[tuple[int, int, bytes]]:
    """解析 ICO, 返回 ``[(w, h, bmp_blob), ...]``。"""
    count = struct.unpack("<H", data[4:6])[0]
    frames = []
    for i in range(count):
        base = 6 + i * 16
        w, h, _colors, _res, _planes, _bpp, size, offset = struct.unpack(
            "<BBBBHHII", data[base:base + 16]
        )
        frames.append((w or 256, h or 256, data[offset:offset + size]))
    return frames


def bmp_to_rgba(blob: bytes, width: int, height: int) -> list[list[tuple]]:
    """把 ICO 里的 32bpp BMP 帧转成 ``rows[y][x] = (r, g, b, a)``。

    ICO 的 BMP 是**自底向上**存的 —— 不翻转会把图上下颠倒。
    """
    header = struct.unpack("<IiiHHIIiiII", blob[:40])
    data_off = header[4]
    stride = width * 4

    rows = []
    for y in range(height):
        src_y = height - 1 - y
        start = data_off + src_y * stride
        row = blob[start:start + stride]
        out = []
        for x in range(width):
            b, g, r, a = row[x * 4:x * 4 + 4]
            # 部分 ICO 用 alpha=0 表示"不透明" (老格式遗留)。这里判断:
            # 如果整帧几乎没有 alpha<255 的像素, 就当全不透明处理。
            out.append((r, g, b, a))
        rows.append(out)
    return rows


def ensure_alpha(rows: list[list[tuple]]) -> list[list[tuple]]:
    """修正"alpha 全 0 但其实不透明"的老式 ICO。

    判据: 不透明像素 (a>=128) 占比为 0 而彩色像素大量存在时, 认为 alpha
    通道没被写入, 全部置 255。这条分支在多数现代 ICO 上不会触发。
    """
    opaque = sum(1 for row in rows for (_r, _g, _b, a) in row if a >= 128)
    if opaque:
        return rows
    return [
        [(r, g, b, 255) for (r, g, b, _a) in row]
        for row in rows
    ]


# ---------------------------------------------------------------------------
# 裁剪
# ---------------------------------------------------------------------------
def content_bbox(rows: list[list[tuple]]) -> tuple[int, int, int, int]:
    """不透明内容的边界 ``(x0, x1, y0, y1)``, 右/下开区间。"""
    height = len(rows)
    width = len(rows[0])
    x0, y0, x1, y1 = width, height, 0, 0

    for y in range(height):
        for x in range(width):
            if rows[y][x][3] > ALPHA_THRESHOLD:
                x0 = min(x0, x)
                y0 = min(y0, y)
                x1 = max(x1, x + 1)
                y1 = max(y1, y + 1)

    if x1 <= x0 or y1 <= y0:
        return 0, width, 0, height
    return x0, x1, y0, y1


def crop(rows: list[list[tuple]], pad: int = PADDING) -> list[list[tuple]]:
    """裁到内容 + ``pad``, 超出原图的部分补透明。"""
    height = len(rows)
    width = len(rows[0])
    x0, x1, y0, y1 = content_bbox(rows)

    x0 = max(0, x0 - pad)
    y0 = max(0, y0 - pad)
    x1 = min(width, x1 + pad)
    y1 = min(height, y1 + pad)

    return [[rows[y][x] for x in range(x0, x1)] for y in range(y0, y1)]


# ---------------------------------------------------------------------------
# 处理
# ---------------------------------------------------------------------------
def recolor(rows: list[list[tuple]], color: tuple[int, int, int]) -> list[list[tuple]]:
    """把内容换成单一颜色, 保留 alpha。

    为什么不简单地对 RGB 取反: 原图是深色字 + 抗锯齿灰边, 逐像素取反会
    把灰边变成另一种灰, 边缘出现脏晕。统一换成目标色、只留 alpha, 边缘
    才是干净的。
    """
    r, g, b = color
    return [
        [(r, g, b, a) for (_r, _g, _b, a) in row]
        for row in rows
    ]


def trim_uniform_alpha(rows: list[list[tuple]]) -> list[list[tuple]]:
    """去掉内容里透明的行列 (裁剪后可能还有一圈 pad 之外的透明)。"""
    return crop(rows, pad=0)


def first_glyph(rows: list[list[tuple]]) -> list[list[tuple]]:
    """切出第一个字母。

    为什么不去猜一个比例: 标识是 "anvil" 五个字母, 每个字母宽度差很多
    (i 很窄, n 很宽)。按 ``宽/5`` 切会把第一个字母和第二个的左半拼在
    一起, favicon 里看起来像两个残缺的字。

    正确做法是找**全透明列**当作分隔符 —— 那是排版时字形之间天然的空隙。
    """
    height = len(rows)
    width = len(rows[0])

    def blank(x: int) -> bool:
        return all(rows[y][x][3] <= ALPHA_THRESHOLD for y in range(height))

    # 跳过开头的空白
    start = 0
    while start < width and blank(start):
        start += 1

    # 扫到下一个空白列
    end = start
    while end < width and not blank(end):
        end += 1

    if end <= start:
        return rows

    # 纵向也收紧到该字母的实际范围
    glyph = [[rows[y][x] for x in range(start, end)] for y in range(height)]
    return trim_uniform_alpha(glyph)


def fit_square(
    rows: list[list[tuple]], size: int, fill: float = 0.82
) -> list[list[tuple]]:
    """把横向 logo 等比塞进正方形画布, 居中。

    Args:
        rows: 横图。
        size: 输出边长。
        fill: 内容最多占边长的比例。留白是给 favicon 用的 —— 铺满会在
            标签栏里显得比别人大一圈。
    """
    height = len(rows)
    width = len(rows[0])

    limit = int(size * fill)
    scale = min(limit / width, limit / height)
    new_w = max(1, int(width * scale))
    new_h = max(1, int(height * scale))

    scaled = resize(rows, new_w, new_h)

    canvas = [[(0, 0, 0, 0)] * size for _ in range(size)]
    ox = (size - new_w) // 2
    oy = (size - new_h) // 2
    for y in range(new_h):
        for x in range(new_w):
            canvas[oy + y][ox + x] = scaled[y][x]
    return canvas


def resize(rows: list[list[tuple]], new_w: int, new_h: int) -> list[list[tuple]]:
    """双线性缩放 (带 alpha 加权)。

    alpha 加权是必须的: 直接对 RGBA 做插值, 透明区域的 RGB=0 会把边缘
    拉成黑边。正确做法是在**预乘 alpha** 的空间里插值。
    """
    height = len(rows)
    width = len(rows[0])
    out = []

    for y in range(new_h):
        row = []
        sy = (y + 0.5) * height / new_h - 0.5
        y0 = max(0, min(height - 1, int(sy)))
        y1 = min(height - 1, y0 + 1)
        fy = sy - y0

        for x in range(new_w):
            sx = (x + 0.5) * width / new_w - 0.5
            x0 = max(0, min(width - 1, int(sx)))
            x1 = min(width - 1, x0 + 1)
            fx = sx - x0

            # 四个角，alpha 加权累加
            acc_r = acc_g = acc_b = acc_a = 0.0
            for (px, py, wgt) in (
                (x0, y0, (1 - fx) * (1 - fy)),
                (x1, y0, fx * (1 - fy)),
                (x0, y1, (1 - fx) * fy),
                (x1, y1, fx * fy),
            ):
                if wgt <= 0:
                    continue
                r, g, b, a = rows[py][px]
                wa = a / 255.0
                acc_r += r * wa * wgt
                acc_g += g * wa * wgt
                acc_b += b * wa * wgt
                acc_a += wa * wgt

            if acc_a <= 0:
                row.append((0, 0, 0, 0))
            else:
                # 逐通道钳制。双线性的权重之和可能因浮点误差略超 1,
                # 于是 acc_a*255 会变成 256 —— PNG 只接受 0~255。
                def clamp(v: float) -> int:
                    return max(0, min(255, int(round(v))))

                row.append(
                    (
                        clamp(acc_r / acc_a),
                        clamp(acc_g / acc_a),
                        clamp(acc_b / acc_a),
                        clamp(acc_a * 255),
                    )
                )
        out.append(row)
    return out


# ---------------------------------------------------------------------------
# 写 PNG
# ---------------------------------------------------------------------------
def write_png(path: Path, rows: list[list[tuple]]) -> None:
    height = len(rows)
    width = len(rows[0])

    raw = bytearray()
    for row in rows:
        raw.append(0)  # filter type 0
        for (r, g, b, a) in row:
            raw += bytes((r, g, b, a))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return (
            struct.pack(">I", len(data))
            + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> int:
    if not SOURCE.exists():
        print(f"找不到源文件: {SOURCE}")
        return 1

    data = SOURCE.read_bytes()
    frames = load_ico_frames(data)

    # 用最大的那帧 —— 缩小比放大干净
    width, height, blob = max(frames, key=lambda f: f[0] * f[1])
    rows = ensure_alpha(bmp_to_rgba(blob, width, height))
    print(f"源帧: {width}x{height}")

    cut = trim_uniform_alpha(crop(rows))
    print(f"裁剪后: {len(cut[0])}x{len(cut)}  (宽高比 {len(cut[0])/len(cut):.2f}:1)")

    colors = Counter(
        (r // 16 * 16, g // 16 * 16, b // 16 * 16)
        for row in cut for (r, g, b, a) in row if a > 128
    )
    print(f"主色: {colors.most_common(1)}")

    OUT.mkdir(parents=True, exist_ok=True)

    # 1) 横向 logo, 两套配色
    #    深色 UI 用浅色版; 浅色 UI 用原色版
    light = recolor(cut, INVERTED)
    dark = recolor(cut, (0x20, 0x20, 0x20))

    # 输出 2 倍尺寸, 高分屏才不糊。CSS 里按一半宽度显示。
    write_png(OUT / "logo-light.png", resize(light, len(cut[0]) * 2, len(cut) * 2))
    write_png(OUT / "logo-dark.png", resize(dark, len(cut[0]) * 2, len(cut) * 2))
    print(f"wrote logo-light.png / logo-dark.png")

    # 2) favicon 见下方单字母分支 —— 整排文字在方形画布里认不出来

    # 3) 方形 favicon 用单字母。
    #
    # 整排文字在 16px 下只有 2~3 行高、5.9% 像素不透明 —— 标签栏里是一条
    # 认不出的墨线。单个字母纵向占满, 才有辨识度。
    letter = first_glyph(cut)
    print(f"首字母: {len(letter[0])}x{len(letter)}")

    mark = recolor(letter, INVERTED)
    write_png(OUT / "favicon-mark.png", fit_square(mark, 256, fill=0.86))
    for size in (16, 32, 48, 64, 180, 192):
        write_png(OUT / f"favicon-{size}.png", fit_square(mark, size, fill=0.86))
    print("wrote favicon-mark.png + favicon-16/32/48/64/180/192.png")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
