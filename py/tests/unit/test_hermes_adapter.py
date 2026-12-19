import json
from pathlib import Path

import pytest

from datum.tools import hermes_adapter as adapter

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("listing", ["not json", "{}", '[{"name":"datum","enabled":false,"transport":"stdio"}]',
                                     '[{"name":"datum","enabled":true,"transport":"http"}]'])
def test_invalid_registration_is_not_absence(listing):
    with pytest.raises(ValueError):
        adapter.registered(listing)


def test_missing_vs_ready():
    assert not adapter.registered("[]")
    assert adapter.registered('[{"name":"datum","transport":"stdio","enabled":true}]')


def test_session_context(tmp_path):
    file = tmp_path / "private context.json"
    project = ROOT / "examples/hello"
    adapter.prepare_context(file, project, ROOT / "plugin")
    assert file.stat().st_mode & 0o777 == 0o600
    messages = json.loads(file.read_text())
    assert [m["role"] for m in messages] == ["user", "assistant"]
    body = messages[0]["content"]
    for key in (str(project), "window_state", "delegate_task", "ПРОЕКТ DATUM", "references/build.md"):
        assert key in body
    assert "datum:critic" not in body
    with pytest.raises(FileExistsError):
        adapter.prepare_context(file, project, ROOT / "plugin")

def test_cancel_never_writes_profile(monkeypatch, tmp_path):
    calls = []

    def read(cmd, **kwargs):
        calls.append(cmd[1:])
        return "[]" if cmd[1] == "mcp" else str(tmp_path / "config.yaml")

    monkeypatch.setattr(adapter.subprocess, "check_output", read)
    monkeypatch.setattr("builtins.input", lambda _: "")
    with pytest.raises(ValueError, match="отменено"):
        adapter.ensure_server("hermes", tmp_path)
    assert calls == [["mcp", "list", "--json"], ["config", "path"]]
    assert not list(tmp_path.iterdir())


def test_wrong_stdio_server(monkeypatch, tmp_path):
    def read(cmd, **kwargs):
        if "list" in cmd:
            return '[{"name":"datum","enabled":true,"transport":"stdio"}]'
        return '{"probe":{"ok":true,"tools":[{"name":"something_else"}]}}'

    monkeypatch.setattr(adapter.subprocess, "check_output", read)
    with pytest.raises(ValueError, match="project_brief"):
        adapter.ensure_server("/bin/true", tmp_path)


def test_hermes_stop_gate_without_code_edits(cube, monkeypatch):
    import runpy
    import sys
    from types import SimpleNamespace
    from datum.doc import critic

    module = runpy.run_path(str(ROOT / "integrations/hermes/datum-critic/__init__.py"))
    hooks = {}
    gates = SimpleNamespace(_pre_verify_nudge=lambda agent, final_response, attempt: None)
    hook = module["install"](hooks.__setitem__, gates, cube, sys.executable, ROOT / "plugin")
    parent = SimpleNamespace(session_id="main", _turn_file_mutation_paths=set())
    child = SimpleNamespace(session_id="child", _parent_session_id="main")
    hooks["pre_llm_call"](session_id="main", user_message="export", platform="cli")
    assert hook(parent, "done", 0) is None
    (cube / "output").mkdir(exist_ok=True)
    (cube / "output/cube.stl").write_bytes(b"fixture")
    assert hook(child, "done", 0) is None
    reason = hook(parent, "done", 0)
    assert "delegate_task" in reason and "critic_verdict" in reason and "Agent/Task" not in reason
    hooks["pre_llm_call"](session_id="child", parent_session_id="main", user_message="review")
    hooks["pre_llm_call"](session_id="main", user_message="[IMPORTANT: Background process finished]")
    hooks["pre_llm_call"](session_id="main", user_message="[ASYNC DELEGATION COMPLETE — test]")
    assert critic.load_state(cube)["task"]["blocks"] == 1
    critic.record(cube, "доработать", ["толщина"])
    assert hook(parent, "done", 1) is None
    part = cube / "parts/cube.py"
    part.write_text(part.read_text() + "\n# revised")
    assert "толщина" in hook(parent, "done", 1)
    critic.record(cube, "принято", [])
    assert hook(parent, "done", 2) is None
    hooks["pre_llm_call"](session_id="main", user_message="new task")
    assert critic.load_state(cube)["task"]["blocks"] == 0


def test_critic_install_respects_consent_and_existing_files(tmp_path, monkeypatch):
    monkeypatch.setattr(adapter.subprocess, "check_output", lambda *a, **k: str(tmp_path / "config.yaml"))
    monkeypatch.setattr("builtins.input", lambda _: "n")
    with pytest.raises(ValueError, match="отменён"):
        adapter.ensure_critic("hermes", ROOT / "plugin")
    assert not (tmp_path / "plugins").exists()
    target = tmp_path / "plugins/datum-critic"
    target.mkdir(parents=True)
    code = target / "__init__.py"
    code.write_text("# local version")
    with pytest.raises(ValueError, match="Другая версия"):
        adapter.ensure_critic("hermes", ROOT / "plugin")
    assert code.read_text() == "# local version"
