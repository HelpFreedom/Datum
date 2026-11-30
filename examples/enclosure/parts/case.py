"""Корпус под плату: основание, крышка и сама плата (не печатается)."""

from datum.build import P, part
from lib.case import case


@part("корпус", color="#7f9cc0", print_up="+Z")
def base():
    return case(P).base()


# Крышка печатается вверх дном: губка и бобышки винтов смотрят вверх.
@part("крышка", color="#c0a77f", print_up="-Z")
def lid():
    return case(P).lid()


@part("плата", color="#2f7d4a", printed=False)
def pcb():
    return case(P).board_solid()
