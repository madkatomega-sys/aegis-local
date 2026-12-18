/**
 * Aegis status for OpenCode 2.x: the terminal UI part.
 *
 * After each tool call and each finished turn, it asks the server part (server.ts) for the chat's
 * Aegis status and shows a toast when something worth knowing has changed: untrusted content read,
 * a paused chat, a call awaiting approval, or a low call budget. At start it says whether any
 * call is already waiting for approval.
 *
 * Informational only. Nothing about safety depends on it.
 */

// The same definition is in server.ts. Each part is loaded on its own, so neither imports the other.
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
} as const

const WHEN = ["session.tool.success", "session.tool.failed", "session.execution.succeeded", "session.execution.failed"]

const START_DELAY_MS = 6000

type Answer ={ chat: string; line: string; signature: string; alarming: boolean }

export default {
  id: "aegis-status-tui",
  setup(context: any) {
    const last = new Map<string, string>()

    async function check(sessionID: string) {
      let answer: Answer | undefined
      try {
        const res: any = await context.client.rpc(AegisStatus).status({ sessionID })
        answer = (res?.data ?? res) as Answer
      } catch {
        return // the server part isn't loaded, or the server is restarting
      }
      if (!answer?.line || last.get(answer.chat) === answer.signature) return
      last.set(answer.chat, answer.signature)
      context.ui.toast.show({
        title: "Aegis",
        message: answer.line.replace(/^Aegis: /, ""),
        variant: answer.alarming ? "warning" : "info",
        ...(sessionID ? { sessionID } : {}),
      })
    }

    const stops = WHEN.map((type) => context.data.on(type, (event: any) => void check(event?.data?.sessionID ?? "")))
    // At start, once the server part has registered (asked too early, the server answers 400) and
    // OpenCode's own start-up toasts have had their turn.
    const start = setTimeout(() => void check(""), START_DELAY_MS)
    return () => {
      clearTimeout(start)
      stops.forEach((stop: () => void) => stop())
    }
  },
}
