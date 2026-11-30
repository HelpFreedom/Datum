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
    nu, sol = cavity(1e4, 16, time_limit=60)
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
