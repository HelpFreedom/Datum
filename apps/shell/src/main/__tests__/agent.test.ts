/**
 * Терминал агента: поздний выход ОСТАНОВЛЕННОГО процесса не трогает новый.
 *
 * `stop` не ждёт смерти процесса. Прежде его onExit, пришедший после запуска
 * следующего, обнулял ссылку на НОВЫЙ процесс (тот оставался без управления),
 * стирал его файлы сеанса и говорил окну «агент вышел»; поздний вывод
 * старого ложился в новый экран. Идея проверки — из Kadr.
 */
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

interface FakePty {
  pid: number;
  data: (chunk: string) => void;
  exit: (code: number) => void;
  killed: boolean;
  command: string;
  args: string[];
  options: { cwd: string; env: NodeJS.ProcessEnv };
}
const spawned: FakePty[] = [];
let spawnError: Error | null;
const { agyCalls } = vi.hoisted(() => ({ agyCalls: [] as string[][] }));

vi.mock("node:child_process", () => ({
  execFileSync: (command: string, args: string[]) => {
    agyCalls.push([command, ...args]);
    return "";
  },
}));

vi.mock("node-pty", () => ({
  spawn: (command: string, args: string[], options: FakePty["options"]) => {
    if (spawnError) throw spawnError;
    const fake: FakePty = {
      pid: 1000 + spawned.length, data: () => {}, exit: () => {}, killed: false,
      command, args, options,
    };
    spawned.push(fake);
    return {
      pid: fake.pid,
      onData: (cb: (chunk: string) => void) => { fake.data = cb; },
      onExit: (cb: (e: { exitCode: number }) => void) => { fake.exit = (code) => cb({ exitCode: code }); },
      write: () => {},
      resize: () => {},
      kill: () => { fake.killed = true; },
    };
  },
}));

const { Agent } = await import("../agent");
const { pythonExe } = await import("../paths");

const endpoint = { port: 1, token: "t", project: "/tmp" };
const size = { cols: 80, rows: 24 };
const opencode = { kind: "opencode", proxy: null } as const;
const agy = { kind: "agy", proxy: "http://127.0.0.1:8765" } as const;
let runtime = "";
const saved = { ...process.env };

beforeEach(() => {
  spawned.length = 0;
  agyCalls.length = 0;
  spawnError = null;
  runtime = fs.mkdtempSync(path.join(os.tmpdir(), "datum-agent-"));
  process.env.XDG_RUNTIME_DIR = runtime;
  process.env.DATUM_OPENCODE = "/bin/sh";             // существует; не запускается
  process.env.DATUM_AGY = "/bin/sh";
});
afterEach(() => {
  process.env = { ...saved };
  fs.rmSync(runtime, { recursive: true, force: true });
});

const sessionFiles = () => fs.readdirSync(runtime).flatMap((dir) => {
  const session = path.join(runtime, dir);
  return fs.readdirSync(session).map((name) => path.join(session, name));
});

describe("агент", () => {
  it("поздний выход остановленного процесса не трогает новый", () => {
    const agent = new Agent();
    const exits: number[] = [];
    const screen: string[] = [];
    expect(agent.start(endpoint, size, (c) => screen.push(c), (c) => exits.push(c), opencode).ok).toBe(true);
    const [first] = spawned;

    agent.stop();                                     // убит, но ещё не вышел
    expect(first.killed).toBe(true);
    expect(agent.start(endpoint, size, (c) => screen.push(c), (c) => exits.push(c), opencode).ok).toBe(true);
    const second = spawned[1];
    const files = sessionFiles();
    expect(files.length).toBe(2);                      // рукопожатие и конфиг нового

    first.data("поздний вывод старого");
    first.exit(129);

    expect(agent.running).toBe(true);                  // новый по-прежнему под управлением
    expect(exits).toEqual([]);                         // окну не сказано «вышел»
    expect(screen).toEqual([]);                        // чужой вывод не лёг на экран
    expect(sessionFiles()).toEqual(files);             // файлы нового целы

    second.data("свой вывод");
    second.exit(0);
    expect(screen).toEqual(["свой вывод"]);
    expect(exits).toEqual([0]);
    expect(agent.running).toBe(false);
    expect(sessionFiles()).toEqual([]);                // свои файлы убраны при выходе
  });

  it("обычный выход по-прежнему доходит до окна и убирает файлы", () => {
    const agent = new Agent();
    const exits: number[] = [];
    agent.start(endpoint, size, () => {}, (c) => exits.push(c), opencode);
    expect(sessionFiles().length).toBe(2);
    spawned[0].exit(3);
    expect(exits).toEqual([3]);
    expect(agent.running).toBe(false);
    expect(sessionFiles()).toEqual([]);
  });

  it("повторный запуск при живом процессе отдаёт хвост, а не второй процесс", () => {
    const agent = new Agent();
    agent.start(endpoint, size, () => {}, () => {}, opencode);
    spawned[0].data("экран до перезагрузки окна");
    const again = agent.start(endpoint, size, () => {}, () => {}, agy, true);
    expect(spawned.length).toBe(1);
    expect(again).toEqual({ ok: true, kind: "opencode", backlog: "экран до перезагрузки окна" });
  });

  it("подключает OpenCode к MCP Datum временным конфигом", () => {
    process.env.DATUM_HANDSHAKE = "/tmp/old";
    process.env.DATUM_DESKTOP_LAUNCH = "1";
    process.env.OPENCODE_SESSION_ID = "чужая сессия";
    process.env.OPENCODE_CONFIG_CONTENT = "{}";
    const agent = new Agent();
    const project = { ...endpoint, token: "secret-token-fixture", project: "/tmp/деталь с пробелом" };
    const settings = { kind: "opencode", proxy: "http://127.0.0.1:1" } as const;
    expect(agent.start(project, size, () => {}, () => {}, settings)).toEqual({ ok: true, kind: "opencode" });
    const [pty] = spawned;
    expect(sessionFiles()).toHaveLength(2);
    const handshake = sessionFiles().find((file) => file.endsWith("handshake.json"))!;
    const config = sessionFiles().find((file) => file.endsWith("opencode.json"))!;
    expect(pty.command).toBe("/bin/sh");
    expect(pty.args).toEqual(["--standalone"]);
    expect(pty.options.cwd).toBe(project.project);
    expect(pty.options.env.OPENCODE_CONFIG).toBe(config);
    expect(pty.options.env.OPENCODE_SESSION_ID).toBeUndefined();
    expect(pty.options.env.OPENCODE_CONFIG_CONTENT).toBeUndefined();
    expect(pty.options.env.HTTPS_PROXY).toBe(settings.proxy);
    expect(pty.options.env.NO_PROXY).toContain("127.0.0.1");
    expect(pty.options.env.DATUM_HANDSHAKE).toBeUndefined();
    expect(pty.options.env.DATUM_DESKTOP_LAUNCH).toBeUndefined();
    expect(pty.args.join(" ")).not.toContain(project.token);
    expect(fs.statSync(handshake).mode & 0o777).toBe(0o600);
    expect(fs.statSync(path.dirname(handshake)).mode & 0o777).toBe(0o700);
    expect(JSON.parse(fs.readFileSync(handshake, "utf8"))).toMatchObject(project);
    const written = JSON.parse(fs.readFileSync(config, "utf8"));
    expect(written.mcp.servers.datum.command).toEqual([pythonExe, "-m", "datum.cli", "mcp", "--stdio"]);
    expect(written.mcp.servers.datum.environment.DATUM_HANDSHAKE).toBe(handshake);
    pty.exit(0);
    expect(agent.kind).toBeNull();
    expect(sessionFiles()).toEqual([]);
  });

  it("подключает agy через пользовательский MCP и убирает сервер при выходе", () => {
    process.env.ANTIGRAVITY_CONVERSATION_ID = "чужая сессия";
    const agent = new Agent();
    const project = { ...endpoint, token: "secret-token-fixture", project: "/tmp/деталь с пробелом" };
    expect(agent.start(project, size, () => {}, () => {}, agy)).toEqual({ ok: true, kind: "agy" });
    const [pty] = spawned;
    expect(sessionFiles()).toHaveLength(2);
    const handshake = sessionFiles().find((file) => file.endsWith("handshake.json"))!;
    expect(pty.command).toBe("/bin/sh");
    expect(pty.args).toEqual(["--add-dir", path.dirname(handshake)]);
    expect(pty.options.cwd).toBe(project.project);
    expect(pty.options.env.HTTPS_PROXY).toBe(agy.proxy);
    expect(pty.options.env.NO_PROXY).toContain("127.0.0.1");
    expect(pty.options.env.ANTIGRAVITY_CONVERSATION_ID).toBeUndefined();
    // Навык и проверяющие — плагином в каталоге сеанса.
    const plugin = path.join(path.dirname(handshake), ".agents", "plugins", "datum");
    expect(JSON.parse(fs.readFileSync(path.join(path.dirname(handshake), ".agents", "plugins.json"), "utf8")))
      .toEqual({ entries: [{ path: path.join(path.dirname(handshake), ".agents", "plugins") }] });
    expect(JSON.parse(fs.readFileSync(path.join(plugin, "plugin.json"), "utf8")).name).toBe("datum");
    expect(fs.existsSync(path.join(plugin, "skills", "datum", "SKILL.md"))).toBe(true);
    expect(fs.readFileSync(path.join(plugin, "agents", "critic.md"), "utf8")).toContain("name: datum_critic");
    expect(fs.readFileSync(path.join(plugin, "agents", "auditor.md"), "utf8")).toContain("name: datum_auditor");
    expect(agyCalls[0]).toEqual(["/bin/sh", "mcp", "list"]);
    expect(agyCalls[1]).toEqual([
      "/bin/sh", "mcp", "add", "--env", `DATUM_HANDSHAKE=${handshake}`,
      "datum", pythonExe, "-m", "datum.cli", "mcp", "--stdio",
    ]);
    expect(fs.statSync(handshake).mode & 0o777).toBe(0o600);
    expect(fs.statSync(path.dirname(handshake)).mode & 0o777).toBe(0o700);
    expect(JSON.parse(fs.readFileSync(handshake, "utf8"))).toMatchObject(project);
    pty.exit(0);
    expect(agent.kind).toBeNull();
    expect(sessionFiles()).toEqual([]);
    expect(agyCalls.at(-1)).toEqual(["/bin/sh", "mcp", "remove", "datum"]);
  });

  it("убирает рукопожатие при ошибке запуска и позволяет повторить запуск", () => {
    const agent = new Agent();
    spawnError = new Error("PTY недоступен");
    expect(agent.start(endpoint, size, () => {}, () => {}, opencode)).toEqual({
      ok: false, error: "PTY недоступен",
    });
    expect(fs.readdirSync(runtime)).toEqual([]);
    spawnError = null;
    expect(agent.start(endpoint, size, () => {}, () => {}, opencode).ok).toBe(true);
  });

  it("перезагрузка окна не запускает новый процесс, если старый успел выйти", () => {
    const agent = new Agent();
    expect(agent.start(endpoint, size, () => {}, () => {}, opencode, true).ok).toBe(false);
    expect(spawned).toEqual([]);
    expect(fs.readdirSync(runtime)).toEqual([]);
  });
});
