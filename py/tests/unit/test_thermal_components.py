"""Вентилятор и температура чипов: `checks.thermal.component_temperature`.

Числа выведены из тех же формул, что записаны в проверке: рабочая точка —
корень квадратного уравнения «прямая кривая вентилятора = k·V̇²», нагрев с
вентилятором — линейный баланс P = (U·A + ρ·c_p·V̇)·ΔT, чип — воздух + P·θ.
"""

from __future__ import annotations

import math

import pytest

from datum.checks.thermal import (CFM_TO_M3H, CP_AIR, KELVIN, P_ATM, R_AIR,
                                  component_temperature, enclosure_thermal)
from datum.std.enclosure import Board, Component, Enclosure, EnclosureError

BOX_AREA = 2 * (100 * 60 + 100 * 30 + 60 * 30)       # 21 600 мм², коробка 100×60×30


def _u(h: float, wall_mm: float = 2.0, k: float = 0.2) -> float:
    return 1.0 / (2.0 / h + wall_mm * 1e-3 / k)


def _rho(t_c: float) -> float:
    return P_ATM / (R_AIR * (t_c + KELVIN))


def test_cfm_conversion_is_cubic_feet_per_minute():
    assert CFM_TO_M3H == pytest.approx(0.3048 ** 3 * 60, rel=1e-3)


def test_fan_operating_point_matches_hand_calc():
    """Щели 400 мм² (по 200 на вход и выход), вентилятор 5.1 м³/ч / 20 Па.

    A_eff = 200e-6/√2, k = ρ/(2·(C_d·A_eff)²); p·(1 − V/V₀) = k·V².
    """
    a_eff = 200e-6 / math.sqrt(2)
    k = _rho(25) / (2 * (0.6 * a_eff) ** 2)
    v0, p0 = 5.1 / 3600, 20.0
    b = p0 / v0
    v = (-b + math.sqrt(b * b + 4 * k * p0)) / (2 * k)
    r = enclosure_thermal(power=3, limit=60, area=BOX_AREA, vent_area=400,
                          vent_height=20, fan_flow=5.1, fan_pressure=20)
    data = r.evidence[0].data
    assert data["fan_operating_m3h"] == pytest.approx(v * 3600, rel=1e-9)
    assert data["fan_operating_m3h"] < 0.3 * 5.1          # ≈ 1.5 м³/ч из 5.1
    assert "щели душат вентилятор" in r.message and "Тяга при вентиляторе не считается" in r.message
    # Тепловой баланс с вентилятором линеен: ΔT = P/(U·A + ρ·c_p·V̇), тяги нет.
    pess = data["corners"]["пессимистичный"]
    expected = 3.0 / (_u(4) * BOX_AREA * 1e-6 + _rho(25) * CP_AIR * v)
    assert pess["dt"] == pytest.approx(expected, rel=1e-6)
    assert pess["q_vents"] == 0.0


def test_fan_without_pressure_takes_free_flow_and_says_so():
    r = enclosure_thermal(power=3, limit=60, area=BOX_AREA, vent_area=400,
                          vent_height=20, fan_flow=5.1)
    assert r.evidence[0].data["fan_operating_m3h"] == 5.1
    assert "ВЕРХНЯЯ оценка" in r.message


def test_more_fan_is_cooler_and_any_fan_beats_closed_box():
    temps = [enclosure_thermal(power=3, limit=60, area=BOX_AREA, vent_area=400,
                               vent_height=20, fan_flow=q, fan_pressure=30).value
             for q in (2, 5, 10, 20)]
    assert temps == sorted(temps, reverse=True) and len(set(temps)) == 4
    closed = enclosure_thermal(power=3, limit=60, area=BOX_AREA).value
    assert temps[0] < closed


def test_fan_without_vents_is_refused():
    with pytest.raises(ValueError, match="по кругу"):
        enclosure_thermal(power=3, limit=60, area=BOX_AREA, fan_flow=5)


def test_fan_does_not_need_vent_height():
    """Щели только в крышке: без вентилятора — отказ, с вентилятором — считается."""
    with pytest.raises(ValueError, match="разноса по высоте"):
        enclosure_thermal(power=3, limit=60, area=BOX_AREA, vent_area=400)
    r = enclosure_thermal(power=3, limit=60, area=BOX_AREA, vent_area=400, fan_flow=5)
    assert r.status == "pass"


def test_chip_is_air_plus_p_theta():
    kw = dict(area=BOX_AREA, vent_area=400, vent_height=20)
    air = enclosure_thermal(power=1.0, limit=200, **kw)
    res = component_temperature(components=[{"name": "U1", "watts": 1.0, "theta": 30,
                                             "limit": 200}], **kw)
    assert [r.id for r in res] == ["корпус.воздух", "корпус.U1.температура"]
    assert res[0].value == pytest.approx(air.value, rel=1e-9)
    assert res[1].value == pytest.approx(air.value + 1.0 * 30, rel=1e-9)
    assert res[1].status == "pass"


def test_power_ranges_reach_air_and_chip():
    """watts [1, 2] у чипа и [0, 1] прочего: воздух по 1…3 Вт, чип + P·θ по краям."""
    kw = dict(area=BOX_AREA, vent_area=400, vent_height=20)
    res = component_temperature(components=[{"name": "U1", "watts": [1, 2],
                                             "theta": [20, 30], "limit": 300}],
                                power=[0, 1], **kw)
    hot = enclosure_thermal(power=3.0, limit=300, **kw)
    cold = enclosure_thermal(power=1.0, limit=300, **kw)
    t_cold = cold.evidence[0].data["corners"]["оптимистичный"]["t"]
    data = res[0].evidence[0].data
    assert data["power_w"] == [1.0, 3.0]
    assert data["air_c"] == pytest.approx([t_cold, hot.value], rel=1e-9)
    assert data["components"][0]["t"] == pytest.approx((t_cold + 1 * 20, hot.value + 2 * 30))


def _hot_case(**extra):
    # Воздух закрытой коробки при 2.5 Вт — около 84 °C; чипу с пределом 70 не хватает воздуха.
    return component_temperature(
        components=[{"name": "U1", "watts": [1.5, 2.0], "theta": [8, 10], "limit": 70},
                    {"name": "U2", "watts": 0.5, "theta": 20, "limit": 90}],
        area=BOX_AREA, vent_area=400, vent_height=20, **extra)


def test_min_fan_passes_and_slightly_less_fails():
    res = _hot_case()
    assert any(r.status != "pass" for r in res[1:])
    q = res[0].evidence[0].data["min_fan_flow_m3h"]
    assert 0 < q < math.inf
    assert "вентилятор нужен" in res[0].message.lower() and "Па напора" in res[0].message
    enough = _hot_case(fan_flow=q * 1.01)
    assert all(r.status == "pass" for r in enough)
    short = _hot_case(fan_flow=q * 0.99)
    assert short[1].status != "pass"
    assert enough[0].evidence[0].data["min_fan_flow_m3h"] is None   # вентилятор дан — не советуем


def test_radiator_needed_when_theta_alone_overheats():
    """25 + 3·25 = 100 °C > 80 даже при воздухе = окружающему: вентилятор бессилен."""
    res = component_temperature(components=[{"name": "SoC", "watts": 3, "theta": 25,
                                             "limit": 80}],
                                area=BOX_AREA, vent_area=400, vent_height=20)
    assert res[1].status == "fail"
    assert res[0].evidence[0].data["min_fan_flow_m3h"] == math.inf
    assert "вентилятор не поможет — нужен радиатор" in res[0].message.lower()
    assert "упирается в θ (радиатор)" in res[1].message


def test_air_bound_chip_points_at_vents_or_fan():
    res = _hot_case()
    assert "в воздух корпуса (щели/вентилятор)" in res[1].message


def test_component_needs_theta_and_limit():
    with pytest.raises(ValueError, match="theta"):
        component_temperature(components=[{"name": "U1", "watts": 1, "limit": 80}],
                              area=BOX_AREA)


# ------------------------------------------------------------ корпус-генератор
def _enc(**comp):
    b = Board.rect(70, 50, corner_r=3, components=[Component("U1", 20, 15, 35, 30, height=2.0, **comp),
                                       Component("L1", 40, 15, 46, 21, height=3.0,
                                                 watts=(0.1, 0.3))])
    return Enclosure(b, gap=5.0, top_clear=4.0, lid_screw="M2.5")


def test_enclosure_uses_chip_check_when_theta_given():
    res = _enc(watts=(0.5, 1.0), theta=(30, 40), t_max=85).thermal()
    assert [r.id for r in res] == ["корпус.воздух", "корпус.U1.температура"]
    assert res[0].evidence[0].data["power_w"] == pytest.approx([0.6, 1.3])


def test_enclosure_lid_vents_count_with_fan():
    e = _enc(watts=1.0, theta=30, t_max=85).vents("lid")
    passive = e.thermal()
    assert "одной высоте" in passive[0].message
    fan = e.thermal(fan_flow=5, fan_pressure=20)
    assert fan[0].evidence[0].data["vent_area_mm2"] == pytest.approx(e.vent_area_mm2)
    assert fan[1].value < passive[1].value


def test_enclosure_theta_without_t_max_is_refused():
    with pytest.raises(EnclosureError, match="вместе"):
        _enc(watts=1.0, theta=30)
