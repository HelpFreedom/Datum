"""Проверки корпуса Pi 5 одной строкой: зазоры, вилки, стойки, крышка, тепло.

Тепло — с вентилятором из параметров: без него SoC под нагрузкой не
укладывается в порог троттлинга (см. NOTES.md), и отчёт сам называет
нужный расход.
"""

from datum.doc.project import check
from lib.case import case


@check("корпус.по_плате", title="Корпус Pi 5 по плате", group="enclosure")
def enclosure_checks(P):
    # Па в параметрах — единица напряжений, она хранится в МПа: проверке тепла
    # напор нужен в Па, поэтому × 1e6.
    fan = (dict(fan_flow=P.FAN_FLOW, fan_pressure=P.FAN_PRESSURE * 1e6)
           if P.FAN_FLOW > 0 else {})
    return case(P).checks(P, min_clear=0.5, thermal=P.T_AIR_MAX, **fan)
