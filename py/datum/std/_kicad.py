"""Чтение .kicad_pcb (KiCad 6–9) — ровно то, что нужно корпусу.

Свой маленький разборщик S-выражений, а не библиотека: формат прост, а
лишняя зависимость ради сотни строк не окупается. Читается:

  * контур платы — всё на слое Edge.Cuts: `gr_line`, `gr_rect`, `gr_arc`
    (start/mid/end), `gr_circle`, `gr_poly` и то же `fp_*` внутри посадочных
    мест; отрезки сшиваются `shapely.ops.polygonize`;
  * посадочные места — `(footprint "Lib:Name" (layer …) (at x y [угол]) …)`:
    обозначение, сторона, габарит по контуру CrtYd (нет его — по площадкам,
    с пометкой), путь к 3D-модели, сверловки площадок.

Координаты здесь — как в файле KiCad (Y ВНИЗ, мм). Переворот Y и сдвиг в
ноль делает `Board.from_kicad`: разбор ничего не нормализует сам, чтобы его
было видно и проверить отдельно.

KiCad 5 и старше (`module`, дуга через центр и угол) не поддерживаются:
отказ называет формат, а не рисует неверный контур.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

__all__ = ["parse_sexpr", "read_pcb", "PcbFootprint", "PcbData"]

_TOKEN = re.compile(r'\(|\)|"((?:[^"\\]|\\.)*)"|([^\s()"]+)')


class _Str(str):
    """Строка, бывшая в кавычках: «"0"» в файле — имя, а не число."""


def parse_sexpr(text: str) -> list:
    """S-выражение в списки: атомы — str, строки в кавычках — `_Str`."""
    stack: list[list] = [[]]
    for m in _TOKEN.finditer(text):
        tok = m.group(0)
        if tok == "(":
            stack.append([])
        elif tok == ")":
            if len(stack) < 2:
                raise ValueError("лишняя «)» в файле KiCad")
            done = stack.pop()
            stack[-1].append(done)
        elif m.group(1) is not None:
            stack[-1].append(_Str(m.group(1).replace('\\"', '"').replace("\\\\", "\\")))
        else:
            stack[-1].append(m.group(2))
    if len(stack) != 1:
        raise ValueError(f"файл KiCad оборван: не закрыто скобок — {len(stack) - 1}")
    return stack[0]


def _kids(node: list, head: str) -> list[list]:
    return [c for c in node[1:] if isinstance(c, list) and c and c[0] == head]


def _kid(node: list, head: str) -> list | None:
    found = _kids(node, head)
    return found[0] if found else None


def _nums(node: list | None) -> list[float]:
    if node is None:
        return []
    out = []
    for v in node[1:]:
        if isinstance(v, str) and not isinstance(v, _Str):
            try:
                out.append(float(v))
            except ValueError:
                pass
    return out


def _pt(node: list, head: str) -> tuple[float, float] | None:
    n = _nums(_kid(node, head))
    return (n[0], n[1]) if len(n) >= 2 else None


def _layer(node: list) -> str:
    n = _kid(node, "layer")
    return str(n[1]) if n and len(n) > 1 else ""


def arc_points(s, m, e, *, step_deg: float = 5.0) -> list[tuple[float, float]]:
    """Дуга через три точки — ломаная от s через m к e (концы точные)."""
    (ax, ay), (bx, by), (cx, cy) = s, m, e
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-12:                         # три точки на прямой — это отрезок
        return [s, e]
    ux = ((ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay)
          + (cx * cx + cy * cy) * (ay - by)) / d
    uy = ((ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx)
          + (cx * cx + cy * cy) * (bx - ax)) / d
    r = math.hypot(ax - ux, ay - uy)
    a0, am, a1 = (math.atan2(p[1] - uy, p[0] - ux) for p in (s, m, e))
    two = 2 * math.pi
    sweep = (a1 - a0) % two
    if (am - a0) % two > sweep:                # середина не на пути против часовой
        sweep -= two
    n = max(2, int(math.ceil(abs(math.degrees(sweep)) / step_deg)))
    pts = [s]
    for i in range(1, n):
        a = a0 + sweep * i / n
        pts.append((ux + r * math.cos(a), uy + r * math.sin(a)))
    pts.append(e)
    return pts


def _circle_points(c, e, n: int = 72) -> list[tuple[float, float]]:
    r = math.hypot(e[0] - c[0], e[1] - c[1])
    return [(c[0] + r * math.cos(2 * math.pi * i / n), c[1] + r * math.sin(2 * math.pi * i / n))
            for i in range(n)]


def _shape_paths(node: list, prefix: str) -> tuple[list[list], list[list]]:
    """Графический элемент → (открытые ломаные, замкнутые контуры)."""
    kind = node[0][len(prefix):]
    if kind == "line":
        return [[_pt(node, "start"), _pt(node, "end")]], []
    if kind == "rect":
        (x0, y0), (x1, y1) = _pt(node, "start"), _pt(node, "end")
        return [], [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]]
    if kind == "arc":
        if _kid(node, "mid") is None:
            raise ValueError("дуга без (mid …) — это формат KiCad 5; пересохраните плату "
                             "в KiCad 6 или новее")
        return [arc_points(_pt(node, "start"), _pt(node, "mid"), _pt(node, "end"))], []
    if kind == "circle":
        return [], [_circle_points(_pt(node, "center"), _pt(node, "end"))]
    if kind == "poly":
        pts = [(float(p[1]), float(p[2])) for p in _kids(_kid(node, "pts") or [], "xy")]
        return [], [pts] if len(pts) >= 3 else []
    return [], []


@dataclass
class PcbFootprint:
    ref: str
    lib: str                                   # «Lib:Name»
    side: str                                  # top | bottom
    at: tuple[float, float, float]             # x, y, угол — как в файле (Y вниз)
    courtyard: list[tuple[float, float]] = field(default_factory=list)
    pads: list[tuple[float, float]] = field(default_factory=list)   # углы площадок
    drills: list[float] = field(default_factory=list)
    model: str = ""
    model_offset: tuple[float, float, float] = (0.0, 0.0, 0.0)
    model_rotate: tuple[float, float, float] = (0.0, 0.0, 0.0)

    @property
    def name(self) -> str:
        return self.lib.split(":", 1)[-1]


@dataclass
class PcbData:
    open_paths: list[list[tuple[float, float]]]
    closed_paths: list[list[tuple[float, float]]]
    footprints: list[PcbFootprint]


def _local(at: tuple[float, float, float]):
    """Локальные координаты посадочного места → координаты платы KiCad.

    Угол в KiCad — против часовой НА ЭКРАНЕ, где Y смотрит вниз: вектор (1, 0)
    при 90° уходит в (0, −1).
    """
    x0, y0, rot = at
    c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))

    def tf(p):
        return (x0 + p[0] * c + p[1] * s, y0 - p[0] * s + p[1] * c)

    return tf


def read_pcb(text: str) -> PcbData:
    root = parse_sexpr(text)
    if not root or not isinstance(root[0], list) or root[0][0] != "kicad_pcb":
        raise ValueError("это не файл .kicad_pcb: нет корня (kicad_pcb …)")
    pcb = root[0]
    if _kids(pcb, "module"):
        raise ValueError("посадочные места записаны как (module …) — это KiCad 5; "
                         "пересохраните плату в KiCad 6 или новее")
    open_paths: list = []
    closed: list = []
    for node in pcb[1:]:
        if isinstance(node, list) and node and str(node[0]).startswith("gr_") \
                and _layer(node) == "Edge.Cuts":
            o, c = _shape_paths(node, "gr_")
            open_paths += o
            closed += c

    fps: list[PcbFootprint] = []
    for fp in _kids(pcb, "footprint"):
        at_n = _nums(_kid(fp, "at"))
        at = (at_n[0], at_n[1], at_n[2] if len(at_n) > 2 else 0.0)
        tf = _local(at)
        ref = ""
        for prop in _kids(fp, "property"):
            if len(prop) > 2 and prop[1] == "Reference":
                ref = str(prop[2])
        for t in _kids(fp, "fp_text"):
            if not ref and len(t) > 2 and t[1] == "reference":
                ref = str(t[2])
        side = "bottom" if _layer(fp) == "B.Cu" else "top"
        item = PcbFootprint(ref=ref or "?", lib=str(fp[1]), side=side, at=at)
        for g in fp[1:]:
            if not (isinstance(g, list) and g and str(g[0]).startswith("fp_")):
                continue
            layer = _layer(g)
            if layer not in ("Edge.Cuts", "F.CrtYd", "B.CrtYd"):
                continue
            o, c = _shape_paths(g, "fp_")
            o = [[tf(p) for p in path] for path in o]
            c = [[tf(p) for p in path] for path in c]
            if layer == "Edge.Cuts":
                open_paths += o
                closed += c
            else:
                for path in o + c:
                    item.courtyard += path
        for pad in _kids(fp, "pad"):
            p = _nums(_kid(pad, "at"))
            size = _nums(_kid(pad, "size"))
            drill = _nums(_kid(pad, "drill"))
            if drill:
                item.drills.append(drill[0])
            if len(p) >= 2:
                half = max(size + drill + [0.0]) / 2
                for dx, dy in ((-half, -half), (half, -half), (half, half), (-half, half)):
                    item.pads.append(tf((p[0] + dx, p[1] + dy)))
        model = _kid(fp, "model")
        if model is not None and len(model) > 1:
            item.model = str(model[1])
            off = _nums(_kid(_kid(model, "offset") or ["offset"], "xyz"))
            rot = _nums(_kid(_kid(model, "rotate") or ["rotate"], "xyz"))
            if len(off) == 3:
                item.model_offset = tuple(off)
            if len(rot) == 3:
                item.model_rotate = tuple(rot)
        fps.append(item)
    return PcbData(open_paths=open_paths, closed_paths=closed, footprints=fps)
