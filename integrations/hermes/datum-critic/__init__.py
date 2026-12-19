"""Ограниченная проверка завершения хода только для Hermes CLI внутри Datum."""

import inspect
import json
import os
import subprocess
import sys
from pathlib import Path


def install(register_hook, gates, project, python, plugin):
    # Hermes 1.0.7 вызывает публичный pre_verify только после правок кода.
    # Выгрузка через MCP — не правка. Сохраняем исходную проверку и продолжаем
    # ход штатным механизмом, не имитируя правки и не завершая ответ.
    original = gates._pre_verify_nudge
    inspect.signature(original).bind(None, "", 0)
    active = set()

    def gate(event, prompt=""):
        env = os.environ.copy()
        env.pop("CLAUDE_PROJECT_DIR", None)
        result = subprocess.run([python, "-I", "-m", "datum.cli", "critic-gate", event],
                                cwd=project, env=env, input=json.dumps({"prompt": prompt}),
                                encoding="utf-8", stdout=subprocess.PIPE, timeout=20, check=True)
        return json.loads(result.stdout) if result.stdout.strip() else None

    def prompt(session_id="", user_message="", parent_session_id="", **kwargs):
        if not session_id or parent_session_id or not isinstance(user_message, str):
            return
        if user_message.lstrip().startswith(("[ASYNC DELEGATION ", "[IMPORTANT: ",
                                              "[INTERNAL NOTIFICATION", "[Subagent", "[SUBAGENT")):
            # Фоновый результат возвращает управление родительскому агенту.
            # Это не новая задача: счётчик блокировок и кругов не сбрасываем.
            return
        try:
            gate("prompt", user_message)
            active.add(session_id)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return {"action": "block", "message": f"Datum: ошибка запуска критика: {exc}"}

    def stop(agent, final_response, attempt):
        prior = original(agent, final_response, attempt)
        if (prior or getattr(agent, "_parent_session_id", None)
                or getattr(agent, "session_id", None) not in active):
            return prior
        try:
            decision = gate("stop")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f"Datum: проверка критика не выполнена: {exc}", file=sys.stderr)
            return None
        if not decision or decision.get("decision") != "block":
            return None
        role = f"через delegate_task (роль {plugin}/agents/critic.md)"
        reason = decision["reason"].replace("datum:critic (инструмент Agent/Task)", role)
        return (reason.replace("datum:critic", role) + f" Проект: {project}. Передайте путь критику. "
                "Не ставьте вердикт сами. Дождитесь critic_verdict независимого субагента; "
                "если он недоступен, явно сообщите, что проверка не состоялась.")

    register_hook("pre_llm_call", prompt)
    gates._pre_verify_nudge = stop
    return stop


def register(ctx):
    # Метка одноразовая: не наследуется дочерними процессами.
    marker = os.environ.pop("DATUM_HERMES_PROJECT", "")
    if not marker or Path(marker) != Path.cwd() or not (Path(marker) / "datum.toml").is_file():
        return
    from agent import turn_stop_gates

    binding = json.loads(Path(__file__).with_name("binding.json").read_text(encoding="utf-8"))
    install(ctx.register_hook, turn_stop_gates, Path(marker), binding["python"], binding["plugin"])
    print("Datum: Stop-хук критика активен.", file=sys.stderr, flush=True)
