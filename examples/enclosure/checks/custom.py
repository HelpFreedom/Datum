"""Проверки корпуса: зазоры каждого компонента, досягаемость вилки, стенки
стоек и колонн, съём крышки, нагрев воздуха — одной строкой из генератора."""

from datum.doc.project import check
from lib.case import case


@check("корпус.по_плате", title="Корпус по плате", group="enclosure")
def enclosure_checks(P):
    return case(P).checks(P, min_clear=0.5, thermal=P.T_AIR_MAX)
