"""Решатель воздуха: эталон де Валь Дэвиса и физический смысл на корпусе.

Эталоны быстрые (секунды): плоский режим того же кода на сетках 24–48.
"""

import numpy as np
import pytest

from datum.flow.solver import FlowError, Problem, air_properties, solve
from datum.flow.verify import REFERENCE, cavity, verify_cavity


@pytest.mark.parametrize("ra,grid", [(1e3, 24), (1e4, 32), (1e5, 48)])
def test_de_vahl_davis_nusselt(ra, grid):
    """Нуссельт горячей стенки в пределах 5 % от эталона, и поле сошлось."""
    nu, sol = cavity(ra, grid)
    assert sol.converged, sol.notes
    assert abs(nu - REFERENCE[ra]) / REFERENCE[ra] < 0.05, nu


def test_verify_report_has_errors():
    cases = verify_cavity({1e3: 16})
    assert len(cases) == 1 and cases[0].status == "converged"
    assert "эталон 1.118" in cases[0].line()


def test_conduction_only_without_gravity():
    """Без тяжести поле — чистая теплопроводность: Nu = 1 с точностью схемы."""
    n = 12
    p = Problem(solid=np.zeros((n, 1, n), bool), h=1 / n, k=np.ones((n, 1, n)),
                q=np.zeros((n, 1, n)), nu=0.71, alpha=1.0, rho_c=1.0, gbeta=0.0,
                t_ref=0.5, bc={"x-": ("wall", 1.0), "x+": ("wall", 0.0)}, t_init=0.5)
    sol = solve(p, tol=1e-6, balance_tol=1e-4)
    assert sol.converged
    assert abs(-sol.heat["x-"] * n - 1.0) < 1e-3
    assert np.abs(sol.centre_velocity()).max() < 1e-9


def test_open_side_face_is_refused():
    with pytest.raises(FlowError, match="верхняя"):
        Problem(solid=np.zeros((4, 4, 4), bool), h=1, k=np.ones((4, 4, 4)),
                q=np.zeros((4, 4, 4)), nu=1, alpha=1, rho_c=1, gbeta=1, t_ref=0,
                bc={"x-": ("open", 0.0)})


def test_unconverged_field_is_flagged():
    """Обрезанный по шагам расчёт не выдаётся за ответ."""
    p = Problem(solid=np.zeros((16, 1, 16), bool), h=1 / 16, k=np.ones((16, 1, 16)),
                q=np.zeros((16, 1, 16)), nu=0.71, alpha=1.0, rho_c=1.0, gbeta=1e4 * 0.71,
                t_ref=0.5, bc={"x-": ("wall", 1.0), "x+": ("wall", 0.0)}, t_init=0.5)
    short = solve(p, max_steps=100)
    assert short.status == "unconverged" and not short.converged
    assert any("не сошлось" in n or "предел шагов" in n for n in short.notes)


def test_air_properties_at_room_temperature():
    air = air_properties(25.0)
    assert 1.5e-5 < air["nu"] < 1.6e-5          # таблица: 1.56e-5 м²/с
    assert 0.0255 < air["k"] < 0.0265            # таблица: 0.0261 Вт/(м·К)
    assert 0.70 < air["nu"] / air["alpha"] < 0.73


def test_closed_box_agrees_with_lumped_model_in_order():
    """Закрытая коробка с нагревателем: средний воздух внутри — в пределах
    порядка от сосредоточенной модели `enclosure_thermal`.

    Совпадения до градуса здесь не ждут и не должны: у сосредоточенной модели
    наружная отдача — вилка h 4…10 Вт/(м²·К), у поля — слой воздуха `margin`
    до стенок «комнаты» и никакого излучения (теплее). Проверяется, что поле не
    врёт в разы: перегрев в пределах [0.5·оптимистичного, 2·пессимистичного].
    """
    from datum.checks.thermal import enclosure_thermal
    from datum.flow.enclosure import Body, Source, airflow
    from datum.geom.booleans import diff
    from datum.geom.prims import box

    a, wall = 30.0, 3.0
    shell = diff(box(-a / 2, a / 2, -a / 2, a / 2, 0, a),
                 [box(-a / 2 + wall, a / 2 - wall, -a / 2 + wall, a / 2 - wall, wall, a - wall)])
    res = airflow([Body("коробка", shell, 0.2)],
                  [Source("нагреватель", 0.3, box=(-4.5, -4.5, wall, 4.5, 4.5, wall + 3))],
                  ambient=25.0, step=3.0, margin=9.0, top_margin=12.0,
                  inside=(-a / 2 + wall, -a / 2 + wall, wall, a / 2 - wall, a / 2 - wall, a - wall),
                  time_limit=240)
    assert res.usable, res.report()
    rise = res.stats["t_air_mean"] - 25.0
    area = 6 * a * a
    pess = enclosure_thermal(power=0.3, limit=200, area=area, wall=wall, h_out=(4.0, 4.0))
    opt = enclosure_thermal(power=0.3, limit=200, area=area, wall=wall, h_out=(10.0, 10.0))
    lo, hi = opt.value - 25.0, pess.value - 25.0
    assert 0.5 * lo <= rise <= 2 * hi, (rise, lo, hi)
    assert res.stats["heat"]["balance"] < 0.05


def test_board_k_counts_copper_along_the_board():
    """Два слоя по 35 мкм на 1.6 мм ≈ 17 Вт/(м·К); без меди — стеклотекстолит."""
    from datum.flow.enclosure import K_FR4, board_k

    assert 16.5 < board_k(1.6, 2, 35) < 17.5
    assert 33 < board_k(1.6, 4, 35) < 35
    assert board_k(1.6, 0) == pytest.approx(K_FR4)
    with pytest.raises(FlowError):
        board_k(0.05, 2, 35)


def test_thin_sheet_keeps_conductance_along_itself():
    """Лист 1.6 мм в слое ячеек 2 мм: k·толщина вдоль листа — настоящая."""
    from datum.flow.enclosure import Body, _cell_k, _sheet_mask
    from datum.geom.prims import box

    sheet = box(0, 20, 0, 20, 0.3, 1.9)          # центры ячеек при шаге 2 — на z=1
    m = _sheet_mask(sheet, (0.0, 0.0, -2.0), 2.0, (10, 10, 3))
    assert m[:, :, 1].all() and not m[:, :, (0, 2)].any()
    b = Body("плата", sheet, 17.0, thickness=1.6)
    assert _cell_k(b, m, 2.0) * 2.0 == pytest.approx(17.0 * 1.6)
    assert _cell_k(Body("стенка", sheet, 0.2), m, 2.0) == 0.2


def test_sheet_missing_every_cell_centre_still_lands_in_the_grid():
    from datum.flow.enclosure import _mask_of, _sheet_mask
    from datum.geom.prims import box

    sheet = box(0, 20, 0, 20, 0.2, 0.9)          # между центрами z=-1 и z=1
    grid = ((0.0, 0.0, -2.0), 2.0, (10, 10, 2))
    assert not _mask_of(sheet, *grid).any()
    assert _sheet_mask(sheet, *grid)[:, :, 1].all()


def test_solid_relax_gives_steady_conduction_between_known_air():
    """Брусок тела между двумя ячейками воздуха 0 и 10 °C: линейный профиль."""
    from datum.flow.solver import _Grid, _SolidRelax

    n = 8
    solid = np.zeros((n, 1, 1), bool)
    solid[1:-1] = True
    k = np.where(solid, 5.0, 0.026)
    air = air_properties(25.0)
    p = Problem(solid=solid, h=1e-3, k=k, q=np.zeros(solid.shape), nu=air["nu"],
                alpha=air["alpha"], rho_c=air["rho_c"], gbeta=0.0, t_ref=0.0,
                bc={f: ("insulated", 0.0) for f in ("x-", "x+", "y-", "y+", "z-", "z+")},
                t_init=0.0)
    T = np.zeros(solid.shape)
    T[-1] = 10.0
    out = _SolidRelax(_Grid(p))(T)[:, 0, 0]
    inner = out[1:-1]
    assert np.all(np.diff(inner) > 0)                     # монотонно от холодного к горячему
    assert np.allclose(np.diff(inner), np.diff(inner)[0])  # линейно внутри бруска
    assert out[0] == 0.0 and out[-1] == 10.0              # воздух не тронут


def test_solid_relax_does_not_change_the_answer():
    """Замена тел установившимися ускоряет, но стационар тот же."""
    from datum.flow.enclosure import Body, Source, airflow
    from datum.geom.booleans import diff
    from datum.geom.prims import box

    a, wall = 24.0, 3.0
    shell = diff(box(-a / 2, a / 2, -a / 2, a / 2, 0, a),
                 [box(-a / 2 + wall, a / 2 - wall, -a / 2 + wall, a / 2 - wall, wall, a - wall)])
    plate = box(-6, 6, -6, 6, wall, wall + 3)
    runs = {}
    import datum.flow.enclosure as fe
    from datum.flow import solver

    real = solver.solve
    for every in (0, 10):
        fe.solve = lambda prob, every=every, **kw: real(prob, relax_every=every, **kw)
        try:
            res = airflow([Body("коробка", shell, 0.2), Body("пластина", plate, 20.0)],
                          [Source("нагреватель", 0.2, box=(-2, -2, wall + 3, 2, 2, wall + 6))],
                          ambient=25.0, step=3.0, margin=9.0, top_margin=12.0, time_limit=240)
        finally:
            fe.solve = real
        assert res.usable, res.report()
        runs[every] = res
    slow, fast = runs[0].stats, runs[10].stats
    assert fast["t_air_mean"] == pytest.approx(slow["t_air_mean"], abs=0.05 * (slow["t_air_mean"] - 25))
    assert runs[10].solution.steps <= runs[0].solution.steps
