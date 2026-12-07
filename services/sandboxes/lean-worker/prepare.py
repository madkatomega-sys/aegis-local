"""Fetch Mathlib into /mathlib for the Lean worker. Runs in `lean-prepare`, which has a network.

A Lake project that requires Mathlib at the tag matching the worker's Lean version is set up in a
fresh folder; `lake update` fetches Mathlib's source and its dependencies with git, and `lake exe
cache get` downloads their compiled files from Mathlib's cache rather than building them (hours).
A check that `import Mathlib` works comes last; only then does the new folder replace the old one,
so a failed fetch leaves whatever was there before.

The worker mounts /mathlib read-only and has no network; it reads the compiled files only.
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(os.environ.get("AEGIS_MATHLIB", "/mathlib"))
VERSION = os.environ.get("AEGIS_LEAN_VERSION", "")


def run(args: list[str], cwd: Path, env: dict[str, str]) -> str:
    print("$", " ".join(args), flush=True)
    proc = subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True)  # noqa: S603
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-15:]
    print("\n".join(tail), flush=True)
    if proc.returncode != 0:
        sys.exit(f"failed: {' '.join(args)} (exit {proc.returncode})")
    return proc.stdout


def size_of(folder: Path) -> int:
    return sum(f.stat().st_size for f in folder.rglob("*") if f.is_file() and not f.is_symlink())


def main() -> int:
    if not VERSION:
        sys.exit("AEGIS_LEAN_VERSION is not set")
    tag = f"v{VERSION}"
    new, project, cache = ROOT / "project.new", ROOT / "project", ROOT / "cache"
    shutil.rmtree(new, ignore_errors=True)
    new.mkdir(parents=True)
    (new / "lean-toolchain").write_text(f"leanprover/lean4:{tag}\n", encoding="utf-8")
    (new / "lakefile.toml").write_text(
        'name = "aegis"\n\n[[require]]\nname = "mathlib"\n'
        f'git = "https://github.com/leanprover-community/mathlib4"\nrev = "{tag}"\n',
        encoding="utf-8",
    )
    env = {**os.environ, "HOME": tempfile.gettempdir(), "XDG_CACHE_HOME": str(cache), "MATHLIB_NO_CACHE_ON_UPDATE": "1"}
    run(["lake", "update"], new, env)
    run(["lake", "exe", "cache", "get"], new, env)
    (new / "Check.lean").write_text("import Mathlib\n\nexample : (2 : ℝ) + 2 = 4 := by norm_num\n", encoding="utf-8")
    run(["lake", "env", "lean", "Check.lean"], new, env)
    (new / "Check.lean").unlink()
    manifest = json.loads((new / "lake-manifest.json").read_text(encoding="utf-8"))
    revs = {p["name"]: p.get("rev", "") for p in manifest.get("packages", [])}
    shutil.rmtree(cache, ignore_errors=True)  # the downloaded archives; the unpacked files stay
    for package in (new / ".lake" / "packages").iterdir():
        shutil.rmtree(package / ".git", ignore_errors=True)  # history the worker doesn't need
    info = {
        "mathlib": tag,
        "mathlib_commit": revs.get("mathlib", ""),
        "packages": revs,
        "lean": VERSION,
        "fetched": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "bytes": size_of(new),
    }
    (new / "aegis-mathlib.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    shutil.rmtree(project, ignore_errors=True)
    new.rename(project)
    print(f"Mathlib {tag} ({info['mathlib_commit'][:12]}) ready: {info['bytes'] / 1e9:.1f} GB", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
