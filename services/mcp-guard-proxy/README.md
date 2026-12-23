# mcp-guard-proxy

The control plane for tool use. OpenCode (or any MCP client) connects only to this service. It
fronts the tool servers of the loaded modules ([`config/modules`](../../config/modules)) and those in
[`config/mcp-servers.yaml`](../../config/mcp-servers.yaml),
and applies [`config/policy.yaml`](../../config/policy.yaml) to every call.

| Module | Responsibility |
|---|---|
| [`canonical.py`](aegis_guard/canonical.py) | Canonical JSON and call hashes, so formatting can't hide a repeat |
| [`breaker.py`](aegis_guard/breaker.py) | Budgets, repeat and retry detection, oscillation, near-miss failure streaks (similar by difflib, or by the writing auditor's embeddings), per-turn caps on a tool |
| [`policy.py`](aegis_guard/policy.py) | Tool rules, subagent roles, session taint, allow / hold / deny decisions |
| [`chat.py`](aegis_guard/chat.py) | The plugin's signed chat tag: a chat, its turn, and for a subagent its parent, root and role |
| [`quarantine.py`](aegis_guard/quarantine.py) | Turns untrusted output into a schema-checked extraction via the extractor alias (tier 1, no tools) |
| [`ledger.py`](aegis_guard/ledger.py) | SQLite audit log and the one-shot approval queue |
| [`upstream.py`](aegis_guard/upstream.py) | Minimal Streamable HTTP MCP client for upstream servers |
| [`goals.py`](aegis_guard/goals.py) | Goals that outlive a chat: their store, budget, briefs for a hierarchy, and the guard's own `goal__` tools |
| [`escalation.py`](aegis_guard/escalation.py) | Which tier each chat's model runs on: tier 2 once too many of its calls have failed |
| [`app.py`](aegis_guard/app.py) | The MCP endpoint, status, the router's tier lookup, and admin API |

## Order of checks for `tools/call`

1. **Policy.** No matching rule or a deny rule: denied. A mutating tool in a tainted session (or
   one marked `approval: always`): held until `python aegis.py approve <id>`.
2. **Circuit breaker.** Repeat, retry-after-failure, oscillation and near-miss streak refuse only
   the call that matches them, and so does a tool rule's `max_per_turn` once the tool has run that
   many times since the user's last message (three rounds of `code__review_checks`). The budget and the failure streak pause the session until the
   user's next message in the chat, or their answer to the agent's question (signed into the chat
   tag by the OpenCode plugin), or, for a
   client without the plugin, until `python aegis.py reset <session>`. A call the user approved
   runs even in a paused session.
3. **Upstream call.**
4. **Taint and quarantine.** Output from an untrusted server taints the session and is replaced
   by a structured extraction before it reaches the agent.
5. **Ledger.** Decision, rule, outcome, and a hash of the result.
6. **Tier.** With a tier 2 running, the outcome counts toward the chat's tier (`escalation` in the
   policy). A call refused above never ran, and doesn't count.

## Authentication

- `AEGIS_CLIENT_TOKEN` is required on `/mcp` and `/status`. OpenCode sends it from its environment.
- `AEGIS_ADMIN_TOKEN` is required on `/admin/*`. Only `aegis.py` has it.
- `AEGIS_ROUTER_TOKEN` is required on `/chats/{chat}/tier`, which says only which tier a chat is on.
  Only the router has it, and only when the profile has a tier 2.

The service refuses to start without both. Sandbox containers can reach the guard over their
internal networks but never receive either token.
