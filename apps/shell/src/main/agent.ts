/**
 * Терминал системного OpenCode или Antigravity CLI (agy). У каждого свой CLI,
 * настройки и авторизация. Временный MCP подключается к серверу открытого проекта.
 */
import { execFileSync } from "node:child_process";
import { spawn as ptySpawn, type IPty } from "node-pty";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

import { pythonExe } from "./paths";
import { Backlog } from "./backlog";
import { sessionPlugin } from "./agy";
import { config as opencodeConfig } from "./opencode";
import { skillsDir } from "./plugin";
import { proxyEnvironment, type AgentKind, type AgentSettings } from "./agent-settings";

export const AGENT_LABELS: Record<AgentKind, string> = {
  opencode: "OpenCode",
  agy: "Antigravity CLI",
};
const MCP_ARGS = ["-m", "datum.cli", "mcp", "--stdio"];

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
  const candidates = [
    path.join(os.homedir(), ".local", "bin", kind),
    ...(process.env.PATH ?? "").split(path.delimiter)
      .filter((dir) => path.isAbsolute(dir)).map((dir) => path.join(dir, kind)),
    `/usr/local/bin/${kind}`,
    `/usr/bin/${kind}`,
  ];
  return candidates.find(canExecute);
}

export type StartResult = { ok: true; kind: AgentKind; backlog?: string } | { ok: false; error: string };

export class Agent {
  private pty: IPty | null = null;
  private dir: string | null = null;
  private provider: AgentKind | null = null;
  private readonly backlog = new Backlog();
  /** Когда запущен нынешний агент, мс; 0 — не запущен. */
  private started = 0;
  /** Временный конфиг OpenCode в каталоге сеанса. */
  private config: string | null = null;
  /** Сервер Datum, добавленный нами в пользовательский конфиг agy. */
  private agyServer = false;
  private command = "";

  get running(): boolean {
    return this.pty !== null;
  }

  get kind(): AgentKind | null {
    return this.provider;
  }

  /** Время запуска идущего агента — чтобы не принять прошлую сессию за эту. */
  get startedAt(): number {
    return this.pty ? this.started : 0;
  }

  /**
   * Рукопожатие с токеном лежит в файле 0600 внутри случайного каталога 0700.
   * MCP-клиенту передаётся путь к нему.
   */
  private prepare(
    endpoint: AgentEndpoint, kind: AgentKind, command: string,
  ): { ok: true; args: string[] } | { ok: false; error: string } {
    const base = process.env.XDG_RUNTIME_DIR || os.tmpdir();
    const dir = fs.mkdtempSync(path.join(base, "datum-agent-"));
    this.dir = dir;
    const handshake = path.join(dir, "handshake.json");
    fs.writeFileSync(
      handshake,
      JSON.stringify({ port: endpoint.port, token: endpoint.token,
                       pid: process.pid, project: endpoint.project }),
      { mode: 0o600, flag: "wx" },
    );

    if (kind === "opencode") {
      const skill = path.join(skillsDir, "datum", "SKILL.md");
      if (!fs.existsSync(skill)) {
        return {
          ok: false,
          error: `нет навыка Datum: ${skill} — без него агент не знал бы правил работы с проектом`,
        };
      }
      const config = path.join(dir, "opencode.json");
      fs.writeFileSync(
        config,
        JSON.stringify(opencodeConfig(handshake, pythonExe), null, 2),
        { mode: 0o600, flag: "wx" },
      );
      this.config = config;
      // Свой сервер, а не общий фоновый: временный конфиг из OPENCODE_CONFIG
      // читает только запущенный с ним процесс, общий сервис окружение
      // клиента не видит.
      return { ok: true, args: ["--standalone"] };
    }

    // У agy нет временного MCP-конфига: его серверы живут в пользовательском
    // mcp_config.json. Datum добавляется туда на время сеанса и убирается при
    // выходе; уже объявленный чужой сервер datum не трогается.
    if (!this.addAgyServer(command, handshake)) {
      return { ok: false, error: "agy не принял MCP-сервер Datum." };
    }
    // Навык и независимые проверяющие приходят плагином из каталога сеанса.
    sessionPlugin(dir);
    return { ok: true, args: ["--add-dir", dir] };
  }

  /** Добавить сервер Datum в конфиг agy. false — agy не дал этого сделать. */
  private addAgyServer(command: string, handshake: string): boolean {
    let listed = "";
    try {
      listed = execFileSync(command, ["mcp", "list"], { encoding: "utf8", timeout: 15_000 });
    } catch {
      /* список не прочитался — пробуем добавить */
    }
    if (/^datum\s/m.test(listed)) return true;      // чужой сервер datum: не трогаем
    try {
      execFileSync(command, [
        "mcp", "add", "--env", `DATUM_HANDSHAKE=${handshake}`,
        "datum", pythonExe, ...MCP_ARGS,
      ], { timeout: 15_000, stdio: "ignore" });
      this.agyServer = true;
      return true;
    } catch {
      return false;
    }
  }

  private removeAgyServer(): void {
    if (!this.agyServer) return;
    this.agyServer = false;
    try {
      execFileSync(this.command, ["mcp", "remove", "datum"], { timeout: 15_000, stdio: "ignore" });
    } catch {
      /* agy занят или обновлён — убрать не вышло */
    }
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
    const variable = kind === "opencode" ? "DATUM_OPENCODE" : "DATUM_AGY";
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

    // Метки сеанса, ЗАПУСТИВШЕГО Datum. Если Datum открыт из другого агента,
    // встроенный унаследовал бы их и счёл себя потомком чужой сессии. Это
    // дескрипторы сеанса, а не настройка: пользовательские настройки CLI не
    // касаются.
    for (const name of [
      "OPENCODE", "OPENCODE_SESSION_ID", "OPENCODE_TERMINAL",
      "OPENCODE_CONFIG", "OPENCODE_CONFIG_CONTENT",
      "ANTIGRAVITY_CONVERSATION_ID", "ANTIGRAVITY_LS_ADDRESS",
    ]) {
      delete env[name];
    }

    let pty: IPty;
    try {
      this.command = command;
      const launch = this.prepare(endpoint, kind, command);
      if (!launch.ok) {
        this.cleanup();
        return launch;
      }
      if (this.config) env.OPENCODE_CONFIG = this.config;
      pty = ptySpawn(command, launch.args, {
        name: "xterm-256color",
        cols: Math.max(20, size.cols),
        rows: Math.max(5, size.rows),
        // cwd — каталог проекта, поэтому Read/Edit/Grep у агента естественно
        // попадают в parts/, params/ и NOTES.md.
        cwd: endpoint.project,
        env,
      });
    } catch (e) {
      this.cleanup();
      return { ok: false, error: e instanceof Error ? e.message : String(e) };
    }
    this.pty = pty;
    this.provider = kind;
    this.started = Date.now();

    // Обработчики привязаны к СВОЕМУ процессу и своим файлам (идея из Kadr).
    // `stop` не ждёт смерти процесса: убитый агент может выйти уже после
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
        this.cleanup();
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
    this.config = null;
    this.removeAgyServer();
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
