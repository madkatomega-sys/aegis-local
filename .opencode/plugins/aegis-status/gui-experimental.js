/**
 * Aegis status for OpenCode 2.x: the desktop app part.
 *
 * A pill above each chat's message box: whether the chat has read untrusted content, is paused, or
 * has calls waiting for approval, and how many calls it has left. Its menu lists each fact. It asks
 * the server part (server.ts) every few seconds while a chat is open, as the terminal part asks it
 * after each call.
 *
 * Informational only. Nothing about safety depends on it.
 *
 * OpenCode 2.4 loads this file as a plugin folder's `./gui-experimental` bundle: CommonJS, run in
 * every desktop app window, given only the modules the app shares. The browser page doesn't load
 * it. The API is marked experimental by OpenCode and may change in a later release. Plain
 * JavaScript, so there is no build step.
 */
"use strict"

const { ComposerPill, createKeyed } = require("@opencode/plugin/gui")
const { createSignal, onCleanup } = require("solid-js")

// The same definition is in server.ts and tui.ts. Each part is loaded on its own.
const AegisStatus = {
  id: "aegis-status",
  methods: {
    status: {
      input: {
        type: "object",
        properties: { sessionID: { type: "string" } },
        required: ["sessionID"],
        additionalProperties: false,
      },
      output: {
        type: "object",
        properties: {
          chat: { type: "string" },
          line: { type: "string" },
          signature: { type: "string" },
          alarming: { type: "boolean" },
          // The same facts, one by one, for a part that lays them out itself (gui-experimental.js).
          // A chat the guard hasn't seen has a budget of -1.
          budget: { type: "number" },
          untrusted: { type: "array", items: { type: "string" } },
          paused: { type: "string" },
          pending: { type: "number" },
        },
        required: ["chat", "line", "signature", "alarming"],
        additionalProperties: false,
      },
    },
  },
  events: {},
}

const EVERY_MS = 4000
const LOW_BUDGET = 20
const SHIELD =
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 14 14" fill="none">' +
  '<path d="M7 1.5 2.5 3.2v3.3c0 2.8 1.9 5 4.5 6 2.6-1 4.5-3.2 4.5-6V3.2L7 1.5Z" ' +
  'stroke="currentColor" stroke-width="1.2" stroke-linejoin="round"/></svg>'

/** What the pill shows for one answer from the server part; undefined shows no pill. */
function view(answer, icon) {
  if (!answer) return undefined
  if (answer.budget === undefined) {
    // The server part answered, but the guard didn't.
    return {
      label: "Aegis: no status",
      icon,
      tone: "warning",
      title: "Aegis status",
      rows: [{ id: "guard", label: "The guard didn't answer", detail: "python aegis.py status" }],
    }
  }
  const untrusted = answer.untrusted ?? []
  const pending = answer.pending ?? 0
  const rows = []
  if (answer.paused) rows.push({ id: "paused", label: "Paused until your next message", tone: "danger", detail: answer.paused })
  if (pending)
    rows.push({ id: "pending", label: `${pending} awaiting approval`, tone: "warning", detail: "python aegis.py pending" })
  rows.push(
    untrusted.length
      ? { id: "untrusted", label: "Read untrusted content", tone: "warning", detail: untrusted.join(", ") }
      : { id: "untrusted", label: "No untrusted content read", tone: "success" },
  )
  if (answer.budget >= 0)
    rows.push({
      id: "budget",
      label: `${answer.budget} calls left`,
      tone: answer.budget <= LOW_BUDGET ? "warning" : undefined,
      detail: "until your next message",
    })

  const label = answer.paused
    ? "Aegis: paused"
    : pending
      ? `Aegis: ${pending} awaiting approval`
      : untrusted.length
        ? "Aegis: untrusted content"
        : answer.budget >= 0 && answer.budget <= LOW_BUDGET
          ? `Aegis: ${answer.budget} calls left`
          : "Aegis: clean"
  const tone = answer.paused ? "danger" : pending || untrusted.length || (answer.budget >= 0 && answer.budget <= LOW_BUDGET) ? "warning" : "success"
  return { label, icon, tone, title: "Aegis status for this chat", rows }
}

function setup(ctx) {
  // The last answer for each chat, by the session's key.
  const [answers, setAnswers] = createSignal(new Map())
  const remember = (key, answer) =>
    setAnswers((previous) => {
      const next = new Map(previous)
      if (answer) next.set(key, answer)
      else next.delete(key)
      return next
    })

  // Asks about the open chat now and every few seconds, until another chat is opened or it closes.
  createKeyed(
    () => {
      const session = ctx.sessions.current()
      if (!session || !session.id || !session.server.connected) return undefined
      return { key: session.key, sessionID: session.id, directory: session.directory }
    },
    (target) => {
      const controller = new AbortController()
      let busy = false
      const ask = async () => {
        if (busy || controller.signal.aborted) return
        busy = true
        try {
          const res = await ctx.client
            .rpc(AegisStatus)
            .status({ sessionID: target.sessionID }, { location: { directory: target.directory }, signal: controller.signal })
          if (!controller.signal.aborted) remember(target.key, res && res.data ? res.data : res)
        } catch {
          // This chat's server has no Aegis status part, or it is restarting: show nothing.
          if (!controller.signal.aborted) remember(target.key, undefined)
        } finally {
          busy = false
        }
      }
      void ask()
      const timer = setInterval(() => void ask(), EVERY_MS)
      onCleanup(() => {
        clearInterval(timer)
        controller.abort()
      })
    },
    { equals: (a, b) => a.key === b.key && a.directory === b.directory },
  )

  ctx.add(ComposerPill, {
    id: "aegis-status",
    show: (input) => view(answers().get(input.session.key), ctx.icons.shield),
  })
}

module.exports = { default: { icons: { shield: SHIELD }, setup }, view }
