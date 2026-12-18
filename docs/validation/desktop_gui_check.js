// The desktop app part of the Aegis status plugin, run as the OpenCode 2.4 desktop app runs it.
//
// It fetches the plugin's `./gui-experimental` bundle from a live server and evaluates it as the
// app's window host does: a CommonJS function given `require`, `module` and `exports`, with only the
// modules the app shares, and its default export checked. It then runs the window setup with
// stand-ins for the host's `createKeyed`, signals and registry, opens each chat in turn, and asks the
// server's Aegis status RPC through the bundle's own code. The window itself isn't drawn.
//
// desktop_check.py runs it with the CLI the desktop app bundles, which is a Bun executable:
//   BUN_BE_BUN=1 opencode-cli desktop_gui_check.js <server url> <password> <directory> <chat id>...
// The last line printed is a JSON summary.
const [server, password, directory, ...sessions] = process.argv.slice(2)
const auth = "Basic " + Buffer.from(`opencode:${password}`).toString("base64")

const code = await (await fetch(`${server}/api/plugin/gui?id=aegis-status`, { headers: { authorization: auth } })).json()
const summary = { bytes: code.data.code.length, views: {} }
console.log("bundle served:", code.data.code.length, "bytes, revision", code.data.revision.slice(0, 12))

// solid-js stand-ins: a signal, and an owner stack for onCleanup.
let owner = null
const solid = {
  createSignal(value) {
    return [() => value, (next) => (value = typeof next === "function" ? next(value) : next)]
  },
  onCleanup(fn) { owner?.push(fn) },
}
const pills = []
let keyed = null
const gui = {
  ComposerPill: { id: "composer-pill" },
  createKeyed(source, fn, options) {
    keyed = { source, fn, options, cleanups: [], key: undefined }
    rekey()
  },
}
function rekey() {
  const next = keyed.source()
  if (keyed.key !== undefined && next !== undefined && keyed.options.equals(keyed.key, next)) return
  keyed.cleanups.forEach((f) => f())
  keyed.cleanups = []
  keyed.key = next
  if (next === undefined) return
  owner = keyed.cleanups
  keyed.fn(next)
  owner = null
}
const shared = { "@opencode/plugin/gui": gui, "solid-js": solid }
const required = []
const require = (name) => {
  required.push(name)
  if (shared[name]) return shared[name]
  throw new Error(`Plugin GUI bundle requires a module the app does not share: ${name}`)
}
const mod = { exports: {} }
Function("require", "module", "exports", code.data.code)(require, mod, mod.exports)
const definition = Object.hasOwn(mod.exports, "default") ? mod.exports.default : mod.exports
const allowed = new Set(["os", "stores", "icons", "i18n", "setup", "main"])
summary.requires = required
summary.keys = Object.keys(definition)
console.log("requires:", required.join(", "))
console.log("default export keys:", Object.keys(definition).join(", "), "| all allowed:", Object.keys(definition).every((k) => allowed.has(k)))
if (typeof definition.setup !== "function") throw new Error("no window setup")

let calls = 0
let current = null
const ctx = {
  id: "aegis-status",
  icons: { shield: "aegis-status:shield" },
  sessions: { current: () => current },
  add(registry, item) { pills.push({ registry: registry.id, item }) },
  client: {
    rpc(def) {
      return {
        status: async (input, options) => {
          calls++
          const query = `location%5Bdirectory%5D=${encodeURIComponent(options.location.directory)}`
          const res = await fetch(`${server}/api/rpc/${def.id}/status?${query}`, {
            method: "POST",
            headers: { authorization: auth, "content-type": "application/json" },
            body: JSON.stringify({ input }),
            signal: options.signal,
          })
          if (!res.ok) throw new Error(`${res.status} ${await res.text()}`)
          return { data: (await res.json()).output }
        },
      }
    },
  },
}
definition.setup(ctx)
summary.contributed = pills.map((p) => `${p.registry}/${p.item.id}`)
console.log("contributed:", pills.map((p) => `${p.registry}/${p.item.id}`).join(", "))
const pill = pills[0].item
const wait = (ms) => new Promise((r) => setTimeout(r, ms))

summary.noChat = pill.show({ session: { key: "s\nnone" } }) ?? null
summary.callsBeforeAChat = calls
console.log("no chat open:", JSON.stringify(summary.noChat), "| calls", calls)
for (const id of sessions) {
  current = { key: `builtin\n${id}`, id, directory, server: { id: "builtin", connected: true } }
  rekey()
  await wait(500)
  const v = pill.show({ session: current })
  summary.views[id] = v ?? null
  console.log(`chat ${id}:`, JSON.stringify(v))
}
const before = calls
await wait(4500)
summary.repeats = calls > before
console.log("asked again after 4.5 s:", calls > before, `(${calls - before} more)`)
current = null
rekey()
const after = calls
await wait(4500)
summary.stops = calls === after
console.log("stops asking when no chat is open:", calls === after)

// The states a live chat in this check doesn't reach, as the server part would answer them.
const base = { chat: "c", line: "", signature: "", alarming: false, untrusted: [], paused: "", pending: 0 }
const cases = {
  clean: { ...base, budget: 76 },
  "not seen yet": { ...base, budget: -1 },
  "low budget": { ...base, budget: 12 },
  untrusted: { ...base, budget: 70, untrusted: ["web"], alarming: true },
  held: { ...base, budget: 70, untrusted: ["github"], pending: 2, alarming: true },
  paused: { ...base, budget: 0, paused: "budget", pending: 1, alarming: true },
  "guard down": { chat: "c", line: "", signature: "", alarming: false },
}
summary.cases = {}
for (const [name, answer] of Object.entries(cases)) {
  const v = mod.exports.view(answer, "aegis-status:shield")
  summary.cases[name] = { label: v.label, tone: v.tone, rows: v.rows.map((r) => r.id) }
  console.log(`case ${name}: ${v.label} (${v.tone}); rows ${v.rows.map((r) => r.id).join(", ")}`)
}
console.log(JSON.stringify(summary))
