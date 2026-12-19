# Datum + Hermes Agent

## In the Linux desktop app / В окне Datum

Установите Datum по основному README (из этого архива пропустите `git clone`) и настройте
Hermes CLI со своим провайдером. Внизу окна: **Настройки агента → Hermes → Сохранить →
Запустить Hermes**. При первом запуске проверьте путь профиля и подтвердите добавление
сервера и выбор инструментов. Для текущего проекта скажите «Покажи выделенную деталь».
Ручное копирование навыка для встроенного запуска не нужно. Только для доверенных проектов.

Install this source tree as in the main README (skip cloning when using the archive),
then set up your own [Hermes CLI](https://hermes-agent.nousresearch.com/docs) and provider.
Select Hermes in the bottom panel settings, save and start. Tested with Hermes 1.0.7 on Linux.
Set `DATUM_HERMES` to the absolute CLI path if necessary. Launch Datum with the desired
`HERMES_HOME` for a specific profile. Only open trusted projects: Datum can run project Python.

- The first launch offers `hermes mcp add` for the active profile only. Review its path,
  tools and permissions. Declining cancels launch. Existing entries are not overwritten or
  re-enabled. Registration persists for external sessions; `hermes mcp remove datum` undoes
  a registration you created here. After moving the checkout inspect `hermes mcp get datum`.
- Startup probes the configured server and checks its advertised brief and window tools.
  Profile filters still apply. The session runs `hermes chat --in <project>` without sending
  a query. A private temporary `HERMES_PREFILL_MESSAGES_FILE` takes precedence over custom
  prefill for this session. It includes the bundled design guide, reference paths and an initial
  project snapshot (including journal data sent to your provider with chat). Refresh using
  `project_brief` and `window_state`; an offline fallback is not proof of a live window.
### Критик / Stop gate

Подтвердите установку `datum-critic` в активный профиль. Признак загрузки в терминале:
`Datum: Stop-хук критика активен.` Без него не считайте проверку включённой. После
выгрузки или нарезки без вердикта агент получает указание вызвать независимого критика.
После «доработать» и изменения конструкции второй круг включает замечания первого.
Лимит автора — два круга и три блокировки на задачу, а не бесконечный запрет.

The embedded launcher asks once to copy the native plugin into the chosen profile and
run `hermes plugins enable datum-critic --no-allow-tool-override`. Check the displayed
path. It pins the Python interpreter and plugin path of this checkout. Other sessions
without the launch marker do not activate it. To revoke, run `hermes plugins disable
datum-critic`. For a moved/updated installation, disable it and move the old plugin
directory outside `plugins/` as a backup before accepting installation again. No
existing plugin is overwritten or silently re-enabled.

`pre_llm_call` forwards new tasks to Datum's own `critic-gate prompt`. Hermes 1.0.7's
public `pre_verify` skips turns without code edits, so a process-local wrapper around
`agent.turn_stop_gates._pre_verify_nudge` preserves the original check and then calls
`critic-gate stop` even for MCP-only turns. No Hermes source files change. This is a
private API: re-test after upgrading Hermes. Streaming previews can be visible before
continuation. Delegation and `critic_verdict` must be available. The gate checks recorded
verdicts, not reviewer identity. As upstream, errors, budget exhaustion and retry limits
can end a turn without approval. This is not a printing interlock. `Datum audit` requests
a separate independent audit.

## Optional: external Hermes without launching Datum

Skip MCP registration if the desktop has already added it. The standalone skill below is optional
for external chat. Use a trusted checkout and the Python environment from the main README.

## Choose exactly one profile

The commands below use `HERMES_HOME` explicitly for **every** Hermes invocation. Set `PROFILE_HOME` to the absolute home of the existing profile you actually want to change (for example `~/.hermes` for the default profile, or the named profile's directory under `~/.hermes/profiles/`). Quote all paths. Check the directory first; don't substitute a profile name for a path. You can instead use Hermes's `-p NAME` consistently for MCP commands, but the skill must still be copied to that same profile's home. See [Hermes profiles](https://hermes-agent.nousresearch.com/docs/user-guide/profiles).

```sh
# Run from the Datum checkout, in a POSIX shell.
DATUM_ROOT="$(pwd -P)"
PROFILE_HOME="$HOME/.hermes/profiles/YOUR_EXISTING_PROFILE"  # EDIT deliberately
[ -d "$PROFILE_HOME" ] && [ -f "$DATUM_ROOT/integrations/hermes/skills/datum-hermes/SKILL.md" ] && [ -x "$DATUM_ROOT/.venv/bin/python" ] || { printf '%s\n' 'Check profile, checkout and Python paths' >&2; return 1 2>/dev/null || exit 1; }
```

For the default profile, set `PROFILE_HOME="$HOME/.hermes"` instead. For testing, use a newly created disposable directory and keep it separate from your real profile. Do not copy credentials into it.

## Register MCP

First inspect the existing registration. **Stop if `datum` already exists**: inspect it and decide manually; do not overwrite another server. Then run the add command interactively and review the tools before confirming. The list includes operations that modify projects and execute project Python; only enable what you trust and retain your normal approvals. Never put a handshake, bearer token, or credentials in this command or persistent config.

```sh
HERMES_HOME="$PROFILE_HOME" hermes mcp list
HERMES_HOME="$PROFILE_HOME" hermes mcp add datum -- "$DATUM_ROOT/.venv/bin/python" -I -m datum.cli mcp --stdio
HERMES_HOME="$PROFILE_HOME" hermes mcp get datum --json
HERMES_HOME="$PROFILE_HOME" hermes mcp test datum
```

The add command starts the server to discover tools and prompts for confirmation; cancel if unsure. Hermes versions may differ: consult `hermes mcp add --help` and the [MCP guide](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp). Long Datum operations can exceed client defaults; configure an appropriate MCP tool timeout in the chosen profile using the current Hermes documentation if needed. Do not weaken approval settings to work around setup.

## Install the Hermes-specific skill

Hermes's local skill install is a copy, not `hermes skills install` on a directory. This uses a fresh directory and **fails instead of overwriting** an existing skill; inspect an existing copy manually before replacing it. The skill is self-contained and refers to upstream reference material in the checkout.

```sh
mkdir -p "$PROFILE_HOME/skills"
if mkdir "$PROFILE_HOME/skills/datum-hermes"; then
  cp "$DATUM_ROOT/integrations/hermes/skills/datum-hermes/SKILL.md" "$PROFILE_HOME/skills/datum-hermes/SKILL.md"
else
  printf '%s\n' 'Skill destination exists or cannot be created; nothing copied.' >&2
fi
HERMES_HOME="$PROFILE_HOME" hermes skills list --source local
```

If copying fails, inspect the incomplete directory before retrying; do not remove or replace unknown user data. Start a **new** Hermes session with that same profile/home when convenient; no application restart is performed by this setup. Skill availability and MCP tool availability also depend on profile toolsets and skill enablement. Ask the agent to load `datum-hermes`; verify the discovered Datum tools rather than assuming registration implies usage.

## Project and window context

Give Hermes the absolute path of the intended project and ask it to call `project_brief`. Without `DATUM_HANDSHAKE`, supply `project` explicitly on every project-scoped tool call; changing cwd alone does not provide it. For 'this part' or an on-screen measurement, ask for `window_state`. If a matching live Datum server is discoverable, calls route to it; otherwise they run locally. A successful call does not prove that the window received it. Both processes must see the same project path and runtime directory. The private handshake/announcement files contain authentication material: do not expose or paste them.

External MCP-only sessions do not install or activate the embedded Stop gate.
See [Hermes hooks](https://hermes-agent.nousresearch.com/docs/user-guide/features/hooks)
and [security](../../docs/security.md).
