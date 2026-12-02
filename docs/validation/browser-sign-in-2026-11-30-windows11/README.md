# Signing in to the browser interface from a real browser (W2)

The 0.3 release check drove `opencode --web` through its HTTP API. This is the same server used by
a person, in Chrome: the sign-in prompt, one chat, and the status toast.

**Result:** sign-in and chat work. **The status toast doesn't appear in the browser.** The plugin
sends it, but nothing in the browser page handles the event. And **reloading from
Chrome's error page after a canceled sign-in is refused by the Aegis proxy**, until the browser is
closed and opened again.

| | |
|---|---|
| Code under test | `main` at `935e990`, no uncommitted changes |
| Date | 2026-11-30 |
| Machine | Windows 11 Pro 26300, RTX 4070 12 GB, Docker Desktop, profile `nvidia-12gb` |
| OpenCode | 1.19.5, `python aegis.py opencode --web --no-browser` |
| Browser | Chrome 158.0.8127.36. The instructions asked for a private window. |

"Reported" is what the person at the browser said. "Checked" was read from the server, the guard
or the machine at the time.

## Sign-in

| Check | Result | How |
|---|---|---|
| The browser asks for a username and password | yes | reported |
| A request without a password | 401, with `WWW-Authenticate: Basic` | checked |
| A wrong password | refused at once, and the prompt comes back | reported; 401 checked |
| An empty password | the same | reported; 401 checked |
| Cancel | the browser's "page cannot be displayed" | reported |
| Refresh after Cancel | refused by the proxy: "a cross-site request isn't allowed" | reported; reproduced |
| Closing the browser and opening it again | the prompt is back | reported |
| The right password | signed in | reported; Chrome's connection to the proxy checked |
| Listening address | `127.0.0.1:4096` only | checked |
| The server stops | yes: the launcher and OpenCode processes were gone before the second run | checked; how it was stopped wasn't reported |
| The page stops loading while the server is down | not reported | |

**Refresh after Cancel is a bug in the proxy** (`aegis_web.py`). The message comes from one place: a
request with no `Origin` whose `Sec-Fetch-Site` is `cross-site`. Sending `GET /` with that header
gives the same 403, with no challenge, so the browser never asks for the password. The same request
with `none` or `same-origin` gets the 401. The refusal fails safe, but it locks out the
user it's meant to protect.

What Chrome sends was then recorded with the same Chrome version, headless with a temporary profile,
driven through DevTools against the proxy and a stand-in server:

| After canceling the sign-in | `Sec-Fetch-Site` | Result |
|---|---|---|
| Reload (as F5 does) | `none` | asked again |
| The Reload button on Chrome's error page | `cross-site` | refused |
| Reload after that | `cross-site` | refused |

So F5 works at first; the error page's button is what starts the lockout. The person reported a
refresh, and didn't say which kind.

**Fixed, and retested by a person.** The server was restarted on the fix (`6a4cfe3`). That was checked
first: a new process on port 4096, whose refusal carries the "Go to sign-in" link. The person then
reported that, after Cancel, the Reload button showed the link and the link got them signed in.
They then repeated the other sign-ins on the same server and reported the same results as before:
no password and a wrong password were refused, and the right one signed in. Whether F5 brought the
prompt back wasn't reported; it did in the headless Chrome.

**The landing page.** A fresh browser profile opens on "Nothing here yet", and **+** does nothing
until a project is opened with **Add project**. It is OpenCode's own behavior: it was the same
without the proxy, with no failed request or page error.

## Chat

One chat with the `builder` agent, which was sent the same message twice ("List the files in the
sandbox workspace with the Aegis tools, then read one of them..."):

- Both replies finished. Each called `aegis_code__list_files` and `aegis_code__read_file`, and all
  four calls completed. The answers named the sandbox's three files and described `slug.py`.
- The guard held the chat under its own session, `<connection>:<chat ID>`, with a budget of 76
  after the four calls, no untrusted content and no tripped breaker.
- The chat's project was a folder picked in the browser, outside the repository. The Aegis tools
  and the chat tag worked there too.

## The status toast

The person saw the tool calls, but no toast. Then:

- **It is sent.** A short `builder` chat through the API in the same folder put one event on both
  streams, `/event` and `/global/event`: `tui.toast.show`, `Aegis: budget 79 | clean`, for 5000 ms.
- **The page doesn't handle it.** Following every script reference from the page gave 835 scripts
  (28 million characters, none failed to load). None contains `tui.toast.show`, `tui.toast` or
  `toast.show`.

So a browser user gets no warning from the plugin about untrusted content, a tripped breaker, a
waiting approval or a low budget. The guard doesn't depend on the plugin and enforces the same
rules. `python aegis.py status` and `python aegis.py pending` show the state.

**This corrects earlier evidence.** The [0.3.0 validation](../0.3.0-windows11-rtx4070/README.md) and
the [plugin check](../opencode2-plugins-2026-11-27-windows11/README.md) said the plugin raised a toast
in each chat. `web_check.py` listens for the event, which is sent; neither check looked at a page.

## Not covered

- Edge, Vivaldi, Firefox, and the launcher opening the browser itself (`--no-browser` was used).
- Whether the terminal interface shows the toast; it wasn't rechecked here.
- Files, the terminal panel and other parts of the page.

## A status display, 2026-12-01

The proxy (`aegis_web.py`) now adds one script of its own, `/__aegis/status.js`, to each HTML page OpenCode
serves. OpenCode's page allows scripts from its own origin (`script-src 'self'`), and the script is served from
it. It reads `/global/event` with the browser's own sign-in and shows each `tui.toast.show` message in the
bottom-right corner, as text, in amber for warnings.

| Check | Result |
|---|---|
| OpenCode 1.19.5's page through the proxy | loads, with the script in its head, under its own security policy |
| One `builder` chat through the proxy, live stack | the page showed "Aegis: budget 79 \| clean \| 4 awaiting approval", in amber |
| Other answers (JSON, compressed pages, pages over 4 MB) | passed on unchanged (unit tests) |
| `/__aegis/status.js` from another origin | refused, like any cross-site request |

That was in a Chromium-based browser pane, driven by a script, with a private OpenCode home and no password
(so the sign-in was not part of it). A person still has to see it in Chrome or Edge, signed in; that is in the
0.4 release check.
