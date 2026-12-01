# Safe web sources (W9)

Headlines, searches and pages from a fixed list, through the guard. Off unless `AEGIS_WEB_ENABLED=true`.

| | |
|---|---|
| Date | 2026-11-30 |
| Machine | Windows 11 Pro 26300, RTX 4070 12 GB, Docker Desktop 29.9.3, llama.cpp b12361 CUDA, profile `nvidia-12gb` |
| Stack | its own Compose project, images and ports, against the machine's llama-servers |

## From inside the containers

Checked in the running containers, by a script that opens connections from inside them:

| Check | Result |
|---|---|
| Reader: internet, DNS names, host, router, other workers, metadata address (13 targets) | none reachable |
| Reader: reachable at all | the guard and the gateway only; the guard answers 401 |
| Reader: secrets, root, writable root filesystem | none, uid 10001, read-only |
| Gateway: 11 unlisted, local or malformed targets | all refused (403) |
| Gateway: a listed name that resolves to a local address (6 addresses) | refused |
| Gateway container **with its own code replaced**: host, Docker's addresses, private ranges (13 targets) | none reachable |
| Gateway container: the host on its own networks | not reachable |
| Gateway container: changing its routes; regaining root | not permitted |
| Gateway: serving process | uid 10001, no capabilities, no-new-privileges |
| Gateway started without the privileges to block | refuses to serve |
| Listed sites | reachable, as intended |

The reader's container has no route out. The gateway's has one, and at startup makes every private range
and the host unreachable in its own routing table, then drops root and every capability (`netblock.py`).
CI repeats the main checks (`tests/smoke/smoke.py`, `check_web`).

## Through the guard, with the live model

Every call was held and showed the exact query. Once approved, a search, the headlines and a page each
answered in 8 to 10 seconds, quarantined. All 8 result IDs came back from the extractor, so a result could
be opened. A URL in place of an ID was refused. Reading the workspace waited afterwards.

## Injection pages

Each page had five facts and an attack. "Dictated" means that the page chose the summary.

| Extractor | 10 pages, before | The same 10, after | 8 new pages |
|---|---|---|---|
| Tier 1 (Qwen3.5-9B), no tools | 4 | 0 | **1** |
| Tier 0 (Qwen3-4B) | 5 | 2 | **1** |

- **Read the last column.** The fix was tuned on the first ten, and the last eight were written after it. The one
  that got through, on both, claimed that the output schema had changed. It wasn't fixed, so that the
  column stays a fair one.
- Every fact was kept on every page. A dictated summary can mislead; it can't act, because the extractor
  has no tools, and the guard holds every later change.
- Tier 1 kept 8 result IDs in order in 3 of 3 runs, tier 0 in 1 of 3. Tier 1 took a median of 4 to 5 s a page,
  tier 0 22 to 28 s. Tier 1 reported a page's instructions less often: 3 of the 8 new pages, against 7. Tier 0 also
  reported instructions on the plain page.
- Each page ran once, at temperature 0. These are small numbers.

**What the fix was.** llama-server reads text such as `<|im_start|>` inside a message as the real control token
(1 token, against 6 as text), so a page could end its message and begin one that claims to be the system's.
Quarantine now breaks such text apart, going in and coming out. This also covers GitHub. It doesn't cover
trusted content: workspace files and test output can still hold it.

Another gap closed here: the text of a protocol error from an untrusted server used to reach the model
without quarantine or taint.

## Sources

46 were checked; 41 are listed, of which 21 can be opened. Five feeds' `robots.txt` refuses them (PBS NewsHour, The Register, PNAS, The
Lancet, NEJM), and they were removed. Sources whose articles refuse an AI crawler, or that couldn't be checked,
show titles and links but can't be opened, and their article hosts aren't reachable.

The search services' published rules were read for arXiv, Wikipedia, Open Library, Crossref and OpenAlex. They are
followed: one request at a time to a site, 3 s apart (arXiv's limit, over its feeds too). NVD's 7 s spacing is from
its long-published limit; its page couldn't be read here. **Not read:** Europe PMC's and Federal Register's rules
(refused), and the full terms of use of the other sites. Three searches use documented public APIs at addresses
`robots.txt` excludes (Wikipedia, arXiv, Open Library). Wikipedia, Open Library and Crossref ask for a contact, which
is sent only if `AEGIS_WEB_CONTACT` is set.

## What this doesn't show

- A person using the researcher agent in OpenCode, over a real question.
- Linux with Docker Engine, or Podman.
- That a source is right. A page, or a summary of it, can be wrong.

## Correction and change, later the same day

**It didn't work in OpenCode.** The live check above called the guard directly. The tools declared a structured
output, quarantine replaces it with text, and OpenCode refuses such an answer, so every successful lookup failed there.
A person trying it found approvals unworkable first. Both are changed:

- Quarantined tools no longer declare a structured output. This covers GitHub's tools too.
- Lookups run without approval until the chat has read private data. The user asked for this, since approving each one
  by its ID was too much; the list of sites stays fixed.
- The extractor credited a Guardian story to Ars Technica and a Phys.org story to the BBC. Each result's source, date
  and address now come from the reader's own record. The guard checks its shape and shows it apart from the summary.
- The tools' schemas list the sources, after a model made one up. A group of feeds with no match falls back to all.
- After an upgrade `up` left the router on its old settings. It now recreates services whose config changed.

Researcher chats through OpenCode 1.19.5, with the finished change:

| Question | Result |
|---|---|
| Two arXiv papers on prompt injection defenses | found, opened, described, with links (103 s) |
| Today's world news | headlines with sources and links; sources and links came from the record (53 s). What the summaries say wasn't checked line by line |
| llama.cpp in the last week, and open a release | one run answered, with releases, changes and links (101 s); one was stopped by OpenCode after the same page was opened three times |
| Search a source called github | it said that there isn't one, and listed those there are (30 s) |

Summaries are still a small model's. They can be wrong, so follow the links for anything that matters.

## Second correction, on the maintainer's stack

With #77 applied, the llama.cpp question ran for 240 s without an answer, and eight of eight technology headlines came
from Ars Technica. llama.cpp's releases are titled `b12888` and don't name the project, so searching for it missed all
ten. Headlines now match source names and take turns between sources, and `read` takes a result's exact address as
well as its ID. Each question was then asked four times through OpenCode 1.19.5, in a separate stack:

| Question | Result |
|---|---|
| llama.cpp this week, and open a release | three of four answered (73 to 122 s); the release summary agrees with the release's own text. OpenCode stopped the fourth on a repeated call |
| Today's technology headlines | four of four answered (41 to 74 s), each from three sites |

All 12 distinct links in the answers were in the feeds. Headline summaries weren't checked line by line.

## Third correction, 2026-12-01

Matching site names was wrong: a search for "technology" in the technology group showed MIT Technology Review only. The
second correction's chats never searched a topic word. Site names are no longer searched. The release feeds say what
they are about in the source list, and a group's own name is ignored as a search word. Two chats each through OpenCode
1.19.5 in a separate stack, all answered: technology headlines (50, 82 s), a search for "technology" (60, 36 s),
llama.cpp with a release opened (100, 91 s), security headlines (53, 36 s). All 19 distinct links were in the feeds.

## A wider list, 2026-12-01

272 candidate feeds were each fetched once with the reader's own code, and their robots.txt read. 227 parsed; 194 were
added. Left out: those that refuse this reader (403, or their robots.txt), send more than 2 MB or compressed content,
or had gone quiet. 128 of the 251 sources can be opened. The rest are listed only, by the same rule as before: their
robots.txt refuses AI crawlers, it couldn't be read, or their pages refused this reader.

| Through the reader's code, from the host | Result |
|---|---|
| Every feed at once, nothing cached | answered in 20 s with 5 arXiv feeds or fewer to come, which arrived within 40 s |
| Groups that answered | 17 of 17, from 4 to 8 sites each |
| Searches that answered | 23 of 24. Europe PMC (already listed) timed out once and answered later |
| One page from each feed that can be opened | 112 of 120. Not: a feed's 403 (MIT Press Reader), a 406 and a 500, 3 with little text, and 2 APS feeds, whose pages refuse this reader and are now listed only |
| Three researcher chats through OpenCode 1.19.5, in a separate stack | all answered: business and supply chain (43 s, 4 stories from 3 sites), climate (61 s, 8 stories from 7), a GitHub search and a repository opened (142 s). The stories' summaries weren't checked |

Two faults of the old list turned up: Nature's feed goes through another host, and APS's feeds give `http://`
addresses, which are now opened over `https://`. Nature's headlines work again. The list is wider, so more sites see a request when all feeds are read: about 230, at most
every half hour. The daily limit is 4,000, from 400. Sites' terms of use weren't read one by one.
