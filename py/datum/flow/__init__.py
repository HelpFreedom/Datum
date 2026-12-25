"""Воздух в корпусе: естественная конвекция на регулярной сетке.

`solver` — сам решатель (конечные объёмы, Буссинеск, стационар псевдовременем),
`verify` — эталон де Валь Дэвиса, без которого полю верить нельзя,
`enclosure` — от тел Datum к сетке и обратно к числам и картинкам.
"""

from datum.flow.solver import FlowError, Problem, Solution, air_properties, solve

__all__ = ["FlowError", "Problem", "Solution", "air_properties", "solve",
           "airflow", "enclosure_airflow", "verify_cavity"]


def __getattr__(name):
    # Обёртки тянут геометрию (manifold, shapely) — грузим их по требованию,
    # чтобы эталон решателя не зависел от ядра.
    if name in ("airflow", "enclosure_airflow"):
        from datum.flow import enclosure
        return getattr(enclosure, name)
    if name == "verify_cavity":
        from datum.flow.verify import verify_cavity
        return verify_cavity
    raise AttributeError(name)
