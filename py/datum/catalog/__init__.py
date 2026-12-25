"""Открытый каталог готовых моделей (KiCad, FreeCAD-library, Adafruit).

Подробности и правила — в `datum.catalog.core`; сеть — `datum.catalog.net`.
`kicad_model(model_path) -> Path` — вход для импорта плат KiCad: имя и
сигнатура держатся.
"""

from datum.catalog.core import (  # noqa: F401
    INDEX_TTL_S, SOURCES, CatalogError, CatalogItem, Source, catalog_dir, fetch, find_item,
    index, kicad_model, origin_of, search,
)

__all__ = ["SOURCES", "Source", "CatalogItem", "CatalogError", "catalog_dir", "search",
           "index", "fetch", "find_item", "kicad_model", "origin_of", "INDEX_TTL_S"]
