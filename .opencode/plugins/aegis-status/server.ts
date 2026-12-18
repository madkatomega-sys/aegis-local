/**
 * Aegis status for OpenCode 2.x: the server part.
 *
 * Informational only: the guard enforces, whatever this shows. In OpenCode 2.x, toasts
 * belong to the parts of a plugin that run in a client (the terminal UI, the desktop app), but the
 * client token lives in the server, which is what talks to the guard. So this part answers one
 * plugin RPC method, `status`. The terminal UI part (tui.ts) asks it after each tool call and each
 * turn, and shows what changed as a toast. The desktop app part (gui-experimental.js) asks it every
 * few seconds while a chat is open, and shows it as a pill above the message box.
 */

const GUARD_STATUS = process.env.AEGIS_GUARD_STATUS_URL ?? "http://127.0.0.1:4100/status"
const TOKEN = process.env.AEGIS_CLIENT_TOKEN ?? ""
const MAX_DEPTH = 32

// The same definition is in tui.ts. Each part is loaded on its own, so neither imports the other.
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

type SessionStatus = {
  remaining_budget: number
  tainted: boolean
  taint_sources: string[]
  tripped: { rule: string; reason: string } | null
}

type GuardStatus = {
  sessions: Record<string, SessionStatus>
  pending_approvals: number
}

async function fetchStatus(): Promise<GuardStatus | null> {
  if (!TOKEN) return null
  try {
    const res = await fetch(GUARD_STATUS, { headers: { Authorization: `Bearer ${TOKEN}` } })
    return res.ok ? ((await res.json()) as GuardStatus) : null
  } catch {
    return null
  }
}

// The guard session for a chat: the tagged one ("...:<chat>") if there is one, else the
// connection's untagged session when there is exactly one.
function sessionFor(status: GuardStatus, chat: string): SessionStatus | null {
  const entries = Object.entries(status.sessions)
  const tagged = chat ? entries.find(([id]) => id.endsWith(`:${chat}`)) : undefined
  if (tagged) return tagged[1]
  const untagged = entries.filter(([id]) => !id.includes(":"))
  return untagged.length === 1 ? untagged[0][1] : null
}

function summarize(session: SessionStatus | null, pending: number): string {
  const parts: string[] = []
  if (session) {
    parts.push(`budget ${session.remaining_budget}`)
    parts.push(session.tainted ? `read untrusted content (${session.taint_sources.join(", ")})` : "clean")
    if (session.tripped) parts.push(`paused (${session.tripped.rule}) until your next message or answer`)
  }
  if (pending) parts.push(`${pending} awaiting approval`)
  return parts.length ? `Aegis: ${parts.join(" | ")}` : ""
}

export default {
  id: "aegis-status",
  setup: async (ctx: any) => {
    // A chat's root, as aegis-chat.ts finds it: through subagents' parents and forks' sources.
    const roots = new Map<string, string>()
    async function rootOf(sessionID: string): Promise<string> {
      if (!sessionID) return ""
      if (roots.has(sessionID)) return roots.get(sessionID) ?? ""
      let current = sessionID
      let root = ""
      for (let depth = 0; depth < MAX_DEPTH; depth++) {
        let up: string | null | undefined
        try {
          const info = await ctx.session.get({ sessionID: current })
          up = info && info.id === current ? (info.parentID ?? info.fork?.sessionID ?? null) : undefined
        } catch {
          up = undefined
        }
        if (up === undefined) break
        if (up === null) {
          root = current
          break
        }
        current = up
      }
      roots.set(sessionID, root)
      return root
    }

    await ctx.rpc.register(AegisStatus, {
      status: async (input: any) => {
        const chat = await rootOf(typeof input?.sessionID === "string" ? input.sessionID : "")
        const status = await fetchStatus()
        if (!status) return { chat, line: "", signature: "", alarming: false }
        const session = chat ? sessionFor(status, chat) : null
        const line = summarize(session, status.pending_approvals)
        // What is worth a toast when it changes: untrusted content, a paused chat, an approval
        // waiting, or the budget running low (20 or fewer). Not every call.
        const budget = session?.remaining_budget ?? 0
        const signature = JSON.stringify([
          session?.tainted ?? null,
          session?.tripped?.rule ?? null,
          status.pending_approvals,
          budget <= 20 ? budget : "ok",
        ])
        const alarming = Boolean(session?.tripped || session?.tainted || status.pending_approvals)
        return {
          chat,
          line,
          signature,
          alarming,
          budget: session ? session.remaining_budget : -1,
          untrusted: session?.tainted ? session.taint_sources : [],
          paused: session?.tripped?.rule ?? "",
          pending: status.pending_approvals,
        }
      },
    })
  },
}
