/**
 * Временный конфиг OpenCode для встроенного агента.
 *
 * В него входит то, что делает OpenCode полноценным агентом Datum: MCP-сервер
 * открытого проекта, навык с правилами, субагенты критика и аудитора, команда
 * независимого аудита и плагин с кругами критика. Конфиг лежит в каталоге
 * сеанса и передаётся через OPENCODE_CONFIG: пользовательский конфиг не
 * трогается, а после выхода каталог удаляется.
 */
import * as fs from "node:fs";
import * as path from "node:path";

import { pluginDir, skillsDir } from "./plugin";

const MCP_ARGS = ["-m", "datum.cli", "mcp", "--stdio"];

/** Субагенты Datum: имя в OpenCode → файл роли в плагине. */
const ROLES = { datum_critic: "critic.md", datum_auditor: "auditor.md" } as const;

/** Разобрать markdown с frontmatter (тот же вид, что читает codex_adapter). */
export function markdown(file: string): { front: string; body: string } | null {
  let text: string;
  try {
    text = fs.readFileSync(file, "utf8");
  } catch {
    return null;
  }
  if (!text.startsWith("---\n")) return null;
  const end = text.indexOf("\n---\n", 4);
  if (end < 0) return null;
  const body = text.slice(end + 5).trim();
  return body ? { front: text.slice(4, end), body } : null;
}

function field(front: string, name: string): string {
  const prefix = `${name}:`;
  const line = front.split("\n").find((item) => item.startsWith(prefix));
  return line ? line.slice(prefix.length).trim() : "";
}

/** Субагенты критика и аудитора: чистый контекст, только чтение и операции Datum. */
export function agents(): Record<string, object> {
  const found: Record<string, object> = {};
  for (const [name, file] of Object.entries(ROLES)) {
    const doc = markdown(path.join(pluginDir, "agents", file));
    if (!doc) continue;
    found[name] = {
      description: field(doc.front, "description"),
      mode: "subagent",
      system: `${doc.body}\n\n` +
        "В OpenCode операции Datum называются datum_<операция> " +
        "(вердикт критик пишет через datum_critic_verdict). " +
        "Ничего не меняйте: параметры, файлы и положение деталей меняет главный агент.",
      permissions: [
        { action: "edit", resource: "*", effect: "deny" },
        { action: "shell", resource: "*", effect: "deny" },
        { action: "subagent", resource: "*", effect: "deny" },
      ],
    };
  }
  return found;
}

/** Команда независимого аудита — та же, что /datum:audit в плагине Claude. */
export function commands(): Record<string, object> {
  const doc = markdown(path.join(pluginDir, "commands", "audit.md"));
  if (!doc) return {};
  return {
    "datum-audit": {
      description: field(doc.front, "description") || "Независимый аудит проекта Datum",
      template: doc.body.replace(
        /`datum:auditor`[^.]*?Codex\./s,
        "`datum_auditor` в OpenCode.",
      ),
    },
  };
}

/** Конфиг целиком: его пишет agent.ts в каталог сеанса. */
export function config(handshake: string, python: string): object {
  return {
    $schema: "https://opencode.ai/config.json",
    mcp: {
      servers: {
        datum: {
          type: "local",
          command: [python, ...MCP_ARGS],
          environment: { DATUM_HANDSHAKE: handshake },
        },
      },
    },
    skills: [skillsDir],
    plugins: [{ package: path.join(pluginDir, "opencode"), options: { python } }],
    agents: agents(),
    commands: commands(),
    // MCP-инструменты Datum не спрашивают подтверждения: они и есть работа
    // агента в проекте; правки файлов этим правилом не покрыты.
    permissions: [{ action: "datum_*", resource: "*", effect: "allow" }],
  };
}
