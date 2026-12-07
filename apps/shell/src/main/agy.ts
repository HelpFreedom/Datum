/**
 * Сеансный плагин agy: навык Datum и независимые проверяющие.
 *
 * У agy нет временного MCP-конфига (сервер Datum добавляется в пользовательский
 * mcp_config.json на время сеанса), но кастомизации он берёт из `.agents/`
 * в каталогах рабочей области. Поэтому в каталоге сеанса собирается плагин
 * `.agents/plugins/datum` с навыком и агентами, а agy запускается с
 * `--add-dir <каталог сеанса>`: проект пользователя не трогается.
 */
import * as fs from "node:fs";
import * as path from "node:path";

import { markdown } from "./opencode";
import { pluginDir, skillsDir } from "./plugin";

/** Агенты проверки: имя в agy → файл роли в плагине Datum. */
const ROLES = { datum_critic: "critic.md", datum_auditor: "auditor.md" } as const;

function field(front: string, name: string): string {
  const prefix = `${name}:`;
  const line = front.split("\n").find((item) => item.startsWith(prefix));
  return line ? line.slice(prefix.length).trim() : "";
}

/** Собрать `.agents/plugins/datum` и `.agents/plugins.json` в каталоге сеанса. */
export function sessionPlugin(dir: string): void {
  const agents = path.join(dir, ".agents");
  const plugin = path.join(agents, "plugins", "datum");
  fs.mkdirSync(path.join(plugin, "skills"), { recursive: true });
  fs.mkdirSync(path.join(plugin, "agents"), { recursive: true });

  fs.writeFileSync(path.join(plugin, "plugin.json"), JSON.stringify({
    name: "datum",
    version: "0.1.2",
    description: "Навык Datum и независимые проверяющие для Antigravity CLI.",
  }, null, 2) + "\n");

  // Навык копируется: плагин живёт до конца сеанса, а навык в репозитории
  // может обновиться обновлением Datum.
  fs.cpSync(path.join(skillsDir, "datum"), path.join(plugin, "skills", "datum"), { recursive: true });

  for (const [name, file] of Object.entries(ROLES)) {
    const doc = markdown(path.join(pluginDir, "agents", file));
    if (!doc) continue;
    const description = field(doc.front, "description");
    const body = `${doc.body}\n\n` +
      "В этом сеансе операции Datum доступны как инструменты MCP-сервера datum " +
      "(имена вида mcp_datum_<операция>). Ничего не меняйте: параметры, файлы и " +
      "положение деталей меняет главный агент.";
    fs.writeFileSync(
      path.join(plugin, "agents", file),
      `---\nname: ${name}\ndescription: ${JSON.stringify(description)}\n---\n\n${body}\n`,
    );
  }

  fs.writeFileSync(path.join(agents, "plugins.json"), JSON.stringify({
    entries: [{ path: path.join(agents, "plugins") }],
  }, null, 2) + "\n");
}
