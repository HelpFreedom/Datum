"""Каталог готовых моделей — без сети: urllib подменён.

Сеть подменяется на уровне открывателя urllib (`net._opener`), а не функций
каталога: так проверяются и разбор ответов GitLab/GitHub, и честные отказы
(нет связи, предел запросов) — та же дорога, что в жизни.
"""

from __future__ import annotations

import asyncio
import io
import json
import urllib.error

import pytest
import trimesh

KICAD_TREE = "https://gitlab.com/api/v4/projects/kicad%2Flibraries%2Fkicad-packages3D/repository/tree"


class _Resp(io.BytesIO):
    def __init__(self, body: bytes, url: str, headers: dict | None = None):
        super().__init__(body)
        self.headers = headers or {}
        self._url = url

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeNet:
    """Ответы по адресам; всё прочее — 404. Считает запросы."""

    def __init__(self, routes: dict):
        self.routes = routes
        self.calls: list[str] = []

    def open(self, req, timeout=None):
        url = req.full_url
        self.calls.append(url)
        for prefix, answer in self.routes.items():
            if url.startswith(prefix):
                if isinstance(answer, Exception):
                    raise answer
                body, headers = answer if isinstance(answer, tuple) else (answer, {})
                if not isinstance(body, bytes):
                    body = json.dumps(body).encode()
                return _Resp(body, url, headers)
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)


def _stl_bytes() -> bytes:
    return trimesh.creation.box(extents=(4, 6, 8)).export(file_type="stl")


@pytest.fixture
def net(monkeypatch, tmp_path):
    monkeypatch.setenv("DATUM_DATA_HOME", str(tmp_path / "data"))
    from datum.catalog import net as N

    fake = FakeNet({})
    monkeypatch.setattr(N, "_opener", lambda: fake)
    return fake


def _kicad_routes(fake: FakeNet, step: bytes = b"ISO-10303-21;\n"):
    fake.routes.update({
        f"{KICAD_TREE}?path=Connector_USB.3dshapes": [
            {"type": "blob", "name": "USB_C_Receptacle_GCT_USB4085.step",
             "path": "Connector_USB.3dshapes/USB_C_Receptacle_GCT_USB4085.step"},
            {"type": "blob", "name": "USB_C_Receptacle_GCT_USB4085.wrl",
             "path": "Connector_USB.3dshapes/USB_C_Receptacle_GCT_USB4085.wrl"},
            {"type": "blob", "name": "USB_A_Molex.step",
             "path": "Connector_USB.3dshapes/USB_A_Molex.step"}],
        f"{KICAD_TREE}?per_page": [
            {"type": "tree", "name": "Connector_USB.3dshapes", "path": "Connector_USB.3dshapes"},
            {"type": "tree", "name": "Button_Switch_SMD.3dshapes", "path": "x"},
            {"type": "blob", "name": "README.md", "path": "README.md"}],
        "https://gitlab.com/kicad/libraries/kicad-packages3D/-/raw/master/": step,
    })


def test_kicad_search_indexes_the_named_library_lazily(net):
    from datum.catalog import search

    _kicad_routes(net)
    items, notes = search("usb c gct", source="kicad")
    assert [i.path for i in items] == ["Connector_USB.3dshapes/USB_C_Receptacle_GCT_USB4085.step"]
    assert "CC-BY-SA 4.0" in items[0].license and "KiCad" in items[0].attribution
    # Не проиндексированная библиотека — названа в замечаниях, а не молчит.
    assert any("1 библиотеках из 2" in n for n in notes)
    # Повтор — из кеша, без сети.
    before = len(net.calls)
    search("molex", source="kicad")
    assert len(net.calls) == before


def test_kicad_model_path_from_a_board_fetches_step_with_origin(net):
    from datum.catalog import kicad_model, origin_of

    _kicad_routes(net, b"ISO-10303-21;\nHEADER;\n")
    path = kicad_model("${KICAD9_3DMODEL_DIR}/Connector_USB.3dshapes/"
                       "USB_C_Receptacle_GCT_USB4085.wrl")
    assert path.name == "USB_C_Receptacle_GCT_USB4085.step"
    assert path.read_bytes().startswith(b"ISO-10303-21")
    origin = origin_of(path)
    assert origin["source"] == "kicad" and origin["url"].endswith(".step")
    # Подменённый файл — уже не тот, чьё происхождение записано.
    path.write_bytes(b"ISO-10303-21; other")
    assert origin_of(path) is None


def test_kicad_model_unknown_names_neighbours(net):
    from datum.catalog import CatalogError, kicad_model

    _kicad_routes(net)
    with pytest.raises(CatalogError, match="нет STEP"):
        kicad_model("Connector_USB.3dshapes/USB_C_Nonexistent.wrl")
    with pytest.raises(CatalogError, match="не путь модели KiCad"):
        kicad_model("/etc/passwd")


def test_offline_is_an_error_not_an_empty_result(net):
    from datum.catalog import CatalogError, search

    net.routes["https://"] = urllib.error.URLError("Name or service not known")
    with pytest.raises(CatalogError, match="нет связи"):
        search("feather", source="adafruit")


def test_github_rate_limit_is_explained(net):
    from datum.catalog import CatalogError, search

    net.routes["https://api.github.com/"] = urllib.error.HTTPError(
        "u", 403, "rate limit", {"X-RateLimit-Remaining": "0"}, None)
    with pytest.raises(CatalogError, match="предел запросов"):
        search("nema 17", source="freecad")


def test_github_search_and_import_into_project(net, tmp_path, monkeypatch):
    from datum.doc.scaffold import init_project
    from datum.tools import ops_catalog
    from datum.tools.ops_catalog import catalog_import, catalog_search

    net.routes.update({
        "https://api.github.com/repos/adafruit/Adafruit_CAD_Parts/git/trees/HEAD": {
            "tree": [{"type": "blob", "path": "4884 Feather RP2040/4884 Feather RP2040.stl"},
                     {"type": "blob", "path": "4884 Feather RP2040/README.md"},
                     {"type": "tree", "path": "4884 Feather RP2040"}],
            "truncated": False},
        "https://raw.githubusercontent.com/adafruit/Adafruit_CAD_Parts/HEAD/": _stl_bytes(),
    })
    found = asyncio.run(catalog_search(query="feather rp2040", source="adafruit"))
    assert "error" not in found, found
    assert [i["path"] for i in found["items"]] == ["4884 Feather RP2040/4884 Feather RP2040.stl"]
    assert found["items"][0]["license"].startswith("MIT")

    # Импорт — на месте, без воркера (в жизни — воркер без сети).
    # Операция синхронна внутри цикла событий — свой цикл импорту даёт поток.
    from concurrent.futures import ThreadPoolExecutor

    def in_place(fn, kwargs, headroom):
        with ThreadPoolExecutor(1) as pool:
            return pool.submit(lambda: asyncio.run(fn(**kwargs))).result()

    monkeypatch.setattr(ops_catalog, "_run_import", in_place)
    root = tmp_path / "проект"
    init_project(root)
    out = asyncio.run(catalog_import(project=str(root), source="adafruit",
                                     item="4884 Feather RP2040/4884 Feather RP2040.stl",
                                     name="feather"))
    assert "error" not in out, out
    meta = json.loads((root / "imported" / "feather" / "meta.json").read_text(encoding="utf-8"))
    assert meta["origin"]["license"].startswith("MIT")
    assert "Adafruit" in meta["origin"]["attribution"]
    assert "ЛИЦЕНЗИЯ: MIT" in out["report"]

    # Путь не из индекса не скачивается: каталог — не прокси к любому файлу.
    bad = asyncio.run(catalog_import(project=str(root), source="adafruit", item="../secret.stl"))
    assert "error" in bad


def test_index_cache_ttl_and_refresh(net, monkeypatch):
    from datum.catalog import core

    net.routes["https://api.github.com/repos/FreeCAD/FreeCAD-library/git/trees/HEAD"] = {
        "tree": [{"type": "blob", "path": "Electrical Parts/Motors/NEMA_17.step"}]}
    assert core.search("nema17", source="freecad")[0][0].path.endswith("NEMA_17.step")
    calls = len(net.calls)
    core.search("nema 17", source="freecad")
    assert len(net.calls) == calls                       # свежий кеш
    core.search("nema", source="freecad", refresh=True)
    assert len(net.calls) == calls + 1                   # просили обновить
    monkeypatch.setattr(core, "INDEX_TTL_S", -1)
    core.search("nema", source="freecad")
    assert len(net.calls) == calls + 2                   # устарел


def test_proxy_only_when_set(monkeypatch):
    import urllib.request

    from datum.catalog import net as N

    monkeypatch.delenv("DATUM_PROXY", raising=False)
    plain = N._opener()
    assert not any(isinstance(h, urllib.request.ProxyHandler) and h.proxies.get("https")
                   == "http://p:1" for h in plain.handlers)
    monkeypatch.setenv("DATUM_PROXY", "http://p:1")
    opener = N._opener()
    assert any(isinstance(h, urllib.request.ProxyHandler) and h.proxies.get("https") == "http://p:1"
               for h in opener.handlers)


def test_catalog_item_is_not_taken_for_a_file_on_disk():
    """Путь В КАТАЛОГЕ — не путь на диске. Слой MCP делает абсолютными аргументы
    с именами из `_PATH_ARGS`; назови аргумент `path` — и «3968 Speaker 40mm/…»
    приезжал в операцию как «/home/…/проект/3968 Speaker 40mm/…» (живой отказ
    catalog_import в окне)."""
    import inspect

    from datum.tools.registry import OPS
    from datum.tools.remote import _PATH_ARGS

    for name in ("catalog_fetch", "catalog_import"):
        args = set(inspect.signature(OPS[name].fn).parameters)
        assert "item" in args and not args & set(_PATH_ARGS), (name, args)
