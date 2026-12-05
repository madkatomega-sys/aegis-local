/**
 * Aegis's MCP server is the only one OpenCode 2.x connects to.
 *
 * Every tool call the agent makes outside OpenCode's own (turned off or denied by the config) goes
 * through the guard, which keeps the ledger, the breaker and the taint rules. Another MCP server
 * would be a way around it, and a client can add one: over ACP, the IDE sends its own MCP servers
 * with each session (`session/new`, `session/load` and the like), local commands included, and
 * OpenCode starts and connects them as given. A project's or user's own OpenCode config can add
 * them too.
 *
 * So this plugin removes every MCP server but `aegis` from OpenCode's list before it connects: an
 * IDE's command never starts, and its tools never reach the model. As a backstop, a call to a tool
 * of any other MCP server that still gets through is refused before it runs.
 *
 * Loaded by `python aegis.py opencode` and `python aegis.py acp`, which set OPENCODE_CONFIG_DIR to
 * this folder.
 */

const GUARD_SERVER = "aegis" // the name config/opencode.json gives the guard

export default {
  id: "aegis-mcp",

  setup: async (ctx: any) => {
    await ctx.mcp.transform((servers: any) => {
      for (const [name] of servers.list()) {
        if (name !== GUARD_SERVER) {
          servers.remove(name)
          console.error(`aegis: not connecting MCP server "${name}"; Aegis's guard is the only one`)
        }
      }
    })

    await ctx.tool.hook("execute.before", async (event: any) => {
      // An MCP tool's namespace is its server's name. OpenCode's own tools have none, or their own.
      const namespace = event?.info?.options?.namespace
      if (typeof namespace !== "string" || namespace === GUARD_SERVER) return
      let servers: string[] | undefined
      try {
        const listed = await ctx.mcp.list()
        servers = (listed?.data ?? listed ?? []).map((s: any) => s?.name)
      } catch {
        servers = undefined // can't tell: refuse
      }
      if (servers === undefined || servers.includes(namespace)) {
        throw new Error(`Aegis refused ${event?.tool}: tools of MCP servers other than Aegis's guard are not allowed`)
      }
    })
  },
}
