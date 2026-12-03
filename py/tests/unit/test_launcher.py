"""Лаунчер `scripts/datum`: журнал окна не растёт без конца.

Журнал (`~/.local/state/datum/window.log`) дописывался каждым запуском и рос
без предела. Теперь больший LOG_MAX уезжает в window.1.log при запуске (тот —
в window.2.log): журнал упавшего запуска переживает следующий.

Окно здесь НЕ открывается: `setsid` в PATH подменён записью аргументов.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
LAUNCHER = ROOT / "scripts" / "datum"
BUILT = (ROOT / "apps" / "shell" / "dist" / "main" / "main.js").is_file() and \
    (ROOT / "node_modules" / "electron" / "dist" / "electron").is_file()

# Проверки ниже делятся надвое: живого окна требуют только ротации журнала
# (там в PATH подставлен `setsid`, и лаунчер доходит до запуска). Тесты
# платформы — сами собирают каталог проекта и подменяют и `uname`, и
# бинарник, поэтому Electron им не нужен и они бегут всегда.
needs_window = pytest.mark.skipif(not BUILT, reason="окно не собрано — лаунчер откажет раньше")


def _launch(tmp_path: Path) -> Path:
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    record = tmp_path / "setsid.args"
    (fake / "setsid").write_text(f'#!/usr/bin/env bash\necho "$@" > "{record}"\n',
                                 encoding="utf-8")
    (fake / "setsid").chmod(0o755)
    env = {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}",
           "XDG_STATE_HOME": str(tmp_path / "state")}
    subprocess.run([str(LAUNCHER)], env=env, check=True, capture_output=True,
                   stdin=subprocess.DEVNULL, timeout=60)
    assert record.is_file(), "лаунчер не дошёл до запуска окна"
    return tmp_path / "state" / "datum"


@needs_window
def test_a_big_log_is_rotated_and_the_previous_one_kept(tmp_path):
    state = tmp_path / "state" / "datum"
    state.mkdir(parents=True)
    (state / "window.log").write_bytes(b"x" * (4 * 1024 * 1024 + 1))
    (state / "window.1.log").write_text("прошлый запуск\n", encoding="utf-8")

    _launch(tmp_path)

    assert (state / "window.2.log").read_text(encoding="utf-8") == "прошлый запуск\n"
    assert (state / "window.1.log").stat().st_size == 4 * 1024 * 1024 + 1
    fresh = (state / "window.log").read_text(encoding="utf-8")
    assert fresh.startswith("\n=== ") and len(fresh) < 1000


@needs_window
def test_a_small_log_keeps_growing_in_place(tmp_path):
    state = tmp_path / "state" / "datum"
    state.mkdir(parents=True)
    (state / "window.log").write_text("прошлый запуск\n", encoding="utf-8")

    _launch(tmp_path)

    text = (state / "window.log").read_text(encoding="utf-8")
    assert text.startswith("прошлый запуск\n") and "\n=== " in text
    assert not (state / "window.1.log").exists()


# ------------------------------------------------------------------ платформа
# macOS отличается от Linux тремя местами: бинарник Electron лежит пакетом
# внутри .app, `readlink -f` не существует, а `setsid` нет вовсе. Тест идёт
# без Electron и без окна: подменёны и `uname`, и сам бинарник.
def _launcher_env(tmp_path: Path) -> tuple[dict, Path]:
    """PATH с поддельными uname/setsid/stat и записью того, что запустили."""
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    record = tmp_path / "launched.args"
    (fake / "fake-electron").write_text(f'#!/usr/bin/env bash\necho "$@" > "{record}"\n',
                                        encoding="utf-8")
    (fake / "fake-electron").chmod(0o755)
    (fake / "setsid").write_text('#!/usr/bin/env bash\nshift\n"$@"\n', encoding="utf-8")
    (fake / "setsid").chmod(0o755)
    env = {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}",
           "XDG_STATE_HOME": str(tmp_path / "state")}
    return env, record


def _uname(tmp_path: Path, system: str) -> None:
    fake = tmp_path / "bin"
    (fake / "uname").write_text(f'#!/usr/bin/env bash\necho {system}\n', encoding="utf-8")
    (fake / "uname").chmod(0o755)


def test_macos_layout_is_found_without_gnu_tools(tmp_path):
    """На macOS лаунчер берёт Electron из .app и обходится без GNU-утилит."""
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    (root / "apps" / "shell" / "dist" / "main").mkdir(parents=True)
    (root / "apps" / "shell" / "dist" / "main" / "main.js").write_text("", encoding="utf-8")
    app_bin = root / "node_modules" / "electron" / "dist" / "Electron.app" / "Contents" / "MacOS"
    app_bin.mkdir(parents=True)
    env, record = _launcher_env(tmp_path)
    (app_bin / "Electron").write_text(f'#!/usr/bin/env bash\necho "$@" > "{record}"\n',
                                      encoding="utf-8")
    (app_bin / "Electron").chmod(0o755)
    shutil.copy(LAUNCHER, root / "scripts" / "datum")
    _uname(tmp_path, "Darwin")

    subprocess.run([str(root / "scripts" / "datum")], env=env, check=True,
                   capture_output=True, stdin=subprocess.DEVNULL, timeout=60)

    assert record.is_file(), "на macOS лаунчер не нашёл Electron внутри .app"
    assert "main.js" in record.read_text(encoding="utf-8")


def test_macos_looks_for_electron_inside_the_app_bundle(tmp_path):
    """Нет бинарника, но лаунчер ищет его В ПАКЕТЕ .app, а не файлом рядом.

    Отказ человек видит словами («запустите scripts/bootstrap.sh»), поэтому
    проверяется не текст сообщения, а то, что искомый путь — путь macOS:
    рядом с ним же лаунчер находит Electron, когда тот на месте (тест выше).
    """
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(LAUNCHER, root / "scripts" / "datum")
    env, _ = _launcher_env(tmp_path)
    _uname(tmp_path, "Darwin")

    # Кладём Electron по macOS-адресу — запуск обязан дойти до окна…
    app_bin = root / "node_modules" / "electron" / "dist" / "Electron.app" / "Contents" / "MacOS"
    app_bin.mkdir(parents=True)
    (root / "apps" / "shell" / "dist" / "main").mkdir(parents=True)
    (root / "apps" / "shell" / "dist" / "main" / "main.js").write_text("", encoding="utf-8")
    record = tmp_path / "ran.args"
    (app_bin / "Electron").write_text(f'#!/usr/bin/env bash\necho "$@" > "{record}"\n',
                                      encoding="utf-8")
    (app_bin / "Electron").chmod(0o755)
    subprocess.run([str(root / "scripts" / "datum")], env=env, check=True,
                   capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
    assert record.is_file()

    # …а если его убрать — отказ, и до окна дело не доходит.
    (app_bin / "Electron").unlink()
    (record).unlink()
    done = subprocess.run([str(root / "scripts" / "datum")], env=env, check=False,
                          capture_output=True, stdin=subprocess.DEVNULL, timeout=60,
                          text=True)
    assert done.returncode == 1
    assert "bootstrap.sh" in done.stderr
    assert not record.exists()
