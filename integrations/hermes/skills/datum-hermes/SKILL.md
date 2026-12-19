---
name: datum-hermes
description: "Use when designing or inspecting a Datum project. Connect project context, checks and review."
---

# Datum in Hermes

Use for a project containing `datum.toml` or when using Datum MCP tools. Ask for the project's absolute path if unknown; never guess a project. Search the available tools for `datum`, then load their schemas. Without a session handshake pass the absolute `project` path to every project-scoped call, even if Hermes is running in that directory. Start with `project_brief`; call it again after context loss. For references to a selection, camera, or measurement, use `window_state`; use `window_show` to show the user relevant geometry.

If Datum tools are unavailable, explain that MCP registration is needed and point to `integrations/hermes/README.md` in the Datum checkout. Do not silently edit Hermes configuration or invent MCP results. Calls can fall back to local execution if the window's server is not discoverable; do not claim the window saw an operation unless verified. The window and MCP process must share the runtime directory and project path.

Record dimensions and their provenance; mark unknown dimensions as assumptions and ask the user to measure consequential ones. Build in stages, inspect views and sections, run relevant checks, and report failed checks and blocking assumptions. Use `param_set` for parameters and `note_add` for decisions and measurements. Do not claim that a design is safe or print-ready solely because a basic check passed. Read the upstream design references in the checkout at `plugin/skills/datum/references/` when the work needs them.

Before delivery, request an independent review when available and report its findings and any unresolved limitations. The embedded CLI uses a separate datum-critic plugin for bounded post-export Stop checks. Loading this skill alone in an external chat does not activate that gate. Never claim such a review happened unless it actually did. Respect existing approvals and use trusted projects only: Datum tools can modify files and execute project Python.
