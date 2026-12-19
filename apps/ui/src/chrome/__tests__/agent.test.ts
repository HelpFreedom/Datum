import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AgentSettingsDialog } from "../AgentSettingsDialog";
import { TerminalPanel } from "../../panels/Terminal";
const state = vi.hoisted(() => ({ defaultAgent: "claude", agentAsk: 0, agent: "idle", setAgent: () => {} }));
vi.mock("../../store/ui", () => ({ useUi: Object.assign(
  (selector: (value: typeof state) => unknown) => selector(state),
  { getState: () => state },
) }));

afterEach(() => {
  state.defaultAgent = "claude";
  vi.unstubAllGlobals();
});

describe("выбор и подписи агента", () => {
  it("предлагает Hermes наряду с Claude и Codex", () => {
    const html = renderToStaticMarkup(createElement(AgentSettingsDialog, { onClose: () => {} }));
    expect(html).toContain('<option value="claude"');
    expect(html).toContain('<option value="codex"');
    expect(html).toContain('<option value="hermes">Hermes</option>');
  });

  it("показывает выбранного агента в карточке запуска", () => {
    vi.stubGlobal("window", {});
    for (const [kind, label] of [["claude", "Claude Code"], ["codex", "Codex"], ["hermes", "Hermes"]] as const) {
      state.defaultAgent = kind;
      const html = renderToStaticMarkup(createElement(TerminalPanel, { visible: true }));
      expect(html).toContain(`Запустить ${label}`);
    }
  });
});
