# Open pull requests that collide, on a seeded repository (R5)

`python aegis.py review --open OWNER/NAME` on the private scratch repository from
[G5](../github-2026-12-19-windows11-rtx4070/README.md), 2026-12-20, with its read-only token.

Three pull requests were seeded there before the command was written:

| Pull request | What it changes | Seeded relation |
|---|---|---|
| #4 | Adds `jobs/durations.py` with `parse_duration`; uses it in `jobs/settings.py` | Defines what #5 needs |
| #5 | Adds a setting in `jobs/settings.py` that calls `parse_duration` | Overlaps #4, and needs it first |
| #6 | A docstring in `jobs/schedule.py` | None |

The [report](report.txt) has the one overlap, says why #5 waits for #4, and suggests #4, #5, #6. Asked what
follows when #4 merges, it has a note for #5 and none for #6. The repository's issues, pull requests and
comments were the same before and after.

## On other people's repositories

Two public repositories, to see how often it is wrong (no token, and nothing recorded here but the counts):

- `pallets/click`, 7 open pull requests: 15 overlapping pairs. The first version also reported three needs, all
  false: names such as `command` and `test`, defined inside another function or only mentioned. Now only a
  top-level definition outside tests counts, and a mention in a document doesn't. It reports none.
- `pallets/flask`, 3 open pull requests: no overlap and no need.

Neither has a known real dependency between pull requests, so this says something about false alarms and
nothing about misses.

## Limits

- A name is matched by its spelling in added lines. A use under another name is missed, and so is a need that
  isn't a name: a changed default, a data format, a setting.
- Line numbers are those of the commit each pull request started from. When two started from different
  commits, "the same lines" and "different lines" are good guesses. Only a merge settles it.
- It reads the newest 100 open pull requests, one request or more for each. Without a token GitHub allows 60
  requests an hour.
