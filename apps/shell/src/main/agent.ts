/**
 * Терминал системного Claude Code или Codex. У каждого свой CLI, настройки
 * и авторизация. Временный MCP подключается к серверу открытого проекта.
 */
import { spawn as ptySpawn, type IPty } from "node-pty";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

import { pythonExe } from "./paths";
import { Backlog } from "./backlog";
import { agentArgs, pluginDir } from "./plugin";
import { proxyEnvironment, type AgentKind, type AgentSettings } from "./agent-settings";

export const AGENT_LABELS: Record<AgentKind, string> = {
  claude: "Claude Code",
  codex: "Codex",
  opencode: "OpenCode",
};
const MCP_ARGS = ["-m", "datum.cli", "mcp", "--stdio"];

/** Где искать CLI, если путь не задан переменной окружения. */
function agentPaths(kind: AgentKind): string[] {
  const home = os.homedir();
  return [
    path.join(home, ".local", "bin", kind),
    path.join(home, ".opencode", "bin", kind),
    path.join(home, ".bun", "bin", kind),
    ...(process.env.PATH ?? "").split(path.delimiter)
      .filter((dir) => path.isAbsolute(dir)).map((dir) => path.join(dir, kind)),
    `/opt/homebrew/bin/${kind}`,
    `/usr/local/bin/${kind}`,
    `/usr/bin/${kind}`,
  ];
}

export interface AgentEndpoint {
  port: number;
  token: string;
  project: string;
}

function canExecute(file: string): boolean {
  try {
    fs.accessSync(file, fs.constants.X_OK);
    return fs.statSync(file).isFile();
  } catch {
    return false;
  }
}

function findAgent(kind: AgentKind, variable: string): string | undefined {
  const explicit = process.env[variable];
  if (explicit) {
    const file = path.resolve(explicit);
    return canExecute(file) ? file : undefined;
  }
  return agentPaths(kind).find(canExecute);
}

/** Что подготовить к запуску: аргументы CLI и добавочные переменные окружения. */
export interface AgentLaunch {
  ok: boolean;
  args?: string[];
  env?: Record<string, string>;
  error?: string;
}

export type StartResult = { ok: true; kind: AgentKind; backlog?: string } | { ok: false; error: string };

export class Agent {
  private pty: IPty | null = null;
  private dir: string | null = null;
  private provider: AgentKind | null = null;
  private readonly backlog = new Backlog();
  /** Когда запущен нынешний `claude`, мс; 0 — не запущен. */
  private started = 0;

  get running(): boolean {
    return this.pty !== null;
  }

  get kind(): AgentKind | null {
    return this.provider;
  }

  /** Время запуска идущего `claude` — чтобы не принять прошлую сессию за эту. */
  get startedAt(): number {
    return this.pty ? this.started : 0;
  }

  /**
   * Рукопожатие с токеном лежит в файле 0600 внутри случайного каталога 0700.
   * MCP-клиенту передаётся путь. Codex получает конфиг только на этот запуск.
   */
  private prepare(endpoint: AgentEndpoint, kind: AgentKind, command: string): AgentLaunch {
    const base = process.env.XDG_RUNTIME_DIR || os.tmpdir();
    this.dir = fs.mkdtempSync(path.join(base, "datum-agent-"));
    const handshake = path.join(this.dir, "handshake.json");
    fs.writeFileSync(
      handshake,
      JSON.stringify({ port: endpoint.port, token: endpoint.token,
                       pid: process.pid, project: endpoint.project }),
      { mode: 0o600, flag: "wx" },
    );
    if (kind === "codex") {
      // В каталоге проекта может лежать свой модуль datum. Берём пакет из .venv.
      return { ok: true, args: ["-I", "-m", "datum.tools.codex_adapter", "launch", command, handshake, pluginDir] };
    }
    if (kind === "opencode") {
      // OpenCode берёт список MCP из своих конфигов и переменные путей запуска
      // (OPENCODE_CONFIG / OPENCODE_CONFIG_CONTENT) в этой версии игнорирует —
      // проверено на v2.4.5 через `opencode debug config`. Поэтому запись
      // `datum` должна уже быть в личном конфиге человека, а одноразовый путь
      // рукопожатия передаётся ей через окружение: сервер MCP (`python -m
      // datum.cli mcp --stdio`) читает DATUM_HANDSHAKE при старте.
      if (!opencodeHasDatum()) {
        return {
          ok: false,
          error: "В конфиге OpenCode нет MCP-сервера datum. Добавьте его командой: " +
            `opencode mcp add datum -- ${pythonExe} -m datum.cli mcp --stdio`,
        };
      }
      return { ok: true, args: [], env: { DATUM_HANDSHAKE: handshake } };
    }
    const config = path.join(this.dir, "mcp.json");
    fs.writeFileSync(
      config,
      JSON.stringify(
        {
          mcpServers: {
            datum: {
              command: pythonExe,
              args: MCP_ARGS,
              env: { DATUM_HANDSHAKE: handshake },
            },
          },
        },
        null,
        2,
      ),
      { mode: 0o600, flag: "wx" },
    );
    return agentArgs(config);
  }

  start(
    endpoint: AgentEndpoint,
    size: { cols: number; rows: number },
    onData: (chunk: string) => void,
    onExit: (code: number) => void,
    { kind, proxy }: AgentSettings,
    attachOnly = false,
  ): StartResult {
    // Уже работает — окно перезагрузилось (упал процесс отрисовки): отдаём
    // хвост вывода, и страница показывает экран как был. Данные дальше идут
    // тем же каналом ПОСЛЕ этого ответа, так что хвост и поток не расходятся.
    if (this.pty && this.provider) {
      this.resize(size.cols, size.rows);
      return { ok: true, kind: this.provider, backlog: this.backlog.text() };
    }
    if (attachOnly) return { ok: false, error: "Сеанс агента завершился." };
    const variable = kind === "claude" ? "DATUM_CLAUDE"
      : kind === "opencode" ? "DATUM_OPENCODE"
      : "DATUM_CODEX";
    const command = findAgent(kind, variable);
    if (!command) {
      return {
        ok: false,
        error: `${AGENT_LABELS[kind]} не найден. Установите CLI или укажите путь через ${variable}.`,
      };
    }
    const env = proxyEnvironment(proxy, process.env);
    env.TERM = "xterm-256color";
    delete env.DATUM_HANDSHAKE;
    delete env.DATUM_DESKTOP_LAUNCH;   // режим окна не должен переходить к дочерним командам
    delete env.DATUM_SCENARIO;
    delete env.CODEX_THREAD_ID;

    // Метки сессии, ЗАПУСТИВШЕЙ Datum. Если Datum открыт из другого Claude
    // Code, встроенный агент унаследовал бы их и счёл себя потомком чужой
    // сессии: делил бы сокет обмена сообщениями и токен, а запись истории
    // отключалась бы с предупреждением про CLAUDE_CODE_CHILD_SESSION.
    //
    // Это именно дескрипторы сеанса, а не настройка: настройки Claude Code
    // живут в ~/.claude/settings.json, и их это не касается. Пользовательские
    // ANTHROPIC_* под правило не попадают и наследуются как прежде.
    for (const name of Object.keys(env)) {
      if (name.startsWith("CLAUDE_CODE_") ||
          name === "CLAUDECODE" ||
          name === "CLAUDE_PID" ||
          name === "CLAUDE_EFFORT" ||
          name === "CLAUDE_BRIDGE_SESSION") {
        delete env[name];
      }
    }

    let pty: IPty;
    try {
      const launch = this.prepare(endpoint, kind, command);
      if (!launch.ok) {
        this.cleanup();
        return { ok: false, error: launch.error ?? "Не удалось подготовить запуск агента." };
      }
      pty = ptySpawn(kind === "codex" ? pythonExe : command, launch.args ?? [], {
        name: "xterm-256color",
        cols: Math.max(20, size.cols),
        rows: Math.max(5, size.rows),
        // cwd — каталог проекта, поэтому Read/Edit/Grep у агента естественно
        // попадают в parts/, params/ и NOTES.md.
        cwd: endpoint.project,
        env: { ...env, ...(launch.env ?? {}) },
      });
    } catch (e) {
      this.cleanup();
      return { ok: false, error: e instanceof Error ? e.message : String(e) };
    }
    this.pty = pty;
    this.provider = kind;
    this.started = Date.now();

    // Обработчики привязаны к СВОЕМУ процессу и своим файлам (идея из Kadr).
    // `stop` не ждёт смерти процесса: убитый claude может выйти уже после
    // того, как запущен следующий, — и прежде его onExit обнулял ссылку на
    // НОВЫЙ процесс (тот оставался без управления), стирал его файлы и
    // сообщал окну «агент вышел», а его поздний вывод ложился в чужой экран.
    const dir = this.dir;
    this.backlog.clear();
    pty.onData((chunk) => {
      if (this.pty !== pty) return;
      this.backlog.push(chunk);
      onData(chunk);
    });
    pty.onExit(({ exitCode }) => {
      removeSessionDir(dir);
      if (this.pty === pty) {
        this.pty = null;
        this.provider = null;
        this.dir = null;
        onExit(exitCode);
      }
    });
    return { ok: true, kind };
  }

  write(data: string): void {
    this.pty?.write(data);
  }

  resize(cols: number, rows: number): void {
    try {
      this.pty?.resize(Math.max(20, cols), Math.max(5, rows));
    } catch {
      /* терминал мог уже закрыться — не беда */
    }
  }

  stop(): void {
    const pty = this.pty;
    this.pty = null;
    this.provider = null;
    try {
      pty?.kill();
    } catch {
      /* уже мёртв */
    }
    this.cleanup();
  }

  private cleanup(): void {
    removeSessionDir(this.dir);
    this.dir = null;
  }
}

/**
 * Есть ли в личном конфиге OpenCode запись `datum`. Проверяем именно личный
 * конфиг: свой файл эта версия CLI не принимает, а подменять чужой нельзя.
 */
function opencodeHasDatum(): boolean {
  const home = process.env.XDG_CONFIG_HOME || path.join(os.homedir(), ".config");
  const file = path.join(home, "opencode", "opencode.json");
  try {
    const cfg = JSON.parse(fs.readFileSync(file, "utf8")) as { mcp?: unknown };
    const mcp = cfg.mcp;
    return Boolean(mcp && typeof mcp === "object" && "datum" in (mcp as object));
  } catch {
    return false;
  }
}

function removeSessionDir(dir: string | null): void {
  if (!dir) return;
  try {
    fs.rmSync(dir, { recursive: true, force: true });
  } catch {
    /* не прерывать остановку агента */
  }
}
