/**
 * Плагин Datum для OpenCode.
 *
 * Две страховки из плагина Claude Code: новое сообщение человека начинает
 * задачу заново (круги критика), а закончить ход после выгрузки нельзя, пока
 * критик не посмотрел конструкцию. Решение принимает та же логика
 * (datum/doc/critic.py) через `datum.cli critic-gate`.
 *
 * Ошибка плагина не мешает работе: любая неудача — молчание и «можно»
 * (страховка не должна становиться поломкой).
 */
import { spawnSync } from "node:child_process"

const CONTINUATION = "Datum продолжает проверку конструкции."

function gate(python, mode, payload) {
  try {
    const result = spawnSync(python, ["-m", "datum.cli", "critic-gate", mode], {
      input: JSON.stringify(payload), encoding: "utf8", timeout: 20000,
    })
    return (result.stdout || "").trim()
  } catch {
    return ""
  }
}

export default {
  id: "datum",
  async setup(ctx) {
    const python = typeof ctx.options?.python === "string" ? ctx.options.python : ""
    const root = ctx.location?.directory || process.cwd()
    const cleanups = []

    // Новое сообщение человека начинает задачу: круги критика считаются заново.
    try {
      const registration = await ctx.session.hook("prompt", (event) => {
        const text = event?.prompt?.text
        if (typeof text !== "string") return
        if (text.trimStart().startsWith(CONTINUATION)) return   // это наш же доклад
        gate(python, "prompt", { cwd: root, prompt: text })
      })
      if (registration?.dispose) cleanups.push(() => registration.dispose())
    } catch {
      /* в этой версии OpenCode нет хука */
    }

    // Конец хода: не дать закончить, пока критик не видел выгруженное.
    const controller = new AbortController()
    cleanups.push(() => controller.abort())
    void (async () => {
      try {
        for await (const event of ctx.event.subscribe({ types: ["session.idle"], signal: controller.signal })) {
          const properties = event?.properties ?? event ?? {}
          const sessionID = properties.sessionID ?? properties.session_id
          if (typeof sessionID !== "string") continue
          const info = await ctx.session.get({ sessionID }).catch(() => null)
          if (!info || info.parentID || info.parent) continue   // только главный разговор
          const answer = gate(python, "stop", { cwd: root })
          if (!answer) continue
          let reason = ""
          try {
            reason = String(JSON.parse(answer).reason || "")
          } catch {
            continue
          }
          if (!reason) continue
          reason = reason
            .replaceAll("datum:critic (инструмент Agent/Task)", "datum_critic (инструмент субагента)")
            .replaceAll("datum:critic", "datum_critic")
          await ctx.session.prompt({ sessionID, text: `${CONTINUATION} ${reason}` })
        }
      } catch {
        /* нет потока событий или сеанс закрыт */
      }
    })()

    return () => {
      for (const cleanup of cleanups) {
        try {
          cleanup()
        } catch {
          /* уже закрыто */
        }
      }
    }
  },
}
