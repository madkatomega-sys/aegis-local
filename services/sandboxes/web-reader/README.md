# Web reader

Headlines, searches and pages from the sources in `config/web-sources.toml`, and nothing else. Off
unless `AEGIS_WEB_ENABLED=true`. Two containers run from this image:

| Container | Runs | Networks |
|---|---|---|
| `web-reader` | `server.py`: the MCP tools, fetching and parsing | internal only: one shared with the guard, one with the gateway |
| `web-egress` | `egress.py`: connects to listed hosts on public addresses | the gateway's, and one with a route out |

The container that parses pages has no route out, and the one with a route out parses nothing: TLS
runs between the reader and the site, through the gateway. At startup the gateway makes private networks
and the host unreachable in its own routing table (`netblock.py`), then gives up root and every
capability. It doesn't start if that fails.

| Tool | What leaves the machine |
|---|---|
| `headlines` | nothing about the query: feeds are fetched whole and searched here |
| `search` | the query, to the chosen source |
| `read` | a request for a page an earlier result named; a caller never gives a URL |

The guard holds a call once the chat has read private data, quarantines every answer, and keeps private
data out of a chat that has used the web. Each call is logged (`python aegis.py web`) (`config/policy.yaml`, [the threat model](../../../docs/THREAT-MODEL.md)).
