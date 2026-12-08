/**
 * Плагин Datum для OpenCode: круги критика.
 *
 * Проверяется без настоящего OpenCode: поддельный Python отвечает за
 * `critic-gate`, а контекст плагина подставлен вручную. Главное здесь — что
 * новое сообщение человека начинает задачу, а конец хода после выгрузки не
 * даёт остановиться, пока критик не посмотрел конструкцию.
 */
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

interface Prompt {
  sessionID: string;
  text: string;
}

const plugin = (await import("../../../../../plugin/opencode/server")).default;

let root: string;
let calls: string;
let python: string;
let prompts: Prompt[];
let hook: ((event: { prompt: { text: string } }) => void) | null;

function fakePython(): void {
  python = path.join(root, "fake-python.sh");
  fs.writeFileSync(python, `#!/bin/sh
printf '%s\\n' "$@" >> "$CALLS"
cat > /dev/null
if [ "$3" = "critic-gate" ] && [ "$4" = "stop" ]; then
  echo '{"decision":"block","reason":"Проект выгружен. Запустите datum:critic (инструмент Agent/Task)."}'
fi
`, { mode: 0o755 });
}

function context(parentID?: string) {
  return {
    location: { directory: root },
    options: { python },
    session: {
      hook: async (name: string, fn: typeof hook) => {
        expect(name).toBe("prompt");
        hook = fn;
        return { dispose: () => {} };
      },
      get: async () => ({ parentID }),
      prompt: async (input: Prompt) => { prompts.push(input); },
    },
    event: {
      subscribe: () => (async function* () {
        yield { type: "session.idle", properties: { sessionID: "ses_main" } };
      })(),
    },
  };
}

beforeEach(() => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), "datum-plugin-"));
  calls = path.join(root, "calls.txt");
  process.env.CALLS = calls;
  prompts = [];
  hook = null;
  fakePython();
});
afterEach(() => {
  delete process.env.CALLS;
  fs.rmSync(root, { recursive: true, force: true });
});

const callLines = () => (fs.existsSync(calls) ? fs.readFileSync(calls, "utf8").trim().split("\n") : []);

describe("плагин Datum для OpenCode", () => {
  it("сообщение человека начинает задачу, машинное продолжение — нет", async () => {
    const cleanup = await plugin.setup(context() as never);
    expect(hook).not.toBeNull();
    hook!({ prompt: { text: "сделай держатель" } });
    expect(callLines()).toContain("prompt");
    hook!({ prompt: { text: "Datum продолжает проверку конструкции. Критик просил доработать." } });
    expect(callLines().filter((line) => line === "prompt")).toHaveLength(1);
    await cleanup();
  });

  it("конец хода после выгрузки продолжает работу с указанием критика", async () => {
    await plugin.setup(context() as never);
    await vi.waitFor(() => expect(prompts).toHaveLength(1));
    expect(prompts[0].sessionID).toBe("ses_main");
    expect(prompts[0].text).toContain("Datum продолжает проверку конструкции.");
    expect(prompts[0].text).toContain("datum_critic (инструмент субагента)");
    expect(prompts[0].text).not.toContain("datum:critic");
  });

  it("субагентский разговор гейт не трогает", async () => {
    await plugin.setup(context("ses_parent") as never);
    // Дать циклу событий шанс (не)сработать.
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(prompts).toEqual([]);
  });
});
