"""От тел Datum к задаче о воздухе и обратно — к числам для человека.

Здесь решается то, о чём решатель не знает: как разложить корпус, плату и
компоненты по ячейкам, где кончается расчётная область и что за её краем.

ОБЛАСТЬ — габарит тел плюс слой наружного воздуха. Без него щели вентиляции
вели бы в никуда: тяга существует только потому, что снаружи есть холодный
воздух, который втекает снизу и уходит сверху. Границы области:

* боковые — стенки при температуре окружающего воздуха (комната) на
  расстоянии `margin` от корпуса. Это и есть главное допущение о наружной
  теплоотдаче: слой в 10 мм даёт теплопроводностью ≈ 2.6 Вт/(м²·К) плюс то,
  что насчитает конвекция в нём. Настоящая наружная конвекция у свободно
  стоящего корпуса — 3–8 Вт/(м²·К), плюс излучение, которого нет вовсе.
  Значит, температура внутри — с ЗАПАСОМ (выше настоящей). Шире слой —
  ближе к свободной конвекции, но дороже сетка;
* нижняя — стол без теплового потока (дерево, пластик): так тоже с запасом —
  металлический стол отвёл бы часть тепла;
* верхняя — открытая: воздух свободно уходит вверх и втекает с температурой
  окружающего. Над корпусом нужен запас (`top_margin`), иначе струя из щелей
  упрётся в границу.

ТВЁРДЫЕ ТЕЛА проводят тепло со своим k: стенки — пластик (печатный PLA/PETG
0.15–0.25 Вт/(м·К), умолчание 0.2), корпус компонента — 1.0 (эпоксидный
компаунд с выводной рамкой, грубо). Плата — не голый стеклотекстолит (0.3):
тепло от горячего чипа растекается по МЕДИ. Её k вдоль платы — среднее по
толщине слоёв, `board_k`: два слоя по 35 мкм на 1.6 мм дают ≈ 17 Вт/(м·К).
Сетка изотропна, поэтому это k и поперёк — там ошибка мала: 1.6 мм поперёк
почти не сопротивляются по сравнению с воздухом у поверхности. Медь
считается сплошной заливкой; редкие дорожки проводят меньше — тогда слоёв
меньше (`copper_layers`) или тоньше медь. Плата тоньше шага сетки ложится
в целый слой ячеек — k пересчитывается на толщину слоя (`Body.thickness`),
чтобы проводимость вдоль платы (k·толщина) осталась настоящей.
Тепло компонента выделяется равномерно по его объёму. Температура самого
компонента в отчёте — грубая (компонент из нескольких ячеек); точная
температура кристалла — по даташиту: θJA, θJC, а не по этой сетке.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from datum.flow.solver import FlowError, Problem, Solution, air_properties, rayleigh, solve

__all__ = ["Body", "Source", "AirflowResult", "airflow", "enclosure_airflow", "board_k"]

#: Предел ячеек: матрица давления раскладывается целиком (`splu`), и на
#: 400 тысячах ячеек это уже около гигабайта. Больше — шаг крупнее.
MAX_CELLS = 400_000


@dataclass
class Body:
    """Твёрдое тело в расчёте: стенка, крышка, плата."""
    name: str
    solid: object
    k: float
    #: Настоящая толщина листа, мм (плата). Растр кладёт лист в целые слои
    #: ячеек; k пересчитывается так, чтобы k·толщина вдоль листа сохранилась.
    thickness: float | None = None


#: Теплопроводность меди и стеклотекстолита FR-4 поперёк слоёв, Вт/(м·К).
K_COPPER, K_FR4 = 385.0, 0.3


def board_k(thickness_mm: float = 1.6, copper_layers: int = 2,
            copper_um: float = 35.0) -> float:
    """Эффективная k платы ВДОЛЬ слоёв: медь и FR-4 параллельно, по толщине.

    1 унция = 35 мкм. Два слоя на 1.6 мм ≈ 17 Вт/(м·К), четыре ≈ 34.
    """
    if thickness_mm <= 0:
        raise FlowError(f"толщина платы {thickness_mm:g} мм")
    if copper_layers < 0 or copper_um < 0:
        raise FlowError("слоёв меди и её толщины не бывает меньше нуля")
    cu = copper_layers * copper_um / 1000.0
    if cu >= thickness_mm:
        raise FlowError(f"меди {cu:g} мм — не меньше толщины платы {thickness_mm:g} мм")
    return (cu * K_COPPER + (thickness_mm - cu) * K_FR4) / thickness_mm


@dataclass
class Source:
    """Источник тепла: тело (компонент) или коробка (x0, y0, z0, x1, y1, z1), мм."""
    name: str
    watts: float
    solid: object = None
    box: tuple | None = None


@dataclass
class AirflowResult:
    solution: Solution
    origin: tuple                     # мм, угол сетки
    step: float                       # мм
    ambient: float
    inside: np.ndarray                # воздух внутри корпуса (маска)
    sources: dict                     # имя → маска
    stats: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)

    @property
    def converged(self) -> bool:
        return self.solution.converged

    @property
    def usable(self) -> bool:
        return self.solution.usable

    def centre(self, i: int, j: int, k: int) -> tuple[float, float, float]:
        o, s = self.origin, self.step
        return (o[0] + (i + .5) * s, o[1] + (j + .5) * s, o[2] + (k + .5) * s)

    def report(self) -> str:
        s = self.stats
        sol = self.solution
        head = (f"Воздух: сетка {s['grid'][0]}×{s['grid'][1]}×{s['grid'][2]} при шаге "
                f"{self.step:g} мм, {sol.steps} шагов, {sol.seconds:.0f} с — {sol.status}.")
        if not self.usable:
            return (head + " ПОЛЕ НЕ СОШЛОСЬ — чисел не даю: " + "; ".join(sol.notes)
                    + ". Попробуйте шаг крупнее, больше времени (max_minutes) или "
                      "проверьте, не колеблется ли течение (история сходимости).")
        lines = [head,
                 f"  воздух внутри: горячий карман {s['t_air_max']:.1f} °C в точке "
                 f"({', '.join(f'{v:.0f}' for v in s['hot_at'])}) мм, среднее "
                 f"{s['t_air_mean']:.1f} °C (окружающий {self.ambient:g} °C); вплотную "
                 f"к источнику — {s['t_air_at_source']:.1f} °C",
                 f"  скорость воздуха внутри до {s['v_inside_mm_s']:.0f} мм/с, "
                 f"Ra ≈ {s['ra']:.1e} (ламинарно до ~1e8)",
                 f"  тепло: {s['heat']['source']:.2f} Вт выделено; ушло через стенки "
                 f"комнаты {s['heat']['walls']:.2f} Вт, вверх с воздухом "
                 f"{s['heat']['up']:.2f} Вт; небаланс {s['heat']['balance']:.1%}"]
        for name, src in s["sources"].items():
            lines.append(f"  {name}: {src['watts']:g} Вт, корпус компонента до "
                         f"{src['t_max']:.1f} °C (грубо: {src['cells']} ячеек)")
        lines += [f"  заметка: {n}" for n in self.notes + sol.notes]
        return "\n".join(lines)


def _mask_of(solid, origin, step, shape) -> np.ndarray:
    """Растр тела на ОБЩЕЙ сетке (у `voxelize` сетка своя, по габариту тела)."""
    from datum.geom.measure import bbox, section_xy
    from datum.geom.voxel import _raster

    nx, ny, nz = shape
    lo, hi = bbox(solid)
    out = np.zeros(shape, dtype=bool)
    for kz in range(nz):
        z = origin[2] + (kz + 0.5) * step
        if z < lo[2] or z > hi[2]:
            continue
        sec = section_xy(solid, z)
        if sec is None or sec.is_empty:
            continue
        out[:, :, kz] = _raster(sec, origin, nx, ny, step)
    return out


def _sheet_mask(solid, origin, step, shape) -> np.ndarray:
    """Лист тоньше шага, не задевший ни одного центра ячейки, — в слой его середины.

    Иначе плата 1.6 мм при шаге 2 мм могла бы целиком выпасть из сетки, и
    тепло компонентов осталось бы без растекания.
    """
    from datum.geom.measure import bbox, section_xy
    from datum.geom.voxel import _raster

    nx, ny, nz = shape
    lo, hi = bbox(solid)
    z = (lo[2] + hi[2]) / 2
    out = np.zeros(shape, dtype=bool)
    kz = int((z - origin[2]) // step)
    if 0 <= kz < nz:
        sec = section_xy(solid, z)
        if sec is not None and not sec.is_empty:
            out[:, :, kz] = _raster(sec, origin, nx, ny, step)
    return out


def _cell_k(b: Body, m: np.ndarray, step: float) -> float:
    """k в ячейках тела: у листа — пересчёт на толщину слоя ячеек в растре."""
    if not b.thickness or not m.any():
        return b.k
    layers = m.sum() / max(int(m.any(axis=2).sum()), 1)
    return b.k * b.thickness / (layers * step)


def _box_mask(box, origin, step, shape) -> np.ndarray:
    axes = [origin[a] + (np.arange(shape[a]) + 0.5) * step for a in range(3)]
    sel = [(axes[a] >= min(box[a], box[a + 3])) & (axes[a] <= max(box[a], box[a + 3]))
           for a in range(3)]
    return sel[0][:, None, None] & sel[1][None, :, None] & sel[2][None, None, :]


def airflow(bodies: list[Body], sources: list[Source], *, ambient: float = 25.0,
            step: float = 2.0, margin: float = 10.0, top_margin: float | None = None,
            inside: tuple | None = None, k_source: float = 1.0,
            time_limit: float = 600.0, max_cells: int = MAX_CELLS,
            progress=None) -> AirflowResult:
    """Поле воздуха вокруг и внутри тел. Размеры — мм, мощности — Вт, °C.

    `inside` — коробка (x0, y0, z0, x1, y1, z1), по воздуху в которой считаются
    «температура внутри» и горячая точка; по умолчанию — габарит тел.
    """
    from datum.geom.measure import bbox

    if step <= 0:
        raise FlowError(f"шаг сетки {step:g} мм — нужен положительный")
    if not bodies and not sources:
        raise FlowError("нет ни тел, ни источников — считать нечего")
    total = sum(s.watts for s in sources)
    if total <= 0:
        raise FlowError("источники тепла не названы или все по 0 Вт — воздух не "
                        "нагреется, считать нечего")
    los, his = [], []
    for b in bodies:
        lo, hi = bbox(b.solid)
        los.append(np.asarray(lo, float))
        his.append(np.asarray(hi, float))
    for s in sources:
        if s.box is not None:
            los.append(np.minimum(s.box[:3], s.box[3:]))
            his.append(np.maximum(s.box[:3], s.box[3:]))
        elif s.solid is not None:
            lo, hi = bbox(s.solid)
            los.append(np.asarray(lo, float))
            his.append(np.asarray(hi, float))
        else:
            raise FlowError(f"источник {s.name}: нет ни тела, ни коробки")
    lo, hi = np.min(los, axis=0), np.max(his, axis=0)
    height = float(hi[2] - lo[2])
    top_margin = max(2 * margin, 0.5 * height) if top_margin is None else top_margin
    d_lo = np.array([lo[0] - margin, lo[1] - margin, lo[2]])
    d_hi = np.array([hi[0] + margin, hi[1] + margin, hi[2] + top_margin])
    shape = tuple(int(math.ceil((d_hi[a] - d_lo[a]) / step)) for a in range(3))
    cells = shape[0] * shape[1] * shape[2]
    if cells > max_cells:
        grow = (cells / max_cells) ** (1 / 3)
        raise FlowError(f"сетка {shape[0]}×{shape[1]}×{shape[2]} = {cells} ячеек при шаге "
                        f"{step:g} мм — больше предела {max_cells} (матрица давления не "
                        f"влезет в разумную память). Шаг не мельче {step * grow:.1f} мм")
    origin = tuple(float(v) for v in d_lo)
    air = air_properties(ambient)
    h = step / 1000.0
    solid = np.zeros(shape, dtype=bool)
    k = np.full(shape, air["k"])
    q = np.zeros(shape)
    notes: list[str] = []
    for b in bodies:
        m = _mask_of(b.solid, origin, step, shape)
        if not m.any() and b.thickness:
            m = _sheet_mask(b.solid, origin, step, shape)
        if not m.any():
            notes.append(f"{b.name}: тело не попало ни в одну ячейку — тоньше шага {step:g} мм")
        solid |= m
        k[m] = _cell_k(b, m, step)
    masks = {}
    for s in sources:
        m = (_box_mask(s.box, origin, step, shape) if s.box is not None
             else _mask_of(s.solid, origin, step, shape))
        if not m.any():
            # Компонент мельче ячейки: тепло — в ячейку его центра. Молча
            # потерять источник нельзя, а отказывать из-за SOT-23 при шаге 2 мм
            # бессмысленно: тепло-то он выделяет.
            if s.box is not None:
                c = [(s.box[a] + s.box[a + 3]) / 2 for a in range(3)]
            else:
                blo, bhi = bbox(s.solid)
                c = [(blo[a] + bhi[a]) / 2 for a in range(3)]
            idx = tuple(min(shape[a] - 1, max(0, int((c[a] - origin[a]) // step)))
                        for a in range(3))
            m = np.zeros(shape, bool)
            m[idx] = True
            notes.append(f"{s.name} мельче ячейки {step:g} мм: тепло отдано одной ячейке "
                         f"в его центре")
        solid |= m
        k[m] = k_source
        q[m] += s.watts / (m.sum() * h ** 3)
        masks[s.name] = m
    bc = {"x-": ("wall", ambient), "x+": ("wall", ambient),
          "y-": ("wall", ambient), "y+": ("wall", ambient),
          "z-": ("insulated", ambient), "z+": ("open", ambient)}
    prob = Problem(solid=solid, h=h, k=k, q=q, nu=air["nu"], alpha=air["alpha"],
                   rho_c=air["rho_c"], gbeta=G_BETA(air), t_ref=ambient, bc=bc,
                   t_init=ambient)
    sol = solve(prob, time_limit=time_limit, progress=progress)

    box = inside if inside is not None else (*lo, *hi)
    in_box = _box_mask(box, origin, step, shape)
    inner = in_box & ~solid
    if not inner.any():
        raise FlowError("в коробке «внутри» нет ни одной ячейки воздуха — проверьте inside")
    res = AirflowResult(solution=sol, origin=origin, step=step, ambient=ambient,
                        inside=inner, sources=masks, notes=notes)
    from scipy import ndimage

    T = sol.T
    vel = np.linalg.norm(sol.centre_velocity(), axis=-1)
    hottest = np.unravel_index(int(np.argmax(np.where(inner, T, -np.inf))), shape)
    # Горячий КАРМАН — не ячейка у самой поверхности компонента: та всегда
    # почти как компонент и про воздух ничего не говорит. Ищем самую горячую
    # ячейку не ближе одной ячейки к источнику.
    near = np.zeros(shape, bool)
    for m in masks.values():
        near |= m
    near = ndimage.binary_dilation(near)
    pocket = inner & ~near
    hot = (np.unravel_index(int(np.argmax(np.where(pocket, T, -np.inf))), shape)
           if pocket.any() else hottest)
    t_mean = float(T[inner].mean())
    walls = sum(sol.heat.get(f, 0.0) for f in ("x-", "x+", "y-", "y+", "z-"))
    up = sol.heat.get("z+", 0.0)
    src = sol.heat["source"]
    res.stats = {
        "grid": list(shape), "cells": cells, "step_mm": step,
        "t_air_max": float(T[hot]), "t_air_mean": t_mean,
        "t_air_at_source": float(T[hottest]),
        "hot_at": [round(v, 1) for v in res.centre(*hot)], "hot_index": [int(v) for v in hot],
        "v_inside_mm_s": float(vel[inner].max() * 1000), "v_max_mm_s": float(vel.max() * 1000),
        "ra": rayleigh(G_BETA(air), max(t_mean - ambient, 0.0), (box[5] - box[2]) / 1000,
                       air["nu"], air["alpha"]),
        "heat": {"source": src, "walls": walls, "up": up,
                 "balance": abs(src - walls - up) / max(src, 1e-30)},
        "sources": {n: {"watts": next(s.watts for s in sources if s.name == n),
                        "t_max": float(T[m].max()), "cells": int(m.sum())}
                    for n, m in masks.items()},
        "status": sol.status, "steps": sol.steps, "seconds": round(sol.seconds, 1),
        "history": [{k2: (round(v, 8) if isinstance(v, float) else v) for k2, v in r.items()}
                    for r in sol.history[-20:]],
    }
    return res


def G_BETA(air: dict) -> float:
    from datum.flow.solver import G
    return G * air["beta"]


def enclosure_airflow(enc, *, ambient: float = 25.0, step: float | None = None,
                      k_wall: float = 0.2, k_board: float | None = None,
                      copper_layers: int = 2, copper_um: float = 35.0,
                      k_component: float = 1.0,
                      margin: float = 10.0, top_margin: float | None = None,
                      time_limit: float = 600.0, progress=None) -> AirflowResult:
    """Поле воздуха в корпусе `datum.std.enclosure.Enclosure`.

    Тела — основание и крышка (пластик `k_wall`), плата с компонентами
    (`k_board`; по умолчанию — медь `copper_layers` слоёв по `copper_um` мкм,
    см. `board_k`); источники — компоненты с мощностью больше нуля (вилка
    мощности берётся верхом — с запасом). Щели вентиляции и
    проёмы портов — это просто дырки в стенках, сетка их видит сама.

    Шаг по умолчанию — 2 мм или тоньше самой тонкой стенки: стенка тоньше
    шага может пропасть из растра, и воздух потечёт сквозь неё.
    """
    walls = min(enc.wall, enc.lid_t, enc.floor)
    step = min(2.0, walls) if step is None else step
    if step > walls + 1e-9:
        raise FlowError(f"шаг {step:g} мм крупнее самой тонкой стенки корпуса {walls:g} мм: "
                        f"стенка может выпасть из сетки, и воздух потечёт сквозь неё. "
                        f"Возьмите шаг не крупнее {walls:g} мм")
    hot = [c for c in enc.board.components if c.watts_band[1] > 0]
    if not hot:
        raise FlowError("ни у одного компонента платы не задана мощность (watts) — "
                        "нечему греть воздух")
    comps = enc.component_solids()
    t = enc.board.thickness
    kb = board_k(t, copper_layers, copper_um) if k_board is None else k_board
    bodies = [Body("корпус", enc.base(), k_wall), Body("крышка", enc.lid(), k_wall),
              Body("плата", enc.board_solid(), kb, thickness=t)]
    sources = [Source(c.name, c.watts_band[1], solid=comps[c.name]) for c in hot]
    iw, idp, _ = enc.inner
    inside = (-iw / 2, -idp / 2, enc.floor, iw / 2, idp / 2, enc.z_lid)
    return airflow(bodies, sources, ambient=ambient, step=step, margin=margin,
                   top_margin=top_margin, inside=inside, k_source=k_component,
                   time_limit=time_limit, progress=progress)
