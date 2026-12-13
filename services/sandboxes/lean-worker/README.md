# lean-worker

Sandboxed MCP worker that checks Lean 4 proofs with a pinned toolchain (Lean 4.36.0, from the
release on GitHub, pinned by the SHA-256 GitHub publishes for each architecture).

| Tool | What it does |
|---|---|
| `check_theorem` | Prove a given statement with a given proof; `proved` only with no errors, no `sorry`, and no axiom beyond `propext`, `Classical.choice` and `Quot.sound` |
| `check_lean_file` | Check a whole file; Lean's messages with line and column and the theorem or definition each is in, and a hint on "No goals to be solved", which is an error |
| `lean_info` | The Lean version, and whether Mathlib is installed |

Each check runs `lean --json` on a fresh temporary file, in its own process group, killed at a
wall-clock limit (`AEGIS_LEAN_TIMEOUT`, 120 seconds). `check_theorem` writes the statement itself,
so a proof can't pass by proving something else, and reads the theorem's axioms from Lean's own
`#print axioms` answer, located by its line so an `#eval` that prints the same words doesn't count.

Lean runs code while it checks (`#eval`, macros); here that code has no network, a read-only root,
dropped capabilities and the time limit, like the code worker's tests.

## Mathlib (optional)

`python aegis.py lean mathlib` runs `lean-prepare`, the same image on a network of its own, which
fetches Mathlib at the tag matching the Lean version (`lake update`, then `lake exe cache get` for
the compiled files) into the `lean-mathlib` volume, checks that `import Mathlib` works, and only
then replaces what was there. The worker mounts that volume read-only and reads the compiled
files directly (`LEAN_PATH`); it never runs Lake and never reaches the network.

Measured on v4.36.0: Mathlib and its dependencies take 7.3 GB in the volume. A check that imports
Mathlib takes about 4 seconds (16 for the first after the worker starts, while the files are read
in), and the worker then uses about 2.4 GB on Windows. Its limit, and `lean-prepare`'s, is 8 GB: on
Linux the page cache of the files Lean maps counts against it, and `import Mathlib` peaked at
6.2 GB there, where 4 GB never finished. Core Lean proofs take 0.2 seconds.

## Enabling it

`python aegis.py lean enable` sets `AEGIS_LEAN_ENABLED=true` in `.env`; `up` then starts this
worker (Compose profile `lean`) and the guard adds its `lean__` tools. `lean disable` turns it off
again and leaves Mathlib where it is.
