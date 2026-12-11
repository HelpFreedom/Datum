"""Решатель естественной конвекции на регулярной сетке: воздух в корпусе.

ЗАЧЕМ ОН, если есть `checks/thermal.py`. Сосредоточенная модель отвечает
одним числом — «средний воздух в корпусе» — и ничего не знает о том, ГДЕ
горячо: что регулятор стоит в углу под глухой крышкой, что щели вентиляции
расположены так, что тяга идёт мимо платы, что воздух над микросхемой на
десять градусов горячее среднего. Это и считает поле: температура и скорость
в каждой ячейке.

МЕТОД — конечные объёмы на разнесённой сетке (MAC) с проекцией давления.
Почему не решёточный Больцман: у него шаг по времени привязан к числу Маха, и
до установления в коробке 50 ячеек он идёт десятки тысяч шагов на D3Q19 — это
десятки минут на numpy. Здесь шаг ограничен только диффузией одной ячейки, а
уравнение давления ОДНО и с постоянной матрицей: геометрия не меняется, и
матрица раскладывается (`splu`) один раз на весь расчёт — каждый шаг потом
стоит одной подстановки.

* Скорости живут на гранях ячеек, температура и давление — в центрах. Так
  нет «шахматного» давления, и стенки ложатся ровно на грани.
* Конвекция — центральная разность там, где ячеечное число Пекле ≤ 2, и
  против потока там, где больше (схема Сполдинга). Центральная — второй
  порядок, против потока — устойчивость; на грубой сетке корпуса работает
  в основном вторая, и это честная цена грубой сетки (поле размазывается).
* Время — явный Эйлер. Нас интересует только СТАЦИОНАР, поэтому
  теплоёмкость твёрдых тел подменена: ρc_тела = k_тела / α_воздуха, то есть
  тело прогревается с той же скоростью, что воздух. Установившееся поле от
  теплоёмкости не зависит, а явный шаг перестаёт упираться в пластик. Время
  в истории сходимости — поэтому ПСЕВДОвремя, не секунды реального прогрева.
* Плавучесть — приближение Буссинеска: плотность меняется только в силе
  тяжести, β = 1/T. Годится при перегреве в десятки градусов, не в сотни.
* Твёрдые тела — маски ячеек: в них скорость ноль (прилипание), тепло идёт
  теплопроводностью со своим k (стенки корпуса — пластик, плата, корпус
  компонента). Сопротивление на стыке воздух/стенка — среднее гармоническое k
  двух ячеек: то же, что последовательные половины ячеек.

ЧЕГО ЗДЕСЬ НЕТ, и это надо говорить вслух:
* ИЗЛУЧЕНИЯ. У матового пластика излучение — заметная доля теплоотдачи
  снаружи (порядка самой конвекции при перегреве 20–30 К). Без него наружная
  отдача занижена, температура внутри — с запасом.
* ТУРБУЛЕНТНОСТИ. Только ламинарный режим: в коробке размером с ладонь
  Ra ≈ 1e4…1e6, это ламинарная область. Если течение не устанавливается
  (колеблется), решатель так и говорит — и поля как ответа не выдаёт.
* Тонкое мельче шага сетка не видит: щель 1 мм при шаге 2 мм либо пропадёт,
  либо станет шириной в ячейку. Отсюда требование «шаг не крупнее стенки».

Сходимость доказывается тремя числами каждые `check_every` шагов: изменение
температуры и скорости за время диффузии через одну ячейку (безразмерно) и
небаланс тепла — источники против того, что ушло через границы. Пока все три
не ниже допусков, статус `unconverged`, и операция поле ответом не называет.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

__all__ = ["FlowError", "Problem", "Solution", "air_properties", "solve"]

#: Ускорение свободного падения, м/с².
G = 9.80665
KELVIN = 273.15


class FlowError(ValueError):
    """Задача поставлена так, что считать её нельзя (или нечестно)."""


def air_properties(t_c: float) -> dict[str, float]:
    """Свойства сухого воздуха при t_c °C и нормальном давлении.

    Вязкость — по Сазерленду, теплопроводность — степенной аппроксимацией
    (ошибка < 1 % на 0…100 °C), плотность — из уравнения состояния. Табличное
    одно число на все температуры давало бы лишние проценты.
    """
    t = t_c + KELVIN
    mu = 1.716e-5 * (t / 273.15) ** 1.5 * (273.15 + 110.4) / (t + 110.4)
    k = 0.0241 * (t / 273.15) ** 0.81
    rho = 101_325.0 / (287.05 * t)
    cp = 1006.0
    return {"nu": mu / rho, "alpha": k / (rho * cp), "k": k, "rho_c": rho * cp,
            "beta": 1.0 / t, "rho": rho}


#: Виды граней расчётной области.
#: wall      — прилипание и заданная температура (стенка комнаты, нагретая стенка);
#: insulated — прилипание без теплового потока (стол, торцы эталона);
#: open      — свободный выход: давление 0, вход воздуха с температурой `T`.
#:             Только верхняя грань: открытая боковая грань при естественной
#:             конвекции неустойчива (вход/выход на одной грани), а проверить
#:             её здесь нечем.
FACES = ("x-", "x+", "y-", "y+", "z-", "z+")


@dataclass
class Problem:
    """Задача в СИ. Оси массивов — (x, y, z), z вверх (против тяжести).

    `ny == 1` — плоский режим: оси y нет вовсе (ни скорости, ни потоков по
    ней). Так считается эталон де Валь Дэвиса — тот же код, что и корпус.
    """

    solid: np.ndarray           # bool (nx, ny, nz): тело, а не воздух
    h: float                    # шаг, м
    k: np.ndarray               # теплопроводность ячейки, Вт/(м·К)
    q: np.ndarray               # объёмный источник, Вт/м³
    nu: float                   # кинематическая вязкость воздуха, м²/с
    alpha: float                # температуропроводность воздуха, м²/с
    rho_c: float                # объёмная теплоёмкость воздуха, Дж/(м³·К)
    gbeta: float                # g·β, м/(с²·К)
    t_ref: float                # опорная температура Буссинеска
    bc: dict                    # грань → (вид, температура)
    t_init: np.ndarray | float = 0.0

    def __post_init__(self):
        if self.solid.ndim != 3:
            raise FlowError("маска тел должна быть трёхмерной (nx, ny, nz)")
        for f in FACES:
            kind = self.bc.get(f, ("insulated", 0.0))[0]
            if kind not in ("wall", "insulated", "open"):
                raise FlowError(f"грань {f}: вид {kind!r} — wall, insulated или open")
            if kind == "open" and f != "z+":
                raise FlowError(f"грань {f}: открытой бывает только верхняя грань z+")
        if not (~self.solid).any():
            raise FlowError("воздуха в области нет: все ячейки — тела")


@dataclass
class Solution:
    """Поле и доказательства: история сходимости и тепловой баланс."""

    T: np.ndarray                       # (nx, ny, nz), температура в центрах
    U: list                             # скорости на гранях: [u, v, w]
    solid: np.ndarray
    h: float
    status: str                         # converged / unconverged / diverged
    steps: int
    pseudo_time: float
    seconds: float
    history: list = field(default_factory=list)
    heat: dict = field(default_factory=dict)   # Вт: source, по граням (наружу)
    notes: list = field(default_factory=list)

    @property
    def converged(self) -> bool:
        return self.status == "converged"

    @property
    def usable(self) -> bool:
        """Можно ли показывать поле ответом: стационар или честное среднее."""
        return self.status in ("converged", "averaged")

    def centre_velocity(self) -> np.ndarray:
        """Скорость в центрах ячеек (nx, ny, nz, 3) — для картинок и максимума."""
        u, v, w = self.U
        out = np.zeros(self.T.shape + (3,))
        out[..., 0] = 0.5 * (u[:-1] + u[1:])
        if v is not None:
            out[..., 1] = 0.5 * (v[:, :-1] + v[:, 1:])
        out[..., 2] = 0.5 * (w[..., :-1] + w[..., 1:])
        return out


# ------------------------------------------------------------------ сдвиги
def _shift(a: np.ndarray, axis: int, s: int, fill=0.0) -> np.ndarray:
    """Сосед по оси: s=+1 — следующий (a[i+1]), s=-1 — предыдущий; за краем `fill`."""
    out = np.empty_like(a)
    src = [slice(None)] * a.ndim
    dst = [slice(None)] * a.ndim
    edge = [slice(None)] * a.ndim
    if s > 0:
        src[axis], dst[axis], edge[axis] = slice(1, None), slice(None, -1), slice(-1, None)
    else:
        src[axis], dst[axis], edge[axis] = slice(None, -1), slice(1, None), slice(None, 1)
    out[tuple(dst)] = a[tuple(src)]
    out[tuple(edge)] = fill
    return out


def _faces_of(cells: np.ndarray, axis: int, mode: str) -> np.ndarray:
    """Значение на гранях оси `axis` из значений в центрах.

    mode="both"  — грань внутренняя и обе ячейки истинны (маски), граничные — False;
    mode="mean"  — среднее соседей, на граничной грани — значение крайней ячейки.
    """
    n = cells.shape[axis]
    shape = list(cells.shape)
    shape[axis] = n + 1
    lo = [slice(None)] * 3
    hi = [slice(None)] * 3
    mid = [slice(None)] * 3
    lo[axis], hi[axis], mid[axis] = slice(None, -1), slice(1, None), slice(1, -1)
    if mode == "both":
        out = np.zeros(shape, dtype=bool)
        out[tuple(mid)] = cells[tuple(lo)] & cells[tuple(hi)]
        return out
    out = np.empty(shape, dtype=float)
    out[tuple(mid)] = 0.5 * (cells[tuple(lo)] + cells[tuple(hi)])
    first = [slice(None)] * 3
    last = [slice(None)] * 3
    first[axis], last[axis] = slice(0, 1), slice(-1, None)
    c0, c1 = [slice(None)] * 3, [slice(None)] * 3
    c0[axis], c1[axis] = slice(0, 1), slice(-1, None)
    out[tuple(first)] = cells[tuple(c0)]
    out[tuple(last)] = cells[tuple(c1)]
    return out


def _diff_along(a: np.ndarray, axis: int) -> np.ndarray:
    """a[i+1] − a[i] по оси (длина по оси уменьшается на 1)."""
    hi = [slice(None)] * a.ndim
    lo = [slice(None)] * a.ndim
    hi[axis], lo[axis] = slice(1, None), slice(None, -1)
    return a[tuple(hi)] - a[tuple(lo)]


# ------------------------------------------------------------------ решатель
class _Grid:
    """Всё, что не меняется по ходу расчёта: маски граней, матрица давления."""

    def __init__(self, p: Problem):
        import scipy.sparse as sp
        from scipy import ndimage
        from scipy.sparse.linalg import splu

        self.p = p
        self.shape = p.solid.shape
        nx, ny, nz = self.shape
        self.axes = (0, 2) if ny == 1 else (0, 1, 2)
        self.fluid = ~p.solid
        self.open_top = p.bc.get("z+", ("insulated", 0.0))[0] == "open"
        # Открытые грани скоростей: внутренние, воздух по обе стороны. Верхние
        # граничные грани при открытом верхе — тоже неизвестные (свободный выход).
        self.O = []
        for a in range(3):
            if a not in self.axes:
                self.O.append(None)
                continue
            o = _faces_of(self.fluid, a, "both")
            if a == 2 and self.open_top:
                o[..., -1] = self.fluid[..., -1]
            self.O.append(o)
        self.top_free = self.fluid[..., -1] if self.open_top else np.zeros((nx, ny), bool)

        # Матрица давления (минус лапласиан) на ячейках воздуха. Постоянна —
        # раскладывается один раз.
        idx = -np.ones(self.shape, dtype=np.int64)
        cells = np.flatnonzero(self.fluid.ravel())
        idx.ravel()[cells] = np.arange(cells.size)
        self.idx, self.n = idx, cells.size
        h2 = p.h ** 2
        rows, cols, vals = [], [], []
        diag = np.zeros(self.n)
        for a in self.axes:
            o = self.O[a]
            mid = [slice(None)] * 3
            mid[a] = slice(1, -1)
            face = o[tuple(mid)]                      # внутренние открытые грани
            lo = [slice(None)] * 3
            hi = [slice(None)] * 3
            lo[a], hi[a] = slice(None, -1), slice(1, None)
            i0 = idx[tuple(lo)][face]
            i1 = idx[tuple(hi)][face]
            rows += [i0, i1]
            cols += [i1, i0]
            vals += [np.full(i0.size, -1.0 / h2)] * 2
            np.add.at(diag, i0, 1.0 / h2)
            np.add.at(diag, i1, 1.0 / h2)
        if self.open_top:
            top = idx[..., -1][self.top_free]
            np.add.at(diag, top, 2.0 / h2)            # давление 0 на полграни выше
        # Замкнутые карманы воздуха (корпус без щелей, полость в теле) — у
        # каждого давление определено с точностью до постоянной: закрепляем
        # по ячейке, иначе матрица вырождена.
        labels, count = ndimage.label(self.fluid)
        touching = set(np.unique(labels[..., -1][self.top_free]).tolist()) - {0}
        self.pockets = 0
        for lab in range(1, count + 1):
            if lab in touching:
                continue
            first = np.flatnonzero((labels == lab).ravel())[0]
            diag[idx.ravel()[first]] += 1.0 / h2
            self.pockets += 1
        rows.append(np.arange(self.n))
        cols.append(np.arange(self.n))
        vals.append(diag)
        A = sp.csc_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
                          shape=(self.n, self.n))
        self.lu = splu(A, permc_spec="COLAMD")

        # Теплопроводность на гранях — среднее гармоническое (последовательные
        # полуячейки), псевдотеплоёмкость тел — чтобы прогрев шёл со скоростью воздуха.
        self.kf = []
        for a in range(3):
            if a not in self.axes:
                self.kf.append(None)
                continue
            lo = [slice(None)] * 3
            hi = [slice(None)] * 3
            lo[a], hi[a] = slice(None, -1), slice(1, None)
            k0, k1 = p.k[tuple(lo)], p.k[tuple(hi)]
            self.kf.append(2 * k0 * k1 / (k0 + k1))
        self.C = np.where(self.fluid, p.rho_c, np.maximum(p.k / p.alpha, 1e-12))
        self.D = max(p.nu, p.alpha)


def _velocity_rhs(g: _Grid, U, T) -> list:
    """Правая часть уравнения импульса на открытых гранях (без давления)."""
    p = g.p
    h = p.h
    centre = {}
    for d in g.axes:
        lo = [slice(None)] * 3
        hi = [slice(None)] * 3
        lo[d], hi[d] = slice(None, -1), slice(1, None)
        centre[d] = 0.5 * (U[d][tuple(lo)] + U[d][tuple(hi)])
    out = [None, None, None]
    for a in g.axes:
        Ua, Oa = U[a], g.O[a]
        lap = np.zeros_like(Ua)
        adv = np.zeros_like(Ua)
        for d in g.axes:
            vel = Ua if d == a else _faces_of(centre[d], a, "mean")
            vals = []
            for s in (+1, -1):
                nb = _shift(Ua, d, s, 0.0)
                nbo = _shift(Oa, d, s, False)
                # Закрытый сосед: по своей оси — стенка, где скорость 0; поперёк —
                # стенка посередине между узлами, отражение со сменой знака.
                val = np.where(nbo, nb, 0.0 if d == a else -Ua)
                if s > 0 and d == 2 and g.open_top:
                    # Над открытым верхом: нормальная скорость — без градиента,
                    # касательные — скольжение. Тоже нулевой градиент.
                    val[..., -1] = np.where(Oa[..., -1], Ua[..., -1], val[..., -1])
                vals.append(val)
            fwd = (vals[0] - Ua) / h
            bwd = (Ua - vals[1]) / h
            lap += (fwd - bwd) / h
            central = 0.5 * (fwd + bwd)
            upwind = np.where(vel > 0, bwd, fwd)
            deriv = np.where(np.abs(vel) * h <= 2 * p.nu, central, upwind)
            adv += vel * deriv
        rhs = p.nu * lap - adv
        if a == 2:
            tf = _faces_of(T, 2, "mean")
            rhs += p.gbeta * (tf - p.t_ref)
        rhs[~Oa] = 0.0
        out[a] = rhs
    return out


class _SolidRelax:
    """Установившаяся теплопроводность ВНУТРИ тел при текущем воздухе вокруг.

    Зачем. Псевдотеплоёмкость тел (см. описание модуля) уравнивает скорость
    прогрева ячейки тела и воздуха, но не длину пути: тепло от чипа по плате
    с медью идёт через десятки ячеек, и явный шаг тянет его туда десятки
    тысяч шагов — дольше, чем устанавливается сам воздух. Поэтому время от
    времени температура всех тел ставится сразу установившейся: уравнение
    теплопроводности по ячейкам тел, где соседние ячейки воздуха — известная
    температура, а грани области — свои условия. Матрица постоянна (k не
    меняется) и раскладывается один раз.

    Стационар задачи — неподвижная точка этой замены: в стационаре на гранях
    тел скорость ноль, тепло в теле идёт только теплопроводностью, и ровно это
    уравнение и выполняется. Поэтому ответ от замены не меняется, меняется
    только число шагов до него.
    """

    def __init__(self, g: "_Grid"):
        import scipy.sparse as sp
        from scipy.sparse.linalg import splu

        p = g.p
        self.mask = p.solid.copy()
        self.n = int(self.mask.sum())
        if not self.n:
            return
        idx = -np.ones(g.shape, dtype=np.int64)
        idx[self.mask] = np.arange(self.n)
        h = p.h
        rows, cols, vals = [], [], []
        diag = np.zeros(self.n)
        self.links = []                   # (номер ячейки тела, индексы соседа-воздуха, проводимость)
        self.bound = np.zeros(self.n)     # вклад граней области с заданной температурой
        for a in g.axes:
            lo = [slice(None)] * 3
            hi = [slice(None)] * 3
            lo[a], hi[a] = slice(None, -1), slice(1, None)
            kf = g.kf[a] / (h * h)
            i0, i1 = idx[tuple(lo)], idx[tuple(hi)]
            s0, s1 = self.mask[tuple(lo)], self.mask[tuple(hi)]
            both = s0 & s1
            c = kf[both]
            a0, a1 = i0[both], i1[both]
            rows += [a0, a1, a0, a1]
            cols += [a1, a0, a0, a1]
            vals += [-c, -c, c, c]
            # Тело рядом с воздухом: воздух — известная температура.
            shape_lo = [np.arange(n) for n in i0.shape]
            grids = np.meshgrid(*shape_lo, indexing="ij")
            for solid_side, other in ((s0 & ~s1, 1), (s1 & ~s0, 0)):
                cell = i0[solid_side] if other == 1 else i1[solid_side]
                pos = [gr[solid_side] for gr in grids]
                if other == 1:
                    pos[a] = pos[a] + 1
                cond = kf[solid_side]
                np.add.at(diag, cell, cond)
                self.links.append((cell, tuple(pos), cond))
            for side, face in ((0, FACES[2 * a]), (1, FACES[2 * a + 1])):
                kind, tb = p.bc.get(face, ("insulated", 0.0))
                if kind != "wall":
                    continue
                sl = [slice(None)] * 3
                sl[a] = slice(0, 1) if side == 0 else slice(-1, None)
                on = self.mask[tuple(sl)]
                cell = idx[tuple(sl)][on]
                cond = p.k[tuple(sl)][on] * 2 / (h * h)
                np.add.at(diag, cell, cond)
                np.add.at(self.bound, cell, cond * tb)
        rows.append(np.arange(self.n))
        cols.append(np.arange(self.n))
        vals.append(diag)
        A = sp.csc_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
                          shape=(self.n, self.n))
        # Тело, не касающееся ни воздуха, ни стенки области, — вырожденная
        # матрица; такого в корпусе нет, но падать из-за него нельзя.
        A = A + sp.identity(self.n, format="csc") * 1e-12 * float(abs(diag).max() or 1.0)
        self.lu = splu(A, permc_spec="COLAMD")
        self.q = p.q[self.mask]

    def __call__(self, T: np.ndarray) -> np.ndarray:
        if not self.n:
            return T
        b = self.q + self.bound
        for cell, pos, cond in self.links:
            np.add.at(b, cell, cond * T[pos])
        out = T.copy()
        out[self.mask] = self.lu.solve(b)
        return out


def _heat(g: _Grid, U, T, *, want_faces: bool = False):
    """Производная температуры (К/с) и, по желанию, потоки тепла через грани области, Вт."""
    p = g.p
    h = p.h
    area = h * h
    div = np.zeros_like(T)
    faces = {}
    for a in g.axes:
        nflux_shape = list(T.shape)
        nflux_shape[a] += 1
        F = np.zeros(nflux_shape)
        lo = [slice(None)] * 3
        hi = [slice(None)] * 3
        mid = [slice(None)] * 3
        lo[a], hi[a], mid[a] = slice(None, -1), slice(1, None), slice(1, -1)
        t0, t1 = T[tuple(lo)], T[tuple(hi)]
        u = U[a][tuple(mid)]
        central = 0.5 * (t0 + t1)
        upwind = np.where(u > 0, t0, t1)
        tface = np.where(np.abs(u) * h <= 2 * p.alpha, central, upwind)
        F[tuple(mid)] = p.rho_c * u * tface - g.kf[a] * (t1 - t0) / h
        for side, face in ((0, FACES[2 * a]), (1, FACES[2 * a + 1])):
            kind, tb = p.bc.get(face, ("insulated", 0.0))
            sl = [slice(None)] * 3
            sl[a] = slice(0, 1) if side == 0 else slice(-1, None)
            tc, kc = T[tuple(sl)], p.k[tuple(sl)]
            if kind == "wall":
                # Стенка на полшага от центра крайней ячейки; поток — по +оси.
                F[tuple(sl)] = (kc * (tc - tb) if side == 1 else kc * (tb - tc)) * 2 / h
            elif kind == "open":
                w = U[2][..., -1:]
                F[tuple(sl)] = p.rho_c * w * np.where(w > 0, tc, tb)
            if want_faces:
                outward = F[tuple(sl)] if side == 1 else -F[tuple(sl)]
                faces[face] = float(outward.sum() * area)
        div += _diff_along(F, a) / h
    dT = (p.q - div) / g.C
    return (dT, faces) if want_faces else dT


def solve(p: Problem, *, max_steps: int = 200_000, time_limit: float = 600.0,
          tol: float = 1e-4, balance_tol: float = 0.01, check_every: int = 50,
          cfl: float = 0.8, window: int = 30, spread_tol: float = 0.03,
          relax_every: int = 10, progress=None) -> Solution:
    """Идти псевдовременем до стационара или до предела шагов/времени.

    Результат всегда возвращается — с честным статусом: поле, не дошедшее до
    стационара, нужно для разбора («почему не сошлось»), но ответом быть не
    может. Это решают вызывающие по `Solution.usable`.

    КОЛЕБЛЮЩЕЕСЯ ТЕЧЕНИЕ. Струя над горячим компонентом и выход через щели
    на грубой сетке часто не замирают, а «дышат»: изменения за шаг не падают
    ниже `tol` никогда. Стационара у такой задачи нет, и ждать его бессмысленно.
    Тогда, если за последние `window` проверок средняя и наибольшая
    температура воздуха гуляют меньше чем на `spread_tol` от перепада
    температур в области, а тепло сходится в среднем за окно, решатель ещё
    `window` проверок КОПИТ СРЕДНЕЕ и отдаёт его со статусом `averaged` и
    размахом в заметках. Это не стационар, и так и сказано; но средняя
    температура при размахе в проценты — честный инженерный ответ. Размах
    больше — `unconverged`, поля ответом нет.

    Каждые `relax_every` проверок, пока среднее не копится, температура тел
    ставится установившейся при текущем воздухе (`_SolidRelax`): иначе тепло
    по плате с медью шло бы через десятки ячеек дольше, чем устанавливается
    воздух. 0 — без этого.
    """
    started = time.perf_counter()
    g = _Grid(p)
    nx, ny, nz = g.shape
    T = np.broadcast_to(np.asarray(p.t_init, dtype=float), g.shape).copy()
    U = [np.zeros((nx + 1, ny, nz)), None if ny == 1 else np.zeros((nx, ny + 1, nz)),
         np.zeros((nx, ny, nz + 1))]
    h = p.h
    ndim = len(g.axes)
    q_src = float(p.q.sum() * h ** 3)
    history: list[dict] = []
    notes: list[str] = []
    if g.pockets:
        notes.append(f"замкнутых карманов воздуха: {g.pockets} (сообщения с наружным "
                     f"воздухом нет — тепло уходит только теплопроводностью стенок)")
    T_prev, U_prev = T.copy(), [None if x is None else x.copy() for x in U]
    t = 0.0
    status = "unconverged"
    step = 0
    tau = h * h / g.D                      # время диффузии через одну ячейку
    dt = cfl * h * h / (2 * ndim * g.D)
    since = 0.0
    mean = None                            # накопитель среднего (см. «колеблющееся течение»)
    relax = _SolidRelax(g) if relax_every and p.solid.any() else None
    for step in range(1, max_steps + 1):
        if step % 10 == 1:
            speed = sum(float(np.abs(U[a]).max()) for a in g.axes)
            # Тела прогреваются псевдовременем: их теплоёмкость подобрана так,
            # чтобы диффузия в них занимала половину того бюджета устойчивости,
            # что уже съела конвекция. Пока воздух неподвижен — как воздух;
            # когда струи ограничили шаг — тела греются быстрее (иначе плата
            # и стенки догоняли бы стационар десятки тысяч шагов). Стационар
            # от теплоёмкости не зависит, поэтому её можно менять на ходу.
            d_solid = max(g.D, 0.5 * speed * h / (2 * ndim))
            g.C = np.where(g.fluid, p.rho_c, np.maximum(p.k / d_solid, 1e-12))
            dt = cfl / (speed / h + 2 * ndim * d_solid / (h * h))
        rhs = _velocity_rhs(g, U, T)
        Us = [None if U[a] is None else U[a] + dt * rhs[a] for a in range(3)]
        if g.open_top:
            # Свободный выход: нормальная скорость на верхней грани — как под ней.
            Us[2][..., -1] = np.where(g.top_free, Us[2][..., -2], 0.0)
        div = np.zeros(g.shape)
        for a in g.axes:
            div += _diff_along(Us[a], a) / h
        rhs_p = -div[g.fluid] / dt
        pf = g.lu.solve(rhs_p)
        P = np.zeros(g.shape)
        P[g.fluid] = pf
        for a in g.axes:
            mid = [slice(None)] * 3
            mid[a] = slice(1, -1)
            grad = _diff_along(P, a) / h
            sub = Us[a][tuple(mid)]
            sub -= dt * np.where(g.O[a][tuple(mid)], grad, 0.0)
            Us[a][~g.O[a]] = 0.0
        if g.open_top:
            Us[2][..., -1] += np.where(g.top_free, dt * P[..., -1] * 2 / h, 0.0)
        U = Us
        T = T + dt * _heat(g, U, T)
        t += dt
        if mean is not None:
            mean["n"] += 1
            mean["T"] += T
            for a in g.axes:
                mean["U"][a] += U[a]
        since += dt
        if step % check_every == 0 or step == max_steps:
            if not np.isfinite(T).all() or not all(np.isfinite(U[a]).all() for a in g.axes):
                status = "diverged"
                notes.append(f"расчёт разошёлся на шаге {step}: в поле появились NaN/∞")
                break
            _, faces = _heat(g, U, T, want_faces=True)
            out = sum(faces.values())
            scale = max(abs(q_src), 0.5 * sum(abs(v) for v in faces.values()), 1e-30)
            balance = abs(q_src - out) / scale
            span = max(float(T.max() - T.min()), 1e-12)
            umax = max(float(np.abs(U[a]).max()) for a in g.axes)
            uscale = max(umax, p.nu / h)
            rT = float(np.abs(T - T_prev).max()) / span * tau / since
            ru = max(float(np.abs(U[a] - U_prev[a]).max()) for a in g.axes) / uscale * tau / since
            tf = T[g.fluid]
            history.append({"step": step, "t": t, "dT": rT, "dU": ru, "balance": balance,
                            "umax": umax, "tmax": float(T.max()),
                            "t_air_max": float(tf.max()), "t_air_mean": float(tf.mean()),
                            "net": q_src - out, "faces": faces})
            if progress is not None:
                progress(history[-1])
            if (relax is not None and mean is None and len(history) % relax_every == 0
                    and not (rT < tol and ru < tol and balance < balance_tol)):
                T = relax(T)
            T_prev, U_prev, since = T.copy(), [None if x is None else x.copy() for x in U], 0.0
            if rT < tol and ru < tol and balance < balance_tol:
                status = "converged"
                break
            # Размах меряется от перегрева воздуха над опорной температурой, а
            # не от всего перепада: горячий компонент раздул бы допуск вдвое.
            heat_span = max(float(tf.max()) - p.t_ref, span * 1e-3)
            if mean is None and len(history) >= 2 * window and _quiet(
                    history[-window:], heat_span, balance_tol, spread_tol, q_src):
                mean = {"n": 0, "T": np.zeros_like(T),
                        "U": [None if x is None else np.zeros_like(x) for x in U],
                        "from": len(history)}
            elif mean is not None and len(history) - mean["from"] >= window:
                tail = history[mean["from"]:]
                if _quiet(tail, heat_span, balance_tol, spread_tol, q_src):
                    status = "averaged"
                    hot = [r["t_air_max"] for r in tail]
                    avg = [r["t_air_mean"] for r in tail]
                    notes.append(
                        f"течение не стационарно (колеблется): поле — СРЕДНЕЕ за "
                        f"{tail[-1]['t'] - tail[0]['t']:.1f} с по {mean['n']} шагам; размах "
                        f"наибольшей температуры воздуха {min(hot):.2f}…{max(hot):.2f}, "
                        f"средней {min(avg):.2f}…{max(avg):.2f}")
                    T = mean["T"] / mean["n"]
                    U = [None if x is None else x / mean["n"] for x in mean["U"]]
                    # Тепло — среднее МГНОВЕННЫХ потоков, а не поток по среднему
                    # полю: перенос струёй нелинеен (⟨w·T⟩ ≠ ⟨w⟩·⟨T⟩), и по
                    # среднему полю выход вверх занижался вчетверо (замерено на
                    # примере корпуса: 0.11 Вт из 0.5).
                    mean_faces = {f: sum(r["faces"].get(f, 0.0) for r in tail) / len(tail)
                                  for f in tail[-1]["faces"]}
                    break
                mean = None                     # снова раскачалось — ждём заново
            if time.perf_counter() - started > time_limit:
                notes.append(f"вышло отведённое время {time_limit:.0f} с на шаге {step}")
                break
    else:
        notes.append(f"исчерпан предел шагов {max_steps}")
    _, faces = _heat(g, U, T, want_faces=True)
    if status == "averaged":
        faces = mean_faces
    if status == "unconverged" and history:
        last = history[-1]
        notes.append(f"не сошлось: изменение T {last['dT']:.1e}, U {last['dU']:.1e} "
                     f"(допуск {tol:g}), небаланс тепла {last['balance']:.1%} "
                     f"(допуск {balance_tol:.0%})")
        if len(history) >= window:
            notes.append(_window_note(history[-window:], max(last["t_air_max"] - p.t_ref,
                                                             1e-12), q_src))
    return Solution(T=T, U=U, solid=p.solid, h=h, status=status, steps=step,
                    pseudo_time=t, seconds=time.perf_counter() - started,
                    history=history, heat={"source": q_src, **faces}, notes=notes)


def _quiet(rows: list, span: float, balance_tol: float, spread_tol: float,
           q_src: float) -> bool:
    """Затихло ли «в среднем»: температуры воздуха гуляют в пределах доли
    перепада, а тепло сходится по среднему за окно (мгновенный небаланс у
    дышащего течения скачет, и по нему одному судить нельзя)."""
    hot = [r["t_air_max"] for r in rows]
    avg = [r["t_air_mean"] for r in rows]
    scale = max(span, 1e-12)
    # Наибольшая температура воздуха — одна ячейка у корня струи над
    # компонентом, она «дышит» сильнее всего; ей допуск втрое шире. Среднее —
    # интеграл, по нему и судим строго. Размах обоих уходит в заметки.
    if (max(hot) - min(hot)) / scale > 3 * spread_tol or \
            (max(avg) - min(avg)) / scale > spread_tol:
        return False
    if not q_src:
        return True
    # Тепло — по среднему за окно и с допуском втрое шире стационарного:
    # у дышащей струи мгновенный небаланс гуляет на ±10 %, и среднее по
    # тридцати отсчётам не точнее нескольких процентов. Итог — в заметках.
    net = abs(sum(r["net"] for r in rows) / len(rows))
    return net / abs(q_src) < 3 * balance_tol


def _window_note(rows: list, span: float, q_src: float) -> str:
    """Почему не вышло даже среднее: размахи и средний небаланс за окно."""
    hot = [r["t_air_max"] for r in rows]
    avg = [r["t_air_mean"] for r in rows]
    net = sum(r["net"] for r in rows) / len(rows)
    return (f"за последние {len(rows)} проверок: размах наибольшей температуры воздуха "
            f"{(max(hot) - min(hot)) / span:.1%} перегрева, средней "
            f"{(max(avg) - min(avg)) / span:.1%}, средний небаланс тепла "
            f"{net / abs(q_src) if q_src else 0.0:+.1%}")


def rayleigh(gbeta: float, dt: float, length: float, nu: float, alpha: float) -> float:
    """Ra = gβΔT·L³/(να) — по нему видно, ламинарен ли режим (до ~1e8–1e9)."""
    return gbeta * dt * length ** 3 / (nu * alpha)

