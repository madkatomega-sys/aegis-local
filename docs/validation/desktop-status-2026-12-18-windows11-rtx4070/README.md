# The desktop app's status display, and the browser page's (G6)

**Result:** the OpenCode desktop app can show Aegis status, and now does. A pill sits above each
chat's message box, and a person saw it there. `desktop_check.py` passed on OpenCode 2.4.4, 35 of
35 checks, including the pill's own code, run as the app's windows run it. The browser page can't
show status under 2.x.

| | |
|---|---|
| Date | 2026-12-18 |
| Machine | Windows 11 Pro 26300, RTX 4070 12 GB, 32 GB RAM, the `nvidia-12gb` stack (Qwen4-35B-A3B on tier 1) |
| OpenCode | the desktop app, and the CLI it bundles: `opencode-cli` 2.4.4 |
| Code | `g6-desktop-check` at `4b55507`, from `main` at `9e85c2f` |

## What 2.4.4 offers a plugin

The guide said the app stayed experimental because a status display in it would have to be a GUI
plugin, and the app loads those only from the user's global `opencode.json`, as a prebuilt bundle.
For 2.4.4 the first half holds and the second doesn't. This was read from what OpenCode ships:
the server inside `opencode-cli`, the browser page that `opencode-cli serve` serves, and the desktop
app's own bundle, whose source maps carry the original source of its plugin host.

- **A plugin has up to three parts, found by file name.** For a plugin folder such as
  `.opencode/plugins/aegis-status`, the server looks for `server`, `tui` and `gui-experimental.js`
  (or `.cjs`). The last is a CommonJS bundle whose default export is a window setup. The server
  lists a plugin's parts (`GET /api/plugin`) and serves that bundle (`GET /api/plugin/gui`).
- **The desktop app's main process asks its own background server for the plugin list**, with no
  project location, and fetches each window bundle. Started with `OPENCODE_CONFIG_DIR` set, as the
  guide's environment step does, that list has the Aegis plugins: here `aegis-status` with
  `server`, `tui` and `gui`. Nothing goes in the user's global config.
- **The app's windows run each bundle** as a function given `require`, `module` and `exports`.
  `require` gives only the modules the app shares with plugins, such as `@opencode/plugin/gui` and
  `solid-js`. The window API's registries include `ComposerPill`, a pill above a chat's message box
  with a tone (success, warning, danger) and a menu of rows, which OpenCode's own Goal plugin uses.
- **The browser page has the same host code but never runs it.** It loads window bundles only
  through a `plugins` bridge on its platform object. The desktop app provides that bridge; the web
  build's platform object has none.

OpenCode names the part `gui-experimental`, and its server describes it as run by "desktop app
windows". It may change in a later version, which is one more reason `desktop_check.py` checks it.

## The pill

`gui-experimental.js` is plain JavaScript, so there is no build step. While a chat is open it asks
the status plugin's server part every 4 seconds, through the same plugin RPC the terminal part
uses. The token stays in the server part. The RPC now also returns its facts one by one (calls
left, untrusted sources, the pause's rule, approvals waiting) beside the line the terminal shows.

| The chat | The pill | Tone |
|---|---|---|
| Nothing untrusted read, nothing held | Aegis: clean | success |
| 20 calls left or fewer | Aegis: 12 calls left | warning |
| Has read untrusted content | Aegis: untrusted content | warning |
| Calls waiting for approval | Aegis: 2 awaiting approval | warning |
| Paused by the breaker | Aegis: paused | danger |
| The guard didn't answer | Aegis: no status | warning |

Its menu has a row for each fact that applies, with `python aegis.py pending` beside held calls.
The host doesn't show pills in a subagent's session; a subagent's calls count toward its chat's.

## The check

[`desktop-client.txt`](desktop-client.txt) is the run. Two Builder chats through a private 2.4.4
server, as before; then:

- **Plugins.** All three Aegis plugins load, and none failed. The check looked for the 1.x plugin
  `aegis-hud.ts` until now, removed with 1.x, so it would have failed on 2.4.4.
- **What the app's windows get.** The server lists `aegis-status` with a `gui` part and serves
  `gui-experimental.js` byte for byte.
- **The status RPC against the ledger.** For each chat it finds the chat's own guard session,
  74 and 78 calls left, with nothing untrusted, paused or held, as the ledger shows.
- **The pill's code, run as a window runs it.** `desktop_gui_check.js` fetches the bundle from the
  server and evaluates it as the window host does: it requires only the two shared modules, its
  default export has only keys the host accepts, and it adds one composer pill. With each chat
  open, the pill reads "Aegis: clean" with its calls left. It asks again while a chat is open and
  stops when none is. The states the chats don't reach are checked from answers shaped like the
  server part's.

The script runs under the CLI's own Bun (`BUN_BE_BUN=1 opencode-cli`), so the check needs nothing
the app doesn't bring.

## In the app's window

After the check, the maintainer restarted the desktop app on this branch and asked a Builder chat to
list the sandbox workspace. One `execute` call ran, and a pill reading "Aegis: clean", with a green
shield, appeared above the message box. Its menu, headed "Aegis status for this chat", showed "No
untrusted content read" and "79 calls left", "until your next message". That matches the guard:
a fresh budget of 80, less the one call. Reported by the maintainer, with a screenshot that isn't
kept here because it shows their own chats.

## What it doesn't cover

- **The window itself.** Stand-ins replace the host's `createKeyed`, signals and registry; the pill
  is the app's to draw from what the setup gives it. A person checked that part (above).
- **The release run.** `release_check.py` doesn't run this check, since it needs the app installed.

## The browser page

It shows no status, and the guide says why. No plugin's window part loads there, as above. Under
OpenCode 1.x the launcher's proxy added a script of its own to the page, which read the page's event
stream. A 2.x page signs its own requests in with the password it keeps, so a script of the
proxy's could ask for status only by reading that password out of the page's storage. That is
OpenCode's internal format, and Aegis doesn't read it.

## Rerunning it

With the stack up, the three user environment variables set (GUIDE §8), and a small Git repository
whose tests fail:

```bash
python docs/validation/desktop_check.py --sample-repo <repo> --out <transcript>
```

The transcript beside this file is unedited, except that local paths are replaced with `<repo>`,
`<home>` and `<sample>`. Chat 1 fixed the bug in 28 s and chat 2 ran the tests in 9 s; an earlier
run of the same check, before the commit, took 70 s and 13 s and also passed.
