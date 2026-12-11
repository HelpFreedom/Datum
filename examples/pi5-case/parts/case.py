"""Корпус Raspberry Pi 5: основание, крышка и сама плата (не печатается)."""

from datum.build import P, part
from lib.case import case


@part("корпус", color="#c04a5a", print_up="+Z")
def base():
    return case(P).base()


# Крышка печатается вверх дном: губка смотрит вверх, поддержки не нужны.
@part("крышка", color="#e8e8e8", print_up="-Z")
def lid():
    return case(P).lid()


@part("плата", color="#2f7d4a", printed=False)
def pcb():
    return case(P).board_solid()
