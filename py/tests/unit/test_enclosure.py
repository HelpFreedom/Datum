"""Корпус под плату (`datum.std.enclosure`): размеры, стойки, проёмы, KiCad, проверки.

Размеры корпуса проверяются от параметров, а не от снимка: полость = плата +
2·gap, шов крышки = дно + стойка + плата + самый высокий компонент + зазор.
Плата из KiCad — по рукописному файлу `fixtures/kicad/enclosure_demo.kicad_pcb`:
скруглённый угол дугой, четыре отверстия, USB-C на краю под 90°, микросхема
под 90°, конденсатор снизу, светодиод без контура CrtYd.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from datum.geom.measure import bbox, inter_vol, section_xy, vol
from datum.geom.xform import move
from datum.std.enclosure import (CLEARANCE, INSERT, MIN_WALL, Board, Component,
                                 Enclosure, EnclosureError, Hole, fastener, usb_c)
from datum.std._kicad import arc_points, parse_sexpr

PCB = Path(__file__).resolve().parents[1] / "fixtures" / "kicad" / "enclosure_demo.kicad_pcb"
HEIGHTS = {"J1": 3.26, "U1": 1.75, "U2": 1.6, "C1": 1.0, "D1": 0.8}


def _board(**kw) -> Board:
    return Board.rect(70, 50, corner_r=3, hole_d=3.2, hole_inset=3.5,
                      components=[Component("U1", 20, 15, 35, 30, height=2.0, watts=0.5),
                                  Component("J1", -0.6, 20.5, 7.0, 29.5, height=3.26)],
                      ports=[usb_c("-X", pos=25, overhang=0.6, component="J1")], **kw)


def _enc(**kw) -> Enclosure:
    args = dict(gap=5.0, top_clear=4.0, lid_screw="M2.5")
    args.update(kw)
    return Enclosure(_board(), **args)


def _bodies(s) -> int:
    return len(s.manifold.decompose())


# ------------------------------------------------------------ размеры
def test_dimensions_follow_the_parameters():
    e = _enc()
    iw, idp, ih = e.inner
    assert (iw, idp) == (70 + 2 * 5.0, 50 + 2 * 5.0)
    assert e.outer[:2] == (iw + 4.0, idp + 4.0)
    assert e.z_board == pytest.approx(2.0 + 5.0)
    assert e.z_lid == pytest.approx(7.0 + 1.6 + 3.26 + 4.0)
    (x0, y0, z0), (x1, y1, z1) = bbox(e.base())
    assert (x0, x1, y0, y1, z0) == pytest.approx((-42, 42, -32, 32, 0))
    assert z1 == pytest.approx(e.z_lid)
    (_, _, lz0), (_, _, lz1) = bbox(e.lid())
    assert lz1 == pytest.approx(e.z_lid + 2.0)
    assert lz0 == pytest.approx(e.z_lid - e.lid_boss_h)


def test_parts_are_single_bodies():
    e = _enc()
    e.vents("lid").vents("+X")
    assert _bodies(e.base()) == 1
    assert _bodies(e.lid()) == 1
    assert e.vent_area_mm2 > 0 and e.vent_height > 0


def test_standoffs_stand_on_the_board_holes():
    """Сечение чуть ниже платы: стойка с отверстием под вставку на каждом отверстии."""
    e = _enc()
    ox, oy = e.origin
    cut = section_xy(e.base(), e.z_board - 1.0)
    from shapely.geometry import Point

    d_in, _ = INSERT["M3"]
    for h in e.board.holes:
        x, y = ox + h.x, oy + h.y
        assert not cut.contains(Point(x, y)), "в центре стойки — отверстие под вставку"
        ring = Point(x, y).buffer(d_in / 2 + MIN_WALL * 0.9).difference(
            Point(x, y).buffer(d_in / 2 + 0.1))
        assert cut.intersection(ring).area == pytest.approx(ring.area, rel=0.02)
    # и между стойками у дна пусто
    assert not cut.contains(Point(0, 0))


def test_port_cutout_position_and_size():
    e = _enc()
    c = e.cuts[0]
    assert c.for_plug, e.summary()
    assert (c.w, c.h) == pytest.approx((12.35 + 0.6, 6.5 + 0.6))
    assert c.u == pytest.approx(e.origin[1] + 25)
    assert c.z == pytest.approx(e.z_top + 3.26 / 2)
    from datum.geom.measure import section_yz

    wall_x = -e.outer[0] / 2 + e.wall / 2
    wall = section_yz(e.base(), wall_x)
    from shapely.geometry import Point

    assert not wall.contains(Point(c.u, c.z)), "в стенке -X проём"
    assert wall.contains(Point(c.u + c.w / 2 + 1.0, c.z)), "рядом с проёмом стенка цела"
    assert wall.contains(Point(c.u, c.z + c.h / 2 + 0.6))


def test_plug_that_breaks_the_seam_falls_back_to_receptacle_and_fails_reach():
    e = _enc(top_clear=3.0)
    c = e.cuts[0]
    assert not c.for_plug
    assert (c.w, c.h) == pytest.approx((8.94 + 0.6, 3.26 + 0.6))
    assert "под гнездо" in e.summary()
    reach = {r.id: r for r in e.check_ports()}["корпус.порт.USB-C"]
    # утоплено на стенку 2 + зазор 5 − вылет 0.6 = 6.4 ≤ 6.65 — дотягивается
    assert reach.status == "pass" and reach.value == pytest.approx(6.4)
    far = _enc(top_clear=3.0, gap=6.0)
    assert {r.id: r for r in far.check_ports()}["корпус.порт.USB-C"].status == "fail"


# ------------------------------------------------------------ проверки
def test_checks_pass_on_a_good_design():
    e = _enc()
    bad = [r for r in e.checks() if not r.ok]
    assert not bad, [r.message for r in bad]
    names = {r.message.split(":")[0] for r in e.check_clearance()}
    assert {"U1 ↔ основание", "U1 ↔ крышка", "J1 ↔ крышка"} <= names


def test_squeezed_design_fails_with_named_component():
    b = Board.rect(70, 50, corner_r=3, hole_d=3.2, hole_inset=3.5,
                   components=[Component("U1", 20, 15, 35, 30, height=2.0),
                               Component("L1", 0.5, 20, 8, 30, height=1.5)])
    assert all(r.ok for r in Enclosure(b, gap=5.0, lid_screw="M2.5").check_clearance())
    # крышка на 0.3 мм над U1, губка крышки над краем платы — у L1
    e = Enclosure(b, gap=0.6, top_clear=0.3, lid_screws=None)
    bad = {r.message.split(":")[0]: r for r in e.check_clearance(min_mm=0.5) if not r.ok}
    assert set(bad) == {"U1 ↔ крышка", "L1 ↔ крышка"}      # L1 — под губкой
    assert bad["U1 ↔ крышка"].value == pytest.approx(0.3, abs=0.01)


def test_lid_lifts_straight_up():
    e = _enc()
    assert e.check_lift()[0].status == "pass"
    lid = e.lid()
    for dz in (1, 10, 50):
        assert inter_vol(move(lid, dz=dz), e.base()) < 0.05
    assert inter_vol(e.lid(), e.board_solid()) < 0.05


def test_lid_screws_above_has_through_holes_and_no_bosses():
    e = _enc(lid_screws="above", lid_screw="M3")
    (_, _, lz0), _ = bbox(e.lid())
    assert lz0 == pytest.approx(e.z_lid - e.lip_h)
    assert e.screw_lengths()["крышка"]["clamp"] == pytest.approx(2.0)
    assert all(r.ok for r in e.checks())


def test_screw_lengths_pick_a_standard_length():
    s = _enc().screw_lengths()
    assert s["плата"]["standard"] == 6               # 1.6 плата + ≥3 во вставку M3
    lo, hi = s["крышка"]["range"]
    assert lo <= s["крышка"]["standard"] <= hi


# ------------------------------------------------------------ отказы
def test_corner_columns_name_the_gap_they_need():
    with pytest.raises(EnclosureError, match=r"нужен gap ≥ \d+\.\d мм"):
        Enclosure(_board(), gap=1.0)


def test_insert_deeper_than_standoff_is_refused():
    with pytest.raises(EnclosureError, match="standoff ≥"):
        _enc(standoff=2.0)


def test_bottom_component_taller_than_standoff():
    b = Board.rect(60, 40, components=[Component("C9", 10, 10, 14, 12, 6.0, side="bottom")])
    with pytest.raises(EnclosureError, match="C9.*standoff ≥ 6.2"):
        Enclosure(b, lid_screws=None, standoff=5.0)


def test_screw_head_over_a_component():
    b = Board.rect(60, 40, hole_d=3.2, hole_inset=3.5,
                   components=[Component("U7", 4, 4, 12, 10, 1.0)])
    with pytest.raises(EnclosureError, match="головка винта.*U7"):
        Enclosure(b, lid_screws=None)


def test_board_must_start_at_origin():
    from shapely.geometry import box

    with pytest.raises(EnclosureError, match=r"\(0, 0\)"):
        Board(box(5, 5, 20, 20))


def test_fastener_overrides():
    f = fastener("M3", hole_d=4.2)
    assert f.hole_d == 4.2 and f.clear_d == CLEARANCE["M3"]
    with pytest.raises(EnclosureError, match="в каталоге"):
        fastener("M5")


# ------------------------------------------------------------ KiCad
def test_sexpr_keeps_quoted_strings_and_escapes():
    tree = parse_sexpr('(a "x \\"y\\"" (b 1 2))')
    assert tree[0][1] == 'x "y"' and tree[0][2] == ["b", "1", "2"]


def test_arc_through_three_points():
    pts = arc_points((3, 0), (2.1213, 2.1213), (0, 3))
    assert pts[0] == (3, 0) and pts[-1] == (0, 3)
    assert all(abs((x * x + y * y) ** 0.5 - 3) < 1e-3 for x, y in pts)


def test_kicad_outline_flip_and_arc():
    b = Board.from_kicad(PCB, heights=HEIGHTS)
    assert (b.width, b.depth) == pytest.approx((60, 40))
    assert b.thickness == 1.6
    # скруглён один угол: KiCad (160, 90) — правый НИЖНИЙ, после переворота (60, 0)
    from shapely.geometry import Point

    assert not b.outline.contains(Point(59.8, 0.2))
    assert b.outline.contains(Point(59.8, 39.8)) and b.outline.contains(Point(0.2, 0.2))
    assert b.outline.area == pytest.approx(60 * 40 - (9 - 9 * 3.14159265 / 4), abs=0.05)


def test_kicad_mounting_holes():
    b = Board.from_kicad(PCB, heights=HEIGHTS)
    got = sorted((h.x, h.y, h.d) for h in b.holes)
    assert got == pytest.approx(sorted([(3.5, 36.5, 3.2), (56.5, 36.5, 3.2),
                                        (3.5, 3.5, 3.2), (56.5, 3.5, 3.2)]))


def test_kicad_components_rotation_side_and_fallback():
    b = Board.from_kicad(PCB, heights=HEIGHTS)
    c = {x.name: x for x in b.components}
    assert set(c) == {"J1", "U1", "U2", "C1", "D1"}
    u1 = c["U1"]
    assert (u1.x0, u1.y0, u1.x1, u1.y1) == pytest.approx((26.3, 22.3, 33.7, 27.7))
    u2 = c["U2"]                                    # 12×6 повёрнут на 90° → 6×12
    assert (u2.x0, u2.y0, u2.x1, u2.y1) == pytest.approx((42, 9, 48, 21))
    j1 = c["J1"]                                    # выступает за край на 0.6
    assert (j1.x0, j1.y0, j1.x1, j1.y1) == pytest.approx((-0.6, 15.3, 7.4, 24.7))
    assert j1.model.endswith("USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal.wrl")
    assert c["C1"].side == "bottom" and c["C1"].height == 1.0
    assert c["D1"].source == "pads" and c["U1"].source == "courtyard"


def test_kicad_missing_heights_are_listed_not_guessed():
    with pytest.raises(EnclosureError) as e:
        Board.from_kicad(PCB, heights={"J1": 3.26})
    msg = str(e.value)
    for ref in ("U1", "U2", "C1", "D1"):
        assert ref in msg
    assert "J1 (" not in msg
    b = Board.from_kicad(PCB, heights={"J1": 3.26}, default_height=2.0)
    assert {x.name: x.height for x in b.components}["U2"] == 2.0


def test_kicad_board_makes_an_enclosure():
    b = Board.from_kicad(PCB, heights=HEIGHTS,
                         ports=[usb_c("-X", pos=20, overhang=0.6, component="J1")])
    e = Enclosure(b, gap=6.0, top_clear=4.0, lid_screw="M2.5")
    assert _bodies(e.base()) == 1
    bad = [r for r in e.checks() if not r.ok]
    assert not bad, [r.message for r in bad]


def test_component_models_need_the_step_branch():
    b = Board.from_kicad(PCB, heights=HEIGHTS)
    try:
        import datum.catalog  # noqa: F401
        import datum.io.step  # noqa: F401
    except ImportError:
        with pytest.raises(EnclosureError, match="use_models=False"):
            b.component_solids(use_models=True)
    boxes = b.component_solids()
    assert vol(boxes["U1"]) == pytest.approx(7.4 * 5.4 * 1.75, rel=1e-3)


def test_thin_boss_wall_fails_the_boss_check():
    e = _enc(boss_wall=1.2)
    bad = [r for r in e.check_bosses() if not r.ok]
    assert {r.id for r in bad} == {"корпус.стойки.стенка", "корпус.колонны.стенка"}


def test_thermal_is_delegated_with_air_limit():
    r = _enc().thermal(60.0)
    assert len(r) == 1 and r[0].status in ("pass", "fail", "warn")
    assert r[0].unit == "°C" and r[0].threshold == 60.0


def test_lid_only_vents_are_not_counted_as_draft():
    """Щели только в крышке — на одной высоте: тяги нет, и расчёт так и говорит."""
    e = _enc().vents("lid")
    assert e.vent_area_mm2 > 0 and e.vent_height == 0
    r = e.thermal(60.0)[0]
    assert "тяги нет" in r.message


def test_checks_include_thermal_only_when_a_limit_is_given():
    e = _enc()
    assert not any(x.unit == "°C" for x in e.checks())
    assert any(x.unit == "°C" for x in e.checks(thermal=60.0))
