"""STEP: чтение точной модели в сетку и импорт в проект.

Файлы делаются тут же через OpenCASCADE (коробка известного размера), и один —
настоящая модель KiCad из сети (помечен `network`, без сети пропускается).
Без OCP весь модуль пропускается, кроме проверки внятного отказа.
"""

from __future__ import annotations

import asyncio
import json
import sys

import pytest


def _write_box(path, dx=10.0, dy=20.0, dz=30.0, *, second=False):
    pytest.importorskip("OCP")
    from OCP.BRep import BRep_Builder
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from OCP.TopoDS import TopoDS_Compound

    shape = BRepPrimAPI_MakeBox(dx, dy, dz).Shape()
    if second:                     # два тела: коробка и кубик сбоку, касается гранью
        comp = TopoDS_Compound()
        b = BRep_Builder()
        b.MakeCompound(comp)
        b.Add(comp, shape)
        b.Add(comp, BRepPrimAPI_MakeBox(gp_Pnt(dx, 0, 0), 5.0, 5.0, 5.0).Shape())
        shape = comp
    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    assert int(w.Write(str(path))) == 1
    return path


def test_without_ocp_the_refusal_names_the_extra(monkeypatch, tmp_path):
    from datum.io import step

    monkeypatch.setitem(sys.modules, "OCP", None)          # import OCP → ImportError
    with pytest.raises(step.StepError, match=r"pip install -e py\[brep\]"):
        step.read_step(tmp_path / "x.step")


def test_box_reads_closed_and_in_millimetres(tmp_path):
    from datum.geom.measure import bbox, vol
    from datum.io.step import load_step, read_step

    path = _write_box(tmp_path / "box.step")
    read = read_step(path)
    assert read.unit == "мм" and len(read.parts) == 1 and read.parts[0].closed
    assert read.notes == []
    solid = load_step(path)
    lo, hi = bbox(solid)
    assert tuple(round(v, 6) for v in hi) == (10.0, 20.0, 30.0) and tuple(lo) == (0, 0, 0)
    assert vol(solid) == pytest.approx(6000.0)
    # Детерминизм: тот же файл и допуск — та же сетка вершина в вершину.
    assert load_step(path).digest() == solid.digest()


def test_metre_file_is_scaled_to_millimetres(tmp_path):
    from datum.geom.measure import bbox
    from datum.io.step import load_step, read_step

    path = _write_box(tmp_path / "box.step", 0.01, 0.02, 0.03)
    text = path.read_text(encoding="latin-1")
    assert "SI_UNIT(.MILLI.,.METRE.)" in text
    metre = tmp_path / "metre.step"
    metre.write_text(text.replace("SI_UNIT(.MILLI.,.METRE.)", "SI_UNIT($,.METRE.)"),
                     encoding="latin-1")
    read = read_step(metre)
    assert read.unit == "м" and any("переведено в мм" in n for n in read.notes)
    _, hi = bbox(load_step(metre))
    assert hi[2] == pytest.approx(30.0, rel=1e-6)          # 0.03 м → 30 мм


def test_bodies_are_listed_and_merged(tmp_path):
    from datum.geom.measure import vol
    from datum.io.step import load_step, step_parts

    path = _write_box(tmp_path / "two.step", second=True)
    parts = step_parts(path)
    assert len(parts) == 2
    assert sorted(round(vol(s)) for _, s in parts) == [125, 6000]
    assert vol(load_step(path)) == pytest.approx(6125.0)


def test_bad_arguments_are_refused(tmp_path):
    from datum.io.step import StepError, read_step

    pytest.importorskip("OCP")
    path = _write_box(tmp_path / "box.step")
    with pytest.raises(StepError, match="допуск"):
        read_step(path, tolerance=0)
    junk = tmp_path / "junk.step"
    junk.write_text("not a step")
    with pytest.raises(StepError, match="не разобрал"):
        read_step(junk)


def test_import_model_keeps_step_and_records_tolerance(tmp_path):
    from datum.doc.scaffold import init_project
    from datum.tools.ops import import_model, import_to_bed

    path = _write_box(tmp_path / "Корпус платы.step", second=True)
    root = tmp_path / "проект"
    init_project(root)
    out = asyncio.run(import_model(project=str(root), path=str(path), tolerance=0.1))
    assert "error" not in out, out
    folder = root / "imported" / out["name"]
    assert (folder / "source.step").read_bytes() == path.read_bytes()
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    assert meta["step"]["tolerance_mm"] == 0.1 and meta["step"]["bodies"] == 2
    assert "STEP: разбит с допуском 0.1 мм" in out["report"]
    # Два касающихся тела слиты, а не отброшены «крупнейшим телом».
    assert meta["after"]["bodies"] == 1
    assert meta["after"]["volume_mm3"] == pytest.approx(6125.0, rel=1e-6)

    bed = asyncio.run(import_to_bed(project=str(root), path=str(path), name="плата"))
    assert "error" not in bed, bed
    assert len(bed["parts"]) == 1                            # STEP — один объект


@pytest.mark.network
def test_real_kicad_model(tmp_path, monkeypatch):
    """Настоящая модель KiCad: 34 тела, один вывод — незамкнутая оболочка."""
    import socket

    pytest.importorskip("OCP")
    try:
        socket.create_connection(("gitlab.com", 443), timeout=5).close()
    except OSError:
        pytest.skip("нет сети")
    monkeypatch.setenv("DATUM_DATA_HOME", str(tmp_path / "data"))
    from datum.catalog import kicad_model, origin_of
    from datum.geom.measure import bbox
    from datum.io.step import StepError, load_step, read_step

    path = kicad_model("${KICAD9_3DMODEL_DIR}/Connector_USB.3dshapes/"
                       "USB_C_Receptacle_GCT_USB4085.wrl")
    assert path.suffix == ".step" and "CC-BY-SA" in origin_of(path)["license"]
    read = read_step(path)
    assert len(read.parts) > 10 and read.unit == "мм"
    if any(not p.closed for p in read.parts):
        assert any("НЕЗАМКНУТЫЕ" in n for n in read.notes)
        with pytest.raises(StepError, match="skip_open"):
            load_step(path)
    solid = load_step(path, skip_open=True)
    lo, hi = bbox(solid)
    assert 5 < hi[0] - lo[0] < 15                            # разъём USB-C ~9 мм
