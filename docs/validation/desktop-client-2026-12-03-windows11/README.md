# The OpenCode desktop client (2.3.0) with Aegis

This is the thick-client counterpart to the browser check (E8, `web_check.py`). It drives the CLI
the OpenCode desktop app bundles, in the environment the app's background service runs in, and
checks what the guard recorded. Run on Windows 11 with the live stack and the 12 GB profile.

**Result: pass, 23 of 23 checks.** Both Builder chats finished, the first fixed the sample project
and the second ran its tests, and every guard call carried the chat's session tag.

## Why the CLI and not the window

The app's window can't be driven from a script without creating sessions in the user's own OpenCode
data. The app's background service and `opencode-cli serve` are the same v2 server, so the check
starts a private one with the environment the app needs (`OPENCODE_CONFIG`, `OPENCODE_CONFIG_DIR`,
`AEGIS_CLIENT_TOKEN`) and points the bundled `opencode-cli run` at it. Making the window work is the
environment step in [GUIDE §8](../../GUIDE.md#8-the-opencode-desktop-app-and-other-clients); this
check verifies that step and the client/server path.

The check finds the bundled CLI under
`%APPDATA%\ai.opencode.desktop\cli\<version>\opencode-cli.exe`, so it follows the app's version.

## What it checked

- **The app's environment.** The three persistent User variables point at this checkout, and the
  config's lockdown is in place: OpenCode's own code-mode tools are off by name, and `webfetch`,
  `bash` and `edit` are denied.
- **A private v2 server.** It listens on loopback, prints its password, and accepts the bundled CLI
  with `OPENCODE_PASSWORD`.
- **Two Builder chats, one MCP connection.** Chat 1 fixed `calc`; chat 2 ran the tests. Each used
  code mode (`execute`) to reach the Aegis tools, each had its own OpenCode session id, and both
  chats share one MCP connection.
- **The guard ledger.** Every call is tagged `<connection>:<chat session>`; no call was denied,
  held, or tripped; chat 1 made the edit (`code__replace_in_file`), and chat 2's `code__run_check`
  returned `ok=1`.
- **The plugins.** `aegis-chat.ts` and `aegis-hud.ts` load under 2.x (OpenCode logs this to its own
  log file, not to the server's stdout).

## What it does not cover

- **The window itself.** The GUI is not automated; the check exercises the same server and client
  code the window uses.
- **The status display.** 2.x gives toasts only to GUI and TUI plugins, and `aegis-hud.ts` has no
  2.x setup yet, so there is no toast to see. Use `python aegis.py status` and `pending`.
- **The release run.** `release_check.py` still runs the browser check as E8. This script is
  separate because it needs the desktop app installed; it is not wired into E0–E10.

## Observation

Chat 1 took 324 s and repeated the `question` tool many times before finishing; OpenCode cancels
those in a non-interactive run and tells the agent to continue. Chat 2 took 12 s. Both exited 0.

## Rerunning it

With the stack up (`python aegis.py up`) and a small Git repository whose tests fail:

```bash
python docs/validation/desktop_check.py \
    --sample-repo <small git repo with a failing test> --out <transcript>
```

Pass `--opencode-cli` to use a CLI other than the bundled one, and `--expect-version` to change the
version it insists on (by default the one this release was checked with, `OPENCODE_CHECKED` in
`aegis.py`; it was 2.3.0 when this run was made).

The transcript beside this file is unedited, except that local paths are replaced with `<repo>` and
`<home>`, and the server's generated password with `<password>`.
