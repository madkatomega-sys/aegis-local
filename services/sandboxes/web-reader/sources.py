"""The source list, and turning each source's answer into plain results.

A source is a feed (headlines, searched here, so the search words go nowhere) or a search service
(which receives the query). Everything parsed here was written by someone else.
Standard library only.
"""

from __future__ import annotations

import json
import re
import tomllib
import urllib.parse
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from xml.parsers import expat

FIELDS = ("title", "link", "date", "summary")
HOST = re.compile(r"(?=.{1,253}$)[a-z0-9-]+(\.[a-z0-9-]+)+")


class SourceError(ValueError):
    pass


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    kind: str  # "feed" or "search"
    group: str
    url: str  # for a search, {query} is where the query goes
    hosts: frozenset[str]  # every host this source may use: its own, redirects, and its articles
    format: str = "feed"
    note: str = ""
    read: bool = True  # whether its results may be opened, or only listed
    spacing: float = 3.0  # seconds between requests to its site
    about: str = ""  # words every item of a feed matches, such as the project its releases are of
    fields: tuple[tuple[str, str], ...] = ()  # for format "json": where things are in the answer


@dataclass(frozen=True)
class Item:
    title: str
    url: str
    date: str
    summary: str


def host_of(url: str) -> str:
    """The host of a URL this worker may fetch: HTTPS, the standard port, no credentials."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise SourceError("not a valid URL") from exc
    if parts.scheme != "https" or port not in (None, 443) or parts.username is not None or not parts.hostname:
        raise SourceError("only https URLs on the standard port are used")
    return parts.hostname.lower()


def site_of(url: str) -> str:
    """The site a limit applies to: rss.arxiv.org and export.arxiv.org are both arxiv.org."""
    labels = host_of(url).split(".")
    return ".".join(labels[-3:] if len(labels) > 2 and labels[-2] in ("co", "ac", "gov", "org") else labels[-2:])


def load(path: str | Path) -> dict[str, Source]:
    with Path(path).open("rb") as fh:
        raw = tomllib.load(fh)
    found: dict[str, Source] = {}
    for key, entry in raw.get("sources", {}).items():
        if not re.fullmatch(r"[a-z0-9-]{1,40}", key):
            raise SourceError(f"bad source id {key!r}")
        kind, url, fmt = entry["kind"], entry["url"], entry.get("format", "feed")
        hosts = frozenset({host_of(url.replace("{query}", "x")), *entry.get("hosts", [])})
        if kind not in ("feed", "search") or (kind == "search") != ("{query}" in url):
            raise SourceError(f"{key}: a search has {{query}} in its url and a feed doesn't")
        if kind == "search" and ("?" not in url.split("{query}")[0]) or url.count("{query}") > 1 or "#" in url:
            raise SourceError(f"{key}: {{query}} goes once, after the ?")
        fields = tuple((f, str(entry.get(f, ""))) for f in ("items", *FIELDS)) if fmt == "json" else ()
        if fmt == "json" and not (entry.get("title") and entry.get("link")):
            raise SourceError(f"{key}: a json search says where its title and link are")
        if fmt not in ("feed", "json") and fmt not in PARSERS:
            raise SourceError(f"{key}: unknown format {fmt!r}")
        if bad := [h for h in hosts if not HOST.fullmatch(h) or re.fullmatch(r"[0-9.]+", h)]:
            raise SourceError(f"{key}: bad hosts {bad}")
        found[key] = Source(
            key,
            entry["name"],
            kind,
            entry["group"],
            url,
            hosts,
            fmt,
            entry.get("note", ""),
            entry.get("read", True) is True,
            float(entry.get("spacing", 3.0)),
            str(entry.get("about", "")),
            fields,
        )
    return found


def all_hosts(listed: dict[str, Source]) -> frozenset[str]:
    return frozenset().union(*(s.hosts for s in listed.values()))


def check_query(query: str) -> str:
    query = " ".join(query.split())
    if not query or len(query) > 200 or not query.isprintable():
        raise SourceError("a query is 1 to 200 printable characters")
    return query


def search_url(source: Source, query: str) -> str:
    return source.url.replace("{query}", urllib.parse.quote(check_query(query), safe=""))


# -- text ------------------------------------------------------------------------------------


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "svg", "head", "nav", "footer", "form", "iframe"}
    BREAK = {"p", "br", "div", "li", "h1", "h2", "h3", "h4", "tr", "section", "article", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self.skipping.append(tag)
        elif tag in self.BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.skipping:
            while self.skipping.pop() != tag:
                pass

    def handle_data(self, data: str) -> None:
        if not self.skipping:
            self.parts.append(data)


def plain(text: str, limit: int) -> str:
    parser = _Text()
    parser.feed(text)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line)[:limit]


# -- formats ---------------------------------------------------------------------------------


def parse_xml(data: bytes) -> ET.Element:
    """Parse XML that has no document type, which is where entities (and XML bombs) are defined.

    The parser refuses it, not a search of the bytes: in some encodings the bytes don't show it."""

    def refuse(*args: object) -> None:
        raise SourceError("the XML has a document type, which isn't accepted")

    check = expat.ParserCreate()
    check.StartDoctypeDeclHandler = check.EntityDeclHandler = refuse
    try:
        check.Parse(data, True)
        return ET.fromstring(data)  # noqa: S314 - checked just above
    except (expat.ExpatError, ET.ParseError, ValueError, LookupError) as exc:
        raise exc if isinstance(exc, SourceError) else SourceError("the XML can't be read") from exc


def _local(tag: object) -> str:
    return str(tag).rsplit("}", 1)[-1]


def _first(node: ET.Element, *names: str) -> str:
    for name in names:
        for child in node:
            if _local(child.tag) == name and (text := "".join(child.itertext()).strip()):
                return text
    return ""


def _link(node: ET.Element) -> str:
    links = [c for c in node if _local(c.tag) == "link"]
    for child in links:
        if child.get("href") and child.get("rel", "alternate") == "alternate":
            return child.get("href", "")
    return next((c.text.strip() for c in links if c.text and c.text.strip()), "")


def parse_feed(data: bytes) -> list[Item]:
    """RSS 1.0 and 2.0, and Atom."""
    items = []
    for node in parse_xml(data).iter():
        if _local(node.tag) in ("item", "entry"):
            date = _first(node, "pubDate", "published", "updated", "date")
            summary = _first(node, "description", "summary", "content", "encoded")
            items.append(Item(plain(_first(node, "title"), 300), _link(node), date[:40], plain(summary, 600)))
    return items


def _json(data: bytes) -> Any:
    try:
        return json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise SourceError("the JSON can't be read") from exc


def _s(value: Any, limit: int = 300) -> str:
    while isinstance(value, list):
        value = value[0] if value else ""
    return plain(str(value), limit) if isinstance(value, str | int | float) else ""


def _at(value: Any, path: str) -> Any:
    for name in path.split(".") if path else ():
        if isinstance(value, list):
            value = value[0] if value else None
        value = value.get(name) if isinstance(value, dict) else None
    return value


def _by_fields(d: Any, fields: dict[str, str]) -> list[Item]:
    """A search's answer, by the templates its entry in the list gives. An item's values are only ever text."""
    found = _at(d, fields["items"])
    if not isinstance(found, list):
        raise KeyError(fields["items"])
    out = []
    for item in found:

        def fill(template: str, item: Any = item) -> str:
            return re.sub(r"\{([\w.]+)\}", lambda m: _s(_at(item, m.group(1)), 600), template)

        out.append(Item(*(fill(fields[f])[:600] for f in FIELDS)))
    return out


def _wikipedia(d: Any, site: str = "en.wikipedia.org") -> list[Item]:
    return [
        Item(
            _s(p["title"]),
            f"https://{site}/wiki/" + urllib.parse.quote(str(p["title"]).replace(" ", "_")),
            _s(p.get("timestamp")),
            _s(p.get("snippet"), 600),
        )
        for p in d["query"]["search"]
    ]


def _crossref(d: Any) -> list[Item]:
    out = []
    for w in d["message"]["items"]:
        year = "-".join(str(n) for n in (w.get("issued", {}).get("date-parts") or [[""]])[0])
        summary = f"{_s(w.get('publisher'))}; {_s(w.get('container-title'))}. {_s(w.get('abstract'), 600)}"
        out.append(Item(_s(w.get("title")), _s(w.get("URL")), year, summary))
    return out


def _openalex(d: Any) -> list[Item]:
    out = []
    for w in d["results"]:
        source = ((w.get("primary_location") or {}).get("source") or {}).get("display_name")
        note = f"{_s(source)}; cited by {_s(w.get('cited_by_count'))}"
        out.append(Item(_s(w.get("title")), _s(w.get("doi") or w.get("id")), _s(w.get("publication_date")), note))
    return out


def _europepmc(d: Any) -> list[Item]:
    return [
        Item(
            _s(r.get("title")),
            f"https://europepmc.org/article/{_s(r.get('source'))}/{_s(r.get('id'))}",
            _s(r.get("firstPublicationDate") or r.get("pubYear")),
            f"{_s(r.get('journalTitle'))}. {_s(r.get('abstractText'), 600)}",
        )
        for r in d["resultList"]["result"]
    ]


def _doaj(d: Any) -> list[Item]:
    out = []
    for r in d["results"]:
        b = r["bibjson"]
        links = [link.get("url") for link in b.get("link", []) if link.get("type") == "fulltext"]
        out.append(Item(_s(b.get("title")), _s(links), _s(b.get("year")), _s(b.get("abstract"), 600)))
    return out


def _openlibrary(d: Any) -> list[Item]:
    return [
        Item(_s(b.get("title")), "https://openlibrary.org" + _s(b.get("key")), _s(b.get("first_publish_year")),
             ", ".join(_s(a) for a in (b.get("author_name") or [])[:5]))
        for b in d["docs"]
    ]  # fmt: skip


def _nvd(d: Any) -> list[Item]:
    out = []
    for v in d["vulnerabilities"]:
        c = v["cve"]
        text = next((x["value"] for x in c.get("descriptions", []) if x.get("lang") == "en"), "")
        url = "https://nvd.nist.gov/vuln/detail/" + _s(c.get("id"))
        out.append(Item(_s(c.get("id")), url, _s(c.get("published")), _s(text, 600)))
    return out


def _federalregister(d: Any) -> list[Item]:
    return [
        Item(_s(r.get("title")), _s(r.get("html_url")), _s(r.get("publication_date")), _s(r.get("abstract"), 600))
        for r in d["results"]
    ]


PARSERS: dict[str, Callable[..., list[Item]]] = {
    "wikipedia": _wikipedia,
    "crossref": _crossref,
    "openalex": _openalex,
    "europepmc": _europepmc,
    "doaj": _doaj,
    "openlibrary": _openlibrary,
    "nvd": _nvd,
    "federalregister": _federalregister,
}


def parse(source: Source, data: bytes) -> list[Item]:
    if source.format == "feed":
        return parse_feed(data)
    try:
        if source.format == "json":
            return _by_fields(_json(data), dict(source.fields))
        site = (host_of(source.url.replace("{query}", "x")),) if source.format == "wikipedia" else ()
        return PARSERS[source.format](_json(data), *site)
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise SourceError(f"{source.name} answered in a form this worker doesn't know") from exc
