"""Тепловые проверки: до скольки нагреется воздух внутри печатного корпуса.

Откуда взялась. Плата с регулятором, драйвером шагового двигателя или
светодиодами греет воздух в корпусе, а корпус печатный — пластик проводит тепло
в сотни раз хуже металла, и интуиция «коробка большая, остынет» подводит.
Вопрос «нужны ли щели и сколько» решался на глаз, а ответ «перегреется» узнавали,
когда в жаркий день начинал сбрасываться контроллер.

ГЛАВНОЕ ПРАВИЛО — то же, что в `analysis.py`: НИ ОДНОГО СВОЙСТВА МАТЕРИАЛА
ВНУТРИ. Теплопроводность печатной стенки зависит от пластика, заполнения и
периметров; коэффициент теплоотдачи — от того, где стоит корпус (на открытом
столе, в шкафу, у стены). Всё это приходит аргументами и объявляется в проекте
параметрами с происхождением. Внутри живут только физические константы воздуха
и ускорение свободного падения — их не надо угадывать.

Почему ответ — ВИЛКА. Коэффициент теплоотдачи естественной конвекции не
вычисляется точно для корпуса неизвестной ориентации, с неизвестными соседями
и неизвестным потоком в помещении: честно известен только диапазон. Поэтому
считаются два угла — пессимистичный (нижние концы диапазонов теплоотдачи) и
оптимистичный (верхние), — и вердикт выносится по всей вилке, как у
`fem.flexure_force_fem`: если предел попал внутрь, проверка так и говорит и
вердикта не выносит.
"""

from __future__ import annotations

import math
import time
from collections.abc import Iterable

from datum.checks.result import Artifact, CheckResult
from datum.geom.solid import Solid

__all__ = ["enclosure_thermal", "component_temperature", "fan_operating_point", "CFM_TO_M3H"]

#: Ускорение свободного падения, м/с².
G = 9.80665
#: Газовая постоянная сухого воздуха, Дж/(кг·К), и нормальное давление, Па.
#: Плотность воздуха берётся из уравнения состояния ρ = p/(R·T): на 25…80 °C
#: она меняется на 15 %, и подставлять одно табличное число незачем.
R_AIR = 287.05
P_ATM = 101_325.0
#: Удельная теплоёмкость воздуха при постоянном давлении, Дж/(кг·К). В
#: диапазоне 0…100 °C меняется меньше чем на 0.5 % — это константа.
CP_AIR = 1006.0
#: Абсолютный нуль в °C.
KELVIN = 273.15


def _air_density(t_c: float) -> float:
    return P_ATM / (R_AIR * (t_c + KELVIN))


def _vent_heat(dt: float, *, t_in: float, a_eff_m2: float, height_m: float,
               discharge: float) -> float:
    """Тепло, уносимое тягой через щели, Вт.

        V̇ = C_d · A_eff · √(2·g·H·ΔT / T_in)
        Q_v = ρ(T_in) · c_p · V̇ · ΔT

    Тяга — разность веса столба тёплого воздуха внутри и холодного снаружи на
    высоте H между нижними и верхними щелями. Скорость растёт как √ΔT, поэтому
    Q_v ∝ ΔT^1.5: чем горячее, тем сильнее работают щели.
    """
    if a_eff_m2 <= 0 or height_m <= 0 or dt <= 0:
        return 0.0
    t_k = t_in + KELVIN
    flow = discharge * a_eff_m2 * math.sqrt(2.0 * G * height_m * dt / t_k)
    return _air_density(t_in) * CP_AIR * flow * dt


def _solve(power: float, *, u: float, area_m2: float, ambient: float,
           a_eff_m2: float, height_m: float, discharge: float,
           flow_m3s: float = 0.0) -> float:
    """Перегрев ΔT, при котором P = U·A·ΔT + Q_v(ΔT) + Q_f(ΔT). Бисекция.

    Правая часть строго растёт с ΔT и равна нулю при ΔT = 0, поэтому корень
    один. Верхняя граница — перегрев без щелей P/(U·A): щели и вентилятор
    только помогают. `flow_m3s` — расход вентилятора (рабочая точка, а не
    паспортный свободный расход); при нём тягу передают с `height_m = 0`.
    """
    if power <= 0:
        return 0.0
    rho_cp_flow = _air_density(ambient) * CP_AIR * flow_m3s

    def balance(dt: float) -> float:
        return (u * area_m2 * dt + rho_cp_flow * dt
                + _vent_heat(dt, t_in=ambient + dt, a_eff_m2=a_eff_m2,
                             height_m=height_m, discharge=discharge)
                - power)

    lo, hi = 0.0, power / (u * area_m2)
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if balance(mid) > 0:
            hi = mid
        else:
            lo = mid
        if hi - lo < 1e-9 * max(1.0, hi):
            break
    return 0.5 * (lo + hi)


#: Перевод паспортного расхода вентилятора: 1 CFM (фут³/мин) = 0.0283168 м³ ×
#: 60 = 1.699 м³/ч. Аргументы здесь в м³/ч; паспорт в CFM умножьте на это число.
CFM_TO_M3H = 1.699


def _impedance_k(a_eff_m2: float, discharge: float, rho: float) -> float:
    """Коэффициент сопротивления щелей k в Δp = k·V̇², Па/(м³/с)².

    Каждая щель — отверстие с острой кромкой: Δp = ρ/2·(V̇/(C_d·A))². Вход и
    выход стоят последовательно, расход через них один, перепады складываются:
    Δp = ρ/2·V̇²/C_d²·(1/A_вх² + 1/A_вых²) = ρ/2·(V̇/(C_d·A_eff))² — та же
    A_eff, что и в формуле тяги.
    """
    return rho / (2.0 * (discharge * a_eff_m2) ** 2)


def fan_operating_point(free_m3h: float, pressure_pa: float | None, *,
                        a_eff_m2: float, discharge: float, rho: float) -> float:
    """Рабочая точка вентилятора на щелях корпуса, м³/ч.

    Паспортная кривая вентилятора приближается прямой от (0, p_max) до
    (V̇_св, 0) — у осевых вентиляторов она выпуклее, прямая даёт расход чуть
    НИЖЕ настоящего (сторона запаса). Сопротивление корпуса — k·V̇²
    (`_impedance_k`). Пересечение p_max·(1 − V̇/V̇_св) = k·V̇² — корень
    квадратного уравнения k·V̇² + (p_max/V̇_св)·V̇ − p_max = 0.

    Без `pressure_pa` кривой нет — берётся свободный расход: это ВЕРХНЯЯ оценка,
    и вызывающий обязан сказать об этом в отчёте.
    """
    v0 = free_m3h / 3600.0
    if pressure_pa is None or v0 <= 0:
        return free_m3h
    k = _impedance_k(a_eff_m2, discharge, rho)
    b = pressure_pa / v0
    v = (-b + math.sqrt(b * b + 4.0 * k * pressure_pa)) / (2.0 * k)
    return v * 3600.0


def _band(v, what: str) -> tuple[float, float]:
    """Число или диапазон [низ, верх] → (низ, верх). Отрицательное — отказ."""
    if isinstance(v, (int, float)):
        lo = hi = float(v)
    else:
        try:
            lo, hi = (float(x) for x in v)
        except (TypeError, ValueError):
            raise ValueError(f"{what} = {v!r}: нужно число или диапазон [низ, верх]") from None
    if not (0 <= lo <= hi) or not math.isfinite(hi):
        raise ValueError(f"{what} = {v!r}: нужен неотрицательный диапазон с низом ≤ верха")
    return lo, hi


def _prepare(*, area, part, vent_area, vent_height, ambient, wall, conductivity,
             h_out, h_in, discharge, fan_flow, fan_pressure) -> dict:
    """Проверка входов и перевод в СИ — общая часть воздуха и компонентов."""
    if area is None and part is None:
        raise ValueError("площадь корпуса неизвестна: дайте `area` (мм²) или "
                         "`part` — тогда возьмётся площадь его выпуклой оболочки")
    if area is None:
        area = _hull_area(part)
        area_note = "по оболочке детали"
    else:
        area_note = "задана"
    if not area > 0:
        raise ValueError(f"площадь корпуса {area:g} мм²: нужна положительная — "
                         f"без стенок тепло уходит только щелями, а это уже не корпус")
    if not vent_area >= 0 or not vent_height >= 0:
        raise ValueError(f"площадь щелей {vent_area:g} мм² и их разнос {vent_height:g} мм "
                         f"не могут быть отрицательными")
    fan = fan_flow is not None
    if fan:
        if not fan_flow > 0:
            raise ValueError(f"расход вентилятора {fan_flow:g} м³/ч: нужен положительный "
                             f"(паспорт в CFM × {CFM_TO_M3H})")
        if fan_pressure is not None and not fan_pressure > 0:
            raise ValueError(f"напор вентилятора {fan_pressure:g} Па: нужен положительный")
        if vent_area <= 0:
            raise ValueError("вентилятор без щелей гоняет воздух по кругу: внутри "
                             "закрытого корпуса он перемешивает воздух, но тепло наружу "
                             "не выносит. Дайте `vent_area` — вход и выход")
    elif fan_pressure is not None:
        raise ValueError("fan_pressure без fan_flow: напор — точка кривой вентилятора, "
                         "без свободного расхода кривой нет")
    if vent_area > 0 and vent_height <= 0 and not fan:
        # Молча выбросить щели нельзя: человек их нарисовал и ждёт, что они
        # работают. Без разноса по высоте тяги нет — так и скажем.
        raise ValueError(f"щели {vent_area:g} мм² без разноса по высоте (vent_height = "
                         f"{vent_height:g} мм): тяга возникает только между НИЖНИМИ и "
                         f"ВЕРХНИМИ щелями. Укажите расстояние между ними или уберите щели")
    if not wall > 0 or not conductivity > 0:
        raise ValueError(f"толщина стенки {wall:g} мм и теплопроводность {conductivity:g} "
                         f"Вт/(м·К) должны быть положительными")
    if not 0 < discharge <= 1:
        raise ValueError(f"коэффициент расхода {discharge:g}: должен лежать в (0, 1]")
    h_in = h_out if h_in is None else h_in
    for label, band in (("h_out", h_out), ("h_in", h_in)):
        if len(band) != 2 or not 0 < band[0] <= band[1]:
            raise ValueError(f"{label} = {tuple(band)}: нужен диапазон (меньший, больший) "
                             f"положительных коэффициентов, Вт/(м²·К)")
    half = vent_area * 1e-6 / 2.0
    a_eff_m2 = 1.0 / math.sqrt(2.0 / half ** 2) if half > 0 else 0.0
    env = {"area": area, "area_note": area_note, "area_m2": area * 1e-6,
           "vent_area": vent_area, "vent_height": vent_height,
           # Вентилятор работает — тягу не считаем: она того же знака, но её
           # напор (доли паскаля) тонет в напоре вентилятора, а складывать два
           # потока через одни щели формулой нельзя. Это сторона запаса.
           "height_m": 0.0 if fan else vent_height * 1e-3,
           "a_eff_m2": a_eff_m2, "r_wall": wall * 1e-3 / conductivity,
           "h_in": tuple(h_in), "h_out": tuple(h_out), "discharge": discharge,
           "ambient": ambient, "fan_flow": fan_flow, "fan_pressure": fan_pressure,
           "rho": _air_density(ambient), "flow_m3h": 0.0}
    if fan:
        env["flow_m3h"] = fan_operating_point(fan_flow, fan_pressure, a_eff_m2=a_eff_m2,
                                              discharge=discharge, rho=env["rho"])
    return env


def _corner(env: dict, power: float, which: int, flow_m3h: float | None = None) -> dict:
    """Один угол вилки: which=0 — нижние концы h (пессимистичный), 1 — верхние."""
    hi_, ho_ = env["h_in"][which], env["h_out"][which]
    resist = 1.0 / hi_ + env["r_wall"] + 1.0 / ho_
    u = 1.0 / resist
    flow = env["flow_m3h"] if flow_m3h is None else flow_m3h
    height = 0.0 if flow > 0 else env["height_m"]
    dt = _solve(power, u=u, area_m2=env["area_m2"], ambient=env["ambient"],
                a_eff_m2=env["a_eff_m2"], height_m=height,
                discharge=env["discharge"], flow_m3s=flow / 3600.0)
    q_w = u * env["area_m2"] * dt
    q_v = _vent_heat(dt, t_in=env["ambient"] + dt, a_eff_m2=env["a_eff_m2"],
                     height_m=height, discharge=env["discharge"])
    q_f = env["rho"] * CP_AIR * flow / 3600.0 * dt
    return {"u": u, "dt": dt, "t": env["ambient"] + dt, "q_walls": q_w, "q_vents": q_v,
            "q_fan": q_f, "wall_share_of_resistance": env["r_wall"] / resist}


def _r(lo: float, hi: float, fmt: str = ".1f") -> str:
    """Вилка для сообщения: «a…b», а если концы совпали — одно число."""
    a, b = format(lo, fmt), format(hi, fmt)
    return a if a == b else f"{a}…{b}"


def _q(x: float) -> str:
    """Расход в м³/ч для сообщения: десятые у малых, целые у больших."""
    return f"{x:.1f}" if x < 100 else f"{x:.0f}"


def _fan_note(env: dict) -> str:
    """Строка о рабочей точке вентилятора — где он на самом деле работает."""
    free, op = env["fan_flow"], env["flow_m3h"]
    if env["fan_pressure"] is None:
        return (f" Вентилятор: взят свободный расход {free:g} м³/ч — напор не дан, "
                f"сопротивление щелей не учтено, это ВЕРХНЯЯ оценка; дайте fan_pressure "
                f"из паспорта. Тяга при вентиляторе не считается.")
    dp = _impedance_k(env["a_eff_m2"], env["discharge"], env["rho"]) * (op / 3600.0) ** 2
    s = (f" Вентилятор: рабочая точка {_q(op)} из {free:g} м³/ч свободного расхода "
         f"при {dp:.3g} Па на щелях")
    if op < 0.7 * free:
        s += (f" — щели душат вентилятор: {_q(op)} из {free:g} м³/ч; расход растёт с "
              f"площадью щелей, а не с паспортом вентилятора")
    return s + ". Тяга при вентиляторе не считается."

def _hull_area(part) -> float:
    """Площадь выпуклой оболочки, мм² — наружный конверт корпуса.

    Именно оболочки, а не поверхности тела: у полого корпуса площадь тела
    включает внутренние стенки, рёбра и бобышки, и тепло через стенку
    засчиталось бы почти вдвое. Наружу тепло отдаёт только внешний конверт.
    Выпуклая оболочка чуть БОЛЬШЕ его у корпуса с углублениями — это
    оптимистичная сторона; для коробки разница нулевая.
    """
    from datum.geom.booleans import compose, hull
    from datum.geom.measure import area as surface

    if not isinstance(part, Solid):
        if isinstance(part, Iterable):
            part = compose(list(part))
        else:
            raise TypeError(f"part: ожидалось тело или список тел, получено {type(part).__name__}")
    return float(surface(hull(part)))


def enclosure_thermal(*, power: float, limit: float, area: float | None = None,
                      part: Solid | None = None, vent_area: float = 0.0,
                      vent_height: float = 0.0, ambient: float = 25.0,
                      wall: float = 2.0, conductivity: float = 0.2,
                      h_out: tuple[float, float] = (4.0, 10.0),
                      h_in: tuple[float, float] | None = None,
                      discharge: float = 0.6, fan_flow: float | None = None,
                      fan_pressure: float | None = None,
                      name: str = "корпус") -> CheckResult:
    """Установившаяся температура воздуха в корпусе против допустимой.

    Что значат аргументы:

      power        рассеиваемая внутри мощность, Вт (всё, что потребляет
                   электроника и не уходит наружу проводом или светом);
      limit        предельная температура ВОЗДУХА внутри, °C. Это не рабочая
                   температура компонента: из неё вычтен собственный перегрев
                   самого горячего элемента над воздухом. Пример: регулятор
                   с допуском 85 °C греется над окружающим воздухом на 25 К —
                   предел воздуха 60 °C;
      area         наружная площадь корпуса, мм². Если не дана — берётся у
                   `part` как площадь выпуклой оболочки (внутренние стенки не
                   отдают тепло наружу и не считаются);
      vent_area    суммарная площадь щелей, мм², поровну на нижние (вход) и
                   верхние (выход);
      vent_height  разнос по высоте между нижними и верхними щелями, мм.
                   Щели на одной высоте тяги не дают;
      ambient      температура снаружи, °C — берите худшую (летняя комната,
                   шкаф), а не 20;
      wall         толщина стенки, мм;
      conductivity теплопроводность печатной стенки, Вт/(м·К). Для примера:
                   PLA около 0.13, ABS около 0.17, PETG 0.2…0.29 — у печатной
                   детали с заполнением ниже, чем у сплошного пластика;
      h_out, h_in  диапазоны коэффициента теплоотдачи снаружи и внутри,
                   Вт/(м²·К). h_in по умолчанию равен h_out;
      discharge    коэффициент расхода щели C_d (0.6 — острая кромка);
      fan_flow     свободный расход вентилятора по паспорту, м³/ч (паспорт в
                   CFM × 1.699). Без щелей — отказ: вентилятору нечем
                   выносить тепло. С вентилятором разнос щелей не нужен;
      fan_pressure максимальный статический напор вентилятора по паспорту,
                   Па. С ним считается рабочая точка на сопротивлении щелей
                   (`fan_operating_point`); без него — свободный расход,
                   верхняя оценка, и отчёт так и скажет.

    С вентилятором воздух в корпусе принимается перемешанным: выходит он с
    температурой воздуха внутри, и уносит Q_f = ρ·c_p·V̇·ΔT, где V̇ — РАБОЧАЯ
    точка, а не паспорт. Тяга при этом не считается (запас).

    Модель — один тепловой узел «воздух внутри» и два пути наружу:

        стенки    Q_w = U·A·ΔT,  1/U = 1/h_in + t/k + 1/h_out
        щели      Q_v = ρ·c_p·V̇·ΔT,
                  V̇ = C_d · A_eff · √(2·g·H·ΔT / T_in),
                  A_eff = 1/√(1/A_вх² + 1/A_вых²) = vent_area / (2·√2)

    и уравнение баланса P = Q_w(ΔT) + Q_v(ΔT), решаемое бисекцией.

    ИЗЛУЧЕНИЕ ВКЛЮЧЕНО в h, линеаризованное: h_rad = 4·ε·σ·T³ ≈ 5.5…6
    Вт/(м²·К) при ε ≈ 0.9 у печатного пластика и комнатной температуре.
    Конвекция у стенки корпуса такого размера при перегреве 10…30 К даёт
    3…6 Вт/(м²·К). Диапазон по умолчанию 4…10 поэтому означает: нижний конец —
    почти одна конвекция (корпус в тесном шкафу, излучать некуда, соседи
    тёплые), верхний — конвекция и бо́льшая часть излучения на открытом столе.
    Сверка: для пластиковых шкафов производители электрощитового оборудования
    дают общий коэффициент около 3.5 Вт/(м²·К); при умолчаниях U лежит в
    1.96…4.76 — опорное число внутри вилки.

    Внутри принимается то же самое: стенку изнутри обдувает конвекция, и на
    неё излучают компоненты. Это ЗАВЫШЕНИЕ температуры воздуха, а не занижение:
    всё P считается прошедшим через воздух, хотя излучение платы уходит в
    стенку мимо него.

    Вилка — по коэффициентам теплоотдачи: пессимистичный угол берёт нижние
    концы h_out и h_in, оптимистичный — верхние. Теплопроводность, C_d и
    температуру снаружи в вилку не тянем: это объявленные параметры, их
    разброс показывает `sweep_assumed`.
    """
    t0 = time.perf_counter()
    check_id = f"{name}.нагрев"

    # --- входы. Отказ с причиной лучше уверенного числа из бессмыслицы.
    if not power >= 0:
        raise ValueError(f"мощность {power:g} Вт: нужна неотрицательная")
    env = _prepare(area=area, part=part, vent_area=vent_area, vent_height=vent_height,
                   ambient=ambient, wall=wall, conductivity=conductivity, h_out=h_out,
                   h_in=h_in, discharge=discharge, fan_flow=fan_flow,
                   fan_pressure=fan_pressure)
    area, area_note = env["area"], env["area_note"]

    corners = {"пессимистичный": _corner(env, power, 0),
               "оптимистичный": _corner(env, power, 1)}
    worst, best = corners["пессимистичный"], corners["оптимистичный"]
    t_hi, t_lo = worst["t"], best["t"]

    if t_hi <= limit:
        status = "pass"
    elif t_lo > limit:
        status = "fail"
    else:
        status = "warn"

    # --- сообщение. Главное в нём — КУДА тянуть: щели, площадь или пластик.
    share_v = (worst["q_vents"] + worst["q_fan"]) / power if power > 0 else 0.0
    verdict = {
        "pass": "в пределе по всей вилке",
        "fail": "ПЕРЕГРЕВ даже в оптимистичном углу",
        "warn": ("предел попал ВНУТРЬ вилки — вердикта нет; уточните, где стоит "
                 "корпус (открытый стол или шкаф — это и есть разброс h), или "
                 "добавьте запас щелями"),
    }[status]
    msg = (f"{name}: {power:g} Вт внутри, воздух {t_lo:.1f}…{t_hi:.1f} °C "
           f"(перегрев {best['dt']:.1f}…{worst['dt']:.1f} К над {ambient:g} °C) "
           f"при пределе {limit:g} °C — {verdict}. "
           f"Площадь {area:.0f} мм² ({area_note}), U = {worst['u']:.2f}…{best['u']:.2f} "
           f"Вт/(м²·К).")
    if power > 0:
        if fan_flow is not None:
            msg += _fan_note(env)
            msg += (f" В худшем углу вентилятор уносит {share_v * 100:.0f} %, стенки "
                    f"{(1 - share_v) * 100:.0f} %.")
            if status != "pass":
                msg += (" Тепло, уносимое вентилятором, пропорционально РАБОЧЕМУ расходу: "
                        "больше площадь щелей или вентилятор с бо́льшим напором.")
        elif vent_area > 0:
            msg += (f" В худшем углу щели уносят {share_v * 100:.0f} %, стенки "
                    f"{(1 - share_v) * 100:.0f} %")
            msg += (" — работают щели." if share_v >= 0.5 else
                    " — работают стенки, щелей мало или разнос мал.")
        else:
            msg += " Щелей нет — всё тепло уходит через стенки."
        if status != "pass" and fan_flow is None:
            if share_v >= 0.5:
                msg += (" Тяга растёт с площадью щелей линейно и с их разносом по "
                        "высоте как √H: увеличивайте то и другое.")
            else:
                msg += (" Стенками ΔT убывает лишь обратно площади; заметнее помогают "
                        "щели — низкие на вход, высокие на выход, разнесённые по высоте.")
        msg += (f" Стенка — {worst['wall_share_of_resistance'] * 100:.0f} % теплового "
                f"сопротивления"
                + (": менять пластик или толщину почти бесполезно, сопротивление — в "
                   "воздушных слоях." if worst["wall_share_of_resistance"] < 0.15 else "."))

    return CheckResult(
        id=check_id, title="Нагрев воздуха в корпусе", group="thermal", status=status,
        message=msg, value=t_hi, unit="°C", op="<=", threshold=limit,
        inputs=(name,),
        evidence=(Artifact(kind="json", caption="тепловой баланс по углам вилки",
                           data={"power": power, "area_mm2": area,
                                 "vent_area_mm2": vent_area, "vent_height_mm": vent_height,
                                 "ambient": ambient, "limit": limit,
                                 "fan_flow_m3h": fan_flow, "fan_pressure_pa": fan_pressure,
                                 "fan_operating_m3h": env["flow_m3h"] if fan_flow else None,
                                 "corners": corners}),),
        duration_ms=(time.perf_counter() - t0) * 1000)


def _component(c, i: int) -> dict:
    """Компонент из словаря или объекта с полями name, watts, theta, limit/t_max."""
    get = (lambda k: c.get(k)) if isinstance(c, dict) else (lambda k: getattr(c, k, None))
    cname = get("name") or f"компонент {i + 1}"
    limit = get("limit") if get("limit") is not None else get("t_max")
    if get("theta") is None:
        raise ValueError(f"{cname}: нет theta — теплового сопротивления кристалл→воздух, "
                         f"°C/Вт. Возьмите θJA (или ψJT/θJC + радиатор) из паспорта или "
                         f"замерьте: (T_чипа − T_воздуха) / P")
    if limit is None:
        raise ValueError(f"{cname}: нет limit — предельной температуры чипа, °C (порог "
                         f"троттлинга или Tj max из паспорта минус запас)")
    return {"name": str(cname), "watts": _band(get("watts") or 0.0, f"{cname}.watts"),
            "theta": _band(get("theta"), f"{cname}.theta"), "limit": float(limit)}


def _min_fan(env: dict, p_hi: float, budget: float) -> float:
    """Наименьший рабочий расход, м³/ч, при котором воздух пессимистичного угла
    не горячее `budget`. Бисекция по тому же `_corner`, что и сам расчёт:
    перегрев монотонно падает с расходом, а верхняя граница удваивается, пока
    не хватит. Зовётся, только когда budget > ambient — иначе корня нет."""
    def t_air(flow: float) -> float:
        return _corner(env, p_hi, 0, flow_m3h=flow)["t"]

    lo, hi = 0.0, 1.0
    while t_air(hi) > budget:
        lo, hi = hi, hi * 2.0
        if hi > 1e7:               # 10 млн м³/ч — заведомо не корпус; страховка от вечного цикла
            return math.inf
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        if t_air(mid) > budget:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-6 * hi:
            break
    return hi


def component_temperature(*, components, limit: float | None = None, power=0.0,
                          area: float | None = None, part: Solid | None = None,
                          vent_area: float = 0.0, vent_height: float = 0.0,
                          ambient: float = 25.0, wall: float = 2.0,
                          conductivity: float = 0.2,
                          h_out: tuple[float, float] = (4.0, 10.0),
                          h_in: tuple[float, float] | None = None,
                          discharge: float = 0.6, fan_flow: float | None = None,
                          fan_pressure: float | None = None,
                          name: str = "корпус") -> list[CheckResult]:
    """Температура каждого чипа в корпусе — и нужен ли вентилятор.

    Откуда взялась. `enclosure_thermal` отвечает про ВОЗДУХ, и предел воздуха
    человеку приходилось выводить в уме: «чип 85 °C, перегрев над воздухом
    ~20 К, значит воздух 60». Этот перегрев и есть P·θ из паспорта, и считать
    его надо здесь, с вилками, а не на глаз.

      components   список {name, watts, theta, limit}: watts — рассеяние чипа,
                   Вт; theta — тепловое сопротивление кристалл→воздух корпуса,
                   °C/Вт (θJA из паспорта, с радиатором — θJC + θ радиатора,
                   или замер (T_чипа − T_воздуха)/P); limit — предел чипа, °C
                   (порог троттлинга, Tj max минус запас). watts и theta —
                   число или диапазон [низ, верх];
      limit        предел ВОЗДУХА, °C, необязателен: чипы проверяются и без него;
      power        прочее тепло внутри, Вт (число или диапазон) — то, у чего
                   нет своего θ, но что греет воздух;
      остальное    как у `enclosure_thermal`, включая вентилятор.

    Модель:  T_чипа = T_воздуха(ΣP) + P_чипа·θ.  Мощность входит дважды — в
    воздух (сумма всех) и в собственный перегрев — поэтому вилки мощности
    тянутся в оба слагаемых: пессимистичный угол — верх мощностей, верх θ и
    нижние концы h; оптимистичный — наоборот.

    НУЖЕН ЛИ ВЕНТИЛЯТОР. Если вентилятор не задан, а какой-то чип не проходит в
    пессимистичном углу, отчёт называет наименьший РАБОЧИЙ расход через
    имеющиеся щели, при котором проходят все чипы (и воздух, если предел дан), и
    напор, который этот расход требует от щелей — его сверяют с кривой
    вентилятора. Если чип перегрет даже при воздухе, равном окружающему
    (ambient + P·θ > limit), вентилятор не поможет ни при каком расходе — нужен
    радиатор, то есть меньше θ.
    """
    t0 = time.perf_counter()
    comps = [_component(c, i) for i, c in enumerate(components)]
    if not comps:
        raise ValueError("components пуст: проверять нечего — для одного воздуха есть "
                         "enclosure_thermal")
    names = [c["name"] for c in comps]
    if len(set(names)) != len(names):
        raise ValueError(f"имена компонентов повторяются: {names} — результаты не различить")
    extra = _band(power, "power")
    p_lo = extra[0] + sum(c["watts"][0] for c in comps)
    p_hi = extra[1] + sum(c["watts"][1] for c in comps)
    env = _prepare(area=area, part=part, vent_area=vent_area, vent_height=vent_height,
                   ambient=ambient, wall=wall, conductivity=conductivity, h_out=h_out,
                   h_in=h_in, discharge=discharge, fan_flow=fan_flow,
                   fan_pressure=fan_pressure)
    worst, best = _corner(env, p_hi, 0), _corner(env, p_lo, 1)
    air_hi, air_lo = worst["t"], best["t"]

    def verdict(lo: float, hi: float, lim: float) -> str:
        return "pass" if hi <= lim else ("fail" if lo > lim else "warn")

    rows = []
    for c in comps:
        self_hi = c["watts"][1] * c["theta"][1]
        self_lo = c["watts"][0] * c["theta"][0]
        t_hi, t_lo = air_hi + self_hi, air_lo + self_lo
        rows.append({**c, "self": (self_lo, self_hi), "t": (t_lo, t_hi),
                     "status": verdict(t_lo, t_hi, c["limit"])})

    # --- нужен ли вентилятор: только если его нет и кто-то не проходит.
    fan_advice, min_fan = "", None
    need = [r for r in rows if r["status"] != "pass"] or (
        [] if limit is None or air_hi <= limit else ["воздух"])
    if fan_flow is None and need:
        budgets = [(r["limit"] - r["self"][1], r["name"]) for r in rows]
        if limit is not None:
            budgets.append((limit, "воздух"))
        budget, who = min(budgets)
        hopeless = [r for r in rows if ambient + r["self"][1] >= r["limit"]]
        if hopeless:
            min_fan = math.inf
            fan_advice = ("вентилятор не поможет — нужен радиатор (меньше θ): даже при "
                          "воздухе, равном окружающему, " + "; ".join(
                              f"{r['name']} {ambient:g} + {r['watts'][1]:g}·{r['theta'][1]:g}"
                              f" = {ambient + r['self'][1]:.1f} °C > {r['limit']:g}"
                              for r in hopeless))
        else:
            min_fan = _min_fan(env, p_hi, budget)
            if vent_area > 0:
                dp = _impedance_k(env["a_eff_m2"], discharge, env["rho"]) * (min_fan / 3600) ** 2
                tail = (f"через имеющиеся щели {vent_area:.0f} мм² это {dp:.3g} Па напора — "
                        f"вентилятор должен давать его на этом расходе (кривая паспорта), "
                        f"иначе щели его задушат")
            else:
                tail = "щелей нет — сначала прорежьте вход и выход, без них вентилятор бесполезен"
            fan_advice = (f"вентилятор нужен: наименьший рабочий расход {_q(min_fan)} м³/ч "
                          f"({_q(min_fan / CFM_TO_M3H)} CFM), упор — {who} в пессимистичном "
                          f"углу; {tail}")

    # --- воздух
    air_status = verdict(air_lo, air_hi, limit) if limit is not None else "pass"
    air_msg = (f"{name}: {p_lo:g}…{p_hi:g} Вт внутри, воздух {air_lo:.1f}…{air_hi:.1f} °C "
               f"над {ambient:g} °C" + (f" при пределе {limit:g} °C" if limit is not None
                                        else " (предел воздуха не задан — судят чипы)")
               + f". Площадь {env['area']:.0f} мм² ({env['area_note']}).")
    if fan_flow is not None:
        air_msg += _fan_note(env)
    elif vent_area > 0:
        air_msg += (f" Щели {vent_area:.0f} мм² с разносом {vent_height:g} мм уносят "
                    f"{worst['q_vents'] / p_hi * 100 if p_hi else 0:.0f} % в худшем углу.")
    else:
        air_msg += " Щелей нет — всё через стенки."
    if fan_flow is None:
        air_msg += (" " + fan_advice[0].upper() + fan_advice[1:] + "." if fan_advice
                    else " Вентилятор не нужен: все чипы проходят в пессимистичном углу.")

    evidence = (Artifact(kind="json", caption="воздух и чипы по углам вилки", data={
        "power_w": [p_lo, p_hi], "ambient": ambient, "air_limit": limit,
        "air_c": [air_lo, air_hi], "corners": {"пессимистичный": worst, "оптимистичный": best},
        "vent_area_mm2": vent_area, "vent_height_mm": vent_height,
        "fan_flow_m3h": fan_flow, "fan_pressure_pa": fan_pressure,
        "fan_operating_m3h": env["flow_m3h"] if fan_flow else None,
        "min_fan_flow_m3h": min_fan,
        "components": [{k: r[k] for k in ("name", "watts", "theta", "limit", "self", "t",
                                          "status")} for r in rows]}),)
    out = [CheckResult(
        id=f"{name}.воздух", title="Воздух в корпусе", group="thermal", status=air_status,
        message=air_msg, value=air_hi, unit="°C", op="<=" if limit is not None else "none",
        threshold=limit, inputs=(name,), evidence=evidence,
        duration_ms=(time.perf_counter() - t0) * 1000)]

    for r in rows:
        air_rise = air_hi - ambient
        lo, hi = r["t"]
        msg = (f"{r['name']}: {_r(lo, hi)} °C при пределе {r['limit']:g} °C = воздух "
               f"{_r(air_lo, air_hi)} + собственный перегрев P·θ {_r(*r['self'])} К "
               f"({_r(*r['watts'], 'g')} Вт × {_r(*r['theta'], 'g')} °C/Вт) — ")
        msg += {"pass": "в пределе по всей вилке.",
                "fail": "ПЕРЕГРЕВ даже в оптимистичном углу.",
                "warn": ("предел ВНУТРИ вилки — вердикта нет; сузьте вилку замером "
                         "(мощность и θ) или добавьте запас.")}[r["status"]]
        if r["status"] != "pass":
            air_need = r["limit"] - r["self"][1]
            if air_need <= ambient:
                msg += (f" Чип упирается в θ (радиатор): даже при воздухе {ambient:g} °C он "
                        f"{ambient + r['self'][1]:.1f} °C > {r['limit']:g} — щели и вентилятор "
                        f"не помогут ни при какой площади и расходе.")
            elif r["self"][1] >= air_rise:
                msg += (f" Больший вклад — θ (радиатор): собственный перегрев "
                        f"{r['self'][1]:.1f} К против нагрева воздуха {air_rise:.1f} К; без "
                        f"радиатора спасает и воздух корпуса не горячее {air_need:.1f} °C "
                        f"(щели/вентилятор).")
            else:
                msg += (f" Упор — в воздух корпуса (щели/вентилятор): он нагрет на "
                        f"{air_rise:.1f} К, а собственный перегрев чипа {r['self'][1]:.1f} К; "
                        f"воздух нужен не горячее {air_need:.1f} °C.")
            if fan_advice:
                msg += " " + fan_advice[0].upper() + fan_advice[1:] + "."
        out.append(CheckResult(
            id=f"{name}.{r['name']}.температура", title=f"Температура {r['name']}",
            group="thermal", status=r["status"], message=msg, value=hi, unit="°C", op="<=",
            threshold=r["limit"], inputs=(name,), evidence=evidence,
            duration_ms=(time.perf_counter() - t0) * 1000))
    return out
