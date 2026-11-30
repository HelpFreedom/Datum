"""Корпус под плату: основание со стойками и проёмами, крышка на винтах.

    from datum.std.enclosure import Board, Enclosure, Component, usb_c

    плата = Board.rect(70, 50, corner_r=3, hole_d=3.2, hole_inset=3.5,
                       components=[Component("U1", 20, 15, 35, 30, height=2.0)],
                       ports=[usb_c("-X", pos=25, overhang=0.6)])
    # или: Board.from_kicad("плата.kicad_pcb", heights={"J1": 3.3, "U1": 1.2})
    корпус = Enclosure(плата, wall=2.0, gap=5.0, standoff=5.0)
    return корпус.base()             # и корпус.lid(), корпус.board_solid()

КООРДИНАТЫ. Плата: X вправо, Y вверх, угол габарита платы в (0, 0) — так её
описывают руками и так её отдаёт `Board.from_kicad` (Y у KiCad смотрит ВНИЗ,
он переворачивается). Корпус: по центру XY, низ основания на Z=0. Основание
печатается как стоит (`print_up="+Z"`), крышка — ВВЕРХ ДНОМ (`print_up="-Z"`):
губка и бобышки тогда смотрят вверх и поддержек не просят.

ПОРЯДОК ПО ВЫСОТЕ: дно `floor` → стойки `standoff` → плата `thickness` →
самый высокий верхний компонент (или порт) → зазор `top_clear` → низ крышки.
Шов крышки — на верхнем торце стенок.

ВЫСОТ КОМПОНЕНТОВ В KiCad НЕТ. Их не угадывают: `heights` по обозначению или
имени посадочного места, `default_height` — явно, иначе отказ со списком
обозначений. В проекте высоты — параметры с происхождением (паспорт, замер).

ВИНТЫ. Правило мастерской — «каждый наружный винт вертикально снизу»:
`lid_screws="below"` (по умолчанию) — винт идёт снизу через дно и угловую
колонну во вставку в бобышке крышки, головка утоплена в дно. `"above"` —
винт сверху через крышку во вставку колонны, головка на крышке. Плата
крепится сверху винтами во вставки (`board_fix="insert"`) или в пилотное
отверстие под саморез (`"self_tap"`).

Ошибки — `EnclosureError` с названной причиной и тем, что есть: «угловая колонна ⌀9.2
… задевает плату при gap 1: нужен gap ≥ 5.4 мм». Тихих подмен нет: проём под
вилку, который не помещается в стенку, сужается до проёма под гнездо — и
об этом говорит `summary()` и проверка досягаемости.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from pathlib import Path

from datum.geom.booleans import diff, union
from datum.geom.features import cup
from datum.geom.measure import inter_vol, min_gap
from datum.geom.prims import box, cyl_z, extrude, prism_xz, prism_yz
from datum.geom.profile2d import rrect_poly
from datum.geom.solid import Solid
from datum.geom.xform import move, rotate

__all__ = ["EnclosureError", "Board", "Hole", "Component", "Port", "Fastener", "Enclosure",
           "usb_c", "fastener", "MIN_WALL", "INSERT", "PILOT", "CLEARANCE", "HEAD_D",
           "STANDARD_LENGTHS", "USBC_RECEPTACLE", "USBC_PLUG", "USBC_PLUG_MATING"]

# ------------------------------------------------------------ правило мастерской
MIN_WALL = 1.6               # стенки от 1.6 мм: четыре периметра сопла 0.4
MIN_UNDER = 0.6              # под глухим отверстием остаётся хотя бы три слоя
_EPS = 0.02

# ------------------------------------------------------ крепёж, мм
# Вставки с нагревом: типовые рекомендации производителей вставок (Ruthex /
# CNC Kitchen), сверить с паспортом своих. (⌀ отверстия, глубина отверстия.)
INSERT = {"M2": (3.2, 4.0), "M2.5": (3.6, 5.0), "M3": (4.0, 6.0)}   # M3: вставка 5.7 → 6
# Пилотное отверстие под саморез в пластик — те же источники; глубина —
# заход 2d плюс миллиметр на конус винта.
PILOT = {"M2": (1.6, 5.0), "M2.5": (2.0, 6.0), "M3": (2.5, 7.0)}
CLEARANCE = {"M2": 2.4, "M2.5": 2.9, "M3": 3.4}     # ISO 273, средний ряд
HEAD_D = {"M2": 3.8, "M2.5": 4.5, "M3": 5.5}        # ISO 4762, головка под шестигранник
HEAD_CLEAR = 0.5             # цековка шире головки
STANDARD_LENGTHS = (3, 4, 5, 6, 8, 10, 12, 14, 16, 18, 20, 22, 25, 30, 35, 40, 45, 50)

# ------------------------------------------------------ USB Type-C, мм
# По спецификации USB Type-C, сверить с паспортом разъёма.
USBC_RECEPTACLE = (8.94, 3.26)     # проём гнезда
USBC_PLUG = (12.35, 6.5)           # наибольший корпус вилки
USBC_PLUG_MATING = 6.65            # длина сопряжения вилки
PORT_CLEAR = 0.3                   # зазор проёма на сторону


class EnclosureError(ValueError):
    """Плата и параметры корпуса несовместимы — с названной причиной."""


# ============================================================== плата
@dataclass(frozen=True)
class Hole:
    """Крепёжное отверстие платы: центр (x, y), диаметр d — в координатах платы."""
    x: float
    y: float
    d: float


def _watts(v):
    """Мощность из словаря `watts`: число или вилка [низ, верх] → кортеж."""
    return float(v) if isinstance(v, (int, float)) else tuple(float(x) for x in v)


@dataclass(frozen=True)
class Component:
    """Компонент коробкой: габарит в плане (x0, y0)–(x1, y1) и высота над платой.

    `side="bottom"` — под платой, высота вниз от её низа. `watts` — рассеиваемая
    мощность для теплового расчёта, Вт: число или вилка (низ, верх). `theta` —
    тепловое сопротивление кристалл→воздух корпуса, °C/Вт (паспорт или замер,
    число или вилка), `t_max` — предел чипа, °C: с ними `Enclosure.thermal`
    считает температуру самого чипа, а не только воздуха. `model` — путь к 3D-модели KiCad, если плата
    пришла оттуда; `source` — откуда габарит (`courtyard`, `pads`, `manual`).
    """
    name: str
    x0: float
    y0: float
    x1: float
    y1: float
    height: float
    side: str = "top"
    watts: float | tuple = 0.0
    theta: float | tuple | None = None
    t_max: float | None = None
    model: str = ""
    model_offset: tuple = (0.0, 0.0, 0.0)
    model_rotate: tuple = (0.0, 0.0, 0.0)
    at: tuple = (0.0, 0.0, 0.0)        # положение и угол посадочного места (Y вверх)
    footprint: str = ""
    source: str = "manual"

    def __post_init__(self):
        if self.side not in ("top", "bottom"):
            raise EnclosureError(f"{self.name}: side — top или bottom, получено {self.side!r}")
        if not (self.x1 > self.x0 and self.y1 > self.y0):
            raise EnclosureError(f"{self.name}: габарит ({self.x0:g}, {self.y0:g})–"
                                 f"({self.x1:g}, {self.y1:g}) пуст")
        if self.height <= 0:
            raise EnclosureError(f"{self.name}: высота {self.height:g} мм — нужна положительная")
        if (self.theta is None) != (self.t_max is None):
            # Одно без другого бессмысленно: θ без предела не с чем сравнить,
            # предел без θ не во что пересчитать. Молча пропустить — значит
            # человек решит, что чип проверен.
            raise EnclosureError(f"{self.name}: theta и t_max задаются вместе — "
                                 f"θ (°C/Вт) без предела чипа не с чем сравнить, и наоборот")

    @property
    def watts_band(self) -> tuple[float, float]:
        """Мощность вилкой (низ, верх) — `watts` бывает числом или парой."""
        w = self.watts
        return (float(w), float(w)) if isinstance(w, (int, float)) else (float(w[0]), float(w[1]))


@dataclass(frozen=True)
class Port:
    """Разъём на краю платы, под который в стенке режется проём.

    `edge` — край платы (`+X`, `-X`, `+Y`, `-Y`), `pos` — центр вдоль края (Y для
    ±X, X для ±Y), `z` — центр над ВЕРХОМ платы, `width`×`height` — сечение
    гнезда, `overhang` — насколько разъём выступает за край платы. `plug` —
    сечение корпуса вилки (w, h): пролезет в стенку — проём режется под вилку;
    `plug_reach` — на сколько гнездо может быть утоплено от наружной грани
    стенки, если вилка в проём не входит. `component` — имя компонента-разъёма:
    его зазор до основания мерится от проёма, а не от стенки.
    """
    name: str
    edge: str
    pos: float
    z: float
    width: float
    height: float
    overhang: float = 0.0
    plug: tuple | None = None
    plug_reach: float | None = None
    round: bool = False
    component: str = ""

    def __post_init__(self):
        if self.edge not in ("+X", "-X", "+Y", "-Y"):
            raise EnclosureError(f"порт {self.name}: край {self.edge!r} — один из +X, -X, +Y, -Y")
        if self.width <= 0 or self.height <= 0:
            raise EnclosureError(f"порт {self.name}: сечение {self.width:g}×{self.height:g} пусто")


def usb_c(edge: str, pos: float, *, z: float | None = None, overhang: float = 0.0,
          name: str = "USB-C", component: str = "", plug: tuple | None = USBC_PLUG,
          plug_reach: float | None = USBC_PLUG_MATING) -> Port:
    """Гнездо USB Type-C, лежащее на плате: центр по умолчанию на половине высоты."""
    w, h = USBC_RECEPTACLE
    return Port(name, edge, pos, h / 2 if z is None else z, w, h, overhang=overhang,
                plug=plug, plug_reach=plug_reach, round=True, component=component)


@dataclass
class Board:
    """Печатная плата: контур (shapely, мм), толщина, отверстия, компоненты, порты.

    Угол габарита контура — в (0, 0): все остальные координаты от него.
    """
    outline: object
    thickness: float = 1.6
    holes: list = field(default_factory=list)
    components: list = field(default_factory=list)
    ports: list = field(default_factory=list)
    source: str = ""

    def __post_init__(self):
        o = self.outline
        if o is None or o.is_empty or not o.is_valid or o.geom_type != "Polygon":
            raise EnclosureError("контур платы — один правильный многоугольник shapely")
        x0, y0, _, _ = o.bounds
        if abs(x0) > 1e-6 or abs(y0) > 1e-6:
            raise EnclosureError(f"угол габарита платы в ({x0:g}, {y0:g}), а должен быть в (0, 0): "
                                 f"сдвиньте контур и всё остальное (shapely.affinity.translate)")
        if self.thickness <= 0:
            raise EnclosureError(f"толщина платы {self.thickness:g} мм")
        self.holes = [h if isinstance(h, Hole) else Hole(*h) for h in self.holes]
        from shapely.geometry import Point

        for h in self.holes:
            if not o.contains(Point(h.x, h.y).buffer(h.d / 2)):
                raise EnclosureError(f"отверстие ⌀{h.d:g} в ({h.x:g}, {h.y:g}) не внутри контура платы")
        names = [c.name for c in self.components]
        dup = sorted({n for n in names if names.count(n) > 1})
        if dup:
            raise EnclosureError(f"одинаковые имена компонентов: {', '.join(dup)}")

    @property
    def width(self) -> float:
        return self.outline.bounds[2]

    @property
    def depth(self) -> float:
        return self.outline.bounds[3]

    def component(self, name: str) -> Component:
        for c in self.components:
            if c.name == name:
                return c
        raise EnclosureError(f"нет компонента {name!r}; есть: "
                             f"{', '.join(c.name for c in self.components) or 'ни одного'}")

    # ------------------------------------------------------------ построение
    @classmethod
    def rect(cls, w: float, d: float, *, thickness: float = 1.6, corner_r: float = 0.0,
             holes=(), hole_d: float | None = None, hole_inset: float | None = None,
             components=(), ports=()) -> "Board":
        """Прямоугольная плата; `hole_d` + `hole_inset` — четыре отверстия по углам."""
        outline = rrect_poly(0, 0, w, d, corner_r) if corner_r > 0 else \
            rrect_poly(0, 0, w, d, 0.0)
        hs = list(holes)
        if (hole_d is None) != (hole_inset is None):
            raise EnclosureError("угловые отверстия задаются парой: hole_d и hole_inset")
        if hole_d is not None:
            i = hole_inset
            hs += [Hole(i, i, hole_d), Hole(w - i, i, hole_d), Hole(w - i, d - i, hole_d),
                   Hole(i, d - i, hole_d)]
        return cls(outline, thickness, hs, list(components), list(ports), source="rect")

    @classmethod
    def from_kicad(cls, path, *, heights: dict | None = None,
                   default_height: float | None = None, thickness: float | None = None,
                   ignore=(), watts: dict | None = None, ports=()) -> "Board":
        """Плата из .kicad_pcb: контур Edge.Cuts, компоненты по CrtYd, отверстия.

        Отверстия — посадочные места, чьё имя начинается с `MountingHole`
        (⌀ — сверловка площадки). Высоты — `heights` по обозначению («J1»),
        полному («Lib:Name») или короткому имени места, затем `default_height`;
        без высоты — отказ со списком. `ignore` — обозначения, которые не
        компоненты (логотипы, реперы). Толщина — из (general (thickness …)).
        """
        from shapely.affinity import translate
        from shapely.geometry import LineString, Polygon
        from shapely.ops import polygonize, unary_union

        from datum.std._kicad import parse_sexpr, read_pcb

        text = Path(path).read_text(encoding="utf-8")
        try:
            data = read_pcb(text)
        except ValueError as e:
            raise EnclosureError(f"{Path(path).name}: {e}") from None
        if thickness is None:
            root = parse_sexpr(text)[0]
            gen = next((c for c in root[1:] if isinstance(c, list) and c[0] == "general"), [])
            th = next((c for c in gen[1:] if isinstance(c, list) and c[0] == "thickness"), None)
            thickness = float(th[1]) if th else 1.6
        flip = (lambda p: (p[0], -p[1]))
        lines = [LineString([flip(p) for p in path]) for path in data.open_paths if len(path) > 1]
        polys = list(polygonize(unary_union(lines))) if lines else []
        polys += [Polygon([flip(p) for p in path]) for path in data.closed_paths]
        polys = [p.buffer(0) for p in polys if p.area > 1e-6]
        if not polys:
            raise EnclosureError(f"{Path(path).name}: нет замкнутого контура на слое Edge.Cuts")
        outline = max(polys, key=lambda p: p.area)
        for p in polys:
            if p is not outline and outline.contains(p.representative_point()):
                outline = outline.difference(p)
        if outline.geom_type != "Polygon":
            raise EnclosureError(f"{Path(path).name}: контур Edge.Cuts распался на части")
        ox, oy = outline.bounds[0], outline.bounds[1]
        outline = translate(outline, -ox, -oy)

        def tf(p):
            return (p[0] - ox, -p[1] - oy)

        heights = dict(heights or {})
        watts = dict(watts or {})
        holes, comps, missing = [], [], []
        for fp in data.footprints:
            if fp.ref in ignore:
                continue
            x, y = tf(fp.at[:2])
            if fp.name.startswith("MountingHole"):
                if not fp.drills:
                    raise EnclosureError(f"{fp.ref} ({fp.lib}): у отверстия нет сверловки площадки")
                holes.append(Hole(round(x, 4), round(y, 4), max(fp.drills)))
                continue
            pts, src = fp.courtyard, "courtyard"
            if not pts:
                pts, src = fp.pads, "pads"
            if not pts:
                continue                       # ни контура, ни площадок: графика
            h = next((heights[k] for k in (fp.ref, fp.lib, fp.name) if k in heights),
                     default_height)
            if h is None:
                missing.append(f"{fp.ref} ({fp.lib})")
                continue
            q = [tf(p) for p in pts]
            xs, ys = [p[0] for p in q], [p[1] for p in q]
            comps.append(Component(fp.ref, min(xs), min(ys), max(xs), max(ys), float(h),
                                   side=fp.side, watts=_watts(watts.get(fp.ref, 0.0)),
                                   model=fp.model, model_offset=fp.model_offset,
                                   model_rotate=fp.model_rotate, at=(x, y, fp.at[2]),
                                   footprint=fp.lib, source=src))
        if missing:
            raise EnclosureError(
                f"в KiCad нет высот компонентов, а угадывать их нельзя — нет высоты у: "
                f"{', '.join(missing)}. Задайте heights={{обозначение: мм}} (из паспорта) "
                f"или default_height")
        return cls(outline, thickness, holes, comps, list(ports), source=str(path))

    # ------------------------------------------------------------ тела
    def component_solids(self, use_models: bool = False) -> dict[str, Solid]:
        """Тела компонентов в координатах платы: Z=0 — низ платы.

        `use_models=True` — настоящие формы из STEP моделей KiCad (нужны
        `datum.catalog.kicad_model` и `datum.io.step.load_step`); иначе коробки
        по габариту. Модель ставится по смещению и повороту из файла платы —
        это расчёт по формату KiCad, сверьте вид с окном KiCad.
        """
        t = self.thickness
        out: dict[str, Solid] = {}
        if use_models:
            try:
                from datum.catalog import kicad_model
                from datum.io.step import load_step
            except ImportError as e:
                raise EnclosureError(f"use_models=True требует datum.catalog.kicad_model и "
                                     f"datum.io.step.load_step, а их нет ({e}); "
                                     f"возьмите коробки: use_models=False") from None
        for c in self.components:
            if use_models and c.model:
                s = load_step(kicad_model(c.model))
                rx, ry, rz = c.model_rotate
                s = rotate(s, rx=-rx, ry=-ry, rz=-rz)
                s = move(s, *c.model_offset)
                s = rotate(s, rz=c.at[2])
                if c.side == "bottom":
                    s = rotate(s, ry=180)
                s = move(s, c.at[0], c.at[1], t if c.side == "top" else 0.0)
                out[c.name] = s.renamed(c.name)
                continue
            z0, z1 = (t, t + c.height) if c.side == "top" else (-c.height, 0.0)
            out[c.name] = box(c.x0, c.x1, c.y0, c.y1, z0, z1, name=c.name)
        return out


# ============================================================== крепёж
@dataclass(frozen=True)
class Fastener:
    """Винт и то, во что он входит: `kind` — insert | self_tap.

    `hole_d`/`depth` — глухое отверстие под вставку или саморез, `clear_d` —
    сквозное под стержень, `head_d`/`head_h` — головка.
    """
    size: str
    kind: str
    d: float
    hole_d: float
    depth: float
    clear_d: float
    head_d: float
    head_h: float

    @property
    def cbore_d(self) -> float:
        return self.head_d + HEAD_CLEAR

    @property
    def engagement(self) -> tuple[float, float]:
        """Сколько резьбы может уйти в отверстие: от и до."""
        lo = 1.0 * self.d if self.kind == "insert" else 2.0 * self.d
        return lo, self.depth - 0.5


def fastener(size: str, kind: str = "insert", **override) -> Fastener:
    """Винт из каталога; любое поле можно заменить: `fastener("M3", hole_d=4.2)`."""
    if size not in INSERT:
        raise EnclosureError(f"винт {size!r}: в каталоге {', '.join(INSERT)}")
    if kind not in ("insert", "self_tap"):
        raise EnclosureError(f"крепление {kind!r}: insert или self_tap")
    d = float(size[1:])
    hole_d, depth = (INSERT if kind == "insert" else PILOT)[size]
    f = Fastener(size, kind, d, hole_d, depth, CLEARANCE[size], HEAD_D[size], d)
    return replace(f, **override) if override else f


def _as_fastener(v, kind: str) -> Fastener:
    return v if isinstance(v, Fastener) else fastener(v, kind)


# ============================================================== корпус
@dataclass
class _Vent:
    face: str
    slots: list                    # shapely в координатах грани
    z: float                       # высота центра
    area: float


@dataclass
class _Cut:
    port: Port
    w: float
    h: float
    for_plug: bool
    u: float                       # центр вдоль стенки (координаты корпуса)
    z: float                       # центр по высоте


class Enclosure:
    """Корпус под плату `board`. Размеры — в мм; координаты см. описание модуля."""

    def __init__(self, board: Board, *, wall: float = 2.0, floor: float = 2.0,
                 lid: float = 2.0, gap: float = 1.0, standoff: float = 5.0,
                 top_clear: float = 3.0, corner_r: float = 2.0,
                 board_fix: str = "insert", board_screw="M3",
                 lid_screws: str | None = "below", lid_screw="M3", lid_fix: str = "insert",
                 fit: float = 0.2, lip_h: float = 2.0, lip_w: float = MIN_WALL,
                 port_clear: float = PORT_CLEAR, boss_wall: float = MIN_WALL,
                 name: str = "корпус"):
        self.board = board
        self.wall, self.floor, self.lid_t, self.gap = wall, floor, lid, gap
        self.standoff, self.top_clear, self.corner_r = standoff, top_clear, corner_r
        self.fit, self.lip_h, self.lip_w, self.port_clear = fit, lip_h, lip_w, port_clear
        self.name = name
        self.boss_wall = boss_wall              # стенка стоек и колонн вокруг отверстия
        if board_fix not in ("insert", "self_tap"):
            raise EnclosureError(f"board_fix {board_fix!r}: insert или self_tap")
        if lid_screws not in ("below", "above", None):
            raise EnclosureError(f"lid_screws {lid_screws!r}: below, above или None")
        self.board_fix, self.lid_screws = board_fix, lid_screws
        self.board_f = _as_fastener(board_screw, board_fix)
        self.lid_f = _as_fastener(lid_screw, lid_fix)
        for label, v in (("wall", wall), ("floor", floor), ("lid", lid)):
            if v < MIN_WALL:
                raise EnclosureError(f"{label} {v:g} мм тоньше {MIN_WALL} — правило мастерской")
        if gap < fit:
            raise EnclosureError(f"gap {gap:g} меньше посадочного зазора fit {fit:g}: "
                                 f"плата упрётся в стенку")
        self._vents: list[_Vent] = []
        self._cache: dict = {}
        self._validate()
        self.cuts = [self._cut(p) for p in board.ports]

    # ------------------------------------------------------------ размеры
    @property
    def inner(self) -> tuple[float, float, float]:
        """Полость: ширина, глубина, высота от дна до низа крышки."""
        return (self.board.width + 2 * self.gap, self.board.depth + 2 * self.gap,
                self.z_lid - self.floor)

    @property
    def outer(self) -> tuple[float, float, float]:
        iw, idp, _ = self.inner
        return iw + 2 * self.wall, idp + 2 * self.wall, self.z_lid + self.lid_t

    @property
    def z_board(self) -> float:
        """Низ платы."""
        return self.floor + self.standoff

    @property
    def z_top(self) -> float:
        """Верх платы."""
        return self.z_board + self.board.thickness

    @property
    def top_height(self) -> float:
        """Самое высокое над платой: компонент или верх порта."""
        hs = [c.height for c in self.board.components if c.side == "top"]
        hs += [p.z + p.height / 2 for p in self.board.ports]
        return max(hs, default=0.0)

    @property
    def z_lid(self) -> float:
        """Низ крышки = верхний торец стенок основания."""
        return self.z_top + self.top_height + self.top_clear

    @property
    def origin(self) -> tuple[float, float]:
        """Где угол платы (0, 0) в координатах корпуса."""
        return -self.board.width / 2, -self.board.depth / 2

    @property
    def outer_area_mm2(self) -> float:
        """Наружная площадь коробки — для теплового расчёта."""
        w, d, h = self.outer
        return 2 * (w * d + w * h + d * h)

    @property
    def vent_area_mm2(self) -> float:
        return sum(v.area for v in self._vents)

    @property
    def vent_height(self) -> float:
        """Перепад высот между нижними и верхними вентиляционными прорезями."""
        zs = [v.z for v in self._vents]
        return max(zs) - min(zs) if zs else 0.0

    # ------------------------------------------------------------ угловые колонны
    @property
    def column_d(self) -> float:
        """Диаметр угловой колонны под винт крышки (0 — винтов нет)."""
        f = self.lid_f
        if self.lid_screws is None:
            return 0.0
        if self.lid_screws == "below":
            return max(f.hole_d, f.clear_d, f.cbore_d) + 2 * self.boss_wall
        return f.hole_d + 2 * self.boss_wall

    @property
    def lid_boss_h(self) -> float:
        """Высота бобышки крышки под вставку (`below`): вся глубина отверстия."""
        return self.lid_f.depth if self.lid_screws == "below" else 0.0

    def _column_centres(self, gap: float | None = None) -> list[tuple[float, float]]:
        if self.lid_screws is None:
            return []
        g = self.gap if gap is None else gap
        iw, idp = self.board.width + 2 * g, self.board.depth + 2 * g
        c = self.column_offset
        return [(sx * (iw / 2 - c), sy * (idp / 2 - c)) for sx in (-1, 1) for sy in (-1, 1)]

    def _column_shapes(self, gap: float | None = None) -> list:
        from shapely.geometry import Point
        from shapely.geometry import box as sbox

        g = self.gap if gap is None else gap
        iw, idp = self.board.width + 2 * g, self.board.depth + 2 * g
        out = []
        for x, y in self._column_centres(g):
            cx, cy = math.copysign(iw / 2, x), math.copysign(idp / 2, y)
            corner = sbox(min(x, cx), min(y, cy), max(x, cx), max(y, cy))
            out.append(Point(x, y).buffer(self.column_d / 2, quad_segs=24).union(corner).convex_hull)
        return out

    @property
    def column_offset(self) -> float:
        """Центр колонны от внутренних граней стенок: колонна касается наружных.

        У `below` верх угла основания (на высоту бобышки) вырезан, и бобышка
        крышки занимает угол целиком, вместе со стенкой: снаружи угол сплошной,
        а вставка окружена пластиком на всю ширину колонны. Иначе бобышке
        пришлось бы сидеть в полости, и колонны съели бы ещё полтора миллиметра
        с каждой стороны платы.
        """
        return max(self.column_d / 2 - self.wall, 0.0)

    @property
    def column_reach(self) -> float:
        """Насколько колонна заходит в полость от стенки."""
        if self.lid_screws is None:
            return 0.0
        return self.column_offset + self.column_d / 2

    def _board_poly(self, gap: float | None = None):
        from shapely.affinity import translate

        return translate(self.board.outline, -self.board.width / 2, -self.board.depth / 2)

    def _columns_hit_board(self, gap: float) -> bool:
        b = self._board_poly().buffer(self.fit + 0.3)
        return any(s.intersects(b) for s in self._column_shapes(gap))

    # ------------------------------------------------------------ проверка параметров
    def _validate(self) -> None:
        from shapely.geometry import Point
        from shapely.geometry import box as sbox

        b, f = self.board, self.board_f
        low = [c for c in b.components if c.side == "bottom"]
        if low:
            tall = max(low, key=lambda c: c.height)
            need = tall.height + self.fit
            if self.standoff < need:
                raise EnclosureError(f"снизу на плате {tall.name} высотой {tall.height:g} мм, а "
                                     f"стойки {self.standoff:g}: нужно standoff ≥ {need:g}")
        if self.lid_screws is not None and self._columns_hit_board(self.gap):
            g = self.gap
            while self._columns_hit_board(g) and g < self.gap + 50:
                g += 0.1
            raise EnclosureError(f"угловая колонна ⌀{self.column_d:g} под винт крышки "
                                 f"{self.lid_f.size} задевает плату при gap {self.gap:g}: нужен "
                                 f"gap ≥ {g:.1f} мм (или lid_screw помельче, lid_screws=None)")
        if b.holes:
            depth_room = self.standoff + self.floor - MIN_UNDER
            if f.depth > depth_room + 1e-9:
                raise EnclosureError(
                    f"отверстие под {'вставку' if f.kind == 'insert' else 'саморез'} "
                    f"{f.size} глубиной {f.depth:g} мм не помещается в стойку {self.standoff:g} "
                    f"+ дно {self.floor:g} (под ним {MIN_UNDER} мм): нужно standoff ≥ "
                    f"{f.depth + MIN_UNDER - self.floor:g}")
        boss_d = f.hole_d + 2 * self.boss_wall
        ox, oy = self.origin
        iw, idp, _ = self.inner
        cols = self._column_shapes()
        for h in b.holes:
            if h.d < f.d + 0.1:
                raise EnclosureError(f"винт {f.size} не пройдёт в отверстие платы ⌀{h.d:g} "
                                     f"в ({h.x:g}, {h.y:g})")
            x, y = ox + h.x, oy + h.y
            reach = min(iw / 2 + self.wall - abs(x), idp / 2 + self.wall - abs(y))
            if reach < boss_d / 2:
                raise EnclosureError(f"стойка ⌀{boss_d:g} у отверстия ({h.x:g}, {h.y:g}) вылезает "
                                     f"за стенку: до наружной грани {reach:.2f} мм")
            disk = Point(h.x, h.y).buffer(boss_d / 2 + self.fit)
            head = Point(h.x, h.y).buffer(f.head_d / 2 + self.fit)
            for c in b.components:
                r = sbox(c.x0, c.y0, c.x1, c.y1)
                if c.side == "bottom" and disk.intersects(r):
                    raise EnclosureError(f"стойка ⌀{boss_d:g} у отверстия ({h.x:g}, {h.y:g}) "
                                         f"задевает {c.name} снизу платы")
                if c.side == "top" and head.intersects(r):
                    raise EnclosureError(f"головка винта ⌀{f.head_d:g} у отверстия ({h.x:g}, "
                                         f"{h.y:g}) задевает {c.name}")
            if any(Point(x, y).buffer(boss_d / 2).intersects(s) for s in cols):
                raise EnclosureError(f"стойка у отверстия ({h.x:g}, {h.y:g}) сливается с угловой "
                                     f"колонной винта крышки — увеличьте gap")
        if self.lid_screws == "below":
            col_h = self.z_lid - self.lid_boss_h - self.floor
            if col_h < self.lid_f.head_h + HEAD_CLEAR:
                raise EnclosureError(f"бобышка крышки {self.lid_boss_h:g} мм съедает колонну: под "
                                     f"ней остаётся {col_h:.2f} мм")
        elif self.lid_screws == "above":
            room = self.z_lid - MIN_UNDER
            if self.lid_f.depth > room:
                raise EnclosureError(f"отверстие под винт крышки глубже колонны: "
                                     f"{self.lid_f.depth:g} > {room:.2f} мм")

    # ------------------------------------------------------------ порты
    def _cut(self, p: Port) -> _Cut:
        ox, oy = self.origin
        iw, idp, _ = self.inner
        u = (oy if p.edge[1] == "X" else ox) + p.pos
        half_along = (idp if p.edge[1] == "X" else iw) / 2 - self.column_reach
        z = self.z_top + p.z
        c2 = 2 * self.port_clear

        def problem(w, h):
            if z - h / 2 < self.floor:
                return f"низ проёма {z - h / 2:.2f} ниже дна {self.floor:g}"
            if z + h / 2 > self.z_lid - MIN_WALL:
                return (f"верх проёма {z + h / 2:.2f} ближе {MIN_WALL} мм к шву крышки "
                        f"{self.z_lid:.2f}")
            if abs(u) + w / 2 > half_along:
                return (f"проём шириной {w:.2f} выходит за {half_along:.2f} мм от середины стенки "
                        f"(углы заняты колоннами)")
            return ""

        if p.plug is not None:
            w, h = p.plug[0] + c2, p.plug[1] + c2
            if not problem(w, h):
                return _Cut(p, w, h, True, u, z)
        w, h = p.width + c2, p.height + c2
        why = problem(w, h)
        if why:
            raise EnclosureError(f"порт {p.name}: {why}")
        return _Cut(p, w, h, False, u, z)

    def _cut_solid(self, c: _Cut) -> Solid:
        iw, idp, _ = self.inner
        r = min(c.w, c.h) / 2 - 1e-3 if c.port.round else min(0.5, c.h / 2)
        prof = rrect_poly(c.u - c.w / 2, c.z - c.h / 2, c.u + c.w / 2, c.z + c.h / 2, r)
        pts = list(prof.exterior.coords)[:-1]
        sign = 1 if c.port.edge[0] == "+" else -1
        half = (iw if c.port.edge[1] == "X" else idp) / 2
        a, b = half - 0.5, half + self.wall + 1.0
        lo, hi = (a, b) if sign > 0 else (-b, -a)
        if c.port.edge[1] == "X":
            return prism_yz(pts, lo, hi)
        return prism_xz(pts, lo, hi)

    # ------------------------------------------------------------ вентиляция
    def vents(self, face: str = "lid", region: tuple | None = None, *, slot_w: float = 2.0,
              slot_l: float | None = None, pitch: float = 4.0) -> "Enclosure":
        """Прорези вентиляции на крышке (`lid`) или стенке (`+X`, `-X`, `+Y`, `-Y`).

        `region` — (u0, v0, u1, v1): для крышки X/Y корпуса, для стенки — вдоль
        стенки и Z. Прорези длиной `slot_l` вдоль v, с шагом `pitch` вдоль u.
        Открытая площадь копится в `vent_area_mm2`.
        """
        from shapely.geometry import box as sbox

        from datum.geom.profile2d import slot_poly

        iw, idp, _ = self.inner
        keep = self.column_reach + 2.0
        if face == "lid":
            inset = self.fit + self.lip_w + 2.0
            default = (-iw / 2 + keep, -idp / 2 + inset, iw / 2 - keep, idp / 2 - inset)
        elif face in ("+X", "-X", "+Y", "-Y"):
            along = (idp if face[1] == "X" else iw) / 2 - keep
            default = (-along, self.floor + 2.0, along, self.z_lid - self.lip_h - 1.0)
        else:
            raise EnclosureError(f"вентиляция: грань {face!r} — lid, +X, -X, +Y или -Y")
        u0, v0, u1, v1 = region or default
        length = (v1 - v0) if slot_l is None else slot_l
        if length < slot_w or u1 - u0 < slot_w:
            raise EnclosureError(f"вентиляция {face}: область {u1 - u0:.1f}×{v1 - v0:.1f} мм меньше "
                                 f"прорези {slot_w:g}")
        if pitch < slot_w + MIN_WALL:
            raise EnclosureError(f"шаг прорезей {pitch:g} мм оставляет перемычку тоньше {MIN_WALL}")
        n = int((u1 - u0 - slot_w) // pitch) + 1
        start = (u0 + u1) / 2 - (n - 1) * pitch / 2
        vm = (v0 + v1) / 2
        slots = []
        for i in range(n):
            u = start + i * pitch
            slots.append(slot_poly(u, vm - length / 2 + slot_w / 2, u, vm + length / 2 - slot_w / 2,
                                   slot_w))
        if face == "lid":
            for s in slots:
                if any(s.intersects(c.buffer(0.5)) for c in self._column_shapes()):
                    raise EnclosureError("вентиляция крышки задевает бобышки винтов: сузьте region")
        else:
            for c in self.cuts:
                if c.port.edge == face:
                    port = sbox(c.u - c.w / 2 - 1, c.z - c.h / 2 - 1, c.u + c.w / 2 + 1,
                                c.z + c.h / 2 + 1)
                    if any(s.intersects(port) for s in slots):
                        raise EnclosureError(f"вентиляция {face} задевает проём порта "
                                             f"{c.port.name}: сузьте region")
        z = self.z_lid + self.lid_t if face == "lid" else vm
        self._vents.append(_Vent(face, slots, z, sum(s.area for s in slots)))
        self._cache.clear()
        return self

    def _vent_solids(self, lid: bool) -> list[Solid]:
        iw, idp, _ = self.inner
        out = []
        for v in self._vents:
            if (v.face == "lid") != lid:
                continue
            for s in v.slots:
                if lid:
                    out.append(extrude(s, self.z_lid - 1.0, self.z_lid + self.lid_t + 1.0))
                    continue
                pts = list(s.exterior.coords)[:-1]
                half = (iw if v.face[1] == "X" else idp) / 2
                a, b = half - 0.5, half + self.wall + 1.0
                lo, hi = (a, b) if v.face[0] == "+" else (-b, -a)
                out.append(prism_yz(pts, lo, hi) if v.face[1] == "X" else prism_xz(pts, lo, hi))
        return out

    # ------------------------------------------------------------ тела
    def _outline(self):
        w, d, _ = self.outer
        return rrect_poly(-w / 2, -d / 2, w / 2, d / 2, self.corner_r)

    def base(self) -> Solid:
        """Основание: стакан, стойки, угловые колонны, проёмы портов, прорези."""
        if "base" in self._cache:
            return self._cache["base"]
        ox, oy = self.origin
        f = self.board_f
        outline = self._outline()
        shell = cup(outline, 0.0, self.z_lid, self.wall, self.floor)
        if self.lid_screws == "below":
            # Угол над колонной — место бобышки крышки (с посадочным зазором).
            hb = self.lid_boss_h
            shell = diff(shell, [extrude(s.buffer(self.fit).intersection(outline.buffer(1.0)),
                                         self.z_lid - hb, self.z_lid + 1.0)
                                 for s in self._column_shapes()])
        body = [shell]
        cuts: list[Solid] = []
        boss_d = f.hole_d + 2 * self.boss_wall
        for h in self.board.holes:
            x, y = ox + h.x, oy + h.y
            body.append(cyl_z(boss_d, self.floor - _EPS, self.z_board, x, y, n=48))
            cuts.append(cyl_z(f.hole_d, self.z_board - f.depth, self.z_board + 1.0, x, y, n=32))
        lf = self.lid_f
        col_top = self.z_lid - self.lid_boss_h
        for shape, (x, y) in zip(self._column_shapes(), self._column_centres()):
            body.append(extrude(shape.intersection(outline), self.floor - _EPS, col_top))
            if self.lid_screws == "below":
                cuts.append(cyl_z(lf.clear_d, -1.0, col_top + 1.0, x, y, n=32))
                cuts.append(cyl_z(lf.cbore_d, -1.0, lf.head_h + HEAD_CLEAR, x, y, n=48))
            else:
                cuts.append(cyl_z(lf.hole_d, col_top - lf.depth, col_top + 1.0, x, y, n=32))
        cuts += [self._cut_solid(c) for c in self.cuts]
        cuts += self._vent_solids(lid=False)
        out = diff(union(body), cuts).renamed(self.name)
        self._cache["base"] = out
        return out

    def lid(self) -> Solid:
        """Крышка в сборочном положении: плита, губка, бобышки или отверстия."""
        if "lid" in self._cache:
            return self._cache["lid"]
        from shapely.geometry import box as sbox

        iw, idp, _ = self.inner
        lf = self.lid_f
        zl = self.z_lid
        body = [extrude(self._outline(), zl, zl + self.lid_t)]
        a = iw / 2 - self.fit
        b = idp / 2 - self.fit
        ring = sbox(-a, -b, a, b).difference(sbox(-a + self.lip_w, -b + self.lip_w,
                                                  a - self.lip_w, b - self.lip_w))
        cols = self._column_shapes()
        for s in cols:
            ring = ring.difference(s.buffer(self.fit))
        body.append(extrude(ring, zl - self.lip_h, zl + _EPS))
        cuts: list[Solid] = []
        for shape, (x, y) in zip(cols, self._column_centres()):
            if self.lid_screws == "below":
                hb = self.lid_boss_h
                body.append(extrude(shape.intersection(self._outline()), zl - hb, zl + _EPS))
                cuts.append(cyl_z(lf.hole_d, zl - hb - 1.0, zl - hb + lf.depth, x, y, n=32))
            else:
                cuts.append(cyl_z(lf.clear_d, zl - 1.0, zl + self.lid_t + 1.0, x, y, n=32))
        cuts += self._vent_solids(lid=True)
        out = diff(union(body), cuts).renamed("крышка")
        self._cache["lid"] = out
        return out

    def component_solids(self) -> dict[str, Solid]:
        """Коробки компонентов в координатах корпуса."""
        ox, oy = self.origin
        return {n: move(s, ox, oy, self.z_board).renamed(n)
                for n, s in self.board.component_solids().items()}

    def board_solid(self) -> Solid:
        """Плата с компонентами в координатах корпуса — для детали printed=False."""
        if "board" in self._cache:
            return self._cache["board"]
        ox, oy = self.origin
        pcb = extrude(self._board_poly(), self.z_board, self.z_top)
        drills = [cyl_z(h.d, self.z_board - 1, self.z_top + 1, ox + h.x, oy + h.y, n=32)
                  for h in self.board.holes]
        out = union([diff(pcb, drills), *self.component_solids().values()]).renamed("плата")
        self._cache["board"] = out
        return out

    # ------------------------------------------------------------ винты
    def screw_lengths(self) -> dict[str, dict]:
        """Какой длины винты нужны в каждом соединении.

        `clamp` — толщина, зажатая под головкой; `range` — допустимая длина
        (зажим + заход от 1d в латунную вставку / 2d в саморез до дна отверстия);
        `standard` — самая длинная стандартная длина в этом диапазоне или None.
        """
        out = {}

        def entry(f: Fastener, clamp: float, count: int, where: str):
            lo, hi = (clamp + e for e in f.engagement)
            std = [L for L in STANDARD_LENGTHS if lo - 1e-9 <= L <= hi + 1e-9]
            return {"screw": f.size, "kind": f.kind, "count": count, "clamp": round(clamp, 2),
                    "range": (round(lo, 2), round(hi, 2)), "standard": max(std) if std else None,
                    "where": where}

        if self.board.holes:
            out["плата"] = entry(self.board_f, self.board.thickness, len(self.board.holes),
                                 "сверху через плату в стойку")
        if self.lid_screws == "below":
            clamp = self.z_lid - self.lid_boss_h - (self.lid_f.head_h + HEAD_CLEAR)
            out["крышка"] = entry(self.lid_f, clamp, 4, "снизу через дно и колонну в крышку")
        elif self.lid_screws == "above":
            out["крышка"] = entry(self.lid_f, self.lid_t, 4, "сверху через крышку в колонну")
        return out

    def summary(self) -> str:
        w, d, h = self.outer
        iw, idp, ih = self.inner
        lines = [f"корпус {w:g}×{d:g}×{h:.2f} мм (полость {iw:g}×{idp:g}×{ih:.2f}); плата "
                 f"{self.board.width:g}×{self.board.depth:g} на высоте {self.z_board:g}, шов "
                 f"крышки на {self.z_lid:.2f}"]
        for c in self.cuts:
            lines.append(f"  порт {c.port.name} ({c.port.edge}): проём {c.w:.2f}×{c.h:.2f} "
                         f"{'под вилку' if c.for_plug else 'под гнездо — вилка не пролезает'}")
        for k, v in self.screw_lengths().items():
            lines.append(f"  винты {k}: {v['count']}× {v['screw']}×{v['standard'] or '?'} "
                         f"({v['where']}, годится {v['range'][0]:g}…{v['range'][1]:g} мм)")
        if self._vents:
            lines.append(f"  вентиляция {self.vent_area_mm2:.0f} мм² на "
                         f"{', '.join(sorted({v.face for v in self._vents}))}")
        return "\n".join(lines)

    # ------------------------------------------------------------ проверки
    def _r(self, id, title, ok, message, value=None, unit="мм", op="none", threshold=None,
           status=None):
        from datum.checks.result import CheckResult

        return CheckResult(id=f"{self.name}.{id}", title=title, group="enclosure",
                           status=status or ("pass" if ok else "fail"), message=message,
                           value=value, unit=unit, op=op, threshold=threshold)

    def check_clearance(self, min_mm: float = 0.5) -> list:
        """Зазор каждого компонента до основания и до крышки (`J1 ↔ крышка: 0.8 мм`).

        Разъём, названный в `Port.component`, сидит в проёме: его зазор до
        основания сравнивается с зазором проёма, а не с `min_mm`.
        """
        search = max(4.0, min_mm * 2)
        in_port = {p.component for p in self.board.ports if p.component}
        out = []
        for name, s in self.component_solids().items():
            for other, label in ((self.base(), "основание"), (self.lid(), "крышка")):
                need = min(min_mm, self.port_clear - 0.05) if (name in in_port and
                                                               label == "основание") else min_mm
                g = min_gap(s, other, search)
                ok = g >= need
                shown = f"{g:.2f}" if g < search else f"≥ {search:g}"
                out.append(self._r(f"{name}.{'основание' if label == 'основание' else 'крышка'}",
                                   "Зазор компонента", ok,
                                   f"{name} ↔ {label}: {shown} мм {'≥' if ok else '<'} {need:g}",
                                   g, op=">=", threshold=need))
        return out

    def check_ports(self) -> list:
        """Дотянется ли вилка до гнезда через стенку."""
        out = []
        for c in self.cuts:
            p = c.port
            if p.plug is None:
                out.append(self._r(f"порт.{p.name}", "Вилка дотягивается", True,
                                   f"{p.name}: вилка не задана — проверять нечего", status="skip"))
                continue
            if c.for_plug:
                out.append(self._r(f"порт.{p.name}", "Вилка дотягивается", True,
                                   f"{p.name}: проём {c.w:.2f}×{c.h:.2f} пропускает корпус вилки "
                                   f"{p.plug[0]:g}×{p.plug[1]:g}"))
                continue
            recess = self.wall + self.gap - p.overhang
            if p.plug_reach is None:
                out.append(self._r(f"порт.{p.name}", "Вилка дотягивается", True,
                                   f"{p.name}: вилка в проём не входит, а plug_reach не задан",
                                   status="skip"))
                continue
            ok = recess <= p.plug_reach
            out.append(self._r(f"порт.{p.name}", "Вилка дотягивается", ok,
                               f"{p.name}: корпус вилки {p.plug[0]:g}×{p.plug[1]:g} в проём "
                               f"{c.w:.2f}×{c.h:.2f} не входит; гнездо утоплено на {recess:.2f} "
                               f"мм (стенка {self.wall:g} + зазор {self.gap:g} − вылет "
                               f"{p.overhang:g}) {'≤' if ok else '>'} {p.plug_reach:g}",
                               recess, op="<=", threshold=p.plug_reach))
        return out

    def check_bosses(self) -> list:
        """Стенка вокруг отверстий стоек, колонн и бобышек ≥ MIN_WALL.

        Строится она из `boss_wall` — проверка ловит, когда его ужали ниже
        правила мастерской (или подменили отверстие крепежа шире).
        """
        out = []
        f, lf = self.board_f, self.lid_f
        if self.board.holes:
            boss_d = f.hole_d + 2 * self.boss_wall
            t = round((boss_d - f.hole_d) / 2, 6)
            out.append(self._r("стойки.стенка", "Стенка стойки", t >= MIN_WALL - 1e-9,
                               f"стойки ⌀{boss_d:g} под ⌀{f.hole_d:g}: стенка {t:.2f} мм",
                               t, op=">=", threshold=MIN_WALL))
        if self.lid_screws is not None:
            hole = max(lf.cbore_d, lf.hole_d) if self.lid_screws == "below" else lf.hole_d
            t = round((self.column_d - hole) / 2, 6)
            out.append(self._r("колонны.стенка", "Стенка колонны", t >= MIN_WALL - 1e-9,
                               f"колонны ⌀{self.column_d:g} под ⌀{hole:g}: стенка {t:.2f} мм",
                               t, op=">=", threshold=MIN_WALL))
        return out

    def check_lift(self, steps=(1, 2, 5, 10, 20, 50), max_vol: float = 0.05) -> list:
        """Крышка снимается прямо вверх: на 1…50 мм не задевает ни основание, ни плату."""
        lid, others = self.lid(), (("основание", self.base()), ("плата", self.board_solid()))
        worst, where = 0.0, ""
        for dz in steps:
            moved = move(lid, dz=dz)
            for label, s in others:
                v = inter_vol(moved, s)
                if v > worst:
                    worst, where = v, f"на подъёме {dz:g} мм задевает {label}: {v:.2f} мм³"
        ok = worst <= max_vol
        return [self._r("крышка.снимается", "Крышка снимается вверх", ok,
                        "крышка снимается вверх без задеваний" if ok else f"крышка {where}",
                        worst, unit="мм³", op="<=", threshold=max_vol)]

    def thermal(self, limit: float | None = None, *, ambient: float = 25.0, **kw) -> list:
        """Нагрев в корпусе — через `datum.checks.thermal`.

        `limit` — допустимая температура ВОЗДУХА внутри, °C (не перегрев): у
        каждого изделия своя, поэтому без умолчания. Если у компонентов есть
        `theta` и `t_max`, считается температура каждого такого чипа
        (`component_temperature`) — тогда предел воздуха можно не давать, а
        отчёт отвечает, нужен ли вентилятор и какой. Прочее (`wall`,
        `conductivity`, `h_out`, `fan_flow`, `fan_pressure`…) уходит в расчёт
        как есть.

        Тяга идёт только между щелями на РАЗНОЙ высоте. Если все щели на одном
        уровне (только в крышке), расчёт без вентилятора считает корпус
        закрытым и говорит об этом: обмен через одну решётку есть, но формула
        тяги его не описывает, а занижать нагрев молча нельзя. С вентилятором
        щели в одной крышке годятся: ему разнос по высоте не нужен.
        """
        import dataclasses

        try:
            from datum.checks.thermal import component_temperature, enclosure_thermal
        except ImportError:
            return [self._r("тепло", "Нагрев в корпусе", True,
                            "тепловой расчёт недоступен: нет datum.checks.thermal",
                            status="skip")]
        comps = self.board.components
        chips = [c for c in comps if c.theta is not None]
        if limit is None and not chips:
            raise EnclosureError("thermal: нет ни предела воздуха, ни компонентов с theta и "
                                 "t_max — проверять нечего")
        fan = kw.get("fan_flow") is not None
        vent_area, vent_h, note = self.vent_area_mm2, self.vent_height, ""
        if vent_area > 0 and vent_h <= 0 and not fan:
            note = (f"; щели {vent_area:.0f} мм² все на одной высоте — тяги нет, они не "
                    f"учтены (оценка с запасом). Добавьте низкие щели в стенках на вход")
            vent_area = 0.0
        kw.setdefault("wall", self.wall)
        common = dict(area=self.outer_area_mm2, vent_area=vent_area,
                      vent_height=vent_h if vent_area > 0 else 0.0, ambient=ambient, **kw)
        if chips:
            lo = sum(c.watts_band[0] for c in comps if c.theta is None)
            hi = sum(c.watts_band[1] for c in comps if c.theta is None)
            res = component_temperature(
                components=[{"name": c.name, "watts": c.watts_band, "theta": c.theta,
                             "limit": c.t_max} for c in chips],
                power=(lo, hi), limit=limit, **common)
        else:
            lo = sum(c.watts_band[0] for c in comps)
            hi = sum(c.watts_band[1] for c in comps)
            if hi > lo:
                # enclosure_thermal берёт одно число: вилку мощности честно даёт
                # только расчёт по чипам, а здесь — верх вилки, сторона запаса.
                note += f"; мощность {lo:g}…{hi:g} Вт — взят верх"
            res = [enclosure_thermal(power=hi, limit=limit, **common)]
        if note:
            res[0] = dataclasses.replace(res[0], message=res[0].message.rstrip(".") + note)
        return res

    def checks(self, P=None, *, min_clear: float = 0.5, thermal: float | None = None,
               **thermal_kw) -> list:
        """Все проверки корпуса одним списком — для `checks/custom.py`.

        thermal — предел температуры воздуха внутри, °C; None — без теплового
        расчёта, если ни у одного компонента нет theta (а есть — чипы
        проверяются и без предела воздуха). Прочие именованные аргументы (`fan_flow`, `conductivity`…) уходят
        в `thermal`.
        """
        out = self.check_clearance(min_clear) + self.check_ports() + self.check_bosses() \
            + self.check_lift()
        if thermal is None and not any(c.theta is not None for c in self.board.components):
            return out
        return out + self.thermal(thermal, **thermal_kw)
