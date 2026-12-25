"""Нагрев воздуха в печатном корпусе: `checks.thermal.enclosure_thermal`.

Числа в тестах не волшебные: каждое выведено из той же формулы, что записана в
проверке, — тест ловит расхождение кода с формулой, а не с чьей-то памятью.
"""

from __future__ import annotations

import math

import pytest

from datum.checks.thermal import CP_AIR, G, KELVIN, P_ATM, R_AIR, enclosure_thermal
from datum.geom.booleans import diff
from datum.geom.prims import box

# Коробка 100×60×30 мм: площадь 2·(100·60 + 100·30 + 60·30) = 21 600 мм².
BOX_AREA = 2 * (100 * 60 + 100 * 30 + 60 * 30)


def _u(h_in: float, h_out: float, wall_mm: float = 2.0, k: float = 0.2) -> float:
    return 1.0 / (1.0 / h_in + wall_mm * 1e-3 / k + 1.0 / h_out)


def test_closed_box_is_exactly_p_over_ua():
    """Без щелей уравнение линейно: ΔT = P / (U·A) в обоих углах вилки."""
    r = enclosure_thermal(power=2.0, limit=200.0, area=BOX_AREA)
    corners = r.evidence[0].data["corners"]
    for corner, h in (("пессимистичный", 4.0), ("оптимистичный", 10.0)):
        expected = 2.0 / (_u(h, h) * BOX_AREA * 1e-6)
        assert corners[corner]["dt"] == pytest.approx(expected, rel=1e-6)
        assert corners[corner]["q_vents"] == 0.0
    assert r.value == pytest.approx(25.0 + 2.0 / (_u(4, 4) * BOX_AREA * 1e-6), rel=1e-6)


def test_petg_box_two_watts_is_tens_of_kelvin():
    """Здравый смысл: PETG-коробка 100×60×30, 2 Вт, без щелей.

    U = 1/(1/4 + 0.002/0.2 + 1/4) = 1/0.51 ≈ 1.96 и 1/(0.1 + 0.01 + 0.1) ≈ 4.76
    Вт/(м²·К), A = 0.0216 м² → ΔT = 2/(U·A) ≈ 47.2 и 19.4 К. Порядок десятков
    кельвинов — то, что и видно на столе у закрытой коробки с регулятором.
    """
    r = enclosure_thermal(power=2.0, limit=200.0, area=BOX_AREA, conductivity=0.2)
    c = r.evidence[0].data["corners"]
    assert c["пессимистичный"]["dt"] == pytest.approx(2.0 / (0.0216 / 0.51), rel=1e-6)
    assert c["оптимистичный"]["dt"] == pytest.approx(2.0 / (0.0216 / 0.21), rel=1e-6)
    assert 15 < c["оптимистичный"]["dt"] < c["пессимистичный"]["dt"] < 50
    # Стенка — 0.01 из 0.51 сопротивления: о пластике сообщение говорит прямо.
    assert "менять пластик" in r.message


def test_vent_balance_matches_the_formula():
    """В найденном ΔT баланс сходится: P = U·A·ΔT + ρ·c_p·V̇·ΔT."""
    vent, height = 400.0, 25.0
    r = enclosure_thermal(power=2.0, limit=200.0, area=BOX_AREA,
                          vent_area=vent, vent_height=height)
    c = r.evidence[0].data["corners"]["пессимистичный"]
    dt, t_in = c["dt"], 25.0 + c["dt"]
    a_eff = (vent / 2 * 1e-6) / math.sqrt(2)
    flow = 0.6 * a_eff * math.sqrt(2 * G * height * 1e-3 * dt / (t_in + KELVIN))
    q_v = P_ATM / (R_AIR * (t_in + KELVIN)) * CP_AIR * flow * dt
    q_w = _u(4, 4) * BOX_AREA * 1e-6 * dt
    assert q_v == pytest.approx(c["q_vents"], rel=1e-9)
    assert q_w + q_v == pytest.approx(2.0, rel=1e-6)


def test_more_vents_lower_temperature_monotonically():
    temps = [enclosure_thermal(power=3.0, limit=200.0, area=BOX_AREA,
                               vent_area=a, vent_height=25.0 if a else 0.0).value
             for a in (0.0, 50.0, 200.0, 800.0, 3200.0)]
    assert all(b < a for a, b in zip(temps, temps[1:])), temps
    heights = [enclosure_thermal(power=3.0, limit=200.0, area=BOX_AREA,
                                 vent_area=400.0, vent_height=h).value
               for h in (5.0, 20.0, 80.0)]
    assert all(b < a for a, b in zip(heights, heights[1:])), heights


def test_zero_power_is_ambient():
    r = enclosure_thermal(power=0.0, limit=40.0, area=BOX_AREA, ambient=31.0,
                          vent_area=100.0, vent_height=20.0)
    assert r.value == pytest.approx(31.0)
    assert r.status == "pass"


def test_verdict_over_the_whole_range():
    t_hi = 25.0 + 2.0 / (_u(4, 4) * BOX_AREA * 1e-6)    # ≈ 72.2
    t_lo = 25.0 + 2.0 / (_u(10, 10) * BOX_AREA * 1e-6)  # ≈ 44.4
    ok = enclosure_thermal(power=2.0, limit=t_hi + 1, area=BOX_AREA)
    assert ok.status == "pass" and ok.margin > 0
    bad = enclosure_thermal(power=2.0, limit=t_lo - 1, area=BOX_AREA)
    assert bad.status == "fail" and bad.margin < 0 and "ПЕРЕГРЕВ" in bad.message
    mid = enclosure_thermal(power=2.0, limit=0.5 * (t_lo + t_hi), area=BOX_AREA)
    assert mid.status == "warn" and "вердикта нет" in mid.message
    assert (mid.op, mid.unit, mid.threshold) == ("<=", "°C", 0.5 * (t_lo + t_hi))
    assert mid.value == pytest.approx(t_hi)


def test_message_names_the_dominant_path():
    walls = enclosure_thermal(power=2.0, limit=30.0, area=BOX_AREA,
                              vent_area=20.0, vent_height=10.0)
    assert "работают стенки" in walls.message and "щели — низкие" in walls.message
    vents = enclosure_thermal(power=10.0, limit=30.0, area=BOX_AREA,
                              vent_area=5000.0, vent_height=80.0)
    assert "работают щели" in vents.message and "√H" in vents.message


def test_area_from_part_is_the_outer_hull():
    """Полая коробка: площадь тела включает внутренние стенки, оболочка — нет."""
    shell = diff(box(0, 100, 0, 60, 0, 30), [box(2, 98, 2, 58, 2, 28)])
    r = enclosure_thermal(power=2.0, limit=200.0, part=shell)
    assert r.evidence[0].data["area_mm2"] == pytest.approx(BOX_AREA, rel=1e-6)
    by_area = enclosure_thermal(power=2.0, limit=200.0, area=BOX_AREA)
    assert r.value == pytest.approx(by_area.value, rel=1e-6)
    assert "по оболочке детали" in r.message
    # Список тел — составной корпус: крышка и дно вместе дают ту же коробку.
    halves = [box(0, 100, 0, 60, 0, 15), box(0, 100, 0, 60, 15, 30)]
    assert (enclosure_thermal(power=2.0, limit=200.0, part=halves)
            .evidence[0].data["area_mm2"] == pytest.approx(BOX_AREA, rel=1e-6))


@pytest.mark.parametrize("kwargs, words", [
    ({}, "площадь корпуса неизвестна"),
    ({"area": BOX_AREA, "power": -1.0}, "мощность"),
    ({"area": 0.0}, "площадь корпуса 0"),
    ({"area": BOX_AREA, "vent_area": 100.0}, "без разноса по высоте"),
    ({"area": BOX_AREA, "vent_area": -1.0, "vent_height": 10.0}, "отрицательными"),
    ({"area": BOX_AREA, "wall": 0.0}, "толщина стенки"),
    ({"area": BOX_AREA, "conductivity": 0.0}, "теплопроводность"),
    ({"area": BOX_AREA, "discharge": 1.5}, "коэффициент расхода"),
    ({"area": BOX_AREA, "h_out": (10.0, 4.0)}, "h_out"),
    ({"area": BOX_AREA, "h_in": (0.0, 4.0)}, "h_in"),
])
def test_bad_input_is_refused_with_a_reason(kwargs, words):
    args = {"power": 2.0, "limit": 60.0, **kwargs}
    with pytest.raises(ValueError, match=words):
        enclosure_thermal(**args)


def test_catalogue_entry_takes_part_as_a_solid():
    from datum.checks.library import LIBRARY

    entry = LIBRARY["enclosure_thermal"]
    assert entry.solid_args == ("part",) and entry.group == "thermal"
