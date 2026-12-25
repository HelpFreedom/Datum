"""Эталон решателя воздуха: квадратная полость с нагретой стенкой.

Та же мысль, что у `fem/verify.py`: пока решатель не воспроизвёл задачу с
известным ответом, числам про корпус верить нельзя. Задача — классика
естественной конвекции (de Vahl Davis, 1983, «Natural convection of air in a
square cavity: a bench mark numerical solution»): квадрат, левая стенка
горячая, правая холодная, верх и низ теплоизолированы, воздух Pr = 0.71.
Ответ — среднее число Нуссельта на горячей стенке:

    Ra = 1e3 → 1.118,  Ra = 1e4 → 2.243,  Ra = 1e5 → 4.519.

Считается ТЕМ ЖЕ КОДОМ, что и корпус, в плоском режиме (ny = 1): никакой
отдельной «эталонной» ветки, которая могла бы быть верной при неверной
основной. Безразмерно: L = 1, ΔT = 1, α = 1, ν = Pr, gβ = Ra·Pr.

Почему допуск 5 %, а не доли процента: сетка грубая (24–48 ячеек на сторону),
и на Ra = 1e5 пограничный слой занимает пару ячеек. Это та же сетка, что
достанется корпусу (несколько ячеек на зазор), — значит, и погрешность
эталона честно переносится на корпус: «плюс-минус несколько процентов в
теплоотдаче на ЭТОЙ густоте сетки».
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from datum.flow.solver import Problem, solve

__all__ = ["REFERENCE", "CavityCase", "cavity", "verify_cavity"]

#: Нуссельт горячей стенки по de Vahl Davis (1983), таблица эталона.
REFERENCE = {1e3: 1.118, 1e4: 2.243, 1e5: 4.519}
#: Сетка по умолчанию: грубее — дольше не проверить на быстром тесте нечего,
#: мельче — минуты. На Ra = 1e5 пограничный слой тоньше, ему нужна густая.
DEFAULT_GRID = {1e3: 24, 1e4: 32, 1e5: 48}
TOLERANCE = 0.05


@dataclass
class CavityCase:
    ra: float
    grid: int
    nu: float
    reference: float
    error: float
    tolerance: float
    status: str
    steps: int
    seconds: float
    balance: float

    @property
    def ok(self) -> bool:
        return self.status == "converged" and abs(self.error) <= self.tolerance

    def line(self) -> str:
        mark = "ok" if self.ok else "ПРОВАЛ"
        return (f"  Ra={self.ra:.0e} сетка {self.grid}×{self.grid}: Nu={self.nu:.3f} "
                f"(эталон {self.reference:.3f}, ошибка {self.error:+.1%}, допуск "
                f"{self.tolerance:.0%}) — {self.status}, {self.steps} шагов, "
                f"{self.seconds:.1f} с  [{mark}]")


def cavity(ra: float, grid: int | None = None, *, pr: float = 0.71,
           time_limit: float = 300.0):
    """Посчитать полость и вернуть (Nu горячей стенки, Solution)."""
    n = int(grid or DEFAULT_GRID.get(ra, 32))
    h = 1.0 / n
    solid = np.zeros((n, 1, n), dtype=bool)
    # Старт с теплопроводного профиля: при малых Ra он почти ответ, и путь до
    # стационара короче в разы. Ответ от старта не зависит — только время.
    x = (np.arange(n) + 0.5) * h
    t0 = np.broadcast_to((1.0 - x)[:, None, None], (n, 1, n))
    p = Problem(solid=solid, h=h, k=np.ones(solid.shape), q=np.zeros(solid.shape),
                nu=pr, alpha=1.0, rho_c=1.0, gbeta=ra * pr, t_ref=0.5,
                bc={"x-": ("wall", 1.0), "x+": ("wall", 0.0),
                    "z-": ("insulated", 0.0), "z+": ("insulated", 0.0)},
                t_init=t0)
    sol = solve(p, tol=1e-5, balance_tol=1e-3, time_limit=time_limit)
    # Поток через горячую стенку внутрь, на единицу глубины (глубина — h).
    nu = -sol.heat["x-"] / h
    return nu, sol


def verify_cavity(cases: dict[float, int] | None = None, *,
                  tolerance: float = TOLERANCE) -> list[CavityCase]:
    """Прогнать эталоны; `cases` — {Ra: сетка}, по умолчанию Ra 1e3 и 1e4."""
    cases = cases or {1e3: DEFAULT_GRID[1e3], 1e4: DEFAULT_GRID[1e4]}
    out = []
    for ra, grid in cases.items():
        if ra not in REFERENCE:
            raise ValueError(f"эталона для Ra={ra:g} нет; есть {sorted(REFERENCE)}")
        nu, sol = cavity(ra, grid)
        ref = REFERENCE[ra]
        out.append(CavityCase(ra=ra, grid=int(grid), nu=nu, reference=ref,
                              error=(nu - ref) / ref, tolerance=tolerance,
                              status=sol.status, steps=sol.steps,
                              seconds=sol.seconds,
                              balance=sol.history[-1]["balance"] if sol.history else 1.0))
    return out
