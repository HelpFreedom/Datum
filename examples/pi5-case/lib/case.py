"""Корпус Raspberry Pi 5 из параметров — общий для деталей и проверок.

Плата — по механическому чертежу Raspberry Pi (RP-008347-DS-1): 85×56,
отверстия ⌀2.7 в 3.5 мм от левого и нижнего краёв с шагом 58×49. Разъёмы —
коробками по чертежу и паспортам; высоты и вылеты, которых на чертеже нет, —
параметрами `assumed` с вилкой (см. params/base.yaml).

Крышка без винтов (`lid_screws=None`), на губке — как у официального
корпуса. Винтам крышки нужны угловые колонны, а им — зазор плата↔стенка от
4.5 мм; при таком зазоре USB и Ethernet, выступающие за край платы на 3 мм,
утонули бы в стенке, и вилка USB-A не села бы до конца. Без колонн зазор
1 мм: лицо разъёмов — заподлицо с наружной гранью стенки.
"""

from datum.std.enclosure import Board, Component, Enclosure, Hole, Port, usb_c

W, D = 85.0, 56.0


def board(P) -> Board:
    """Плата: контур, четыре отверстия, разъёмы и чипы коробками."""
    from datum.geom.profile2d import rrect_poly

    hx = (P.HOLE_INSET, P.HOLE_INSET + P.HOLE_PITCH_X)
    hy = (P.HOLE_INSET, P.HOLE_INSET + P.HOLE_PITCH_Y)
    holes = [Hole(x, y, P.HOLE_D) for x in hx for y in hy]
    ov = P.RIGHT_OVERHANG
    eth_w, usb_w = P.ETH_W, P.USBA_W
    comps = [
        # Правый край (+X): Ethernet снизу, два стека USB-A — центры по чертежу.
        Component("ETH", W + ov - P.ETH_L, P.ETH_Y - eth_w / 2, W + ov, P.ETH_Y + eth_w / 2,
                  P.ETH_H),
        Component("USB1", W + ov - P.USBA_L, P.USB1_Y - usb_w / 2, W + ov, P.USB1_Y + usb_w / 2,
                  P.USBA_H),
        Component("USB2", W + ov - P.USBA_L, P.USB2_Y - usb_w / 2, W + ov, P.USB2_Y + usb_w / 2,
                  P.USBA_H),
        # Нижний край (−Y): питание USB-C и два micro-HDMI.
        Component("PWR", P.USBC_X - 4.47, 0, P.USBC_X + 4.47, 7.35, P.H_USBC),
        Component("HDMI0", P.HDMI0_X - P.HDMI_W / 2, 0, P.HDMI0_X + P.HDMI_W / 2, P.HDMI_L,
                  P.HDMI_H),
        Component("HDMI1", P.HDMI1_X - P.HDMI_W / 2, 0, P.HDMI1_X + P.HDMI_W / 2, P.HDMI_L,
                  P.HDMI_H),
        # Гребёнка GPIO 2×20 вдоль верхнего края.
        Component("GPIO", 7.0, 50.0, 58.0, 55.0, P.H_GPIO),
        # Чипы. Положение — по чертежу (SoC под крышкой-теплоотводом в центре).
        Component("SoC", 25.0, 14.0, 42.0, 31.0, P.H_SOC, watts=P.W_SOC,
                  theta=P.TH_SOC, t_max=P.T_SOC_MAX),
        Component("RP1", 52.0, 29.0, 64.5, 41.0, 1.2, watts=P.W_RP1),
        Component("RAM", 25.5, 34.0, 40.5, 44.0, 1.2, watts=P.W_REST),
        # Снизу: слот microSD у левого края.
        Component("SD", 0.0, P.SD_Y - 7.5, 15.0, P.SD_Y + 7.5, P.H_SD, side="bottom"),
    ]
    ports = [
        Port("Ethernet", "+X", P.ETH_Y, P.ETH_H / 2, eth_w, P.ETH_H, overhang=ov,
             plug=None, component="ETH"),
        Port("USB1", "+X", P.USB1_Y, P.USBA_H / 2, usb_w, P.USBA_H, overhang=ov,
             component="USB1"),
        Port("USB2", "+X", P.USB2_Y, P.USBA_H / 2, usb_w, P.USBA_H, overhang=ov,
             component="USB2"),
        usb_c("-Y", pos=P.USBC_X, name="питание USB-C", component="PWR"),
        Port("HDMI0", "-Y", P.HDMI0_X, P.HDMI_H / 2, P.HDMI_W, P.HDMI_H,
             plug=(P.HDMI_PLUG_W, P.HDMI_PLUG_H), plug_reach=P.HDMI_REACH, round=True,
             component="HDMI0"),
        Port("HDMI1", "-Y", P.HDMI1_X, P.HDMI_H / 2, P.HDMI_W, P.HDMI_H,
             plug=(P.HDMI_PLUG_W, P.HDMI_PLUG_H), plug_reach=P.HDMI_REACH, round=True,
             component="HDMI1"),
        # Карта microSD под платой: проём на её высоте, центр ниже верха платы.
        Port("microSD", "-X", P.SD_Y, -P.PCB_T - P.H_SD / 2, 13.0, P.H_SD + 0.6,
             component="SD"),
    ]
    return Board(rrect_poly(0, 0, W, D, P.PCB_R), thickness=P.PCB_T, holes=holes,
                 components=comps, ports=ports)


def case(P) -> Enclosure:
    enc = Enclosure(board(P), wall=P.WALL, floor=P.FLOOR, lid=P.LID, gap=P.GAP,
                    standoff=P.STANDOFF, top_clear=P.TOP_CLEAR, fit=P.FIT,
                    board_fix="insert", board_screw="M2.5", lid_screws=None,
                    port_clear=P.PORT_CLEAR)
    iw, idp, _ = enc.inner
    # Вход холодного воздуха — низко в стенке над GPIO (+Y), под платой;
    # выход — решётка в крышке над SoC. Разнос по высоте даёт тягу.
    enc.vents("+Y", (-iw / 2 + 8, enc.floor + 1.0, iw / 2 - 8, enc.z_board - 0.5))
    enc.vents("lid", (-30, -20, 20, 14))
    return enc
