"""Сеть каталога: urllib, честные ошибки, никакой тишины.

Каталог — единственное место Datum, которое ходит в сеть само (скрипту детали
сеть запрещена перилами). Поэтому правила здесь строгие:

* нет сети — `CatalogError` с причиной, а не пустой список: «ничего не нашлось»
  и «не смогли спросить» — разные ответы, и агент должен их различать;
* прокси — только если он задан: `DATUM_PROXY` (свой, главнее) или обычные
  `HTTPS_PROXY`/`HTTP_PROXY`, которые urllib читает сам; иначе напрямую;
* предел ответа — чтобы чужой сервер не залил память (модель платы — единицы
  МБ, дерево репозитория — десятки).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass

__all__ = ["CatalogError", "http_get", "http_json", "Response", "USER_AGENT", "MAX_BYTES"]

USER_AGENT = "Datum-catalog/1 (+https://github.com/HelpFreedom/Datum)"

#: Больше этого ответ не читается: самая тяжёлая модель KiCad (разъёмы с
#: сотней выводов) — около 30 МБ STEP.
MAX_BYTES = 200 * 1024 * 1024

TIMEOUT_S = 30


class CatalogError(RuntimeError):
    """Каталог не ответил, ответил не то или запрос негоден."""


@dataclass
class Response:
    body: bytes
    headers: dict[str, str]
    url: str


def _opener():
    proxy = os.environ.get("DATUM_PROXY")
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()


def http_get(url: str, *, accept: str = "*/*", max_bytes: int = MAX_BYTES) -> Response:
    """GET по HTTPS. Отказ — `CatalogError` с кодом и тем, что с ним делать."""
    if not url.startswith("https://"):
        raise CatalogError(f"каталог ходит только по HTTPS, а не {url!r}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    try:
        with _opener().open(req, timeout=TIMEOUT_S) as r:
            body = r.read(max_bytes + 1)
            headers = {k.lower(): v for k, v in r.headers.items()}
            final = r.geturl()
    except urllib.error.HTTPError as e:
        headers = {k.lower(): v for k, v in (e.headers or {}).items()}
        if e.code in (403, 429) and headers.get("x-ratelimit-remaining") == "0":
            reset = headers.get("x-ratelimit-reset", "")
            when = ""
            if reset.isdigit():
                import time
                when = f" — сброс через {max(0, int(reset) - int(time.time())) // 60 + 1} мин"
            raise CatalogError(
                f"исчерпан предел запросов к {url.split('/')[2]} без входа (GitHub даёт 60 "
                f"в час){when}. Готовый индекс в кеше работает и без сети") from e
        if e.code == 404:
            raise CatalogError(f"нет такого файла в каталоге: {url} (HTTP 404)") from e
        raise CatalogError(f"{url}: сервер ответил HTTP {e.code} {e.reason}") from e
    except urllib.error.URLError as e:
        raise CatalogError(
            f"нет связи с {url.split('/')[2]}: {e.reason}. Каталог моделей скачивает их "
            f"по сети; прокси — переменной DATUM_PROXY") from e
    except (TimeoutError, OSError) as e:
        raise CatalogError(f"{url}: {e}") from e
    if len(body) > max_bytes:
        raise CatalogError(f"{url}: ответ больше {max_bytes // (1024 * 1024)} МБ — не читаю")
    return Response(body, headers, final)


def http_json(url: str):
    r = http_get(url, accept="application/json")
    try:
        return json.loads(r.body.decode("utf-8")), r.headers
    except ValueError as e:
        raise CatalogError(f"{url}: ответ не JSON ({r.body[:80]!r}…)") from e
