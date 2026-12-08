"""生成 PetitPad 高清矢量风格 PNG 图标（供 Android APK 与 Windows EXE 共享）。"""
from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def _encode_png(width: int, height: int, rgba: bytearray) -> bytes:
    rows = bytearray()
    stride = width * 4
    for y in range(height):
        rows.append(0)
        rows.extend(rgba[y * stride : (y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + _png_chunk(b"IEND", b"")
    )


def _sd_rounded_box(px: float, py: float, bx: float, by: float, r: float) -> float:
    qx = abs(px) - bx + r
    qy = abs(py) - by + r
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - r


def _sd_circle(px: float, py: float, cx: float, cy: float, r: float) -> float:
    return math.hypot(px - cx, py - cy) - r


def _sd_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    pax, pay = px - ax, py - ay
    bax, bay = bx - ax, by - ay
    h = max(0.0, min(1.0, (pax * bax + pay * bay) / (bax * bax + bay * bay + 1e-9)))
    return math.hypot(pax - bax * h, pay - bay * h)


def _blend(dst: list[float], r: float, g: float, b: float, a: float) -> None:
    if a <= 0.0:
        return
    inv = 1.0 - a
    dst[0] = r * a + dst[0] * inv
    dst[1] = g * a + dst[1] * inv
    dst[2] = b * a + dst[2] * inv
    dst[3] = a + dst[3] * inv


def render_icon(size: int) -> bytes:
    """绘制 Muse 白/浅蓝/炭黑极简线稿手柄圆角图标。"""
    buf = bytearray(size * size * 4)
    aa = 1.6 / size
    for y in range(size):
        ny = (y + 0.5) / size * 2.0 - 1.0
        for x in range(size):
            nx = (x + 0.5) / size * 2.0 - 1.0
            col = [0.0, 0.0, 0.0, 0.0]

            # 1) 外层浅蓝渐变圆角底
            d_outer = _sd_rounded_box(nx, ny, 0.90, 0.90, 0.34)
            a_outer = max(0.0, min(1.0, 0.5 - d_outer / aa))
            if a_outer > 0.0:
                t = max(0.0, min(1.0, (nx + ny + 1.8) / 3.6))
                bg_r = 228 + (196 - 228) * t
                bg_g = 241 + (224 - 241) * t
                bg_b = 255 + (252 - 255) * t
                _blend(col, bg_r, bg_g, bg_b, a_outer)

            # 2) 内层纯白圆角工作台面
            d_inner = _sd_rounded_box(nx, ny, 0.72, 0.72, 0.25)
            a_inner = max(0.0, min(1.0, 0.5 - d_inner / aa))
            if a_inner > 0.0:
                _blend(col, 255.0, 255.0, 255.0, a_inner)

            # 3) 中央炭黑极简手柄轮廓 + 浅蓝按键点缀
            # 机身主躯干与两侧握把（平滑联合）
            d_body = _sd_rounded_box(nx, ny + 0.03, 0.44, 0.22, 0.16)
            d_lgrip = _sd_circle(nx, ny, -0.34, 0.16, 0.18)
            d_rgrip = _sd_circle(nx, ny, 0.34, 0.16, 0.18)
            d_pad = min(d_body, d_lgrip, d_rgrip)
            # 镂空下弧
            d_cut = _sd_circle(nx, ny, 0.0, 0.36, 0.23)
            d_pad = max(d_pad, -d_cut)

            # 炭黑描边（技术线稿风）
            stroke_w = 0.045
            a_stroke = max(0.0, min(1.0, 0.5 - (abs(d_pad) - stroke_w) / aa))
            if a_stroke > 0.0:
                _blend(col, 27.0, 32.0, 41.0, a_stroke)

            # 左侧十字方向键（炭黑）
            d_dh = _sd_segment(nx, ny, -0.33, -0.02, -0.17, -0.02) - 0.032
            d_dv = _sd_segment(nx, ny, -0.25, -0.10, -0.25, 0.06) - 0.032
            a_dpad = max(0.0, min(1.0, 0.5 - min(d_dh, d_dv) / aa))
            if a_dpad > 0.0:
                _blend(col, 27.0, 32.0, 41.0, a_dpad)

            # 右侧两枚浅蓝 + 炭黑几何按键
            d_b1 = _sd_circle(nx, ny, 0.22, -0.08, 0.055)
            d_b2 = _sd_circle(nx, ny, 0.32, 0.02, 0.055)
            a_b1 = max(0.0, min(1.0, 0.5 - d_b1 / aa))
            a_b2 = max(0.0, min(1.0, 0.5 - d_b2 / aa))
            if a_b1 > 0.0:
                _blend(col, 35.0, 122.0, 232.0, a_b1)
            if a_b2 > 0.0:
                _blend(col, 77.0, 163.0, 255.0, a_b2)

            idx = (y * size + x) * 4
            buf[idx] = max(0, min(255, int(round(col[0]))))
            buf[idx + 1] = max(0, min(255, int(round(col[1]))))
            buf[idx + 2] = max(0, min(255, int(round(col[2]))))
            buf[idx + 3] = max(0, min(255, int(round(col[3] * 255.0))))
    return _encode_png(size, size, buf)


def write_ico_from_pngs(ico_path: Path, png_blobs: list[tuple[int, bytes]]) -> None:
    """将多尺寸 PNG 封装为标准 Windows Vista+ ICO（无需第三方库）。"""
    header = struct.pack("<HHH", 0, 1, len(png_blobs))
    offset = 6 + 16 * len(png_blobs)
    entries = bytearray()
    payload = bytearray()
    for size, data in png_blobs:
        dim = 0 if size >= 256 else size
        entries.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset))
        payload.extend(data)
        offset += len(data)
    ico_path.write_bytes(header + bytes(entries) + bytes(payload))


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    assets = root / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    pngs: dict[int, bytes] = {}
    for sz in (48, 72, 96, 144, 192, 256):
        data = render_icon(sz)
        pngs[sz] = data
        (assets / f"icon-{sz}.png").write_bytes(data)
    write_ico_from_pngs(assets / "petitpad.ico", [(48, pngs[48]), (96, pngs[96]), (256, pngs[256])])
    print("Generated icons in", assets)


if __name__ == "__main__":
    main()
