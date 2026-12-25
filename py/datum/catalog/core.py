"""Открытый каталог готовых моделей: KiCad, FreeCAD-library, Adafruit.

Зачем. Покупную деталь — разъём USB-C, плату Feather, шаговый мотор — агент
раньше рисовал «на глаз» коробками, и карман под неё выходил по выдуманным
размерам. У производителей и сообществ эти модели уже есть, точные и под
открытыми лицензиями. Каталог их находит, скачивает по требованию и отдаёт в
обычный импорт (`import_model`), а происхождение и лицензия едут вместе с
файлом до `meta.json` модели и отчёта человеку.

Источники — только проверенно открытые:

* `kicad` — gitlab.com/kicad/libraries/kicad-packages3D, CC-BY-SA 4.0 с
  исключением для проектов: модель в своём изделии ни к чему не обязывает;
  раздавать сами модели СОБРАНИЕМ — только под CC-BY-SA;
* `freecad` — github.com/FreeCAD/FreeCAD-library, CC-BY 3.0: при раздаче
  указывать автора детали;
* `adafruit` — github.com/adafruit/Adafruit_CAD_Parts, MIT.

Кеш — `data_home()/catalog/<источник>/`: индекс (`index.json`, у KiCad — по
библиотекам `libs/<Lib>.json`) живёт `INDEX_TTL_S` (неделю) и обновляется по
просьбе (`refresh`); файлы — `files/<путь в источнике>` и рядом
`<файл>.origin.json` (источник, адрес, лицензия, авторство, sha256). Скачанный
файл не перекачивается.

Индекс KiCad — ЛЕНИВЫЙ: библиотек около сотни, и полный обход — сотня с лишним
запросов к API GitLab. Поиск смотрит уже проиндексированные библиотеки и сам
индексирует ту, чьё имя названо в запросе (`USB` → `Connector_USB`);
полный обход — явный (`index("kicad", full=True)`).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.parse
from dataclasses import asdict, dataclass
from pathlib import Path

from datum.catalog import net
from datum.catalog.net import CatalogError

__all__ = ["SOURCES", "Source", "CatalogItem", "CatalogError", "catalog_dir", "search",
           "index", "fetch", "kicad_model", "origin_of", "find_item", "INDEX_TTL_S"]

#: Сколько живёт индекс в кеше. Библиотеки меняются редко (KiCad — раз в
#: выпуск), а каждый запрос к API GitHub без входа — из 60 в час.
INDEX_TTL_S = 7 * 24 * 3600

MODEL_SUFFIXES = (".step", ".stp", ".stl")


@dataclass(frozen=True)
class Source:
    name: str
    title: str
    home: str
    license: str
    attribution: str           # шаблон; {path} — путь файла в источнике
    suffixes: tuple[str, ...]


SOURCES: dict[str, Source] = {
    "kicad": Source(
        "kicad", "KiCad 3D models (kicad-packages3D)",
        "https://gitlab.com/kicad/libraries/kicad-packages3D",
        "CC-BY-SA 4.0 с исключением для проектов (design exception): модель в вашем "
        "изделии ни к чему не обязывает; раздавать сами модели собранием — только под "
        "CC-BY-SA 4.0",
        "Модель: KiCad Libraries Team, kicad-packages3D, {path}",
        (".step", ".stp")),
    "freecad": Source(
        "freecad", "FreeCAD-library",
        "https://github.com/FreeCAD/FreeCAD-library",
        "CC-BY 3.0: при раздаче модели указывать её автора",
        "Модель из FreeCAD-library ({path}); автор — в истории файла: "
        "https://github.com/FreeCAD/FreeCAD-library/commits/HEAD/{path_q}",
        MODEL_SUFFIXES),
    "adafruit": Source(
        "adafruit", "Adafruit CAD Parts",
        "https://github.com/adafruit/Adafruit_CAD_Parts",
        "MIT: свободно, с сохранением уведомления об авторстве",
        "Модель: Adafruit Industries, Adafruit_CAD_Parts, {path}",
        MODEL_SUFFIXES),
}

_GITHUB = {"freecad": "FreeCAD/FreeCAD-library", "adafruit": "adafruit/Adafruit_CAD_Parts"}
_KICAD_API = ("https://gitlab.com/api/v4/projects/kicad%2Flibraries%2Fkicad-packages3D/"
              "repository/tree")
_KICAD_RAW = "https://gitlab.com/kicad/libraries/kicad-packages3D/-/raw/master/"
_KICAD_LIB_RE = re.compile(r"^[A-Za-z0-9_.+-]+$")


@dataclass(frozen=True)
class CatalogItem:
    source: str
    path: str                  # путь в источнике, через «/»
    name: str                  # имя файла без расширения
    url: str                   # откуда скачивается
    license: str
    attribution: str

    def as_dict(self) -> dict:
        return asdict(self)


def catalog_dir(source: str | None = None) -> Path:
    from datum.doc.datahome import data_home

    base = data_home() / "catalog"
    return base / source if source else base


def _source(name: str) -> Source:
    if name not in SOURCES:
        raise CatalogError(f"нет источника {name!r}; есть: {', '.join(SOURCES)}")
    return SOURCES[name]


def _item(source: str, path: str) -> CatalogItem:
    src = _source(source)
    if source == "kicad":
        url = _KICAD_RAW + urllib.parse.quote(path)
    else:
        url = f"https://raw.githubusercontent.com/{_GITHUB[source]}/HEAD/" + urllib.parse.quote(path)
    attribution = src.attribution.format(path=path, path_q=urllib.parse.quote(path))
    return CatalogItem(source, path, Path(path).stem, url, src.license, attribution)


# ------------------------------------------------------------------ кеш индекса
def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _read_cache(path: Path, refresh: bool) -> dict | None:
    """Индекс из кеша, если он есть, свеж и не просили обновить."""
    if refresh or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None                      # битый кеш — перекачать, это не данные человека
    if time.time() - float(data.get("fetched", 0)) > INDEX_TTL_S:
        return None
    return data


def _gitlab_tree(path: str) -> list[dict]:
    """Каталог репозитория KiCad постранично (API GitLab отдаёт по 100)."""
    out: list[dict] = []
    page = 1
    while True:
        q = urllib.parse.urlencode({"path": path, "per_page": 100, "page": page}) if path else \
            urllib.parse.urlencode({"per_page": 100, "page": page})
        data, headers = net.http_json(f"{_KICAD_API}?{q}")
        if not isinstance(data, list):
            raise CatalogError(f"GitLab вернул не список файлов: {str(data)[:120]}")
        out += data
        nxt = headers.get("x-next-page", "")
        if nxt.isdigit():
            page = int(nxt)
        elif len(data) == 100 and "x-next-page" not in headers:
            page += 1
        else:
            return out
        if page > 200:
            raise CatalogError("GitLab отдаёт страницы без конца — остановлено на 200")


def _kicad_libs(refresh: bool = False) -> list[str]:
    cache = catalog_dir("kicad") / "libs.json"
    data = _read_cache(cache, refresh)
    if data is None:
        tree = _gitlab_tree("")
        libs = sorted(e["name"][: -len(".3dshapes")] for e in tree
                      if e.get("type") == "tree" and e.get("name", "").endswith(".3dshapes"))
        if not libs:
            raise CatalogError("в kicad-packages3D не нашлось ни одной библиотеки *.3dshapes")
        data = {"fetched": time.time(), "libs": libs}
        _write_json(cache, data)
    return list(data["libs"])


def _kicad_lib(lib: str, refresh: bool = False) -> list[str]:
    if not _KICAD_LIB_RE.match(lib or ""):
        raise CatalogError(f"негодное имя библиотеки KiCad {lib!r}")
    cache = catalog_dir("kicad") / "libs" / f"{lib}.json"
    data = _read_cache(cache, refresh)
    if data is None:
        tree = _gitlab_tree(f"{lib}.3dshapes")
        paths = sorted(e["path"] for e in tree if e.get("type") == "blob"
                       and Path(e.get("name", "")).suffix.lower() in SOURCES["kicad"].suffixes)
        data = {"fetched": time.time(), "lib": lib, "paths": paths}
        _write_json(cache, data)
    return list(data["paths"])


def _kicad_indexed() -> list[str]:
    folder = catalog_dir("kicad") / "libs"
    return sorted(p.stem for p in folder.glob("*.json")) if folder.is_dir() else []


def _github_index(source: str, refresh: bool = False) -> list[str]:
    cache = catalog_dir(source) / "index.json"
    data = _read_cache(cache, refresh)
    if data is None:
        repo = _GITHUB[source]
        tree, _ = net.http_json(f"https://api.github.com/repos/{repo}/git/trees/HEAD?recursive=1")
        if not isinstance(tree, dict) or "tree" not in tree:
            raise CatalogError(f"GitHub вернул не дерево {repo}: {str(tree)[:120]}")
        suffixes = SOURCES[source].suffixes
        paths = sorted(e["path"] for e in tree["tree"] if e.get("type") == "blob"
                       and Path(e["path"]).suffix.lower() in suffixes)
        data = {"fetched": time.time(), "paths": paths,
                "truncated": bool(tree.get("truncated"))}
        _write_json(cache, data)
    return list(data["paths"])


def index(source: str, *, lib: str | None = None, full: bool = False,
          refresh: bool = True) -> dict:
    """Обновить индекс источника. Возвращает {source, files, libs?, note}.

    У KiCad: `lib` — одна библиотека, `full` — все (сотня с лишним запросов),
    иначе — только список библиотек.
    """
    _source(source)
    if source != "kicad":
        # У GitHub дерево берётся целиком одним запросом: lib и full ни к чему.
        paths = _github_index(source, refresh=refresh)
        return {"source": source, "files": len(paths), "note": ""}
    libs = _kicad_libs(refresh=refresh)
    if lib:
        if lib not in libs:
            raise CatalogError(f"в KiCad нет библиотеки {lib!r}; похожие: "
                               f"{', '.join(_similar(lib, libs)) or 'нет'}")
        return {"source": source, "libs": 1, "files": len(_kicad_lib(lib, refresh=refresh)),
                "note": f"библиотека {lib}"}
    if full:
        total = sum(len(_kicad_lib(name, refresh=refresh)) for name in libs)
        return {"source": source, "libs": len(libs), "files": total, "note": "все библиотеки"}
    return {"source": source, "libs": len(libs), "files": None,
            "note": f"список библиотек ({len(libs)}); файлы — по библиотекам, лениво"}


def _similar(word: str, names: list[str]) -> list[str]:
    import difflib

    low = word.lower()
    sub = [n for n in names if low in n.lower()]
    return sub[:5] or difflib.get_close_matches(word, names, n=5, cutoff=0.5)


# ------------------------------------------------------------------ поиск
def _flat(text: str) -> str:
    """Только буквы и цифры, нижним регистром: «NEMA_17» и «nema17» — одно."""
    return re.sub(r"[^0-9a-zа-яё]+", "", text.lower())


def _words(query: str) -> list[str]:
    return [f for f in (_flat(w) for w in re.split(r"[\s/,;]+", query)) if f]


def _lib_named(lib: str, words: list[str]) -> bool:
    """Названа ли библиотека KiCad в запросе: слово — начало части её имени.

    По частям, а не подстрокой: «c» из «usb c» иначе назвало бы 69 библиотек
    из ста, и поиск ушёл бы в сотню запросов.
    """
    tokens = [t for t in re.split(r"[_\-.]+", lib.lower()) if t]
    return any(len(w) >= 3 and any(t.startswith(w) for t in tokens) for w in words)


def search(query: str, *, source: str | None = None, limit: int = 20,
           refresh: bool = False) -> tuple[list[CatalogItem], list[str]]:
    """Найти модели: ВСЕ слова запроса — в пути файла (без учёта регистра).

    Возвращает (найденное, замечания). Порядок детерминирован: сперва совпавшие
    с именем файла, затем более короткие пути, затем по алфавиту. Замечания
    говорят, где НЕ искали (не проиндексированные библиотеки KiCad) — чтобы
    «ничего» не читалось как «такой модели нет».
    """
    words = _words(query)
    if not words:
        raise CatalogError("пустой запрос: назовите деталь словами (usb c, feather, nema17)")
    if not 1 <= int(limit) <= 500:
        raise CatalogError(f"limit {limit} вне 1…500")
    names = [source] if source else list(SOURCES)
    for n in names:
        _source(n)
    notes: list[str] = []
    found: list[CatalogItem] = []
    for name in names:
        if name == "kicad":
            libs = _kicad_libs(refresh=refresh)
            wanted = [lib for lib in libs if _lib_named(lib, words)]
            for lib in wanted[:6]:
                _kicad_lib(lib, refresh=refresh)
            if len(wanted) > 6:
                notes.append(f"KiCad: запросу отвечают {len(wanted)} библиотек, "
                             f"проиндексированы первые 6; остальные — catalog_index")
            indexed = _kicad_indexed()
            paths = [p for lib in indexed for p in _kicad_lib(lib)]
            rest = len(libs) - len(indexed)
            if rest > 0:
                notes.append(f"KiCad: искал в {len(indexed)} библиотеках из {len(libs)}; "
                             f"остальные — catalog_index source=kicad full=true или "
                             f"слово из имени библиотеки (Connector_USB → usb)")
        else:
            paths = _github_index(name, refresh=refresh)
        for p in paths:
            low = _flat(p)
            if all(w in low for w in words):
                found.append(_item(name, p))

    def rank(it: CatalogItem):
        stem = _flat(it.name)
        return (-sum(w in stem for w in words), len(it.path), it.source, it.path)

    found.sort(key=rank)
    return found[: int(limit)], notes


def find_item(source: str, path: str) -> CatalogItem:
    """Элемент каталога по источнику и пути — проверенный по индексу.

    Путь сверяется с индексом, а не берётся на веру: иначе «каталог» скачал бы
    что угодно из чужого репозитория под видом открытой модели.
    """
    _source(source)
    path = path.strip().lstrip("/")
    if ".." in path.split("/") or not path:
        raise CatalogError(f"негодный путь {path!r}")
    if source == "kicad":
        lib = path.split("/", 1)[0].removesuffix(".3dshapes")
        known = _kicad_lib(lib)
    else:
        known = _github_index(source)
    if path not in known:
        stem = Path(path).stem.lower()
        near = [p for p in known if stem and stem in p.lower()][:5]
        raise CatalogError(f"в {source} нет файла {path!r}"
                           + (f"; похожие: {', '.join(near)}" if near else
                              "; найдите его через catalog_search"))
    return _item(source, path)


# ------------------------------------------------------------------ файлы
def fetch(item: CatalogItem, *, refresh: bool = False) -> Path:
    """Скачать файл каталога в кеш (если его там нет) и вернуть путь.

    Рядом — `<файл>.origin.json`: откуда, под какой лицензией, чьё. Запись
    атомарная: оборванная загрузка не оставит полфайла под видом модели.
    """
    target = catalog_dir(item.source) / "files" / item.path
    origin = target.with_name(target.name + ".origin.json")
    if target.is_file() and origin.is_file() and not refresh:
        return target
    r = net.http_get(item.url)
    if not r.body:
        raise CatalogError(f"{item.url}: пустой файл")
    head = r.body[:400].lstrip()
    if head[:1] == b"<" or head.lower().startswith(b"version https://git-lfs"):
        raise CatalogError(f"{item.url}: вместо модели пришла страница или указатель Git LFS "
                           f"— файл в источнике не лежит как есть")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.part")
    tmp.write_bytes(r.body)
    os.replace(tmp, target)
    src = SOURCES[item.source]
    _write_json(origin, {**item.as_dict(), "source_title": src.title, "home": src.home,
                         "sha256": hashlib.sha256(r.body).hexdigest(),
                         "bytes": len(r.body),
                         "fetched": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    return target


def origin_of(path: str | Path) -> dict | None:
    """Происхождение файла, скачанного каталогом, — или None.

    Только для файлов внутри кеша каталога и только если файл тот же
    (sha256 сошёлся): `origin.json` рядом с чужим файлом — не повод писать в
    проект чужую лицензию.
    """
    path = Path(path).expanduser().resolve()
    try:
        path.relative_to(catalog_dir().resolve())
    except ValueError:
        return None
    side = path.with_name(path.name + ".origin.json")
    if not side.is_file():
        return None
    try:
        data = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if data.get("sha256") != hashlib.sha256(path.read_bytes()).hexdigest():
        return None
    return {k: data.get(k) for k in ("source", "source_title", "path", "url", "license",
                                     "attribution", "sha256", "fetched")}


_KICAD_PATH_RE = re.compile(r"(?:^|[/\\])([A-Za-z0-9_.+-]+)\.3dshapes[/\\]([^/\\]+)$")


def kicad_model(model_path: str) -> Path:
    """Модель KiCad по пути из платы — скачанный STEP в кеше.

    Плата KiCad ссылается на модель так:
    `${KICAD9_3DMODEL_DIR}/Connector_USB.3dshapes/USB_C_Receptacle_GCT_USB4085.wrl`.
    Переменная окружения отбрасывается, `.wrl` (VRML — для картинки, без
    точной формы) заменяется на `.step` — в библиотеке KiCad они лежат парой.
    Нет такой модели — `CatalogError` с похожими именами.
    """
    text = (model_path or "").strip().strip('"')
    m = _KICAD_PATH_RE.search(text)
    if not m:
        raise CatalogError(f"{model_path!r}: не путь модели KiCad (ожидается "
                           f"…/<Библиотека>.3dshapes/<Имя>.wrl|.step)")
    lib, file = m.group(1), m.group(2)
    stem = re.sub(r"\.(wrl|step|stp|wings)$", "", file, flags=re.I)
    known = _kicad_lib(lib)
    for suffix in (".step", ".stp"):
        path = f"{lib}.3dshapes/{stem}{suffix}"
        if path in known:
            return fetch(_item("kicad", path))
    near = [p for p in known if stem.lower()[:12] in p.lower()][:5]
    raise CatalogError(f"в библиотеке KiCad {lib} нет STEP для {stem!r}"
                       + (f"; похожие: {', '.join(near)}" if near else ""))
