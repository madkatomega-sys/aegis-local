"""What the web tools do: headlines from cached feeds, searches, and reading a result.

A result can be read only by the ID or the exact address this worker gave it, and the address that is
fetched is this worker's own copy, so a caller never supplies a URL. Error messages here are this
worker's own words; nothing a site sent is put in them.
Standard library only.
"""

from __future__ import annotations

import email.utils
import itertools
import re
import threading
import time
import urllib.parse
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import fetch
import sources
from sources import Item, Source, SourceError

RESULTS = 8  # the extractor keeps at least this many facts, one per result
FEED_SECONDS = 1800
REFRESH_SECONDS = 20.0  # how long headlines wait for feeds; the rest arrive for the next call
DAILY = 4000  # requests a day, over all sources; reading every feed once takes about 200
REMEMBERED = 400
# Words that ask for headlines and don't say what about.
ASKING = {"news", "headline", "headlines", "latest", "today", "today's", "recent"}
PAGE_CHARS = 24000


class ReaderError(RuntimeError):
    pass


@dataclass(frozen=True)
class Answer:
    """Text other people wrote, and this worker's own record of where each result came from."""

    text: str
    origins: list[dict[str, str]]


def origin(key: str, source: Source, item: Item) -> dict[str, str]:
    date = when(item.date)
    return {
        "id": key,
        "source": source.name + ("" if source.read else " (listed only)"),
        "date": f"{date:%Y-%m-%d}" if date else "",
        "url": item.url,
    }


def when(text: str) -> datetime | None:
    """A feed's date, or None. Feeds use two formats, and some leave it out."""
    try:
        found = email.utils.parsedate_to_datetime(text)
    except (ValueError, TypeError, IndexError, OverflowError):
        try:
            found = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return found.replace(tzinfo=UTC) if found.tzinfo is None else found


def take_turns(matches: list[tuple[datetime, Source, Item]]) -> list[tuple[Source, Item]]:
    """Every source's newest, then every source's second newest, and so on, so a busy site can't fill the list."""
    seen: set[str] = set()
    shown: dict[str, int] = {}
    turns = []
    for date, source, item in sorted(matches, key=lambda m: m[0], reverse=True):
        if item.url in seen:
            continue
        seen.add(item.url)
        turn = shown[source.id] = shown.get(source.id, 0) + 1
        turns.append((turn, date, source, item))
    turns.sort(key=lambda t: t[0])  # stable: newest first within a turn
    return [(source, item) for _, _, source, item in turns]


class Reader:
    def __init__(
        self,
        listed: dict[str, Source],
        get: Callable[[str, frozenset[str]], tuple[str, bytes]] = fetch.get,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        say: Callable[[str], None] = lambda line: print(line, flush=True),
    ) -> None:
        self.listed, self._get, self._clock, self._sleep = listed, get, clock, sleep
        self._say = say
        self._lock = threading.Lock()
        self._feeds: dict[str, tuple[float, list[Item]]] = {}
        self._known: OrderedDict[str, tuple[Source, Item]] = OrderedDict()
        self._sets = itertools.count(1)
        self._next: dict[str, float] = {}
        self._gates: dict[str, threading.Lock] = {}
        self._day: tuple[float, int] = (clock(), 0)
        self._pool = ThreadPoolExecutor(24)  # most of them wait their turn at a site
        self._coming: dict[str, Future[str | None]] = {}

    def _log(self, *what: str) -> None:
        """What went out, for the user: lookups don't wait for approval. One line, printable."""
        line = " ".join(" ".join(w.split()) for w in what)
        self._say("web " + "".join(c for c in line if c.isprintable())[:400])

    # -- requests

    def _fetch(self, url: str, source: Source) -> tuple[str, bytes]:
        """One request at a time to a site, `spacing` seconds apart, whichever source or host it is for."""
        with self._lock:
            now = self._clock()
            start, used = self._day if now - self._day[0] < 86400 else (now, 0)
            if used >= DAILY:
                raise ReaderError("today's limit on web requests is used up")
            self._day = (start, used + 1)
            site = sources.site_of(url)
            gate = self._gates.setdefault(site, threading.Lock())
        with gate:
            if (wait := self._next.get(site, 0.0) - self._clock()) > 0:
                self._sleep(wait)
            self._next[site] = max(self._next.get(site, 0.0), self._clock()) + source.spacing
            return self._get(url, source.hosts)

    def _refresh(self, feeds: list[Source]) -> tuple[list[str], list[str]]:
        """Fetch the feeds that are stale. Returns the names that couldn't be read, and those still coming."""

        def one(source: Source) -> str | None:
            try:
                items = sources.parse(source, self._fetch(source.url, source)[1])
            except (fetch.FetchError, SourceError, ReaderError):
                return source.name
            with self._lock:
                self._feeds[source.id] = (self._clock(), items)
            return None

        now, asked = self._clock(), {}
        with self._lock:
            for source in feeds:
                if source.id in self._feeds and now - self._feeds[source.id][0] <= FEED_SECONDS:
                    continue
                coming = self._coming.get(source.id)
                if coming is None or coming.done():
                    coming = self._coming[source.id] = self._pool.submit(one, source)
                asked[source.name] = coming
        done, late = wait(asked.values(), timeout=REFRESH_SECONDS)
        failed = [name for name, f in asked.items() if f in done and f.result()]
        return failed, [name for name, f in asked.items() if f in late]

    # -- results

    def _show(self, found: list[tuple[Source, Item]], notes: list[str]) -> Answer:
        number, lines, origins = next(self._sets), [], []
        with self._lock:
            for place, (source, item) in enumerate(found[:RESULTS], 1):
                key = f"{number}-{place}"
                self._known[key] = (source, item)
                origins.append(origin(key, source, item))
                name = source.name if source.read else f"{source.name} (listed only)"
                line = f"[{key}] {item.title} | {item.date or 'no date'} | {name} | {item.url}"
                lines.append(line + (f"\n    {item.summary[:300]}" if item.summary else ""))
            while len(self._known) > REMEMBERED:
                self._known.popitem(last=False)
        notes = [*notes, f"Fetched {datetime.now(UTC):%Y-%m-%d %H:%M} UTC."]
        return Answer("\n".join([*(lines or ["No results."]), *notes]), origins)

    def headlines(self, query: str = "", source: str = "", days: int = 7) -> Answer:
        every = [s for s in self.listed.values() if s.kind == "feed"]
        words = sources.check_query(query).lower().split() if query.strip() else []
        if not source and len(words) == 1 and words[0] in {s.group for s in every}:
            source = words[0]  # a group, given as the query
        feeds = [s for s in every if not source or source in (s.id, s.group)]
        if not feeds:
            raise ReaderError("no such feed or group")
        # "technology" in the technology group is every story, not those that say the word.
        words = [w for w in words if w not in ASKING and w != source]
        self._log("headlines", source or "all", repr(query), "(searched here)")
        failed, late = self._refresh(feeds)
        notes = []
        oldest = datetime.now(UTC) - timedelta(days=max(1, min(days, 90)))
        unknown = datetime.min.replace(tzinfo=UTC)

        def matching(among: list[Source]) -> list[tuple[datetime, Source, Item]]:
            found = []
            for feed in among:
                for item in self._feeds.get(feed.id, (0, []))[1]:
                    text = f"{feed.about} {item.title} {item.summary}".lower()
                    date = when(item.date)
                    if all(w in text for w in words) and (date is None or date >= oldest):
                        found.append((date or unknown, feed, item))
            return found

        matches = matching(feeds)
        if words and source and not matches:
            more, late = self._refresh(every)
            failed += [n for n in more if n not in failed]
            matches = matching(every)
            notes.append(f"Nothing in {source}, so every feed was searched.")
        for said, names in (("Couldn't be read", failed), ("Not here yet, ask again in a minute", late)):
            if names:
                notes.append(f"{said}: {', '.join(names[:8])}{f' and {len(names) - 8} more' * (len(names) > 8)}.")
        return self._show(take_turns(matches), notes)

    def search(self, source: str, query: str) -> Answer:
        chosen = self.listed.get(source)
        if chosen is None or chosen.kind != "search":
            names = ", ".join(s.id for s in self.listed.values() if s.kind == "search")
            raise ReaderError(f"no such search; the searches are: {names}")
        url = sources.search_url(chosen, query)
        self._log("search", source, repr(query))
        _, data = self._fetch(url, chosen)
        return self._show(
            [(chosen, i) for i in sources.parse(chosen, data)], [f"Note: {chosen.note}."] if chosen.note else []
        )

    def read(self, result: str) -> Answer:
        # A model copies the ID as it was shown: "1-1", "[1-1]", or the whole line it begins.
        match = re.match(r"\[?(\d{1,6}-\d{1,2})(?:\]|\s|$)", result.strip())
        asked, result = result.strip(), match.group(1) if match else ""
        with self._lock:
            if not result:  # or the address it was shown with, if it is exactly that
                result = next((k for k in reversed(self._known) if self._known[k][1].url == asked), "")
            known = self._known.get(result)
        if known is None:
            raise ReaderError("no such result; use an ID from headlines or search, exactly as given")
        source, item = known
        if not source.read:
            raise ReaderError(f"{source.name} is listed only; give the user its address to open")
        self._log("read", source.id, item.url)
        # Some feeds still give http:// addresses for pages that are also at https://.
        kind, data = self._fetch(re.sub(r"^http://", "https://", item.url), source)
        if kind not in ("text/html", "application/xhtml+xml", "text/plain"):
            raise ReaderError("that result isn't a page of text")
        decoded = data.decode("utf-8", "replace")
        text = decoded[:PAGE_CHARS] if kind == "text/plain" else sources.plain(decoded, PAGE_CHARS)
        where = urllib.parse.urlsplit(item.url)._replace(fragment="").geturl()
        note = f" ({source.note})" if source.note else ""
        page = f"{source.name}{note}, {item.date or 'no date'}\n{where}\n\n{text}"
        return Answer(page, [origin(result, source, item)])
