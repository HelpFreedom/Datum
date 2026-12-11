"""Каталог готовых моделей: найти, скачать, импортировать.

Покупную деталь (разъём, плату, мотор) агент рисовал по памяти, и карман под
неё выходил по выдуманным размерам. Точные модели уже лежат в открытых
библиотеках (`datum.catalog`): KiCad, FreeCAD-library, Adafruit. Эти операции
ищут там, скачивают в общий кеш (вне проекта) и кладут модель в проект
обычным импортом — с лицензией в `meta.json` и в отчёте.

Почему операции не изолируются. Воркер запрещает сеть (`build/worker.py`,
`allow_network=False`): так скрипт детали не утащит данные и не зависит от
погоды в интернете. Каталогу сеть нужна по существу — поэтому поиск и
скачивание идут в своём процессе, а тяжёлая часть `catalog_import` (разбиение
STEP и ремонт) — в воркере, тем же `import_model`/`import_to_bed`, уже без
сети и с запасом памяти для чужого меша.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from datum.tools.ops import Project, _err, _guard
from datum.tools.registry import Arg, op

__all__ = ["catalog_search", "catalog_index", "catalog_fetch", "catalog_import"]

Source = Literal["kicad", "freecad", "adafruit"]


def _item_line(it) -> str:
    return f"  [{it.source}] {it.path}"


def _license_lines(origin: dict) -> list[str]:
    return [f"  ЛИЦЕНЗИЯ: {origin['license']}", f"  авторство: {origin['attribution']}"]


@op("catalog_search", cli_name="catalog", group="каталог",
    title="Найти готовую модель в открытом каталоге",
    summary=("Найти точную модель покупной детали в открытых библиотеках — KiCad 3D "
             "(разъёмы, кнопки, корпуса микросхем; CC-BY-SA 4.0 с исключением для "
             "проектов), FreeCAD-library (моторы, профили, крепёж; CC-BY 3.0), Adafruit "
             "(платы Feather, дисплеи; MIT). Все слова запроса ищутся в пути файла. Ищите "
             "здесь ПРЕЖДЕ, чем рисовать покупную вещь по памяти. Нужна сеть (индекс "
             "кешируется на неделю)."))
async def catalog_search(
    query: Annotated[str, Arg(help="слова запроса: usb c gct, feather rp2040, nema 17")],
    source: Annotated[Source | None, Arg(help="источник: kicad, freecad или adafruit; "
                                              "пусто — все")] = None,
    limit: Annotated[int, Arg(help="сколько показать, 1…500")] = 20,
    refresh: Annotated[bool, Arg(help="перекачать индекс, даже если он свежий")] = False,
) -> dict[str, Any]:
    def run():
        from datum.catalog import CatalogError, search

        try:
            items, notes = search(query, source=source, limit=limit, refresh=refresh)
        except CatalogError as e:
            return _err(str(e))
        lines = [f"«{query}»: найдено {len(items)}" + (" (показаны первые)" if len(items) >= limit
                                                       else "")]
        lines += [_item_line(it) for it in items]
        if items:
            lines.append("  взять в проект: catalog_import source=<источник> item=<путь>")
        lines += [f"  {n}" for n in notes]
        return {"items": [it.as_dict() for it in items], "notes": notes,
                "report": "\n".join(lines)}

    return _guard(run)


@op("catalog_index", cli_name="catalog-index", group="каталог",
    title="Обновить индекс каталога моделей",
    summary=("Перекачать индекс источника каталога в общий кеш (вне проекта). У KiCad "
             "библиотек около сотни, и они индексируются лениво: lib — одна библиотека "
             "(Connector_USB), full — все (сотня с лишним запросов к GitLab), без них — "
             "список библиотек. У GitHub-источников дерево берётся одним запросом."))
async def catalog_index(
    source: Annotated[Source, Arg(help="источник: kicad, freecad или adafruit")],
    lib: Annotated[str | None, Arg(help="только для kicad: библиотека без .3dshapes")] = None,
    full: Annotated[bool, Arg(help="только для kicad: все библиотеки разом")] = False,
) -> dict[str, Any]:
    def run():
        from datum.catalog import CatalogError, index

        try:
            info = index(source, lib=lib, full=full, refresh=True)
        except CatalogError as e:
            return _err(str(e))
        parts = [f"{source}: индекс обновлён"]
        if info.get("libs") is not None:
            parts.append(f"библиотек {info['libs']}")
        if info.get("files") is not None:
            parts.append(f"файлов моделей {info['files']}")
        if info.get("note"):
            parts.append(info["note"])
        return {**info, "report": ", ".join(parts)}

    return _guard(run)


@op("catalog_fetch", cli_name="catalog-fetch", group="каталог",
    title="Скачать модель из каталога",
    summary=("Скачать модель каталога в общий кеш (вне проекта) и показать путь, "
             "источник и лицензию. Путь — как его вернул catalog_search; у kicad можно и "
             "путь модели из платы KiCad (${KICAD9_3DMODEL_DIR}/<Lib>.3dshapes/<Имя>.wrl — "
             "берётся парный STEP). В проект модель кладёт catalog_import."))
async def catalog_fetch(
    source: Annotated[Source, Arg(help="источник: kicad, freecad или adafruit")],
    # НЕ `path`: аргументы с этим именем слой MCP (`remote._PATH_ARGS`) считает
    # файлами на диске и приклеивает к каталогу проекта — путь в каталоге
    # превращался в «home/boris/…/3968 Speaker 40mm.step» и не находился.
    item: Annotated[str, Arg(help="путь файла в источнике — поле path из catalog_search")],
    refresh: Annotated[bool, Arg(help="скачать заново, даже если файл в кеше")] = False,
) -> dict[str, Any]:
    def run():
        from datum.catalog import CatalogError, origin_of

        try:
            local = _fetch(source, item, refresh)
        except CatalogError as e:
            return _err(str(e))
        origin = origin_of(local) or {}
        lines = [f"[{source}] {origin.get('path', path)} → {local}"] + _license_lines(origin)
        return {"file": str(local), "origin": origin, "report": "\n".join(lines)}

    return _guard(run)


def _fetch(source: str, path: str, refresh: bool):
    from datum.catalog import fetch, find_item, kicad_model

    if source == "kicad" and ("3DMODEL_DIR" in path or path.lower().endswith(".wrl")):
        return kicad_model(path)
    return fetch(find_item(source, path), refresh=refresh)


def _run_import(fn, kwargs: dict, headroom_mb: int) -> dict:
    """Импорт в воркере — без сети, с запасом памяти чужого меша (см. заголовок).
    Отдельной функцией, чтобы тесты могли исполнить его на месте."""
    from datum.tools.isolate import run_isolated

    return run_isolated(fn, kwargs, headroom_mb=headroom_mb)


@op("catalog_import", cli_name="catalog-import", group="каталог", danger="mutates",
    title="Взять модель из каталога в проект",
    summary=("Скачать модель каталога и положить её в проект обычным импортом: образцом "
             "(как import_model — под ложемент, карман, проверку посадки) или to_bed — "
             "деталью на стол (как import_to_bed). STEP разбивается на треугольники с "
             "допуском tolerance. Источник, адрес, лицензия и авторство пишутся в "
             "meta.json модели и в отчёт — передайте их человеку."))
async def catalog_import(
    project: Project,
    source: Annotated[Source, Arg(help="источник: kicad, freecad или adafruit")],
    # НЕ `path`: аргументы с этим именем слой MCP (`remote._PATH_ARGS`) считает
    # файлами на диске и приклеивает к каталогу проекта — путь в каталоге
    # превращался в «home/boris/…/3968 Speaker 40mm.step» и не находился.
    item: Annotated[str, Arg(help="путь файла в источнике — поле path из catalog_search")],
    name: Annotated[str | None, Arg(help="имя модели в проекте; пусто — по имени файла")] = None,
    to_bed: Annotated[bool, Arg(help="поставить деталью на стол (import_to_bed), а не "
                                     "образцом")] = False,
    tolerance: Annotated[float | None, Arg(help="только для STEP: допуск разбиения, мм; "
                                                "пусто — 0.05")] = None,
    repair_level: Annotated[Literal["auto", "light", "remesh", "none"],
                            Arg(help="ремонт: auto, light, remesh или none")] = "auto",
) -> dict[str, Any]:
    def run():
        from datum.catalog import CatalogError, origin_of
        from datum.tools.ops_models import FOREIGN_MESH_HEADROOM_MB
        from datum.tools.registry import OPS

        # Крайний допуск — отказ ДО сети: качать файл, чтобы потом отказать, незачем.
        if tolerance is not None and not 0.001 <= float(tolerance) <= 5.0:
            return _err(f"tolerance {tolerance!r} мм вне 0.001…5: мельче — миллионы "
                        f"треугольников, крупнее — от формы ничего не остаётся")
        try:
            local = _fetch(source, item, False)
        except CatalogError as e:
            return _err(str(e))
        origin = origin_of(local)
        if not origin:                                     # pragma: no cover — свой же файл
            return _err(f"{local}: у скачанного файла нет записи о происхождении — "
                        f"скачайте заново (catalog_fetch refresh=true)")
        target = "import_to_bed" if to_bed else "import_model"
        result = _run_import(OPS[target].fn,
                             {"project": project, "path": str(local), "name": name,
                              "repair_level": repair_level, "tolerance": tolerance},
                             FOREIGN_MESH_HEADROOM_MB)
        if result.get("error"):
            return result
        report = result.get("report", "")
        # import_model сам печатает лицензию (origin в meta.json); у стола — строкой
        # в заметках детали. Повторять не нужно, но если её нет — дописать.
        if origin["license"] not in report:
            report += "\n" + "\n".join(_license_lines(origin))
        return {**result, "origin": origin, "catalog_file": str(local), "report": report}

    return _guard(run)
