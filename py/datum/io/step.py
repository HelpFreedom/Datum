"""Чтение STEP — точной модели (B-rep) — в сетку Datum.

STEP — язык покупных деталей: модели плат, разъёмов, моторов у поставщиков и
в библиотеках KiCad и FreeCAD — STEP, а не STL. Ядро Datum — сетка
(manifold3d), поэтому STEP **разбивается на треугольники при чтении** и дальше
живёт как любая чужая модель. Исходник при этом хранится как есть
(`imported/<имя>/source.step`), а допуск разбиения пишется в `meta.json`:
сетка — производное от точной модели и допуска, и без допуска её не
воспроизвести.

Читается через OpenCASCADE (пакет OCP) напрямую, без build123d: нужен только
читатель и разбиватель. OCP — НЕОБЯЗАТЕЛЬНАЯ зависимость (`pip install -e
py[brep]`, около 100 МБ): без неё Datum работает, а чтение STEP отказывает с
названной причиной — а не молча.

Единицы. В STEP они записаны в самом файле (`SI_UNIT(.MILLI.,.METRE.)`, бывают
и метры, и дюймы). Читатель OCP переводит в единицу сессии; она ставится явно
— миллиметры (`xstep.cascade.unit`), — а единица файла попадает в отчёт.

Детерминизм. Разбиение — `BRepMesh_IncrementalMesh` без параллели; обход тел
и граней — в порядке файла. Один файл и один допуск — одна сетка, вершина в
вершину: от этого зависит отпечаток модели и кеш сборок.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

__all__ = ["load_step", "step_parts", "read_step", "StepError", "StepMesh", "StepRead",
           "STEP_SUFFIXES", "STEP_TOLERANCE_MM", "STEP_ANGULAR_RAD", "ocp_version"]

STEP_SUFFIXES = (".step", ".stp")

#: Допуск разбиения по умолчанию — наибольшее отклонение сетки от точной
#: поверхности, мм. 0.05 мм — вдвое меньше типичного сопла 0.4 мм пополам и
#: меньше шага слоя: тоньше печать всё равно не передаст, а сетка корпуса
#: разъёма остаётся в десятках тысяч треугольников.
STEP_TOLERANCE_MM = 0.05

#: Угловой допуск, рад (~17°). Отвечает за мелкие отверстия и скругления: у
#: дырки под винт M2 при одном линейном допуске вышло бы 6–8 граней.
STEP_ANGULAR_RAD = 0.3

#: Вершины склеиваются после округления до этого шага, мм. Узлы на общем ребре
#: двух граней OCP ставит в одни и те же точки, но после переноса по
#: размещению сборки они могут разойтись в последнем знаке double.
_WELD_DECIMALS = 6

_INSTALL = "pip install -e py[brep]  (ставит cadquery-ocp-novtk)"


class StepError(RuntimeError):
    """STEP не прочитан: нет OCP, файл битый или в нём нет тел."""


@dataclass
class StepMesh:
    """Одно тело STEP сеткой — в координатах файла, мм."""

    name: str
    vertices: np.ndarray
    faces: np.ndarray
    closed: bool                     # оболочка замкнута — из неё выйдет тело
    solid: bool                      # в файле это SOLID, а не голая оболочка/грани

    def trimesh(self):
        import trimesh

        return trimesh.Trimesh(self.vertices, self.faces, process=False)


@dataclass
class StepRead:
    """Что прочитано из файла и что об этом надо сказать человеку."""

    parts: list[StepMesh]
    unit: str                        # единица длины файла, как записана
    tolerance: float
    angular: float
    notes: list[str] = field(default_factory=list)

    def meta(self) -> dict:
        """Происхождение сетки — в `meta.json` модели."""
        return {"tolerance_mm": self.tolerance, "angular_rad": self.angular,
                "file_unit": self.unit, "bodies": len(self.parts),
                "reader": f"OpenCASCADE {ocp_version()}"}


def _ocp():
    try:
        import OCP  # noqa: F401
    except ImportError as e:
        raise StepError(
            f"для чтения STEP нужен OpenCASCADE (пакет OCP), а он не установлен: {_INSTALL}. "
            f"Без него STEP можно перевести в STL во FreeCAD или KiCad и импортировать STL"
        ) from e
    _quiet()


def _quiet() -> None:
    """Снять печать сообщений OpenCASCADE в stdout.

    Читатель и писатель STEP печатают статистику и разбор ошибок прямо в
    stdout процесса (на уровне C++), а stdout у MCP-сервера — канал протокола:
    строка «Statistics on Transfer» посреди JSON-RPC обрывает сессию агента.
    Что важно — статус чтения — Datum проверяет сам и называет в `StepError`.
    """
    from OCP.Message import Message

    messenger = Message.DefaultMessenger_s()
    for printer in list(messenger.Printers()):
        messenger.RemovePrinter(printer)


def ocp_version() -> str:
    try:
        from OCP.Standard import Standard_Version
        return str(Standard_Version.String_s())
    except Exception:                                    # pragma: no cover
        try:
            from importlib.metadata import version
            return version("cadquery-ocp-novtk")
        except Exception:
            return "?"


# ------------------------------------------------------------------ чтение
def _check_args(path: Path, tolerance: float, angular: float) -> None:
    if not path.is_file():
        raise StepError(f"нет такого файла: {path}")
    if path.suffix.lower() not in STEP_SUFFIXES:
        raise StepError(f"{path.name}: не STEP (ожидается {', '.join(STEP_SUFFIXES)})")
    if not (0.001 <= float(tolerance) <= 5.0):
        raise StepError(f"допуск разбиения {tolerance!r} мм вне 0.001…5: мельче — "
                        f"миллионы треугольников, крупнее — уже не та форма")
    if not (0.05 <= float(angular) <= 1.0):
        raise StepError(f"угловой допуск {angular!r} рад вне 0.05…1")


def _file_unit(path: Path) -> str:
    """Единица длины файла — прямо из текста: так её видно и без OCP-сессии.

    Ищется `LENGTH_UNIT` с `SI_UNIT(приставка, METRE)` или `CONVERSION_BASED_UNIT`
    (дюйм). Не нашлась — «не указана»: OCP тогда считает миллиметры.
    """
    import re

    with open(path, "rb") as f:
        text = f.read(4_000_000).decode("latin-1", "replace")
    m = re.search(r"LENGTH_UNIT\(\)\s*NAMED_UNIT\(\*\)\s*SI_UNIT\(\s*(\.\w+\.|\$)\s*,\s*\.METRE\.",
                  text) or re.search(r"SI_UNIT\(\s*(\.\w+\.|\$)\s*,\s*\.METRE\.\s*\)", text)
    if m:
        prefix = m.group(1).strip(".").lower()
        return {"milli": "мм", "$": "м", "centi": "см", "micro": "мкм",
                "deci": "дм", "kilo": "км"}.get(prefix, f"{prefix}метр")
    m = re.search(r"CONVERSION_BASED_UNIT\(\s*'([^']+)'", text)
    if m:
        return m.group(1).lower()
    return "не указана"


def _tessellate(shape, tolerance: float, angular: float) -> tuple[np.ndarray, np.ndarray]:
    """Сетка формы: вершины (мм) и треугольники, обход наружу."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS

    BRepMesh_IncrementalMesh(shape, float(tolerance), False, float(angular), False)
    verts, tris, offset = [], [], 0
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        face = TopoDS.Face(exp.Current())
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        exp.Next()
        if tri is None:
            continue
        trsf = loc.Transformation()
        n = tri.NbNodes()
        pts = np.empty((n, 3))
        for i in range(1, n + 1):
            p = tri.Node(i).Transformed(trsf)
            pts[i - 1] = (p.X(), p.Y(), p.Z())
        idx = np.empty((tri.NbTriangles(), 3), dtype=np.int64)
        for i in range(1, tri.NbTriangles() + 1):
            idx[i - 1] = tri.Triangle(i).Get()
        idx -= 1
        if face.Orientation() == TopAbs_REVERSED:
            idx = idx[:, ::-1]
        verts.append(pts)
        tris.append(idx + offset)
        offset += n
    if not verts:
        return np.empty((0, 3)), np.empty((0, 3), dtype=np.int64)
    v = np.vstack(verts)
    f = np.vstack(tris)
    # Склейка вершин общих рёбер: без неё каждая грань — свой лоскут, и
    # оболочка не замкнута, хотя в точной модели замкнута.
    key = np.round(v, _WELD_DECIMALS)
    uniq, inverse = np.unique(key, axis=0, return_inverse=True)
    f = inverse.reshape(-1)[f]
    f = f[(f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 0] != f[:, 2])]
    return uniq, f


def _closed(vertices: np.ndarray, faces: np.ndarray) -> bool:
    if len(faces) == 0:
        return False
    edges = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]),
                    axis=1)
    _, counts = np.unique(edges, axis=0, return_counts=True)
    return bool(np.all(counts == 2))


def _label_name(label) -> str:
    from OCP.TCollection import TCollection_ExtendedString  # noqa: F401
    from OCP.TDataStd import TDataStd_Name

    attr = TDataStd_Name()
    if label.FindAttribute(TDataStd_Name.GetID_s(), attr):
        return attr.Get().ToExtString()
    return ""


def _leaves(path: Path):
    """Листья сборки STEP: (имя, форма в координатах файла).

    Через XCAF (STEPCAFControl): у него есть имена изделий и размещения
    вложенных сборок — у модели платы это «корпус», «вывод_1»… Порядок —
    порядок файла.
    """
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDF import TDF_Label
    from OCP.collections import Sequence_TDF_Label as TDF_LabelSequence
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopLoc import TopLoc_Location
    from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ShapeTool

    Interface_Static.SetCVal_s("xstep.cascade.unit", "MM")
    doc = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    reader.SetColorMode(False)
    reader.SetLayerMode(False)
    status = reader.ReadFile(str(path))
    if status != IFSelect_RetDone:
        raise StepError(f"{path.name}: OpenCASCADE не разобрал файл (статус {status}) — "
                        f"файл битый или это не STEP AP203/AP214/AP242")
    if not reader.Transfer(doc):
        raise StepError(f"{path.name}: файл разобран, но тела из него не переведены")
    tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    free = TDF_LabelSequence()
    tool.GetFreeShapes(free)

    out: list[tuple[str, object]] = []

    def walk(label, loc: TopLoc_Location, inherited: str, depth: int) -> None:
        if depth > 32:
            raise StepError(f"{path.name}: сборка вложена глубже 32 уровней — похоже на цикл")
        name = _label_name(label) or inherited
        if XCAFDoc_ShapeTool.IsAssembly_s(label):
            comps = TDF_LabelSequence()
            XCAFDoc_ShapeTool.GetComponents_s(label, comps, False)
            for i in range(1, comps.Length() + 1):
                comp = comps.Value(i)
                ref = TDF_Label()
                if not XCAFDoc_ShapeTool.GetReferredShape_s(comp, ref):
                    continue
                cloc = loc.Multiplied(XCAFDoc_ShapeTool.GetLocation_s(comp))
                walk(ref, cloc, _label_name(comp) or name, depth + 1)
            return
        shape = XCAFDoc_ShapeTool.GetShape_s(label)
        if shape.IsNull():
            return
        out.append((name, shape.Moved(loc)))

    for i in range(1, free.Length() + 1):
        walk(free.Value(i), TopLoc_Location(), "", 0)
    return out


def read_step(path: str | Path, *, tolerance: float = STEP_TOLERANCE_MM,
              angular: float = STEP_ANGULAR_RAD) -> StepRead:
    """Файл STEP → тела сетками (по одному на SOLID), мм, с замечаниями.

    Лист сборки, в котором несколько тел, даёт несколько сеток с одним именем
    и номером. Грани и оболочки без тела (так бывает у «поверхностных»
    моделей) тоже разбиваются, но помечаются незамкнутыми — и об этом
    замечание: из них не выйдет тела без ремонта.
    """
    path = Path(path)
    _ocp()                       # до первого импорта из OCP: иначе отказ без причины
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    _check_args(path, tolerance, angular)
    unit = _file_unit(path)
    parts: list[StepMesh] = []
    notes: list[str] = []
    for leaf_no, (name, shape) in enumerate(_leaves(path), start=1):
        label = name or f"тело-{leaf_no}"
        solids = []
        exp = TopExp_Explorer(shape, TopAbs_SOLID)
        while exp.More():
            solids.append((exp.Current(), True))
            exp.Next()
        if not solids:
            # Голые оболочки и грани: берутся, но тела из них не выйдет.
            for kind in (TopAbs_SHELL, TopAbs_FACE):
                exp = TopExp_Explorer(shape, kind)
                if exp.More():
                    solids.append((shape, False))
                    break
        for k, (piece, is_solid) in enumerate(solids, start=1):
            v, f = _tessellate(piece, tolerance, angular)
            if len(f) == 0:
                notes.append(f"«{label}»: разбиение не дало ни одного треугольника — пропущено")
                continue
            part_name = label if len(solids) == 1 else f"{label}-{k}"
            parts.append(StepMesh(part_name, v, f, _closed(v, f), is_solid))
    if not parts:
        raise StepError(f"{path.name}: в файле нет тел — ни SOLID, ни оболочек с гранями")
    open_ = [p.name for p in parts if not p.closed]
    if open_:
        shown = ", ".join(open_[:8]) + (f" и ещё {len(open_) - 8}" if len(open_) > 8 else "")
        notes.append(f"НЕЗАМКНУТЫЕ ОБОЛОЧКИ ({len(open_)} из {len(parts)}): {shown} — "
                     f"в файле это поверхности, а не тела, или разбиение разошлось на "
                     f"стыке граней; без ремонта из них не выйдет тела")
    if unit not in ("мм", "не указана"):
        notes.append(f"единица файла — {unit}; переведено в мм")
    return StepRead(parts, unit, float(tolerance), float(angular), notes)


def _merged_trimesh(read: StepRead, *, name: str = ""):
    """Все тела одной сеткой: замкнутые — СЛИТЫ булевой (вывод, вставленный в
    корпус, — одно тело, как его напечатают), незамкнутые — приложены как есть.

    Без слияния `repair(keep_largest=True)` оставил бы от разъёма один корпус,
    а перекрытия тел считались бы в объёме дважды.
    """
    import trimesh
    from manifold3d import Manifold, OpType

    from datum.geom.convert import from_trimesh, to_trimesh

    closed = [p.trimesh() for p in read.parts if p.closed]
    loose = [p.trimesh() for p in read.parts if not p.closed]
    meshes = []
    if closed:
        mans = [from_trimesh(m) for m in closed]
        bad = [p.name for p, m in zip([p for p in read.parts if p.closed], mans)
               if str(m.status()).removeprefix("Error.") != "NoError" or m.is_empty()]
        if bad:
            read.notes.append(f"тела не слиты булевой ({', '.join(bad[:5])}): сетка не "
                              f"многообразна — приложены как есть")
            meshes += closed
        else:
            body = mans[0] if len(mans) == 1 else Manifold.batch_boolean(mans, OpType.Add)
            meshes.append(to_trimesh(body))
    meshes += loose
    return meshes[0] if len(meshes) == 1 else trimesh.util.concatenate(meshes)


def step_trimesh(path: str | Path, *, tolerance: float = STEP_TOLERANCE_MM,
                 angular: float = STEP_ANGULAR_RAD):
    """Файл STEP одной сеткой trimesh — для `geom.repair.load_mesh`."""
    read = read_step(path, tolerance=tolerance, angular=angular)
    return _merged_trimesh(read), read


def _drop_open(read: StepRead, path: str | Path, skip_open: bool) -> list[str]:
    """Незамкнутые тела: отказ — или, если об этом попросили явно, пропуск.

    Пропуск не молчит: имена пропущенных уходят в журнал тела (`kwargs`), а
    если пропускать пришлось всё — отказ всё равно.
    """
    open_ = [p.name for p in read.parts if not p.closed]
    if open_ and not skip_open:
        raise StepError(f"{Path(path).name}: незамкнутые оболочки — {', '.join(open_[:8])}"
                        + (f" и ещё {len(open_) - 8}" if len(open_) > 8 else "")
                        + "; тела из них не выйдет. Пропустить их — skip_open=True; "
                          "починить — import_model (ремонт с журналом)")
    if open_ and len(open_) == len(read.parts):
        raise StepError(f"{Path(path).name}: замкнутых тел нет ни одного")
    read.parts = [p for p in read.parts if p.closed]
    return open_


def load_step(path: str | Path, *, tolerance: float = STEP_TOLERANCE_MM,
              angular: float = STEP_ANGULAR_RAD, skip_open: bool = False):
    """STEP → одно тело `Solid` (все тела файла слиты).

    Отказ, а не молчание: незамкнутая оболочка в файле — `StepError` с её
    именем (у моделей KiCad так бывает: вывод, касающийся себя ребром).
    `skip_open=True` — взять только замкнутые тела; пропущенные — в журнале
    тела. Сетку для ремонта даёт `import_model` (там ремонт и журнал), а здесь
    нужно тело, с которым работает ядро.
    """
    from datum.geom.convert import from_trimesh
    from datum.geom.solid import Solid

    read = read_step(path, tolerance=tolerance, angular=angular)
    skipped = _drop_open(read, path, skip_open)
    mesh = _merged_trimesh(read)
    man = from_trimesh(mesh)
    if str(man.status()).removeprefix("Error.") != "NoError":
        raise StepError(f"{Path(path).name}: сетка после разбиения не многообразна "
                        f"({man.status()}); попробуйте другой допуск или import_model")
    return Solid.wrap(man, name=Path(path).stem, op="step",
                      kwargs={"file": Path(path).name, "tolerance": read.tolerance,
                              "angular": read.angular, "bodies": len(read.parts),
                              "unit": read.unit, "skipped_open": skipped})


def step_parts(path: str | Path, *, tolerance: float = STEP_TOLERANCE_MM,
               angular: float = STEP_ANGULAR_RAD,
               skip_open: bool = False) -> list[tuple[str, object]]:
    """Тела STEP порознь, с именами из файла: [(имя, Solid)].

    Для сборок вроде модели платы поставщика: корпус, выводы, кнопка — каждое
    своим телом, в координатах файла. Незамкнутое тело — `StepError`, или
    пропуск при `skip_open=True` (как у `load_step`).
    """
    from datum.geom.convert import from_trimesh
    from datum.geom.solid import Solid

    read = read_step(path, tolerance=tolerance, angular=angular)
    _drop_open(read, path, skip_open)
    out = []
    for p in read.parts:
        man = from_trimesh(p.trimesh())
        out.append((p.name, Solid.wrap(man, name=p.name, op="step_part",
                                       kwargs={"file": Path(path).name, "part": p.name,
                                               "tolerance": read.tolerance})))
    return out
