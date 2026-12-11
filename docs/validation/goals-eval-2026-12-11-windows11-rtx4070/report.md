| Fixture | Arm | Runs | Tasks finished | Goal says done | Interventions | Median wall time | Median tokens |
|---|---|---|---|---|---|---|---|
| invoice | one | 1 | 4/5 | 0/5 | 0 | 30 min | 365k |
| invoice | hierarchy | 1 | 0/5 | 0/5 | 0 | 30 min | 408k |
| invoice | best-of-3 | 1 | 4/5 | 0/5 | 4 | 30 min | 397k |
| rev | one | 1 | 3/3 | 3/3 | 0 | 26 min | 246k |
| rev | hierarchy | 1 | 0/3 | 1/3 | 0 | 30 min | 386k |
| rev | best-of-3 | 1 | 0/3 | 0/3 | 2 | 30 min | 286k |
| shop | one | 1 | 4/4 | 4/4 | 0 | 14 min | 170k |
| shop | hierarchy | 1 | 3/4 | 3/4 | 7 | 30 min | 392k |
| **all** | one | 3 | 11/12 | 7/12 | 0 | 26 min | 246k |
| **all** | hierarchy | 3 | 3/12 | 4/12 | 7 | 30 min | 392k |
| **all** | best-of-3 | 2 | 4/8 | 0/8 | 6 | 30 min | 341k |

Hierarchy finished 3 of 12 tasks against one agent's 11 of 12: it doesn't beat one agent, so hierarchies stay opt-in.

Failure checks fired: specification 61, misalignment 31, verification 0

