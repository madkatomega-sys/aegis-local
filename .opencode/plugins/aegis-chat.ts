/**
 * Aegis chat tags for OpenCode 2.x.
 *
 * OpenCode keeps one MCP connection to the guard for as long as its server runs, so without this
 * plugin every chat shares one guard session: one circuit breaker, one call budget, one taint flag.
 * Before each guard tool call, this plugin adds a `_aegis_chat` argument: the chat's place in its
 * tree and an HMAC of it keyed with the client token. The guard checks the HMAC, keeps separate state
 * for each chat, and removes the argument before the call reaches a worker.
 *
 * A chat's place is its session ID, its parent (the chat that started it, for a subagent's chat), the
 * root at the top of its tree, and its role: the agent it runs as. All four come from OpenCode's own
 * record of the session, never from what the model writes. A fork counts as the session it was
 * forked from, since it copies that conversation, untrusted content included. The guard gives a
 * subagent its own breaker and only its role's tools, counts its calls against every chat above it,
 * and shares one taint across the tree, so neither delegating nor forking sheds taint.
 *
 * The tag also carries the turn: the ID of the user's latest message in the chat, taken when the
 * user sends it (the `prompt` hook) in a chat that isn't a subagent's, so a prompt the model writes
 * for a subagent never counts. An answer to one of the agent's questions (OpenCode's `question`
 * tool) is the user's input too, and counts the same way: its turn is the question's call ID. A
 * question that was cancelled, as in `opencode run`, or left without an answer doesn't count. When
 * the turn changes, the guard lifts a paused breaker for the chat: your next message, or your answer,
 * resumes it, with no command to run.
 *
 * Nothing depends on this plugin for safety. Without it, every call counts against the connection's
 * one shared session, which is stricter. The model never sees the client token, so it can't forge
 * a tag; the guard refuses any tag that doesn't verify.
 *
 * The plugin's default export has an `id` and a `setup`, OpenCode 2.x's plugin API. The hook also
 * sees the calls made from inside the code-mode `execute` tool.
 *
 * Loaded by `python aegis.py opencode`, which sets OPENCODE_CONFIG_DIR to this folder.
 */
import { createHmac } from "node:crypto"

const TOKEN = process.env.AEGIS_CLIENT_TOKEN ?? ""
const GUARD_TOOL_PREFIX = "aegis_" // OpenCode names the guard's tools aegis_<server>__<tool>
const TAG_ARG = "_aegis_chat"
const MAX_DEPTH = 32
const ID = /^[A-Za-z0-9_-]{1,128}$/
const ROLE = /^[A-Za-z0-9_-]{1,64}$/

type Info = { parent: string | null; fork: string | null; agent: string | null }
type Lookup = (sessionID: string) => Promise<Info | undefined> // undefined: can't tell
type Place = { chat: string; parent: string; root: string; role: string }

// A chat's place in its tree. If any of it can't be read, return null: no tag, which means the
// stricter, shared session. The tree doesn't change, so it is kept; the role is read each time.
function placeFinder(lookup: Lookup) {
  const trees = new Map<string, { chat: string; parent: string; root: string } | null>()

  // The session itself, or the one a fork came from, with its record.
  async function canonical(id: string): Promise<{ id: string; info: Info } | null> {
    let current = id
    for (let depth = 0; depth < MAX_DEPTH; depth++) {
      const info = await lookup(current)
      if (!info || !ID.test(current)) return null
      if (!info.fork) return { id: current, info }
      current = info.fork
    }
    return null
  }

  return async (sessionID: string): Promise<Place | null> => {
    if (!trees.has(sessionID)) {
      let tree: { chat: string; parent: string; root: string } | null = null
      const self = await canonical(sessionID)
      if (self && !self.info.parent) tree = { chat: self.id, parent: "", root: self.id }
      else if (self && self.info.parent) {
        let up = await canonical(self.info.parent)
        const parent = up?.id ?? ""
        for (let depth = 0; up && up.info.parent && depth < MAX_DEPTH; depth++) up = await canonical(up.info.parent)
        if (up && !up.info.parent && parent && parent !== self.id) tree = { chat: self.id, parent, root: up.id }
      }
      trees.set(sessionID, tree)
    }
    const tree = trees.get(sessionID)
    if (!tree) return null
    const agent = (await lookup(tree.chat))?.agent ?? ""
    return { ...tree, role: ROLE.test(agent) ? agent : "" }
  }
}

// The user's latest message in each chat, by the chat's root.
const turns = new Map<string, string>()

// Note a message the user sent. `typedByUser` is false for a subagent's chat, whose prompts the
// model writes; if it can't tell, the message doesn't count.
async function noteTurn(
  sessionID: unknown,
  messageID: unknown,
  typedByUser: (id: string) => Promise<boolean>,
  placeOf: (id: string) => Promise<Place | null>,
) {
  if (typeof sessionID !== "string" || typeof messageID !== "string" || !ID.test(messageID)) return
  if (!(await typedByUser(sessionID))) return
  const place = await placeOf(sessionID)
  if (place) turns.set(place.root, messageID)
}

// Whether a finished tool call is the user's answer to one of the agent's questions: the question
// tool, completed (not cancelled or failed), with at least one answer chosen or typed.
function answered(event: any): boolean {
  if (event?.tool !== "question" || event?.status !== "completed") return false
  const answers = event?.result?.output?.answers
  return (
    Array.isArray(answers) &&
    answers.some((a: unknown) => Array.isArray(a) && a.some((x) => typeof x === "string" && x.trim() !== ""))
  )
}

// Tag a guard call's arguments in place (OpenCode keeps its own reference to the object). The turn
// is the user's latest message in the tree's root chat.
async function tag(tool: unknown, sessionID: string, args: any, placeOf: (id: string) => Promise<Place | null>) {
  if (typeof tool !== "string" || !tool.startsWith(GUARD_TOOL_PREFIX)) return
  if (!args || typeof args !== "object" || Array.isArray(args)) return
  delete args[TAG_ARG] // never forward a tag the model wrote itself
  if (!TOKEN) return
  const place = await placeOf(sessionID)
  if (!place) return
  const { chat, parent, root, role } = place
  const turn = turns.get(root) ?? ""
  const signed = `aegis-chat2:${chat}:${parent}:${root}:${role}:${turn}`
  const mac = createHmac("sha256", TOKEN).update(signed).digest("hex")
  args[TAG_ARG] = `v2.${chat}.${parent}.${root}.${role}.${turn}.${mac}`
}

export default {
  id: "aegis-chat",

  setup: async (ctx: any) => {
    const placeOf = placeFinder(async (id) => {
      try {
        const info = await ctx.session.get({ sessionID: id })
        if (!info || info.id !== id) return undefined
        return { parent: info.parentID ?? null, fork: info.fork?.sessionID ?? null, agent: info.agent ?? null }
      } catch {
        return undefined
      }
    })
    const typedByUser = async (id: string) => {
      try {
        const info = await ctx.session.get({ sessionID: id })
        return Boolean(info) && info.id === id && !info.parentID
      } catch {
        return false
      }
    }
    await ctx.session.hook("prompt", async (event: any) => {
      await noteTurn(event?.sessionID, event?.messageID, typedByUser, placeOf)
    })
    await ctx.tool.hook("execute.before", async (event: any) => {
      await tag(event?.tool, event?.sessionID, event?.input, placeOf)
    })
    await ctx.tool.hook("execute.after", async (event: any) => {
      if (answered(event)) await noteTurn(event?.sessionID, event?.id, typedByUser, placeOf)
    })
  },
}
