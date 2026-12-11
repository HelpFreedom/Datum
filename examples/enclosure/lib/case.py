"""Корпус из параметров — общий для деталей и проектных проверок.

Функции принимают `P` явно: детали передают фасад сборки, проверки — свой
прокси параметров, и обе стороны строят один и тот же корпус.
"""

from datum.std.enclosure import Board, Component, Enclosure, usb_c


def board(P) -> Board:
    """Плата: контур, отверстия, компоненты коробками, порт USB-C."""
    return Board.rect(
        P.PCB_W, P.PCB_D, thickness=P.PCB_T, corner_r=P.PCB_R,
        hole_d=P.HOLE_D, hole_inset=P.HOLE_INSET,
        components=[
            Component("J1", -P.USB_OVERHANG, P.USB_POS - 4.7, 7.3, P.USB_POS + 4.7, P.H_J1),
            Component("U1", 28, 18, 38, 28, P.H_U1, watts=P.W_U1,
                      theta=P.TH_U1, t_max=P.T_U1_MAX),
            Component("L1", 46, 30, 52, 36, P.H_L1),
            Component("C1", 20, 8, 22, 9.3, P.H_C1, side="bottom"),
        ],
        ports=[usb_c("-X", pos=P.USB_POS, overhang=P.USB_OVERHANG, component="J1")])


def case(P) -> Enclosure:
    enc = Enclosure(board(P), wall=P.WALL, floor=P.FLOOR, lid=P.LID, gap=P.GAP,
                    standoff=P.STANDOFF, top_clear=P.TOP_CLEAR, fit=P.FIT,
                    board_fix="insert", board_screw="M3",
                    lid_screws="below", lid_screw="M2.5")
    return enc.vents("lid")
