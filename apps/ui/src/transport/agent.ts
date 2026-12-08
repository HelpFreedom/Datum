import type { AgentKind } from "../../../shell/src/main/agent-settings";
import type { AgentBridge } from "../../../shell/src/preload/index";

export const AGENT_LABELS: Record<AgentKind, string> = { opencode: "OpenCode", agy: "Antigravity CLI" };

export function agentBridge(): AgentBridge | undefined {
  return (window as unknown as { datum?: { agent?: AgentBridge } }).datum?.agent;
}
