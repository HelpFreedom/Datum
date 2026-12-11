"""Операции воздуха: поле в корпусе (`airflow`) и самопроверка (`airflow_verify`).

Отдельным модулем, как `ops_sim`: регистрируются тем же `@op` и подключаются
импортом из `ops.py`.
"""

from __future__ import annotations

from typing import Annotated, Any

from datum.tools.ops import Project, _blob_rel, _err, _guard, open_project
from datum.tools.registry import Arg, op

#: Имя наложения в окне. Это НЕ деталь проекта: окно показывает его рядом с
#: деталями до следующего перечитывания проекта (см. references/airflow.md).
OVERLAY_NAME = "воздух: поле"


def _verify_payload(full: bool, grid: int) -> dict[str, Any]:
    from datum.flow.verify import DEFAULT_GRID, verify_cavity

    ras = [1e3, 1e4] + ([1e5] if full else [])
    cases = verify_cavity({ra: grid or DEFAULT_GRID[ra] for ra in ras})
    ok = all(c.ok for c in cases)
    return {"ok": ok,
            "cases": [{"ra": c.ra, "grid": c.grid, "nu": round(c.nu, 4), "reference": c.reference,
                       "error": round(c.error, 4), "tolerance": c.tolerance, "status": c.status,
                       "steps": c.steps, "seconds": round(c.seconds, 2)} for c in cases],
            "report": ("Эталон де Валь Дэвиса (полость, воздух Pr 0.71), Нуссельт горячей "
                       "стенки:\n" + "\n".join(c.line() for c in cases)
                       + ("\nРешатель воспроизводит эталон." if ok else
                          "\nЭТАЛОН НЕ ВОСПРОИЗВЕДЁН — полю воздуха верить нельзя."))}


@op("airflow_verify", cli_name="airflow-verify", group="проверки",
    exit_code=lambda r: 1 if (r.get("error") or not r.get("ok", False)) else 0,
    title="Самопроверка решателя воздуха",
    summary=("Воспроизводит ли решатель естественной конвекции классический эталон "
             "(полость де Валь Дэвиса, Нуссельт при Ra 1e3, 1e4 и по просьбе 1e5). Пока "
             "не воспроизводит — полю воздуха в корпусе верить нельзя."))
async def airflow_verify(
    full: Annotated[bool, Arg(help="добавить Ra = 1e5 (тонкий пограничный слой, дольше)")] = False,
    grid: Annotated[int, Arg(help="ячеек на сторону; 0 — по умолчанию (24/32/48)")] = 0,
) -> dict[str, Any]:
    """Эталон считается тем же кодом, что и корпус, в плоском режиме."""
    if grid and not 8 <= grid <= 128:
        return _err(f"grid {grid}: от 8 (грубее эталон не различает) до 128 (дольше минуты)")
    return _verify_payload(full, grid)


def _parse_sources(items: list[str] | None) -> list[tuple[str, float]]:
    out = []
    for raw in items or []:
        name, eq, watts = raw.rpartition("=")
        if not eq or not name.strip():
            raise ValueError(f"источник {raw!r}: пишите ИМЯ=Вт или x0,y0,z0,x1,y1,z1=Вт")
        w = float(watts)
        if not 0 < w <= 500:
            raise ValueError(f"источник {raw!r}: мощность {w:g} Вт — нужна от 0 до 500 Вт "
                             f"(больше — уже не коробка с естественной конвекцией)")
        out.append((name.strip(), w))
    return out


@op("airflow", cli_name="airflow", group="симуляция", isolate=True, memory_headroom_mb=3072,
    exit_code=lambda r: 1 if (r.get("error") or not r.get("ok", False)) else 0,
    title="Воздух в корпусе: температура и тяга",
    summary=("Поле естественной конвекции в корпусе на сетке: где горячий карман, "
             "насколько воздух горячее комнаты, идёт ли тяга через щели. Корпус — из "
             "lib проекта (enclosure=case:case) или детали плюс источники ИМЯ=Вт. "
             "Ответ — числа, картинка сечений со стрелками (в ответе агенту) и цветное "
             "наложение в окне; несошедшееся поле ответом не выдаётся. Минуты."))
async def airflow(
    project: Project,
    enclosure: Annotated[str, Arg(help="корпус Enclosure из lib проекта: модуль:функция "
                                       "(например case:case); функция получает P")] = "",
    parts: Annotated[list[str] | None, Arg(help="без enclosure: детали-тела (стенки, крышка, "
                                                 "плата)")] = None,
    sources: Annotated[list[str] | None, Arg(
        help="источники тепла ИМЯ=Вт: компонент корпуса (перебивает watts), деталь целиком "
             "или коробка x0,y0,z0,x1,y1,z1=Вт", metavar="ИМЯ=ВТ")] = None,
    step: Annotated[float, Arg(help="шаг сетки, мм; 0 — 2 мм или тоньше стенки")] = 0.0,
    ambient: Annotated[float, Arg(help="температура воздуха комнаты, °C")] = 25.0,
    margin: Annotated[float, Arg(help="слой наружного воздуха вокруг корпуса, мм")] = 10.0,
    k_wall: Annotated[float, Arg(help="теплопроводность стенок, Вт/(м·К): PLA/PETG ≈ 0.2")] = 0.2,
    copper_layers: Annotated[int, Arg(help="с enclosure: слоёв меди платы — тепло растекается "
                                           "по ней (0 — голый стеклотекстолит)")] = 2,
    copper_um: Annotated[float, Arg(help="с enclosure: толщина меди слоя, мкм (1 унция = 35)")] = 35.0,
    max_minutes: Annotated[float, Arg(help="предел времени расчёта, мин")] = 10.0,
) -> dict[str, Any]:
    """Посчитать поле, доказать сходимость, нарисовать и показать.

    Перед расчётом прогоняется эталон (секунда): решатель, разучившийся
    воспроизводить полость де Валь Дэвиса, не имеет права отвечать про корпус.
    """

    def run():
        import importlib
        import time

        from datum.flow.enclosure import Body, Source, airflow as flow, enclosure_airflow
        from datum.flow.pictures import overlay_glb, sheet_png
        from datum.flow.solver import FlowError

        if not -30 <= ambient <= 70:
            return _err(f"ambient {ambient:g} °C — вне −30…70 °C: свойства воздуха и "
                        f"приближение Буссинеска считаны для комнатных условий")
        if step < 0 or margin < 0 or k_wall <= 0:
            return _err("step и margin не бывают отрицательными, k_wall — положительна")
        if copper_layers < 0 or copper_layers > 32 or not 0 <= copper_um <= 210:
            return _err("copper_layers — от 0 до 32, copper_um — от 0 до 210 мкм (6 унций)")
        if not 0.2 <= max_minutes <= 60:
            return _err(f"max_minutes {max_minutes:g}: от 0.2 до 60")
        try:
            watts = _parse_sources(sources)
        except ValueError as e:
            return _err(str(e))
        check = _verify_payload(False, 0)
        if not check["ok"]:
            return _err("решатель не воспроизвёл эталон — полю верить нельзя.\n" + check["report"])
        pr = open_project(project)
        started = time.perf_counter()
        try:
            if enclosure:
                mod, _, fn = enclosure.partition(":")
                fn = fn or mod
                from datum.build.context import use_params

                P = pr.params.proxy()
                with pr._context(), use_params(P):
                    try:
                        enc = getattr(importlib.import_module(f"lib.{mod}"), fn)(P)
                    except (ImportError, AttributeError) as e:
                        return _err(f"enclosure {enclosure!r}: нет lib/{mod}.py с функцией "
                                    f"{fn}(P) — {e}")
                    names = {c.name for c in enc.board.components}
                    import dataclasses

                    for name, w in watts:
                        if name not in names:
                            return _err(f"источник {name}: у платы нет такого компонента; "
                                        f"есть {', '.join(sorted(names))}")
                    over = dict(watts)
                    if over:
                        enc.board.components[:] = [
                            dataclasses.replace(c, watts=over.get(c.name, c.watts))
                            for c in enc.board.components]
                        enc._cache.clear()
                    res = enclosure_airflow(enc, ambient=ambient, step=step or None,
                                            k_wall=k_wall, margin=margin,
                                            copper_layers=copper_layers, copper_um=copper_um,
                                            time_limit=max_minutes * 60)
                who = enclosure
            else:
                if not parts:
                    return _err("назовите корпус (enclosure=модуль:функция) или детали parts "
                                "вместе с источниками sources")
                if not watts:
                    return _err("без enclosure источники тепла задаются sources: ИМЯ=Вт")
                wanted = list(dict.fromkeys(list(parts) + [n for n, _ in watts if "," not in n]))
                built = pr.build(wanted)
                for n in wanted:
                    if not built[n].ok:
                        return _err(f"деталь {n} не собралась: {built[n].line()}")
                srcs = []
                for n, w in watts:
                    if "," in n:
                        box = tuple(float(v) for v in n.split(","))
                        if len(box) != 6:
                            return _err(f"коробка {n!r}: нужно шесть чисел x0,y0,z0,x1,y1,z1")
                        srcs.append(Source(f"коробка {n}", w, box=box))
                    else:
                        srcs.append(Source(n, w, solid=built[n].solid))
                bodies = [Body(n, built[n].solid, k_wall) for n in parts]
                res = flow(bodies, srcs, ambient=ambient, step=step or 2.0, margin=margin,
                           time_limit=max_minutes * 60)
                who = ", ".join(parts)
        except FlowError as e:
            return _err(str(e))
        st = res.stats
        base = {"status": res.solution.status, "steps": res.solution.steps,
                "seconds": round(time.perf_counter() - started, 1),
                "grid": st["grid"], "step_mm": res.step, "history": st["history"],
                "verify": check["cases"], "notes": res.notes + res.solution.notes}
        if not res.usable:
            return {"ok": False, **base, "report": res.report()}
        png = sheet_png(res, title=f"Воздух: {who}, {sum(s['watts'] for s in st['sources'].values()):g} Вт, "
                                   f"комната {ambient:g} °C")
        dp = pr.cache.put_blob(png, "png", kind="sim", meta={"airflow": who})
        blob, info = overlay_glb(res, name=OVERLAY_NAME)
        dg = pr.cache.put_blob(blob, "glb", kind="sim", meta={"airflow": who})
        image = {"url": f"/obj/{dp}.png", "path": _blob_rel(pr, dp, "png")}
        overlay = {"url": f"/obj/{dg}.glb", "digest": dg, "bytes": len(blob), **info}
        report = res.report() + (f"\n  картинка сечений: {image['path']}\n  в окне — "
                                 f"наложение «{OVERLAY_NAME}» (до перечитывания проекта)")
        return {"ok": True, **base,
                "t_air_max": round(st["t_air_max"], 2), "t_air_mean": round(st["t_air_mean"], 2),
                "hot_at": st["hot_at"], "v_inside_mm_s": round(st["v_inside_mm_s"], 1),
                "ra": st["ra"], "heat": {k: round(v, 4) for k, v in st["heat"].items()},
                "sources": st["sources"], "images": {"sections": image}, "glb": overlay,
                # Наложение уходит в окно тем же событием, что новая геометрия
                # детали: окно грузит GLB с цветом в вершинах как есть.
                "events": [{"t": "geom.updated", "part": OVERLAY_NAME, "digest": dg,
                            "url": overlay["url"], "bytes": len(blob), "tris": info["tris"],
                            "verts": info["verts"], "bbox": info["bbox"], "draft": False,
                            "volume_mm3": 0.0, "bodies": 1}],
                "report": report}

    return _guard(run)
