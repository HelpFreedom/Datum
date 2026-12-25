"""Картинки поля воздуха: PNG для агента и GLB-наложение для окна.

PNG рисуется без matplotlib (его нет в зависимостях и не нужно): ячейка —
квадрат цвета температуры, тела — серые (источники тепла — тёмно-красные),
поверх — стрелки скорости В ПЛОСКОСТИ сечения. Два сечения через самую
горячую точку воздуха: сбоку (XZ) — видна тяга вверх и щели, сверху (XY) —
где над платой горячий карман.

GLB — те же два сечения цветными плоскостями и стрелки объёмными
указателями, одним мешем с цветом в вершинах (как поле напряжений звена).
Окно показывает его рядом с деталями корпуса.
"""

from __future__ import annotations

import io

import numpy as np
from PIL import Image, ImageDraw

__all__ = ["temperature_rgb", "sheet_png", "overlay_glb"]

#: Шкала температуры: холодный синий → голубой → жёлтый → красный → бордо.
#: Своя, а не heat_rgb напряжений: там зелёный — «хорошо», здесь это
#: смыслом был бы ложный «нормальный воздух».
_STOPS = np.array([0.0, 0.25, 0.5, 0.75, 1.0])
_COLS = np.array([[38, 52, 150], [42, 140, 220], [120, 210, 190], [250, 205, 60],
                  [205, 40, 40]], float)
SOLID_RGB = (150, 150, 150)
SOURCE_RGB = (110, 45, 45)


def temperature_rgb(u: np.ndarray) -> np.ndarray:
    u = np.clip(np.nan_to_num(np.asarray(u, float), nan=1.0), 0.0, 1.0)
    return np.stack([np.interp(u, _STOPS, _COLS[:, k]) for k in range(3)], axis=-1)


def _font(size: int):
    from datum.viz.section import _font as f
    return f(size)


def _slice(res, plane: str):
    """Срез через горячую точку: (T, тело, источник, va, vb, оси подписей)."""
    sol = res.solution
    i, j, k = res.stats["hot_index"]
    vel = sol.centre_velocity()
    src = np.zeros(sol.T.shape, bool)
    for m in res.sources.values():
        src |= m
    if plane == "xz":
        sl = (slice(None), j, slice(None))
        return sol.T[sl], sol.solid[sl], src[sl], vel[sl][..., 0], vel[sl][..., 2], (0, 2)
    sl = (slice(None), slice(None), k)
    return sol.T[sl], sol.solid[sl], src[sl], vel[sl][..., 0], vel[sl][..., 1], (0, 1)


def _panel(res, plane: str, vmin: float, vmax: float, px: int, vref: float):
    T2, solid2, src2, va, vb, _ = _slice(res, plane)
    na, nb = T2.shape
    rgb = temperature_rgb((T2 - vmin) / max(vmax - vmin, 1e-9))
    rgb[solid2] = SOLID_RGB
    rgb[src2] = SOURCE_RGB
    img = Image.fromarray(rgb.transpose(1, 0, 2)[::-1].astype(np.uint8)).resize(
        (na * px, nb * px), Image.NEAREST)
    draw = ImageDraw.Draw(img)
    stride = max(1, int(round(max(na, nb) / 24)))
    for a in range(stride // 2, na, stride):
        for b in range(stride // 2, nb, stride):
            if solid2[a, b]:
                continue
            sa, sb = va[a, b], vb[a, b]
            sp = float(np.hypot(sa, sb))
            if sp < 0.04 * vref:
                continue
            length = min(1.0, sp / vref) * stride * px * 0.9
            cx, cy = (a + 0.5) * px, (nb - b - 0.5) * px
            dx, dy = sa / sp * length, -sb / sp * length
            x0, y0, x1, y1 = cx - dx / 2, cy - dy / 2, cx + dx / 2, cy + dy / 2
            hx, hy = -dx * 0.35, -dy * 0.35
            head = [(x1 + hx - hy * 0.5, y1 + hy + hx * 0.5), (x1, y1),
                    (x1 + hx + hy * 0.5, y1 + hy - hx * 0.5)]
            for colour, width in (((20, 20, 20), 3), ((250, 250, 250), 1)):
                draw.line([(x0, y0), (x1, y1)], fill=colour, width=width)
                draw.line(head, fill=colour, width=width)
    return img


def sheet_png(res, *, title: str = "") -> bytes:
    """Лист: сечение сбоку и сверху через горячую точку, шкала, подписи."""
    st = res.stats
    vmin = res.ambient
    vmax = max(st["t_air_max"], vmin + 0.1)
    vref = max(st["v_inside_mm_s"] / 1000, 1e-6)
    nx, ny, nz = res.solution.T.shape
    px = int(np.clip(560 // max(nx, ny, nz), 4, 16))
    side = _panel(res, "xz", vmin, vmax, px, vref)
    top = _panel(res, "xy", vmin, vmax, px, vref)
    font, small = _font(16), _font(13)
    pad, head = 14, 64
    w = side.width + top.width + 3 * pad
    h = head + max(side.height, top.height) + 110
    sheet = Image.new("RGB", (w, h), (255, 255, 255))
    d = ImageDraw.Draw(sheet)
    d.text((pad, 8), title or "Воздух: температура и скорость", fill=(0, 0, 0), font=font)
    hx, hy, hz = st["hot_at"]
    d.text((pad, 32), f"сбоку: срез Y = {hy:.0f} мм", fill=(60, 60, 60), font=small)
    d.text((2 * pad + side.width, 32), f"сверху: срез Z = {hz:.0f} мм", fill=(60, 60, 60),
           font=small)
    sheet.paste(side, (pad, head))
    sheet.paste(top, (2 * pad + side.width, head))
    # Шкала
    y0 = head + max(side.height, top.height) + 16
    bar_w = min(360, w - 2 * pad)
    grad = temperature_rgb(np.linspace(0, 1, bar_w))[None].repeat(16, 0).astype(np.uint8)
    sheet.paste(Image.fromarray(grad), (pad, y0))
    d.text((pad, y0 + 20), f"{vmin:.1f} °C", fill=(0, 0, 0), font=small)
    d.text((pad + bar_w - 60, y0 + 20), f"{vmax:.1f} °C", fill=(0, 0, 0), font=small)
    d.text((pad, y0 + 42),
           f"воздух: макс. {st['t_air_max']:.1f} °C, среднее {st['t_air_mean']:.1f} °C; "
           f"серое — стенки и плата, тёмно-красное — источники тепла", fill=(0, 0, 0), font=small)
    d.text((pad, y0 + 62),
           f"стрелка во весь шаг = {st['v_inside_mm_s']:.0f} мм/с (в плоскости среза); "
           f"сетка {res.step:g} мм, {res.solution.status}", fill=(0, 0, 0), font=small)
    buf = io.BytesIO()
    sheet.save(buf, "PNG")
    return buf.getvalue()


# ------------------------------------------------------------------ GLB
def _arrow(p0, p1, r):
    """Стрелка: квадратный стержень и пирамида-наконечник. (вершины, треугольники)."""
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    d = p1 - p0
    L = float(np.linalg.norm(d))
    if L < 1e-9:
        return np.zeros((0, 3)), np.zeros((0, 3), int)
    e = d / L
    t = np.array([1.0, 0, 0]) if abs(e[0]) < 0.9 else np.array([0, 1.0, 0])
    a = np.cross(e, t)
    a /= np.linalg.norm(a)
    b = np.cross(e, a)
    neck = p0 + d * 0.65
    ring = lambda c, s: [c + s * (a + b), c + s * (-a + b), c + s * (-a - b), c + s * (a - b)]
    v = np.array(ring(p0, r) + ring(neck, r) + ring(neck, 2.2 * r) + [p1])
    f = []
    for i in range(4):
        j = (i + 1) % 4
        f += [[i, j, 4 + j], [i, 4 + j, 4 + i]]          # стержень
        f += [[8 + i, 8 + j, 12]]                         # наконечник
        f += [[8 + j, 8 + i, 4 + i], [8 + j, 4 + i, 4 + j]]  # уступ
    f += [[0, 2, 1], [0, 3, 2]]
    return v, np.array(f)


def overlay_glb(res, *, name: str = "воздух") -> tuple[bytes, dict]:
    """Два цветных сечения и стрелки одним GLB; (байты, сводка для окна)."""
    from datum.io.glb import mesh_to_glb

    sol = res.solution
    st = res.stats
    vmin, vmax = res.ambient, max(st["t_air_max"], res.ambient + 0.1)
    s, o = res.step, res.origin
    i_hot, j_hot, k_hot = st["hot_index"]
    vel = sol.centre_velocity()
    verts, faces, cols = [], [], []
    nv = 0

    def quad(corners, colour):
        nonlocal nv
        verts.extend(corners)
        cols.extend([colour] * 4)
        faces.extend([[nv, nv + 1, nv + 2], [nv, nv + 2, nv + 3],      # обе стороны:
                      [nv, nv + 2, nv + 1], [nv, nv + 3, nv + 2]])     # материал односторонний
        nv += 4

    rgb = temperature_rgb((sol.T - vmin) / max(vmax - vmin, 1e-9))
    nx, ny, nz = sol.T.shape
    y = o[1] + (j_hot + 0.5) * s
    for i in range(nx):
        for k in range(nz):
            if sol.solid[i, j_hot, k]:
                continue
            x0, z0 = o[0] + i * s, o[2] + k * s
            quad([(x0, y, z0), (x0 + s, y, z0), (x0 + s, y, z0 + s), (x0, y, z0 + s)],
                 rgb[i, j_hot, k])
    z = o[2] + (k_hot + 0.5) * s
    for i in range(nx):
        for j in range(ny):
            if sol.solid[i, j, k_hot]:
                continue
            x0, y0 = o[0] + i * s, o[1] + j * s
            quad([(x0, y0, z), (x0 + s, y0, z), (x0 + s, y0 + s, z), (x0, y0 + s, z)],
                 rgb[i, j, k_hot])
    vref = max(st["v_inside_mm_s"] / 1000, 1e-6)
    stride = max(1, int(round(max(nx, ny, nz) / 20)))
    arrows = 0
    for plane in ("xz", "xy"):
        for i in range(stride // 2, nx, stride):
            for c in range(stride // 2, nz if plane == "xz" else ny, stride):
                j, k = (j_hot, c) if plane == "xz" else (c, k_hot)
                if sol.solid[i, j, k]:
                    continue
                v = vel[i, j, k].copy()
                v[1 if plane == "xz" else 2] = 0.0
                sp = float(np.linalg.norm(v))
                if sp < 0.04 * vref:
                    continue
                centre = np.array(res.centre(i, j, k))
                d = v / sp * min(1.0, sp / vref) * stride * s * 0.9
                av, af = _arrow(centre - d / 2, centre + d / 2, 0.08 * stride * s)
                if not len(av):
                    continue
                verts.extend(av.tolist())
                cols.extend([(25, 25, 25)] * len(av))
                faces.extend((af + nv).tolist())
                nv += len(av)
                arrows += 1
    V = np.asarray(verts, float)
    blob = mesh_to_glb(V, np.asarray(faces, int), name=name,
                       vertex_colors=np.asarray(cols, float))
    lo, hi = (V.min(axis=0), V.max(axis=0)) if len(V) else (np.zeros(3), np.zeros(3))
    return blob, {"tris": len(faces), "verts": len(V), "arrows": arrows,
                  "bbox": [round(float(x), 3) for x in (*lo, *hi)]}
